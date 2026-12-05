"""Shared coordinator: one permanent BLE session per device, commands under a lock."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import timedelta
from typing import Any, Generic, TypeVar

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    HomeAssistantError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import protocol as p
from .catalog import DeviceModel, get_catalog
from .connection import (
    NetleaCommandError,
    NetleaConnection,
    NetleaError,
    NetleaNotConnected,
    NetleaProtocolError,
    NetleaTimeout,
    NetleaTokenRejected,
)
from .const import (
    CONF_ADDRESS,
    CONF_MODEL,
    CONF_NAME,
    CONF_SYS_CONFIG_ID,
    CONF_TOKEN,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

ConnT = TypeVar("ConnT", bound=NetleaConnection)
DataT = TypeVar("DataT")
StateT = TypeVar("StateT")

Action = Callable[[Any], Coroutine[Any, Any, None]]


def parse_token(value: Any) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 0)
    except (TypeError, ValueError):
        # The app uses the add-time Unix timestamp as its link token.
        return int(time.time())


def resolve_model(entry: ConfigEntry) -> DeviceModel | None:
    catalog = get_catalog()
    model = catalog.model_by_name(entry.data.get(CONF_MODEL))
    if model is None:
        model = catalog.model_by_sys_config(int(entry.data.get(CONF_SYS_CONFIG_ID, -1)))
    return model


class NetleaCoordinator(DataUpdateCoordinator[DataT], Generic[ConnT, DataT, StateT]):
    """Maintain the BLE session and run commands for one device.

    Subclasses provide the connection type, the link setup, what a poll
    reads, and the published snapshot.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, *, kind: str) -> None:
        model = resolve_model(entry)
        capabilities = get_catalog().capabilities(model) if model is not None else None
        if model is None or capabilities is None:
            raise ConfigEntryError(
                f"{kind.capitalize()} model {entry.data.get(CONF_MODEL)!r} "
                "is not in the catalog"
            )
        self.model: DeviceModel = model
        self.capabilities = capabilities
        self.address: str = entry.data[CONF_ADDRESS]
        self.entry_id: str = entry.entry_id
        self.device_name: str = entry.title or entry.data.get(CONF_NAME) or model.name
        self.token: int = parse_token(entry.data.get(CONF_TOKEN))

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {self.device_name}",
            update_interval=timedelta(seconds=DEFAULT_POLL_INTERVAL),
        )
        self._entry = entry
        # From the OTA version query on connect; shown as the device firmware.
        self.firmware_version: str | None = None
        self._conn: ConnT | None = None
        self._lock = asyncio.Lock()

    # -- device-specific hooks ----------------------------------------------

    def _new_connection(self, ble_device: Any) -> ConnT:
        raise NotImplementedError

    async def _async_open(self, conn: ConnT) -> None:
        """Link setup after the BLE connection is up."""
        raise NotImplementedError

    async def _async_poll(self, conn: ConnT) -> None:
        """Refresh the session's cached state (raise NetleaError on failure)."""
        raise NotImplementedError

    def _snapshot(self, conn: ConnT) -> DataT | None:
        raise NotImplementedError

    def _follow_device(self, data: DataT) -> None:
        """Track what the device reports (e.g. changes made on the device)."""

    def _conn_state(self, conn: ConnT) -> StateT | None:
        return getattr(conn, "state", None)

    # -- publishing ---------------------------------------------------------

    def _publish_snapshot(self, conn: ConnT) -> None:
        snapshot = self._snapshot(conn)
        if snapshot is not None:
            self.async_set_updated_data(snapshot)

    def async_set_updated_data(self, data: DataT) -> None:
        super().async_set_updated_data(data)
        self._follow_device(data)

    # -- coordinator lifecycle ----------------------------------------------

    async def _async_update_data(self) -> DataT:
        async with self._lock:
            await self._async_ensure_connected()
            assert self._conn is not None
            conn = self._conn
            try:
                await self._async_poll(conn)
            except NetleaError as err:
                await self._async_close()
                raise UpdateFailed(f"{self.device_name}: {err}") from err
            await self._async_require_poll_session(conn)
            snapshot = self._snapshot(conn)
            if snapshot is None:
                raise UpdateFailed(f"{self.device_name}: no state reported")
            self._follow_device(snapshot)
            return snapshot

    async def _async_ensure_connected(self) -> None:
        if self._conn is not None and self._conn.is_connected:
            return
        await self._async_close()
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise UpdateFailed(
                f"{self.device_name} ({self.address}) is not in Bluetooth range"
            )
        conn = self._new_connection(ble_device)
        conn.add_listener(self._handle_push)
        try:
            await conn.async_connect(disconnected_callback=self._handle_disconnect)
            await self._async_open(conn)
            self.firmware_version = conn.firmware_version or self.firmware_version
        except NetleaTokenRejected as err:
            await conn.async_disconnect()
            raise ConfigEntryAuthFailed(
                f"{self.device_name} is paired with another app: {err}"
            ) from err
        except Exception as err:  # noqa: BLE001 - bleak raises many types
            await conn.async_disconnect()
            raise UpdateFailed(f"could not connect to {self.device_name}: {err}") from err
        self._conn = conn

    async def _async_close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            await conn.async_disconnect()

    async def async_shutdown(self) -> None:
        """Disconnect when the config entry is unloaded."""
        await self._async_close()
        parent_shutdown = getattr(super(), "async_shutdown", None)
        if parent_shutdown is not None:
            await parent_shutdown()

    def _session_is_live(self, conn: ConnT | None) -> bool:
        return conn is not None and conn is self._conn and conn.is_connected

    def _mark_disconnected(self) -> None:
        self.async_set_update_error(NetleaError(f"{self.device_name} disconnected"))

    async def _async_require_poll_session(
        self, conn: ConnT, cause: Exception | None = None
    ) -> None:
        """Raise UpdateFailed if the polling session is no longer live."""
        if self._session_is_live(conn):
            return
        self._mark_disconnected()
        await self._async_close()
        raise UpdateFailed(f"{self.device_name}: disconnected while polling") from cause

    @callback
    def _handle_disconnect(self, conn: ConnT) -> None:
        if conn is not self._conn:
            return
        self._conn = None
        self._mark_disconnected()

    @callback
    def _handle_push(self, conn: ConnT, _reason: str) -> None:
        if not self._session_is_live(conn):
            return
        self._publish_snapshot(conn)

    # -- command execution ----------------------------------------------------

    def _command_error(self, err: Exception) -> HomeAssistantError:
        """A translated error for a failed command."""
        if isinstance(err, NetleaTokenRejected | ConfigEntryAuthFailed):
            self._entry.async_start_reauth(self.hass)
            key = "not_owner"
        elif isinstance(err, NetleaCommandError) and err.code == p.CODE_ALARM:
            key = "alarm"
        elif isinstance(err, NetleaCommandError) and err.code != p.CODE_TOKEN_FAIL:
            key = "refused"
        elif isinstance(err, UpdateFailed):
            key = "cannot_connect"
        elif isinstance(err, NetleaTimeout | NetleaProtocolError):
            key = "no_response"
        else:
            key = "disconnected"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.device_name},
        )

    async def _async_execute(
        self, decide: Callable[[ConnT, StateT], Action | None]
    ) -> None:
        """Decide and run a command under the operation lock.

        ``decide`` runs after any earlier command has finished, against the
        current session's state, and returns the write to send (or None when
        there is nothing to send). Choices are never resolved outside the lock.

        Refused by the device (codes 1, 2, 3): the link is fine, so keep the
        session and publish what the device reported. Anything else (link
        loss, no answer, malformed reply, token rejected): close the session;
        the next action reconnects.
        """
        async with self._lock:
            try:
                await self._async_ensure_connected()
            except (UpdateFailed, ConfigEntryAuthFailed) as err:
                raise self._command_error(err) from err
            assert self._conn is not None
            conn = self._conn
            state = self._conn_state(conn)
            if state is None:
                await self._async_close()
                raise self._command_error(NetleaTimeout("no state"))
            action = decide(conn, state)
            if action is None:
                self.async_update_listeners()
                return
            try:
                await action(conn)
            except NetleaError as err:
                refused = (
                    isinstance(err, NetleaCommandError)
                    and err.code != p.CODE_TOKEN_FAIL
                )
                if refused and self._session_is_live(conn):
                    self._publish_snapshot(conn)
                else:
                    self._mark_disconnected()
                    await self._async_close()
                raise self._command_error(err) from err

            if not self._session_is_live(conn):
                self._mark_disconnected()
                await self._async_close()
                raise self._command_error(NetleaNotConnected("disconnected"))
            self._publish_snapshot(conn)
