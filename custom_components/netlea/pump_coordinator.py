"""Pump coordinator: state, settings and commands for one pump."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import protocol as p
from .catalog import PumpCapabilities
from .connection import NetleaError, NetleaNotConnected
from .coordinator import Action, NetleaCoordinator
from .pump_client import PumpConnection


@dataclass
class PumpData:
    """A published snapshot of the pump's observations."""

    state: p.PumpState
    settings: p.PumpSettings | None = None
    state_received_at: datetime | None = None


class NetleaPumpCoordinator(NetleaCoordinator[PumpConnection, PumpData, p.PumpState]):
    """Maintain the BLE session and expose pump state/commands."""

    capabilities: PumpCapabilities

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, entry, kind="pump")
        self.device_type: int = self.model.product_id
        # Levels chosen in HA for a mode that is not running. The firmware
        # only takes a mode's levels together with that mode (the app shows
        # them only for the current mode), so they are kept here and sent
        # when the mode is entered. Feed level is restored by its entity.
        self.feed_level: int | None = None
        self.grade: int | None = None
        self.wave_level: int | None = None
        self.wave_mode: int | None = None

    # -- session hooks --------------------------------------------------------

    def _new_connection(self, ble_device: Any) -> PumpConnection:
        return PumpConnection(ble_device, self.device_name, device_type=self.device_type)

    async def _async_open(self, conn: PumpConnection) -> None:
        await conn.async_ota_query()
        await conn.async_link_init(self.token)
        await conn.async_detect_protocol()

    async def _async_poll(self, conn: PumpConnection) -> None:
        await conn.async_query_state()
        try:
            await conn.async_query_settings()
        except NetleaNotConnected as err:
            await self._async_require_poll_session(conn, err)
        except NetleaError:
            # Settings are optional; keep the last observed settings.
            pass

    def _snapshot(self, conn: PumpConnection) -> PumpData | None:
        if conn.state is None:
            return None
        return PumpData(
            state=conn.state,
            settings=conn.settings,
            state_received_at=conn.state_received_at,
        )

    def _follow_device(self, data: PumpData) -> None:
        """While a mode runs, its levels follow the device (e.g. its buttons)."""
        state = data.state
        if not state.is_on:
            return
        if state.work_mode in (p.WORK_MODE_CONSTANT, p.WORK_MODE_WAVE):
            self.grade = state.grade
        if state.work_mode == p.WORK_MODE_WAVE:
            self.wave_level = state.wave_level
            self.wave_mode = state.wave_mode
        if (
            state.work_mode == p.WORK_MODE_FEED
            and state.feeding_level in self.capabilities.feed_minutes
        ):
            self.feed_level = state.feeding_level

    # -- published snapshot ------------------------------------------------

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
        end = data.state_received_at + timedelta(seconds=state.remain_feeding_seconds)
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
            "grade": pick(self.GRADE_MODES, state.grade if state else None, self.grade),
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

    def _mode_write(self, state: p.PumpState, work_mode: int, **change: int) -> Action:
        """A write of ``work_mode`` with chosen levels, resolved from ``state``."""
        levels = {k: v for k, v in self._levels(state).items() if v is not None}
        levels.update(change)
        return lambda conn: conn.async_set_work_mode(work_mode, **levels)

    # -- commands -------------------------------------------------------------

    async def async_turn_on(self) -> None:
        def decide(conn: PumpConnection, state: p.PumpState) -> Action:
            levels = {k: v for k, v in self._levels(state).items() if v is not None}
            return lambda conn: conn.async_turn_on(**levels)

        await self._async_execute(decide)

    async def async_turn_off(self) -> None:
        await self._async_execute(lambda conn, state: lambda conn: conn.async_turn_off())

    async def async_set_work_mode(self, work_mode: int) -> None:
        await self._async_execute(lambda conn, state: self._mode_write(state, work_mode))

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
        await self._async_choose(self.FEED_MODES, "feed_level", "feeding_level", feeding_level)

    async def async_update_settings(self, **changes: Any) -> None:
        async def write(conn: PumpConnection) -> None:
            current = conn.settings or await conn.async_query_settings()
            await conn.async_set_settings(dataclasses.replace(current, **changes))

        await self._async_execute(lambda conn, state: write)
