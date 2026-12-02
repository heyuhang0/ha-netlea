"""State coordinator for the Netlea pump integration."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import protocol as p
from .catalog import PumpCapabilities, PumpModel, get_catalog
from .const import (
    CONF_ADDRESS,
    CONF_MODEL,
    CONF_NAME,
    CONF_SYS_CONFIG_ID,
    CONF_TOKEN,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
)
from .pump_client import (
    PumpCommandError,
    PumpConnection,
    PumpError,
    PumpNotConnected,
    PumpProtocolError,
    PumpTimeout,
)

_LOGGER = logging.getLogger(__name__)


def _parse_token(value: Any) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 0)
    except (TypeError, ValueError):
        # The app uses the add-time Unix timestamp as its link token.
        return int(time.time())


Action = Callable[[PumpConnection], Coroutine[Any, Any, None]]


@dataclass
class PumpData:
    """A published snapshot of the pump's observations."""

    state: p.PumpState
    settings: p.PumpSettings | None = None
    state_received_at: datetime | None = None


class NetleaPumpCoordinator(DataUpdateCoordinator[PumpData]):
    """Maintain the BLE session and expose pump state/commands."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        catalog = get_catalog()
        model = catalog.model_by_name(entry.data.get(CONF_MODEL))
        if model is None:
            model = catalog.model_by_sys_config(
                int(entry.data.get(CONF_SYS_CONFIG_ID, -1))
            )
        capabilities = catalog.capabilities(model) if model is not None else None
        if model is None or capabilities is None:
            raise ConfigEntryError(
                f"Pump model {entry.data.get(CONF_MODEL)!r} is not in the catalog"
            )

        self.model: PumpModel = model
        self.capabilities: PumpCapabilities = capabilities
        self.address: str = entry.data[CONF_ADDRESS]
        self.entry_id: str = entry.entry_id
        self.device_name: str = entry.title or entry.data.get(CONF_NAME) or model.name
        self.device_type: int = model.product_id
        self.token: int = _parse_token(entry.data.get(CONF_TOKEN))

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {self.device_name}",
            update_interval=timedelta(seconds=DEFAULT_POLL_INTERVAL),
        )
        self._entry = entry
        self._conn: PumpConnection | None = None
        # Levels chosen in HA for a mode that is not running. The firmware
        # only takes a mode's levels together with that mode (the app shows
        # them only for the current mode), so they are kept here and sent
        # when the mode is entered. Feed level is restored by its entity.
        self.feed_level: int | None = None
        self.grade: int | None = None
        self.wave_level: int | None = None
        self.wave_mode: int | None = None
        self._lock = asyncio.Lock()

    # -- published snapshot ----------------------------------------------

    @property
    def state(self) -> p.PumpState | None:
        return self.data.state if self.data is not None else None

    @property
    def settings(self) -> p.PumpSettings | None:
        return self.data.settings if self.data is not None else None

    @property
    def estimated_power(self) -> float | None:
        state = self.state
        return self.capabilities.estimated_power(state) if state is not None else None

    @property
    def wave_period_seconds(self) -> float | None:
        state = self.state
        if state is None:
            return None
        level = self.selected_wave_level
        return self.capabilities.wave_period_seconds(level) if level is not None else None

    @property
    def feed_end_time(self) -> datetime | None:
        """End of the feed pause, anchored to the state frame's receipt time."""
        data = self.data
        if data is None or data.state_received_at is None:
            return None
        state = data.state
        if (
            not state.is_on
            or state.work_mode != p.WORK_MODE_FEED
            or state.remain_feeding_seconds <= 0
        ):
            return None
        end = data.state_received_at + timedelta(
            seconds=state.remain_feeding_seconds
        )
        return end if end > dt_util.now(timezone.utc) else None

    # Mode groups whose levels the firmware takes only with that mode.
    GRADE_MODES = (p.WORK_MODE_CONSTANT, p.WORK_MODE_WAVE)
    WAVE_MODES = (p.WORK_MODE_WAVE,)
    FEED_MODES = (p.WORK_MODE_FEED,)

    @staticmethod
    def _running(state: p.PumpState | None, work_modes: tuple[int, ...]) -> bool:
        return state is not None and state.is_on and state.work_mode in work_modes

    @property
    def is_feeding(self) -> bool:
        return self._running(self.state, self.FEED_MODES)

    def _levels(self, state: p.PumpState | None) -> dict[str, int | None]:
        """Each level: the device's while its mode runs, else the one chosen in HA."""

        def pick(modes: tuple[int, ...], observed: int | None, chosen: int | None):
            if self._running(state, modes) or chosen is None:
                return observed
            return chosen

        feed_minutes = self.capabilities.feed_minutes
        feed = pick(
            self.FEED_MODES,
            state.feeding_level if state is not None else None,
            self.feed_level,
        )
        if feed not in feed_minutes:
            feed = (
                self.feed_level
                if self.feed_level in feed_minutes
                else self.capabilities.feed_default_level
            )
        return {
            "grade": pick(
                self.GRADE_MODES, state.grade if state else None, self.grade
            ),
            "wave_level": pick(
                self.WAVE_MODES, state.wave_level if state else None, self.wave_level
            ),
            "wave_mode": pick(
                self.WAVE_MODES, state.wave_mode if state else None, self.wave_mode
            ),
            "feeding_level": feed,
        }

    @property
    def selected_grade(self) -> int | None:
        return self._levels(self.state)["grade"]

    @property
    def selected_wave_level(self) -> int | None:
        return self._levels(self.state)["wave_level"]

    @property
    def selected_wave_mode(self) -> int | None:
        return self._levels(self.state)["wave_mode"]

    @property
    def selected_feed_level(self) -> int:
        level = self._levels(self.state)["feeding_level"]
        assert level is not None
        return level

    def _mode_write(
        self, state: p.PumpState, work_mode: int, **change: int
    ) -> Action:
        """A write of ``work_mode`` with chosen levels, resolved from ``state``."""
        levels = {k: v for k, v in self._levels(state).items() if v is not None}
        levels.update(change)
        return lambda conn: conn.async_set_work_mode(work_mode, **levels)

    def _snapshot(self, conn: PumpConnection) -> PumpData | None:
        if conn.state is None:
            return None
        return PumpData(
            state=conn.state,
            settings=conn.settings,
            state_received_at=conn.state_received_at,
        )

    def _publish_snapshot(self, conn: PumpConnection) -> None:
        snapshot = self._snapshot(conn)
        if snapshot is not None:
            self.async_set_updated_data(snapshot)

    def async_set_updated_data(self, data: PumpData) -> None:
        super().async_set_updated_data(data)
        self._follow_device(data.state)

    def _follow_device(self, state: p.PumpState) -> None:
        """While a mode runs, its levels follow the device (e.g. its buttons)."""
        if not state.is_on:
            return
        if state.work_mode in (p.WORK_MODE_CONSTANT, p.WORK_MODE_WAVE):
            self.grade = state.grade
        if state.work_mode == p.WORK_MODE_WAVE:
            self.wave_level = state.wave_level
            self.wave_mode = state.wave_mode
        if state.work_mode == p.WORK_MODE_FEED and state.feeding_level in self.capabilities.feed_minutes:
            self.feed_level = state.feeding_level

    # -- coordinator lifecycle --------------------------------------------

    async def _async_update_data(self) -> PumpData:
        async with self._lock:
            await self._async_ensure_connected()
            assert self._conn is not None
            conn = self._conn
            try:
                await conn.async_query_state()
            except PumpError as err:
                await self._async_close()
                raise UpdateFailed(f"{self.device_name}: {err}") from err

            try:
                await conn.async_query_settings()
            except PumpNotConnected as err:
                await self._async_require_poll_session(conn, err)
            except PumpError:
                # Settings are optional; keep the last observed settings.
                pass

            await self._async_require_poll_session(conn)
            snapshot = self._snapshot(conn)
            if snapshot is None:
                raise UpdateFailed(f"{self.device_name}: no state reported")
            self._follow_device(snapshot.state)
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
        conn = PumpConnection(ble_device, self.device_name, device_type=self.device_type)
        conn.add_listener(self._handle_push)
        try:
            await conn.async_connect(disconnected_callback=self._handle_disconnect)
            await conn.async_ota_query()
            await conn.async_link_init(self.token)
            await conn.async_detect_protocol()
        except Exception as err:  # noqa: BLE001 - bleak raises many types
            await conn.async_disconnect()
            raise UpdateFailed(
                f"could not connect to {self.device_name}: {err}"
            ) from err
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

    def _session_is_live(self, conn: PumpConnection | None) -> bool:
        return conn is not None and conn is self._conn and conn.is_connected

    def _mark_disconnected(self) -> None:
        self.async_set_update_error(
            PumpError(f"{self.device_name} disconnected")
        )

    async def _async_require_poll_session(
        self, conn: PumpConnection, cause: Exception | None = None
    ) -> None:
        """Raise UpdateFailed if the polling session is no longer live."""
        if self._session_is_live(conn):
            return
        self._mark_disconnected()
        await self._async_close()
        raise UpdateFailed(
            f"{self.device_name}: disconnected while polling"
        ) from cause

    @callback
    def _handle_disconnect(self, conn: PumpConnection) -> None:
        if conn is not self._conn:
            return
        self._conn = None
        self._mark_disconnected()

    @callback
    def _handle_push(self, conn: PumpConnection, _reason: str) -> None:
        if not self._session_is_live(conn):
            return
        self._publish_snapshot(conn)

    # -- command execution ------------------------------------------------

    def _command_error(self, err: Exception) -> HomeAssistantError:
        """A translated error for a failed command."""
        if isinstance(err, PumpCommandError) and err.code == p.CODE_ALARM:
            key = "alarm"
        elif isinstance(err, PumpCommandError) and err.code != p.CODE_TOKEN_FAIL:
            key = "refused"
        elif isinstance(err, UpdateFailed):
            key = "cannot_connect"
        elif isinstance(err, PumpTimeout | PumpProtocolError):
            key = "no_response"
        else:
            key = "disconnected"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.device_name},
        )

    async def _async_execute(
        self, decide: Callable[[PumpConnection, p.PumpState], Action | None]
    ) -> None:
        """Decide and run a command under the operation lock.

        ``decide`` runs after any earlier command has finished, against the
        current session's state, and returns the write to send (or None when
        there is nothing to send). Choices and the target mode are never
        resolved outside the lock.

        Refused by the pump (codes 1, 2, 3): the link is fine, so keep the
        session and publish what the pump reported. Anything else (link
        loss, no answer, malformed reply, token rejected): close the session;
        the next action reconnects.
        """
        async with self._lock:
            try:
                await self._async_ensure_connected()
            except UpdateFailed as err:
                raise self._command_error(err) from err
            assert self._conn is not None
            conn = self._conn
            if conn.state is None:
                await self._async_close()
                raise self._command_error(PumpTimeout("no state"))
            action = decide(conn, conn.state)
            if action is None:
                self.async_update_listeners()
                return
            try:
                await action(conn)
            except PumpError as err:
                refused = (
                    isinstance(err, PumpCommandError)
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
                raise self._command_error(PumpNotConnected("disconnected"))
            self._publish_snapshot(conn)

    async def async_turn_on(self) -> None:
        def decide(conn: PumpConnection, state: p.PumpState) -> Action:
            levels = {k: v for k, v in self._levels(state).items() if v is not None}
            return lambda conn: conn.async_turn_on(**levels)

        await self._async_execute(decide)

    async def async_turn_off(self) -> None:
        await self._async_execute(lambda conn, state: lambda conn: conn.async_turn_off())

    async def async_set_work_mode(self, work_mode: int) -> None:
        await self._async_execute(
            lambda conn, state: self._mode_write(state, work_mode)
        )

    async def _async_choose(
        self, modes: tuple[int, ...], attr: str, key: str, value: int
    ) -> None:
        """Choose a level (``attr`` here, ``key`` on the wire).

        Decided under the lock: sent now if its mode runs, else kept for the
        next time that mode is entered.
        """

        def decide(conn: PumpConnection, state: p.PumpState) -> Action | None:
            setattr(self, attr, value)
            if not self._running(state, modes):
                return None
            return self._mode_write(state, state.work_mode, **{key: value})

        await self._async_execute(decide)

    async def async_set_flow_level(self, grade: int) -> None:
        await self._async_choose(self.GRADE_MODES, "grade", "grade", grade)

    async def async_set_wave_level(self, level: int) -> None:
        await self._async_choose(self.WAVE_MODES, "wave_level", "wave_level", level)

    async def async_set_wave_pattern(self, wave_pattern: int) -> None:
        await self._async_choose(self.WAVE_MODES, "wave_mode", "wave_mode", wave_pattern)

    async def async_set_feed_duration(self, feeding_level: int) -> None:
        """Choose the feed duration; never starts a feed.

        While feeding, Feed is re-sent with the new level like the app does
        (the countdown restarts).
        """
        await self._async_choose(
            self.FEED_MODES, "feed_level", "feeding_level", feeding_level
        )

    async def async_update_settings(self, **changes: Any) -> None:
        async def write(conn: PumpConnection) -> None:
            current = conn.settings or await conn.async_query_settings()
            await conn.async_set_settings(dataclasses.replace(current, **changes))

        await self._async_execute(lambda conn, state: write)
