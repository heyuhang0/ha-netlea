"""One BLE session with a Netlea device, built on HA's Bluetooth stack.

Shared by pumps and lights: connect, notifications, frame reassembly,
request/response matching and listeners. Device-specific commands live in
``pump_client`` and ``light_client``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from . import protocol as p
from .const import NOTIFY_UUID, OTA_NOTIFY_UUID, WRITE_UUID

_LOGGER = logging.getLogger(__name__)


class NetleaError(Exception):
    """Base device error."""


class NetleaNotConnected(NetleaError):
    """No BLE connection."""


class NetleaTimeout(NetleaError):
    """Device did not answer in time."""


class NetleaProtocolError(NetleaError):
    """Device replied with a malformed payload."""


class NetleaTokenRejected(NetleaError):
    """Device rejected our link token (it is bound to another owner)."""


class NetleaCommandError(NetleaError):
    """Device answered with a non-zero status code."""

    def __init__(self, frame: p.Frame) -> None:
        self.frame = frame
        self.code = frame.code
        super().__init__(f"device returned code {frame.code} ({frame.code_text})")


class NetleaConnection:
    """One BLE session.

    Not HA-specific beyond using HA's Bluetooth `BLEDevice` and the
    bleak-retry-connector connection helper (which also works through ESPHome
    Bluetooth proxies).
    """

    def __init__(
        self,
        ble_device: Any,
        name: str,
        *,
        device_type: int,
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
        self._disconnected_callback: Callable[[Any], None] | None = None
        self._assembler = p.FrameAssembler()
        self._pending: dict[int, asyncio.Future[p.Frame]] = {}
        self._write_lock = asyncio.Lock()
        self._listeners: list[Callable[[Any, str], None]] = []
        self.firmware_version: str | None = None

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
        self, disconnected_callback: Callable[[Any], None] | None = None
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
                future.set_exception(NetleaNotConnected(message))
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

    def add_listener(self, callback: Callable[[Any, str], None]) -> Callable[[], None]:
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
                _LOGGER.exception("listener failed")

    # -- notifications -----------------------------------------------------

    def _on_notify(self, _characteristic: Any, data: bytearray) -> None:
        if self._disconnected:
            return
        for frame in self._assembler.feed(bytes(data)):
            self._handle_frame(frame)

    def _on_ota_notify(self, _characteristic: Any, data: bytearray) -> None:
        _LOGGER.debug("ota notify %s", bytes(data).hex(" "))
        version = p.parse_ota_version(bytes(data))
        if version is not None:
            self.firmware_version = version

    def _handle_frame(self, frame: p.Frame) -> None:
        _LOGGER.debug("rx %s", frame.raw.hex(" "))
        if frame.code == p.CODE_SUCCESS:
            self._on_frame(frame)
        else:
            _LOGGER.debug(
                "ignoring non-success frame cmd=%#04x code=%s", frame.cmd, frame.code
            )
        future = self._pending.pop(frame.cmd, None)
        if future is not None and not future.done():
            future.set_result(frame)

    def _on_frame(self, frame: p.Frame) -> None:
        """Cache a successful frame; device-specific."""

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
            raise NetleaNotConnected("device is not connected")
        _LOGGER.debug("tx %s %s", uuid, frame.hex(" "))
        async with self._write_lock:
            try:
                await self._client.write_gatt_char(uuid, frame, response=response)
            except BleakError:
                await self._client.write_gatt_char(uuid, frame, response=False)

    async def _write(self, frame: bytes) -> None:
        await self._write_char(WRITE_UUID, frame)

    async def async_ota_query(self) -> None:
        """Send the app's OTA version query (AA01 on FFFD)."""
        await self._write_char(OTA_NOTIFY_UUID, bytes.fromhex("aa01"))
        await asyncio.sleep(0.5)

    def _new_pending(self, expect_cmd: int) -> asyncio.Future[p.Frame]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[p.Frame] = loop.create_future()
        previous = self._pending.get(expect_cmd)
        if previous is not None and not previous.done():
            previous.set_exception(NetleaTimeout("superseded by a newer request"))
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
            raise NetleaTimeout(f"no response to cmd {expect_cmd:#04x}") from err
        except BleakError as err:
            raise NetleaNotConnected(str(err)) from err
        finally:
            self._drop_pending(expect_cmd, future)
        if result.code != p.CODE_SUCCESS:
            raise NetleaCommandError(result)
        return result
