"""BLE connection to a Netlea pump, built on HA's Bluetooth stack."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from . import protocol as p
from .const import NOTIFY_UUID, OTA_NOTIFY_UUID, WRITE_UUID

_LOGGER = logging.getLogger(__name__)


class PumpError(Exception):
    """Base pump error."""


class PumpNotConnected(PumpError):
    """No BLE connection."""


class PumpTimeout(PumpError):
    """Device did not answer in time."""


class PumpProtocolError(PumpError):
    """Device replied with a malformed payload."""


class PumpCommandError(PumpError):
    """Device answered with a non-zero status code."""

    def __init__(self, frame: p.Frame) -> None:
        self.frame = frame
        self.code = frame.code
        super().__init__(f"device returned code {frame.code} ({frame.code_text})")


class PumpConnection:
    """One BLE session with a pump.

    Not HA-specific beyond using HA's Bluetooth `BLEDevice` and the
    bleak-retry-connector connection helper (which also works through ESPHome
    Bluetooth proxies).
    """

    def __init__(
        self,
        ble_device: Any,
        name: str,
        *,
        device_type: int = p.DEFAULT_DEVICE_TYPE,
        protocol_type: int | None = None,
        request_timeout: float = 8.0,
    ) -> None:
        self._ble_device = ble_device
        self._name = name
        self._device_type = device_type
        self.protocol_type = protocol_type  # None = auto-detect
        self._seq = 0
        self._request_timeout = request_timeout
        self._client: Any = None
        self._disconnected = False
        self._disconnected_callback: Callable[[PumpConnection], None] | None = None
        self._assembler = p.FrameAssembler()
        self._pending: dict[int, asyncio.Future[p.Frame]] = {}
        self._write_lock = asyncio.Lock()
        self._listeners: list[Callable[[PumpConnection, str], None]] = []
        self.state: p.PumpState | None = None
        self.state_received_at: datetime | None = None
        self.settings: p.PumpSettings | None = None
        self.schedules: list[p.ScheduleSlot] | None = None
        self.last_alarm: dict[str, int] | None = None
        self.last_pause_notice: dict[str, int] | None = None

    @property
    def is_connected(self) -> bool:
        return bool(
            self._client
            and not self._disconnected
            and self._client.is_connected
        )

    @property
    def address(self) -> str:
        return getattr(self._ble_device, "address", "")

    async def async_connect(
        self, disconnected_callback: Callable[[PumpConnection], None] | None = None
    ) -> None:
        if self.is_connected:
            return
        self._disconnected_callback = disconnected_callback
        self._disconnected = False
        client = await establish_connection(
            BleakClientWithServiceCache,
            self._ble_device,
            self._name,
            disconnected_callback=self._on_disconnect,
            max_attempts=3,
        )
        self._client = client
        try:
            with contextlib.suppress(Exception):
                # Android only; BlueZ negotiates automatically.
                await client.request_mtu(512)  # type: ignore[attr-defined]
            await client.start_notify(NOTIFY_UUID, self._on_notify)
            await client.start_notify(OTA_NOTIFY_UUID, self._on_ota_notify)
        except Exception:
            with contextlib.suppress(Exception):
                await client.disconnect()
            self._client = None
            raise
        _LOGGER.debug("connected to %s", self.address)

    def _fail_pending(self, message: str) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(PumpNotConnected(message))
        self._pending.clear()

    def _on_disconnect(self, _client: Any) -> None:
        self._disconnected = True
        self._fail_pending("disconnected")
        if self._disconnected_callback is not None:
            self._disconnected_callback(self)

    async def async_disconnect(self) -> None:
        client = self._client
        self._client = None
        self._disconnected = True
        self._fail_pending("disconnected")
        if client is not None:
            with contextlib.suppress(Exception):
                await client.stop_notify(NOTIFY_UUID)
            with contextlib.suppress(Exception):
                await client.stop_notify(OTA_NOTIFY_UUID)
            with contextlib.suppress(Exception):
                await client.disconnect()

    def add_listener(
        self, callback: Callable[[PumpConnection, str], None]
    ) -> Callable[[], None]:
        self._listeners.append(callback)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(callback)

        return remove

    def _notify_listeners(self, reason: str) -> None:
        for callback in list(self._listeners):
            try:
                callback(self, reason)
            except Exception:  # noqa: BLE001 - a listener must never break IO
                _LOGGER.exception("pump listener failed")

    # -- notifications -----------------------------------------------------

    def _on_notify(self, _characteristic: Any, data: bytearray) -> None:
        if self._disconnected:
            return
        for frame in self._assembler.feed(bytes(data)):
            self._handle_frame(frame)

    def _on_ota_notify(self, _characteristic: Any, data: bytearray) -> None:
        _LOGGER.debug("ota notify %s", bytes(data).hex(" "))

    def _handle_frame(self, frame: p.Frame) -> None:
        _LOGGER.debug("rx %s", frame.raw.hex(" "))
        if frame.code == p.CODE_SUCCESS:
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
                self.last_alarm = p.parse_alarm(frame.payload)
                self._notify_listeners("alarm")
            elif frame.cmd == p.CMD_PAUSE_NOTICE:
                self.last_pause_notice = p.parse_pause_notice(frame.payload)
                self._notify_listeners("pause_notice")
        else:
            _LOGGER.debug(
                "ignoring non-success frame cmd=%#04x code=%s",
                frame.cmd,
                frame.code,
            )

        future = self._pending.pop(frame.cmd, None)
        if future is not None and not future.done():
            future.set_result(frame)

    # -- request/response --------------------------------------------------

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFF
        return self._seq

    def _frame(
        self,
        cmd: int,
        body: bytes = b"",
        *,
        cmd_type: int = p.CMD_TYPE_QUERY,
        device_type: int | None = None,
    ) -> bytes:
        return p.build_frame(
            cmd,
            body,
            device_type=self._device_type if device_type is None else device_type,
            cmd_type=cmd_type,
            protocol_type=self.protocol_type or p.PROTOCOL_5A,
            seq=self._next_seq(),
        )

    async def _write_char(self, uuid: str, frame: bytes, *, response: bool = True) -> None:
        if not self.is_connected:
            raise PumpNotConnected("pump is not connected")
        _LOGGER.debug("tx %s %s", uuid, frame.hex(" "))
        async with self._write_lock:
            try:
                await self._client.write_gatt_char(uuid, frame, response=response)
            except BleakError:
                await self._client.write_gatt_char(uuid, frame, response=False)

    async def async_ota_query(self) -> None:
        """Send the app's OTA version query (AA01 on FFFD)."""
        await self._write_char(OTA_NOTIFY_UUID, bytes.fromhex("aa01"))
        await asyncio.sleep(0.5)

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
            except PumpTimeout:
                continue
        self.protocol_type = None
        raise PumpError("no response with protocol 0x5A or 0x6A")

    async def _write(self, frame: bytes) -> None:
        await self._write_char(WRITE_UUID, frame)

    def _new_pending(self, expect_cmd: int) -> asyncio.Future[p.Frame]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[p.Frame] = loop.create_future()
        previous = self._pending.get(expect_cmd)
        if previous is not None and not previous.done():
            previous.set_exception(PumpTimeout("superseded by a newer request"))
        self._pending[expect_cmd] = future
        return future

    def _drop_pending(self, expect_cmd: int, future: asyncio.Future[p.Frame]) -> None:
        if self._pending.get(expect_cmd) is future:
            self._pending.pop(expect_cmd, None)

    async def _request(
        self, frame: bytes, expect_cmd: int, *, timeout: float | None = None
    ) -> p.Frame:
        future = self._new_pending(expect_cmd)
        try:
            await self._write(frame)
            result = await asyncio.wait_for(
                future, self._request_timeout if timeout is None else timeout
            )
        except asyncio.TimeoutError as err:
            raise PumpTimeout(f"no response to cmd {expect_cmd:#04x}") from err
        except BleakError as err:
            raise PumpNotConnected(str(err)) from err
        finally:
            self._drop_pending(expect_cmd, future)
        if result.code != p.CODE_SUCCESS:
            raise PumpCommandError(result)
        return result

    # -- high level API ----------------------------------------------------

    async def async_query_state(self) -> p.PumpState:
        frame = await self._request(self._frame(p.CMD_QUERY_STATE), p.CMD_QUERY_STATE)
        try:
            parsed = p.parse_state(frame.payload)
        except ValueError as err:
            raise PumpProtocolError(f"invalid state reply: {err}") from err
        # _handle_frame owns the cache; a newer report may have advanced it.
        return self.state if self.state is not None else parsed

    async def async_query_settings(self) -> p.PumpSettings:
        frame = await self._request(self._frame(p.CMD_SETTINGS), p.CMD_SETTINGS)
        try:
            parsed = p.parse_settings(frame.payload)
        except ValueError as err:
            raise PumpProtocolError(f"invalid settings reply: {err}") from err
        return self.settings if self.settings is not None else parsed

    async def _control(self, **changes: Any) -> None:
        """Send a control write.

        The app treats control as fire-and-forget. We wait briefly for an ack
        so a device-reported error can surface, then require either that ack or
        a successful state read as confirmation.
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
            raise PumpNotConnected(str(err)) from err
        finally:
            self._drop_pending(p.CMD_CONTROL, future)
        if result is not None and result.code != p.CODE_SUCCESS:
            raise PumpCommandError(result)

        # The device normally pushes a fun 33 report right after the ack.
        await asyncio.sleep(0.2)
        try:
            await self.async_query_state()
        except PumpError:
            if not self.is_connected:
                raise PumpNotConnected("disconnected after command") from None
            if result is None:
                raise PumpTimeout(
                    "command was not acknowledged and state could not be read"
                ) from None

    def _require_state(self) -> p.PumpState:
        if self.state is None:
            raise PumpError("no state observation available")
        return self.state

    @staticmethod
    def _control_base(state: p.PumpState) -> dict[str, int]:
        """Preserve valid zero levels; only waveMode 0 is treated as unset."""
        return {
            "wave_mode": state.wave_mode or 1,
            "grade": state.grade,
            "wave_level": state.wave_level,
            "feeding_level": state.feeding_level,
        }

    async def async_turn_on(self) -> None:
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
            **self._control_base(state),
        )

    async def async_turn_off(self) -> None:
        state = self._require_state()
        await self._control(
            run_mode=0,
            is_on=0,
            automatic=state.automatic,
            work_mode=state.work_mode,
            restore_act_time=0,
            **self._control_base(state),
        )

    async def async_set_work_mode(
        self, work_mode: int, *, feeding_level: int | None = None
    ) -> None:
        state = self._require_state()
        if feeding_level is None:
            feeding_level = state.feeding_level
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=0,
            work_mode=work_mode,
            **{
                **self._control_base(state),
                "feeding_level": feeding_level,
            },
        )

    async def async_set_grade(self, grade: int, *, wave: bool | None = None) -> None:
        """Set the shared `grade` field.

        Flow level and Wave peak flow are the same device field. When the
        current mode is Wave, keep Wave; otherwise select Flow.
        """
        state = self._require_state()
        if wave is None:
            wave = state.work_mode == p.WORK_MODE_WAVE
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=0,
            work_mode=p.WORK_MODE_WAVE if wave else p.WORK_MODE_CONSTANT,
            **{**self._control_base(state), "grade": grade},
        )

    async def async_set_wave_level(self, level: int) -> None:
        """Set waveLevel and select Wave mode."""
        state = self._require_state()
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=0,
            work_mode=p.WORK_MODE_WAVE,
            **{**self._control_base(state), "wave_level": level},
        )

    async def async_set_wave_pattern(self, wave_mode: int) -> None:
        state = self._require_state()
        await self._control(
            run_mode=2,
            is_on=1,
            automatic=0,
            work_mode=state.work_mode or p.WORK_MODE_WAVE,
            **{**self._control_base(state), "wave_mode": wave_mode},
        )

    async def async_set_feeding_level(
        self, feeding_level: int, *, start: bool = True
    ) -> None:
        """Set the feed duration level.

        ``start=True`` selects Feed mode (the app's countdown starts).
        ``start=False`` only stores the duration and preserves the current
        mode/on state.
        """
        state = self._require_state()
        await self._control(
            run_mode=2 if start else state.run_mode,
            is_on=1 if start else int(state.is_on),
            automatic=0 if start else state.automatic,
            work_mode=p.WORK_MODE_FEED if start else state.work_mode,
            **{**self._control_base(state), "feeding_level": feeding_level},
        )

    async def async_set_settings(self, settings: p.PumpSettings) -> None:
        """Request settings; reported settings update only via _handle_frame."""
        await self._request(
            self._frame(
                p.CMD_SETTINGS, p.encode_settings(settings), cmd_type=p.CMD_TYPE_WRITE
            ),
            p.CMD_SETTINGS,
        )
