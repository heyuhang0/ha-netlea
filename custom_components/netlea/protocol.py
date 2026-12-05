"""Netlea / Sky "protocol 0x5A" BLE codec for pumps and lights.

Reverse-engineered from Netlea Smart 2.0.2. Pure stdlib, no I/O,
unit-testable offline.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Iterable

PROTOCOL_5A = 0x5A
PROTOCOL_6A = 0x6A
PROTOCOL_TYPES = (PROTOCOL_5A, PROTOCOL_6A)

CMD_CONTROL = 0x20  # 32: set run state
CMD_QUERY_STATE = 0x21  # 33: read run state
CMD_SETTINGS = 0x22  # 34: dormancy/buzzer/key light/sensitivity/pause notice
CMD_SCHEDULES = 0x24  # 36: weekly schedules (10 slots)
CMD_ALARM = 0x30  # 48: alarm report (device -> app)
CMD_PAUSE_NOTICE = 0x31  # 49: pause notice (device -> app)

# Link-init commands used by the app for WiFi-flag devices (verified on
# SG-2500-SP1w21), sent with deviceType 1 before control:
CMD_TIME_SYNC = 0x04  # 4: set clock/timezone
CMD_SET_TOKEN = 0x06  # 6: link token handshake
CMD_TOKEN_REPLY = 0x07  # 7: token result (device -> app)
DEVICE_TYPE_LAMP = 1

# Light (deviceType 1) commands, from the app's LampDevice.js.
CMD_LIGHT_CONTROL = 0x10  # 16: main light control
CMD_LIGHT_STATE = 0x14  # 20: state report (device -> app)
CMD_LIGHT_QUERY = 0x15  # 21: ask for a state report

# Token types (cmd 6). Binding replaces the device's owner token; login
# presents it. The light answers cmd 7 [type, status]; status 0 = accepted.
TOKEN_BIND = 0
TOKEN_LOGIN = 1
TOKEN_STATUS_OK = 0

CMD_TYPE_QUERY = 0x00
CMD_TYPE_WRITE = 0x10
FLASH_WIFI = 0x00

# Response status (low nibble of byte 4)
CODE_SUCCESS = 0
CODE_FAIL = 1
CODE_ALARM = 2
CODE_INVALID = 3
CODE_TOKEN_FAIL = 7
CODE_TEXT = {
    CODE_SUCCESS: "success",
    CODE_FAIL: "command failed",
    CODE_ALARM: "device alarm / busy",
    CODE_INVALID: "invalid command",
    CODE_TOKEN_FAIL: "token failure",
}

# Response request state (high nibble of byte 4)
REQUEST_STATE_REPLY = 0
REQUEST_STATE_REPORT = 2

# workMode
WORK_MODE_CONSTANT = 1  # 恒流
WORK_MODE_WAVE = 2  # 造浪
WORK_MODE_FEED = 3  # 喂鱼
WORK_MODE_PAUSE = 4  # 暂停
WORK_MODE_CLOSE = 5  # 关
WORK_MODE_SUCK = 16  # 吸水 (water change)

WORK_MODE_NAMES = {
    WORK_MODE_CONSTANT: "constant_current",
    WORK_MODE_WAVE: "wave",
    WORK_MODE_FEED: "feed",
    WORK_MODE_PAUSE: "pause",
    WORK_MODE_CLOSE: "close",
    WORK_MODE_SUCK: "suck",
}

# waveMode
WAVE_MODE_NAMES = {1: "pulse", 2: "tide", 3: "turbulence"}

# errorCode
ERROR_TEXT = [
    "normal",  # 0
    "current reference abnormal",  # 1
    "over-current protection",  # 2
    "",  # 3
    "under-voltage protection",  # 4
    "over-voltage protection",  # 5
    "",  # 6
    "",  # 7
    "dry-run / jam protection",  # 8
    "bus communication fault",  # 9
]

DEFAULT_DEVICE_TYPE = 2  # SG-2500-SP family, equipmentProductId 2
SCHEDULE_SLOTS = 10
SCHEDULE_SLOT_SIZE = 13


def checksum(data: Iterable[int]) -> int:
    """Additive 8-bit checksum used by the Sky 0x5A protocol."""
    return sum(data) & 0xFF


def _u16le(data: bytes, offset: int) -> int:
    if len(data) < offset + 2:
        return 0
    return int.from_bytes(data[offset : offset + 2], "little")


def _u32le(data: bytes, offset: int) -> int:
    if len(data) < offset + 4:
        return 0
    return int.from_bytes(data[offset : offset + 4], "little")


def build_frame(
    cmd: int,
    body: bytes = b"",
    *,
    device_type: int = DEFAULT_DEVICE_TYPE,
    cmd_type: int = CMD_TYPE_QUERY,
    flash_wifi: int = FLASH_WIFI,
    protocol_type: int = PROTOCOL_5A,
    seq: int = 0,
) -> bytes:
    """Build a complete frame for protocol 0x5A or 0x6A.

    0x5A: 5A | len | deviceType | cmd | cmdType | flashWifi | body | checksum
    0x6A: 6A | len | deviceType | 07 | seqHi | seqLo | cmd | cmdType | 00 00 00 | body | checksum

    `len` counts the whole frame including the checksum. 0x6A is used by some
    WiFi-capable Netlea devices; both protocols carry the same command/body.
    """
    if protocol_type == PROTOCOL_5A:
        if len(body) > 248:
            raise ValueError("body too long for one 0x5A frame")
        length = 6 + len(body) + 1
        header = [
            PROTOCOL_5A,
            length,
            device_type & 0xFF,
            cmd & 0xFF,
            cmd_type & 0xFF,
            flash_wifi & 0xFF,
        ]
    elif protocol_type == PROTOCOL_6A:
        if len(body) > 244:
            raise ValueError("body too long for one 0x6A frame")
        length = 10 + len(body) + 1
        header = [
            PROTOCOL_6A,
            length,
            device_type & 0xFF,
            0x07,
            (seq >> 8) & 0xFF,
            seq & 0xFF,
            cmd & 0xFF,
            cmd_type & 0xFF,
            0x00,
            0x00,
        ]
    else:
        raise ValueError(f"unsupported protocol type {protocol_type}")
    frame = bytes(header) + bytes(body)
    return frame + bytes([checksum(frame)])


@dataclass
class Frame:
    device_type: int
    cmd: int
    code: int
    request_state: int
    payload: bytes
    raw: bytes
    protocol_type: int = PROTOCOL_5A

    @property
    def is_report(self) -> bool:
        return self.request_state == REQUEST_STATE_REPORT

    @property
    def code_text(self) -> str:
        return CODE_TEXT.get(self.code, f"unknown code {self.code}")


def parse_frame(raw: bytes, *, verify_checksum: bool = True) -> Frame:
    if not raw:
        raise ValueError("empty frame")
    protocol_type = raw[0]
    if protocol_type == PROTOCOL_5A:
        if len(raw) < 7:
            raise ValueError(f"short 0x5A frame: {raw.hex(' ')}")
        header_len, cmd_offset, status_offset = 6, 3, 4
    elif protocol_type == PROTOCOL_6A:
        if len(raw) < 11:
            raise ValueError(f"short 0x6A frame: {raw.hex(' ')}")
        header_len, cmd_offset, status_offset = 10, 6, 7
    else:
        raise ValueError(f"not a 0x5A/0x6A frame: {raw.hex(' ')}")
    declared = raw[1]
    if declared != len(raw):
        raise ValueError(f"length mismatch: header says {declared}, got {len(raw)}")
    if verify_checksum and checksum(raw[:-1]) != raw[-1]:
        raise ValueError(f"bad checksum: {raw.hex(' ')}")
    status = raw[status_offset]
    return Frame(
        device_type=raw[2],
        cmd=raw[cmd_offset],
        code=status & 0x0F,
        request_state=(status & 0xF0) >> 4,
        payload=bytes(raw[header_len:-1]),
        raw=bytes(raw),
        protocol_type=protocol_type,
    )


class FrameAssembler:
    """Reassemble frames from arbitrary BLE notification chunks.

    Handles fragmentation (default ATT MTU is small), concatenated frames and
    leading garbage; resynchronises on a valid checksum.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buf.extend(data)
        frames: list[Frame] = []
        while True:
            found: tuple[int, Frame] | None = None
            wait_from: int | None = None
            for i in range(len(self._buf)):
                if self._buf[i] not in PROTOCOL_TYPES:
                    continue
                if i + 2 > len(self._buf):
                    wait_from = i if wait_from is None else wait_from
                    break
                min_length = 11 if self._buf[i] == PROTOCOL_6A else 7
                length = self._buf[i + 1]
                if length < min_length:
                    continue
                if i + length > len(self._buf):
                    if wait_from is None:
                        wait_from = i
                    continue
                candidate = bytes(self._buf[i : i + length])
                if checksum(candidate[:-1]) != candidate[-1]:
                    continue
                found = (i, parse_frame(candidate, verify_checksum=False))
                break
            if found is None:
                if wait_from is None:
                    self._buf.clear()
                else:
                    del self._buf[:wait_from]
                break
            start, frame = found
            del self._buf[: start + len(frame.raw)]
            frames.append(frame)
        return frames


# ---------------------------------------------------------------------------
# Payload models
# ---------------------------------------------------------------------------


@dataclass
class PumpState:
    control_type: int = 0
    run_mode: int = 0
    is_on: bool = False
    automatic: int = 0
    auto_set: int = 0
    state_change_h: int = 0
    state_change_m: int = 0
    work_mode: int = 0
    wave_mode: int = 0
    grade: int = 0
    wave_level: int = 0
    feeding_level: int = 0
    remain_feeding_seconds: int = 0
    error_code: int = 0
    reserve1: int = 0

    @property
    def work_mode_name(self) -> str:
        return WORK_MODE_NAMES.get(self.work_mode, f"unknown_{self.work_mode}")

    @property
    def wave_mode_name(self) -> str:
        return WAVE_MODE_NAMES.get(self.wave_mode, f"unknown_{self.wave_mode}")

    @property
    def error_text(self) -> str:
        if 0 <= self.error_code < len(ERROR_TEXT):
            return ERROR_TEXT[self.error_code] or f"error {self.error_code}"
        return f"error {self.error_code}"


def parse_state(payload: bytes) -> PumpState:
    """Parse the `fun 33` state payload."""
    if len(payload) < 12:
        raise ValueError(f"state payload too short: {payload.hex(' ')}")

    def b(i: int) -> int:
        return payload[i] if i < len(payload) else 0

    return PumpState(
        control_type=b(0),
        run_mode=b(1),
        is_on=bool(b(2)),
        automatic=b(3),
        auto_set=b(4),
        state_change_h=b(5),
        state_change_m=b(6),
        work_mode=b(7),
        wave_mode=b(8),
        grade=b(9),
        wave_level=b(10),
        feeding_level=b(11),
        remain_feeding_seconds=_u16le(payload, 12),
        error_code=b(14),
        reserve1=b(15),
    )


@dataclass
class PumpSettings:
    dormancy: int = 0
    buzzing_enable: int = 0
    key_light_enable: int = 0
    sensitivity: int = 0
    pause_notice: int = 0
    reserve2: int = 0
    reserve3: int = 0
    reserve4: int = 0


def parse_settings(payload: bytes) -> PumpSettings:
    if len(payload) < 8:
        raise ValueError(f"settings payload too short: {payload.hex(' ')}")
    return PumpSettings(*payload[:8])


@dataclass
class ScheduleSlot:
    enable: int = 0
    week: int = 0
    start_h: int = 0
    start_m: int = 0
    end_h: int = 0
    end_m: int = 0
    work_mode: int = 0
    wave_mode: int = 0
    grade: int = 0
    wave_level: int = 0
    feeding_level: int = 0
    reserve1: int = 0
    reserve2: int = 0

    def to_bytes(self) -> bytes:
        return bytes(
            [
                self.enable,
                self.week,
                self.start_h,
                self.start_m,
                self.end_h,
                self.end_m,
                self.work_mode,
                self.wave_mode,
                self.grade,
                self.wave_level,
                self.feeding_level,
                self.reserve1,
                self.reserve2,
            ]
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "ScheduleSlot":
        if len(data) < SCHEDULE_SLOT_SIZE:
            raise ValueError("schedule slot too short")
        return cls(*data[:SCHEDULE_SLOT_SIZE])

    @property
    def days(self) -> list[str]:
        names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        return [name for bit, name in enumerate(names) if self.week & (1 << bit)]


def parse_schedules(payload: bytes) -> list[ScheduleSlot]:
    """Parse the `fun 36` payload: 10 fixed 13-byte slots, empty = week 0."""
    slots: list[ScheduleSlot] = []
    for i in range(0, len(payload) - SCHEDULE_SLOT_SIZE + 1, SCHEDULE_SLOT_SIZE):
        slot = ScheduleSlot.from_bytes(payload[i : i + SCHEDULE_SLOT_SIZE])
        if slot.week:
            slots.append(slot)
    return slots


def parse_pause_notice(payload: bytes) -> dict[str, int]:
    """Parse `fun 49` pause notice. pauseTime is uint32 LE seconds."""
    return {
        "notice_id": payload[0] if len(payload) > 0 else 0,
        "oper_status": payload[1] if len(payload) > 1 else 0,
        "pause_seconds": _u32le(payload, 2),
    }


# ---------------------------------------------------------------------------
# Request builders
# ---------------------------------------------------------------------------


def encode_control(
    *,
    run_mode: int = 0,
    is_on: bool | int = 0,
    automatic: int = 0,
    work_mode: int = WORK_MODE_CONSTANT,
    wave_mode: int = 1,
    grade: int = 0,
    wave_level: int = 0,
    feeding_level: int = 0,
    restore_act_time: int = 0,
    reserve1: int = 0,
) -> bytes:
    """11-byte `cmd 32` body. restoreActTime is uint16 LE."""
    return bytes(
        [
            run_mode & 0xFF,
            int(bool(is_on)),
            automatic & 0xFF,
            work_mode & 0xFF,
            wave_mode & 0xFF,
            grade & 0xFF,
            wave_level & 0xFF,
            feeding_level & 0xFF,
        ]
    ) + (restore_act_time & 0xFFFF).to_bytes(2, "little") + bytes([reserve1 & 0xFF])


def encode_settings(settings: PumpSettings) -> bytes:
    return bytes(
        [
            settings.dormancy & 0xFF,
            settings.buzzing_enable & 0xFF,
            settings.key_light_enable & 0xFF,
            settings.sensitivity & 0xFF,
            settings.pause_notice & 0xFF,
            settings.reserve2 & 0xFF,
            settings.reserve3 & 0xFF,
            settings.reserve4 & 0xFF,
        ]
    )


# ---------------------------------------------------------------------------
# Link initialization (WiFi-flag devices)
# ---------------------------------------------------------------------------


def encode_time_sync(
    when: datetime.datetime | None = None,
    *,
    group_id: int = 0,
    tz_offset_hours: int | None = None,
) -> bytes:
    """`cmd 4` body: groupId, 0, tz byte, year-2000, month, day, h, m, s.

    Matches `ol()` in the app; the timezone byte is the UTC offset in whole
    hours, with +128 for negative offsets.
    """
    if when is None:
        when = datetime.datetime.now().astimezone()
    if tz_offset_hours is None:
        offset = when.utcoffset()
        tz_offset_hours = int(offset.total_seconds() // 3600) if offset else 0
    tz_byte = abs(tz_offset_hours) + (128 if tz_offset_hours < 0 else 0)
    return bytes(
        [
            group_id & 0xFF,
            0,
            tz_byte & 0xFF,
            (when.year - 2000) & 0xFF,
            when.month & 0xFF,
            when.day & 0xFF,
            when.hour & 0xFF,
            when.minute & 0xFF,
            when.second & 0xFF,
        ]
    )


def encode_set_token(
    token: int = 0, *, token_type: int = 0, head: int = 106
) -> bytes:
    """`cmd 6` body: type, token, head.

    Mirrors the app's `vl()`/`ti()` exactly: the 4-byte big-endian token field
    is only emitted when the value is non-zero; a zero token becomes **two**
    zero bytes (the app's else-branch advances by 2).
    """
    token_bytes = (
        (token & 0xFFFFFFFF).to_bytes(4, "big") if token else b"\x00\x00"
    )
    return bytes([token_type & 0xFF]) + token_bytes + bytes([head & 0xFF])


def parse_ota_version(data: bytes) -> str | None:
    """Firmware version from the reply to the OTA query (AA01 on FFFD).

    The app (SkyOta) reads a reply ``AA 81 <bytes>`` as the hex of
    ``<bytes>`` in reverse order, and shows WiFi-flag devices' versions as
    that hex parsed to decimal: ``AA 81 4b 00 00 00`` -> "75".
    """
    if len(data) < 3 or data[0] != 0xAA or data[1] != 0x81:
        return None
    return str(int.from_bytes(data[2:], "little"))


# ---------------------------------------------------------------------------
# Lights
# ---------------------------------------------------------------------------

LIGHT_CHANNEL_COUNT = 5
LIGHT_RESTORE_ACT_TIME = 1000  # what the app sends with manual control
LIGHT_MODE_MANUAL = 1


@dataclass(frozen=True)
class TokenReply:
    token_type: int
    status: int

    @property
    def accepted(self) -> bool:
        return self.status == TOKEN_STATUS_OK


def parse_token_reply(payload: bytes) -> TokenReply:
    if len(payload) < 2:
        raise ValueError(f"token reply too short: {payload.hex(' ')}")
    return TokenReply(token_type=payload[0], status=payload[1])


@dataclass(frozen=True)
class LightState:
    """The main-light block of the `fun 20` report.

    ``channels`` are the five channel bytes in the model's channel order
    (``custom1_text``..``custom5_text``, e.g. R W G B F on SG-600). The app's
    decoder labels them R, G, W, B, F, but on SG-600 they come back in the
    same order they are written. While off, the light reports all zeros.
    """

    state_type: int
    lamp_on: bool
    lamp_mode: int
    pattern: int
    channels: tuple[int, ...]

    @property
    def control(self) -> str:
        """Who drives the light, as the app reads it (su() in devicesUtils).

        manual: set by hand (lampMode 1, or pattern 1/5); schedule: the
        light's own schedule runs (pattern 2); temporary: a temporary on/off
        override of the schedule.
        """
        if self.lamp_mode == LIGHT_MODE_MANUAL or self.pattern in (1, 5):
            return "manual"
        if self.pattern == 2:
            return "schedule"
        return "temporary"


def parse_light_state(payload: bytes) -> LightState:
    if len(payload) < 13:
        raise ValueError(f"light state payload too short: {payload.hex(' ')}")
    return LightState(
        state_type=payload[0],
        lamp_on=bool(payload[3]),
        lamp_mode=payload[4],
        pattern=payload[5],
        channels=tuple(payload[6 : 6 + LIGHT_CHANNEL_COUNT]),
    )


def encode_light_control(
    *,
    lamp_on: bool,
    channels: Iterable[int],
    mode_id: int,
    grade: int,
    lamp_mode: int = LIGHT_MODE_MANUAL,
    restore_act_time: int = LIGHT_RESTORE_ACT_TIME,
) -> bytes:
    """16-byte `cmd 16` body (the app's `tl()`).

    lampState, lampMode, 2 reserved, 5 channel bytes, restoreActTime u16 LE,
    modeId, grade u16 LE, 2 reserved.
    """
    values = list(channels)
    if len(values) != LIGHT_CHANNEL_COUNT:
        raise ValueError(f"expected {LIGHT_CHANNEL_COUNT} channels, got {values}")
    return (
        bytes([int(bool(lamp_on)), lamp_mode & 0xFF, 0, 0])
        + bytes(v & 0xFF for v in values)
        + (restore_act_time & 0xFFFF).to_bytes(2, "little")
        + bytes([mode_id & 0xFF])
        + (grade & 0xFFFF).to_bytes(2, "little")
        + b"\x00\x00"
    )
