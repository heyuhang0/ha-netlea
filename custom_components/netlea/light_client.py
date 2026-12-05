"""Light commands on top of the shared Netlea BLE session.

Verified on SG-600-YDw11:

- The light only takes control from its owner. Binding (token type 0) makes
  us the owner and replaces the phone app's binding; every later session
  logs in with the same token (type 1). A wrong token is answered with
  cmd 7 status 1, and control writes are then refused the same way.
- cmd 21 [0] asks for a state report (cmd 20); a plain cmd 20 query is not
  answered. Every control write (cmd 16) is answered with a state report.
- All light frames carry cmdType 0x10, like the app's builder.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from bleak.exc import BleakError

from . import protocol as p
from .connection import (
    NetleaConnection,
    NetleaError,
    NetleaNotConnected,
    NetleaProtocolError,
    NetleaTimeout,
    NetleaTokenRejected,
)

_LOGGER = logging.getLogger(__name__)


class LightConnection(NetleaConnection):
    """One BLE session with a light."""

    def __init__(self, ble_device: Any, name: str, *, request_timeout: float = 8.0) -> None:
        super().__init__(
            ble_device,
            name,
            device_type=p.DEVICE_TYPE_LAMP,
            protocol_type=p.PROTOCOL_5A,
            request_timeout=request_timeout,
        )
        self.state: p.LightState | None = None
        self.state_received_at: datetime | None = None
        self.token_reply: p.TokenReply | None = None

    def _on_frame(self, frame: p.Frame) -> None:
        if frame.cmd == p.CMD_LIGHT_STATE:
            try:
                self.state = p.parse_light_state(frame.payload)
            except ValueError:
                _LOGGER.warning("bad light state payload: %s", frame.payload.hex(" "))
                return
            self.state_received_at = datetime.now(timezone.utc)
            self._notify_listeners("state")
        elif frame.cmd == p.CMD_TOKEN_REPLY:
            try:
                self.token_reply = p.parse_token_reply(frame.payload)
            except ValueError:
                _LOGGER.warning("bad token reply: %s", frame.payload.hex(" "))

    def _light_frame(self, cmd: int, body: bytes = b"") -> bytes:
        return self._frame(cmd, body, cmd_type=p.CMD_TYPE_WRITE)

    async def _await_any(
        self, frame: bytes, expect: tuple[int, ...], timeout: float | None = None
    ) -> p.Frame:
        """Write ``frame``; return the first reply with one of ``expect``."""
        futures = {cmd: self._new_pending(cmd) for cmd in expect}
        try:
            await self._write(frame)
            done, _ = await asyncio.wait(
                futures.values(),
                timeout=self._request_timeout if timeout is None else timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except BleakError as err:
            raise NetleaNotConnected(str(err)) from err
        finally:
            for cmd, future in futures.items():
                self._drop_pending(cmd, future)
                # A disconnect fails every waiting future; mark the ones we
                # don't return as handled (no "exception never retrieved").
                if future.done() and not future.cancelled():
                    future.exception()
                elif not future.done():
                    future.cancel()
        if not done:
            raise NetleaTimeout(f"no response to {frame.hex(' ')}")
        return next(iter(done)).result()

    async def _token(self, token: int, token_type: int, head: int) -> p.TokenReply:
        reply = await self._await_any(
            self._light_frame(
                p.CMD_SET_TOKEN,
                p.encode_set_token(token, token_type=token_type, head=head),
            ),
            (p.CMD_TOKEN_REPLY,),
        )
        try:
            return p.parse_token_reply(reply.payload)
        except ValueError as err:
            raise NetleaProtocolError(str(err)) from err

    async def _time_sync(self) -> None:
        await self._write(self._light_frame(p.CMD_TIME_SYNC, p.encode_time_sync()))
        await asyncio.sleep(0.3)

    async def async_bind(self, token: int) -> None:
        """Become the light's owner: the app's add-device sequence.

        Time sync, then token type 0 with the new token. The app also sends
        cmd 5 ("lamp init") first; the light accepts the binding without it,
        and the app sends cmd 5 when deleting a device too: tested on
        SG-600, it resets the light's output and stored settings, so it is
        skipped. The light refuses a new owner some time after power-on; a
        power cycle lets it accept one again.
        """
        await self._time_sync()
        reply = await self._token(token, p.TOKEN_BIND, 0)
        if not reply.accepted:
            raise NetleaTokenRejected(f"binding refused (status {reply.status})")

    async def async_login(self, token: int) -> None:
        """Present our token (type 1, as the app does on every connect)."""
        reply = await self._token(token, p.TOKEN_LOGIN, 0x6A)
        if not reply.accepted:
            raise NetleaTokenRejected(f"token refused (status {reply.status})")
        await self._time_sync()

    async def async_query_state(self) -> p.LightState:
        reply = await self._await_any(
            self._light_frame(p.CMD_LIGHT_QUERY, b"\x00"),
            (p.CMD_LIGHT_STATE,),
        )
        if self.state is None:
            raise NetleaProtocolError(f"invalid state reply: {reply.payload.hex(' ')}")
        return self.state

    async def async_control(
        self,
        *,
        lamp_on: bool,
        channels: tuple[int, ...],
        mode_id: int,
        grade: int,
    ) -> None:
        """Write the main light; the light answers with its new state."""
        body = p.encode_light_control(
            lamp_on=lamp_on, channels=channels, mode_id=mode_id, grade=grade
        )
        reply = await self._await_any(
            self._light_frame(p.CMD_LIGHT_CONTROL, body),
            (p.CMD_LIGHT_STATE, p.CMD_TOKEN_REPLY),
        )
        if reply.cmd == p.CMD_TOKEN_REPLY:
            raise NetleaTokenRejected("control refused: not the light's owner")
        if not self.is_connected:
            raise NetleaNotConnected("disconnected after command")
        if self.state is None:
            raise NetleaError("no state after command")
