"""State coordinator for the Netlea pump integration."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn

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

    def _running(self, *work_modes: int) -> bool:
        state = self.state
        return state is not None and state.is_on and state.work_mode in work_modes

    @property
    def is_feeding(self) -> bool:
        return self._running(p.WORK_MODE_FEED)

    def _selected(self, live: bool, observed: int | None, chosen: int | None) -> int | None:
        """The device's value while its mode runs, else the value chosen in HA."""
        if live or chosen is None:
            return observed
        return chosen

    @property
    def selected_grade(self) -> int | None:
        state = self.state
        return self._selected(
            self._running(p.WORK_MODE_CONSTANT, p.WORK_MODE_WAVE),
            state.grade if state is not None else None,
            self.grade,
        )

    @property
    def selected_wave_level(self) -> int | None:
        state = self.state
        return self._selected(
            self._running(p.WORK_MODE_WAVE),
            state.wave_level if state is not None else None,
            self.wave_level,
        )

    @property
    def selected_wave_mode(self) -> int | None:
        state = self.state
        return self._selected(
            self._running(p.WORK_MODE_WAVE),
            state.wave_mode if state is not None else None,
            self.wave_mode,
        )

    @property
    def selected_feed_level(self) -> int:
        feed_minutes = self.capabilities.feed_minutes
        state = self.state
        level = self._selected(
            self.is_feeding,
            state.feeding_level if state is not None else None,
            self.feed_level,
        )
        if level in feed_minutes:
            return level
        if self.feed_level in feed_minutes:
            return self.feed_level
        return self.capabilities.feed_default_level

    def _levels(self, **overrides: int) -> dict[str, int]:
        """Levels to send with a mode change: chosen values, else the device's."""
        levels = {
            "grade": self.selected_grade,
            "wave_level": self.selected_wave_level,
            "wave_mode": self.selected_wave_mode,
            "feeding_level": self.selected_feed_level,
        }
        levels.update(overrides)
        return {key: value for key, value in levels.items() if value is not None}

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

    async def _async_require_session(self, conn: PumpConnection) -> None:
        """Raise if the session used for an awaited command is no longer live."""
        if self._session_is_live(conn):
            return
        self._mark_disconnected()
        await self._async_close()
        raise HomeAssistantError(
            f"{self.device_name}: disconnected after command"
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

    async def _async_execute(
        self, action: Callable[[PumpConnection], Coroutine[Any, Any, None]]
    ) -> None:
        async with self._lock:
            await self._async_ensure_connected()
            assert self._conn is not None
            conn = self._conn
            try:
                await action(conn)
            except PumpNotConnected as err:
                self._mark_disconnected()
                await self._async_close()
                raise HomeAssistantError(f"{self.device_name}: {err}") from err
            except PumpCommandError as err:
                await self._async_rejected(conn, err)
            except PumpError as err:
                await self._async_close()
                raise HomeAssistantError(f"{self.device_name}: {err}") from err

            await self._async_require_session(conn)
            if conn.state is None:
                try:
                    await conn.async_query_state()
                except PumpError as err:
                    if not self._session_is_live(conn):
                        await self._async_require_session(conn)
                    raise HomeAssistantError(
                        f"{self.device_name}: {err}"
                    ) from err
                await self._async_require_session(conn)
            self._publish_snapshot(conn)

    async def _async_rejected(
        self, conn: PumpConnection, err: PumpCommandError
    ) -> NoReturn:
        """The pump answered and refused the command; the link is fine.

        Keep the session and read the state now, so a fault the pump has not
        pushed (it refuses commands with code 2 while alarmed) shows up at
        once instead of at the next poll.
        """
        try:
            await conn.async_query_state()
        except PumpError:
            pass
        if self._session_is_live(conn):
            self._publish_snapshot(conn)
        if err.code == p.CODE_ALARM:
            raise HomeAssistantError(
                f"{self.device_name}: the pump reports an alarm and refused the command"
            ) from err
        raise HomeAssistantError(f"{self.device_name}: {err}") from err

    async def async_turn_on(self) -> None:
        levels = self._levels()
        await self._async_execute(lambda conn: conn.async_turn_on(**levels))

    async def async_turn_off(self) -> None:
        await self._async_execute(lambda conn: conn.async_turn_off())

    async def async_set_work_mode(self, work_mode: int) -> None:
        levels = self._levels()
        await self._async_execute(
            lambda conn: conn.async_set_work_mode(work_mode, **levels)
        )

    async def _async_choose(self, live: bool, **change: int) -> None:
        """Send a level now if its mode runs; otherwise keep it for later."""
        if not live:
            self.async_update_listeners()
            return
        state = self.state
        assert state is not None
        levels = self._levels(**change)
        await self._async_execute(
            lambda conn: conn.async_set_work_mode(state.work_mode, **levels)
        )

    async def async_set_flow_level(self, grade: int) -> None:
        self.grade = grade
        await self._async_choose(
            self._running(p.WORK_MODE_CONSTANT, p.WORK_MODE_WAVE), grade=grade
        )

    async def async_set_wave_level(self, level: int) -> None:
        self.wave_level = level
        await self._async_choose(self._running(p.WORK_MODE_WAVE), wave_level=level)

    async def async_set_wave_pattern(self, wave_pattern: int) -> None:
        self.wave_mode = wave_pattern
        await self._async_choose(
            self._running(p.WORK_MODE_WAVE), wave_mode=wave_pattern
        )

    async def async_set_feed_duration(self, feeding_level: int) -> None:
        """Choose the feed duration; never starts a feed.

        While feeding, Feed is re-sent with the new level like the app does
        (the countdown restarts).
        """
        self.feed_level = feeding_level
        await self._async_choose(self.is_feeding, feeding_level=feeding_level)

    async def async_update_settings(self, **changes: Any) -> None:
        async with self._lock:
            await self._async_ensure_connected()
            assert self._conn is not None
            conn = self._conn
            try:
                current = conn.settings or await conn.async_query_settings()
                updated = dataclasses.replace(current, **changes)
                await conn.async_set_settings(updated)
            except PumpNotConnected as err:
                self._mark_disconnected()
                await self._async_close()
                raise HomeAssistantError(f"{self.device_name}: {err}") from err
            except PumpCommandError as err:
                await self._async_rejected(conn, err)
            except PumpError as err:
                await self._async_close()
                raise HomeAssistantError(f"{self.device_name}: {err}") from err

            await self._async_require_session(conn)
            self._publish_snapshot(conn)
