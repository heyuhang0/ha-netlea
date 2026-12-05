"""Pump commands on top of the shared Netlea BLE session."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import datetime, timezone
from typing import Any

from bleak.exc import BleakError

from . import protocol as p
from .connection import (
    NetleaCommandError,
    NetleaConnection,
    NetleaError,
    NetleaNotConnected,
    NetleaProtocolError,
    NetleaTimeout,
)
from .const import WRITE_UUID

_LOGGER = logging.getLogger(__name__)


class PumpConnection(NetleaConnection):
    """One BLE session with a pump."""

    def __init__(
        self,
        ble_device: Any,
        name: str,
        *,
        device_type: int = p.DEFAULT_DEVICE_TYPE,
        protocol_type: int | None = None,
        request_timeout: float = 8.0,
    ) -> None:
        super().__init__(
            ble_device,
            name,
            device_type=device_type,
            protocol_type=protocol_type,
            request_timeout=request_timeout,
        )
        self.state: p.PumpState | None = None
        self.state_received_at: datetime | None = None
        self.settings: p.PumpSettings | None = None
        self.schedules: list[p.ScheduleSlot] | None = None
        self.last_pause_notice: dict[str, int] | None = None

    def _on_frame(self, frame: p.Frame) -> None:
        if frame.cmd == p.CMD_QUERY_STATE:
            try:
                self.state = p.parse_state(frame.payload)
                self.state_received_at = datetime.now(timezone.utc)
                self._notify_listeners("state")
            except ValueError:
                _LOGGER.warning("bad state payload: %s", frame.payload.hex(" "))
        elif frame.cmd == p.CMD_SETTINGS:
            try:
                self.settings = p.parse_settings(frame.payload)
                self._notify_listeners("settings")
            except ValueError:
                _LOGGER.warning("bad settings payload: %s", frame.payload.hex(" "))
        elif frame.cmd == p.CMD_SCHEDULES:
            try:
                self.schedules = p.parse_schedules(frame.payload)
                self._notify_listeners("schedules")
            except ValueError:
                _LOGGER.warning("bad schedules payload: %s", frame.payload.hex(" "))
        elif frame.cmd == p.CMD_ALARM:
            self._handle_alarm(frame.payload)
        elif frame.cmd == p.CMD_PAUSE_NOTICE:
            self.last_pause_notice = p.parse_pause_notice(frame.payload)
            self._notify_listeners("pause_notice")

    def _handle_alarm(self, payload: bytes) -> None:
        """An alarm report (fun 48) updates the state's errorCode.

        The pump pushes it the moment a fault starts or clears, while the
        state report only carries the code when it is next read. Both write
        the same field, in arrival order, so the last thing the pump said
        wins. The feed deadline keeps its own receipt time.
        """
        if len(payload) < 2:
            _LOGGER.warning("bad alarm payload: %s", payload.hex(" "))
            return
        if self.state is None:
            return
        self.state = dataclasses.replace(self.state, error_code=payload[1])
        self._notify_listeners("state")

    async def async_link_init(self, token: int) -> None:
        """The app's BLE link handshake.

        Captured on SG-2500-SP1w21 and assumed for the other WiFi-flag Sky
        pumps: token first (cmd 6, type 1, head 0x6A), then time (cmd 4), both
        with cmdType 0 and deviceType 1.
        """
        token_frame = self._frame(
            p.CMD_SET_TOKEN,
            p.encode_set_token(token, token_type=1, head=0x6A),
            cmd_type=p.CMD_TYPE_QUERY,
            device_type=p.DEVICE_TYPE_LAMP,
        )
        time_frame = self._frame(
            p.CMD_TIME_SYNC,
            p.encode_time_sync(),
            cmd_type=p.CMD_TYPE_QUERY,
            device_type=p.DEVICE_TYPE_LAMP,
        )
        await self._write_char(WRITE_UUID, token_frame)
        await asyncio.sleep(0.05)
        await self._write_char(WRITE_UUID, time_frame)
        await asyncio.sleep(0.4)
        _LOGGER.debug("sent link-init handshake")

    async def async_detect_protocol(self, timeout: float = 5.0) -> int:
        """Find out whether the device speaks 0x5A or 0x6A frames."""
        if self.protocol_type in p.PROTOCOL_TYPES:
            return self.protocol_type
        for protocol_type in p.PROTOCOL_TYPES:
            self.protocol_type = protocol_type
            try:
                await self._request(
                    self._frame(p.CMD_QUERY_STATE),
                    p.CMD_QUERY_STATE,
                    timeout=timeout,
                )
                _LOGGER.info("pump %s uses protocol 0x%02X", self.address, protocol_type)
                return protocol_type
            except NetleaTimeout:
                continue
        self.protocol_type = None
        raise NetleaError("no response with protocol 0x5A or 0x6A")

    # -- high level API ----------------------------------------------------

    async def async_query_state(self) -> p.PumpState:
        frame = await self._request(self._frame(p.CMD_QUERY_STATE), p.CMD_QUERY_STATE)
        try:
            parsed = p.parse_state(frame.payload)
        except ValueError as err:
            raise NetleaProtocolError(f"invalid state reply: {err}") from err
        # _handle_frame owns the cache; a newer report may have advanced it.
        return self.state if self.state is not None else parsed

    async def async_query_settings(self) -> p.PumpSettings:
        frame = await self._request(self._frame(p.CMD_SETTINGS), p.CMD_SETTINGS)
        try:
            parsed = p.parse_settings(frame.payload)
        except ValueError as err:
            raise NetleaProtocolError(f"invalid settings reply: {err}") from err
        return self.settings if self.settings is not None else parsed

    async def _control(self, **changes: Any) -> None:
        """Send a control write, then always read the state.

        The app treats control as fire-and-forget. We wait briefly for the
        ack, read the state whatever the ack said (so a refusal such as an
        alarm is published with the state that explains it), then raise if
        the pump refused, or if there was neither an ack nor a state reply.
        """
        changes.setdefault("restore_act_time", 0x0202)
        frame = self._frame(
            p.CMD_CONTROL, p.encode_control(**changes), cmd_type=p.CMD_TYPE_WRITE
        )
        future = self._new_pending(p.CMD_CONTROL)
        try:
            await self._write(frame)
            try:
                result = await asyncio.wait_for(future, 2.0)
            except asyncio.TimeoutError:
                result = None
        except BleakError as err:
            raise NetleaNotConnected(str(err)) from err
        finally:
            self._drop_pending(p.CMD_CONTROL, future)

        # The device normally pushes a fun 33 report right after the ack.
        await asyncio.sleep(0.2)
        try:
            await self.async_query_state()
            state_read = True
        except NetleaError:
            state_read = False
        if not self.is_connected:
            raise NetleaNotConnected("disconnected after command")
        if result is not None and result.code != p.CODE_SUCCESS:
            raise NetleaCommandError(result)
        if result is None and not state_read:
            raise NetleaTimeout("command was not acknowledged and state could not be read")

    def _require_state(self) -> p.PumpState:
        if self.state is None:
            raise NetleaError("no state observation available")
        return self.state

    @staticmethod
    def _control_base(state: p.PumpState, levels: dict[str, int]) -> dict[str, int]:
        """The device's levels, overridden by the caller's.

        Valid zero levels are kept; only waveMode 0 is treated as unset.
        """
        base = {
            "wave_mode": state.wave_mode or 1,
            "grade": state.grade,
            "wave_level": state.wave_level,
            "feeding_level": state.feeding_level,
        }
        base.update(levels)
        return base

    async def async_turn_on(self, **levels: int) -> None:
        state = self._require_state()
        work_mode = state.work_mode or p.WORK_MODE_CONSTANT
        if work_mode in (p.WORK_MODE_CLOSE, p.WORK_MODE_SUCK):
            work_mode = p.WORK_MODE_CONSTANT
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=state.automatic,
            work_mode=work_mode,
            restore_act_time=2,
            **self._control_base(state, levels),
        )

    async def async_turn_off(self) -> None:
        state = self._require_state()
        await self._control(
            run_mode=0,
            is_on=0,
            automatic=state.automatic,
            work_mode=state.work_mode,
            restore_act_time=0,
            **self._control_base(state, {}),
        )

    async def async_set_work_mode(self, work_mode: int, **levels: int) -> None:
        """Run ``work_mode`` with the given levels (others as reported).

        The firmware only applies a mode's levels together with that mode,
        so level changes are sent as a write of the mode they belong to.
        """
        state = self._require_state()
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=0,
            work_mode=work_mode,
            **self._control_base(state, levels),
        )

    async def async_set_settings(self, settings: p.PumpSettings) -> None:
        """Request settings; reported settings update only via _handle_frame."""
        await self._request(
            self._frame(
                p.CMD_SETTINGS, p.encode_settings(settings), cmd_type=p.CMD_TYPE_WRITE
            ),
            p.CMD_SETTINGS,
        )
