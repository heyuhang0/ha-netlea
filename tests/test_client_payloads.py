"""Payload tests that do not need Bluetooth or Home Assistant."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "netlea_client_test"


def _load_package() -> tuple[object, object, object]:
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT / "custom_components" / "netlea")]
    sys.modules[PACKAGE] = package

    # Stub the BLE imports; these tests only exercise payload construction.
    bleak = types.ModuleType("bleak")
    bleak_exc = types.ModuleType("bleak.exc")

    class BleakError(Exception):
        pass

    bleak_exc.BleakError = BleakError
    bleak.exc = bleak_exc
    sys.modules["bleak"] = bleak
    sys.modules["bleak.exc"] = bleak_exc
    retry = types.ModuleType("bleak_retry_connector")
    retry.BleakClientWithServiceCache = object
    retry.establish_connection = object
    sys.modules["bleak_retry_connector"] = retry

    def load(name: str, filename: str):
        spec = importlib.util.spec_from_file_location(
            f"{PACKAGE}.{name}", ROOT / "custom_components" / "netlea" / filename
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    protocol = load("protocol", "protocol.py")
    load("const", "const.py")
    load("connection", "connection.py")
    client = load("pump_client", "pump_client.py")
    return protocol, client, bleak_exc


PROTOCOL, CLIENT, _ = _load_package()


class FakeGattClient:
    """Minimal GATT transport that delivers frames through _on_notify."""

    def __init__(self, client) -> None:
        self.client = client
        self.is_connected = True
        self.writes: list[bytes] = []
        self.on_write = None

    async def write_gatt_char(self, _uuid, data, response: bool = True) -> None:
        self.writes.append(bytes(data))
        if self.on_write is not None:
            self.on_write(bytes(data))

    async def stop_notify(self, _uuid) -> None:
        pass

    async def disconnect(self) -> None:
        self.is_connected = False


def _state_payload(is_on: int) -> bytes:
    return bytes([0, 0, is_on, 0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0])


def _attach_transport(client):
    transport = FakeGattClient(client)
    client._client = transport
    client._disconnected = False
    return transport


class ClientPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_levels_are_preserved(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        client.state = PROTOCOL.PumpState(
            is_on=True,
            work_mode=PROTOCOL.WORK_MODE_CONSTANT,
            grade=0,
            wave_level=0,
            wave_mode=1,
            feeding_level=1,
        )
        sent: list[dict] = []

        async def fake_control(**changes):
            sent.append(changes)

        client._control = fake_control
        await client.async_turn_on()
        await client.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE, wave_level=0)

        self.assertEqual(sent[0]["grade"], 0)
        self.assertEqual(sent[0]["wave_level"], 0)
        self.assertEqual(sent[1]["wave_level"], 0)

    async def test_malformed_replies_raise_pump_error(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")

        async def fake_request(*args, **kwargs):
            return PROTOCOL.Frame(
                device_type=2,
                cmd=PROTOCOL.CMD_QUERY_STATE,
                code=PROTOCOL.CODE_SUCCESS,
                request_state=PROTOCOL.REQUEST_STATE_REPLY,
                payload=b"\x00",
                raw=b"",
            )

        client._request = fake_request
        with self.assertRaises(CLIENT.NetleaError):
            await client.async_query_state()
        with self.assertRaises(CLIENT.NetleaError):
            await client.async_query_settings()

    async def test_query_does_not_overwrite_newer_report(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")

        def state_payload(is_on: int) -> bytes:
            return bytes(
                [0, 0, is_on, 0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0]
            )

        reply = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE, state_payload(1), device_type=2
        )
        report = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE, state_payload(0), device_type=2
        )
        client._on_notify(None, bytearray(reply + report))

        async def fake_request(*args, **kwargs):
            return PROTOCOL.parse_frame(reply)

        client._request = fake_request
        state = await client.async_query_state()
        self.assertFalse(state.is_on)
        self.assertFalse(client.state.is_on)

        settings_reply = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS, bytes([0, 1, 0, 3, 0, 0, 0, 0]), device_type=2
        )
        settings_report = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS, bytes([1, 0, 1, 1, 2, 0, 0, 0]), device_type=2
        )
        client._on_notify(None, bytearray(settings_reply + settings_report))

        async def fake_settings_request(*args, **kwargs):
            return PROTOCOL.parse_frame(settings_reply)

        client._request = fake_settings_request
        settings = await client.async_query_settings()
        self.assertEqual(settings.dormancy, 1)
        self.assertEqual(client.settings.dormancy, 1)

    async def test_real_query_reply_then_report(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        reply = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE, _state_payload(1), device_type=2
        )
        report = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE,
            _state_payload(0),
            device_type=2,
            cmd_type=0x20,
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(reply + report)
        )

        state = await client.async_query_state()
        self.assertFalse(state.is_on)
        self.assertFalse(client.state.is_on)
        self.assertIsNotNone(client.state_received_at)

    async def test_settings_write_does_not_replace_newer_report(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        requested = PROTOCOL.PumpSettings(dormancy=0, buzzing_enable=1)
        ack = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS,
            PROTOCOL.encode_settings(requested),
            device_type=2,
        )
        newer = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS,
            PROTOCOL.encode_settings(
                PROTOCOL.PumpSettings(dormancy=1, buzzing_enable=1)
            ),
            device_type=2,
            cmd_type=0x20,
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(ack + newer)
        )

        await client.async_set_settings(requested)
        self.assertEqual(client.settings.dormancy, 1)

    async def test_disconnect_fails_pending_request_promptly(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        transport.on_write = lambda _data: client._on_disconnect(None)

        with self.assertRaises(CLIENT.NetleaNotConnected):
            await client.async_query_state()

    async def test_malformed_or_rejected_reply_keeps_observation(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        client.state = PROTOCOL.PumpState(is_on=True, work_mode=1, grade=5)
        malformed = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE, b"\x00", device_type=2
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(malformed)
        )
        with self.assertLogs(CLIENT._LOGGER, level="WARNING"):
            with self.assertRaises(CLIENT.NetleaProtocolError):
                await client.async_query_state()
        self.assertTrue(client.state.is_on)

        rejected = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE,
            _state_payload(0),
            device_type=2,
            cmd_type=0x21,
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(rejected)
        )
        with self.assertRaises(CLIENT.NetleaCommandError):
            await client.async_query_state()
        self.assertTrue(client.state.is_on)

        client.settings = PROTOCOL.PumpSettings(dormancy=1, buzzing_enable=1)
        malformed_settings = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS, b"\x00", device_type=2
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(malformed_settings)
        )
        with self.assertLogs(CLIENT._LOGGER, level="WARNING"):
            with self.assertRaises(CLIENT.NetleaProtocolError):
                await client.async_query_settings()
        self.assertEqual(client.settings.dormancy, 1)

        rejected_settings = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS,
            PROTOCOL.encode_settings(PROTOCOL.PumpSettings(dormancy=0)),
            device_type=2,
            cmd_type=0x21,
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(rejected_settings)
        )
        with self.assertRaises(CLIENT.NetleaCommandError):
            await client.async_query_settings()
        self.assertEqual(client.settings.dormancy, 1)

    async def test_control_disconnect_fails(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        client.state = PROTOCOL.PumpState(
            is_on=True, work_mode=1, grade=5, wave_level=1, wave_mode=1
        )
        transport.on_write = lambda _data: client._on_disconnect(None)
        with self.assertRaises(CLIENT.NetleaNotConnected):
            await client.async_turn_on()

    async def test_settings_disconnect_fails(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        transport.on_write = lambda _data: client._on_disconnect(None)
        with self.assertRaises(CLIENT.NetleaNotConnected):
            await client.async_set_settings(
                PROTOCOL.PumpSettings(dormancy=1, buzzing_enable=1)
            )

    async def test_real_settings_query_reply_then_report(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        reply = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS,
            PROTOCOL.encode_settings(
                PROTOCOL.PumpSettings(dormancy=0, buzzing_enable=1)
            ),
            device_type=2,
        )
        report = PROTOCOL.build_frame(
            PROTOCOL.CMD_SETTINGS,
            PROTOCOL.encode_settings(
                PROTOCOL.PumpSettings(dormancy=1, buzzing_enable=0)
            ),
            device_type=2,
            cmd_type=0x20,
        )
        transport.on_write = lambda _data: client._on_notify(
            None, bytearray(reply + report)
        )

        settings = await client.async_query_settings()
        self.assertEqual(settings.dormancy, 1)
        self.assertEqual(client.settings.dormancy, 1)

    # Frames captured from an SG-2500-SP1w21 with the motor wire unplugged.
    ALARM_FAULT = bytes.fromhex("5a 0c 02 30 20 00 02 08 00 00 00 c2")
    ALARM_CLEAR = bytes.fromhex("5a 0c 02 30 20 00 02 00 00 00 00 ba")
    STATE_OK = bytes.fromhex(
        "5a 17 02 21 00 00 03 02 01 02 00 03 01 01 01 01 0a 01 00 00 00 00 ae"
    )

    async def test_alarm_frames_set_and_clear_error_code(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        client._on_notify(None, bytearray(self.STATE_OK))
        received_at = client.state_received_at
        self.assertEqual(client.state.error_code, 0)

        client._on_notify(None, bytearray(self.ALARM_FAULT))
        self.assertEqual(client.state.error_code, 8)
        self.assertTrue(client.state.is_on)
        self.assertIs(client.state_received_at, received_at)

        client._on_notify(None, bytearray(self.ALARM_CLEAR))
        self.assertEqual(client.state.error_code, 0)

    async def test_last_report_wins_in_arrival_order(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        client._on_notify(None, bytearray(self.STATE_OK + self.ALARM_FAULT))
        self.assertEqual(client.state.error_code, 8)
        client._on_notify(None, bytearray(self.STATE_OK))
        self.assertEqual(client.state.error_code, 0)

    async def test_alarm_without_state_is_ignored(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        client._on_notify(None, bytearray(self.ALARM_FAULT))
        self.assertIsNone(client.state)

    async def test_refused_control_reads_state_before_raising(self) -> None:
        client = CLIENT.PumpConnection("fake", "Test Pump")
        transport = _attach_transport(client)
        client.state = PROTOCOL.PumpState(
            is_on=True, work_mode=1, grade=5, wave_level=1, wave_mode=1
        )
        refused = PROTOCOL.build_frame(
            PROTOCOL.CMD_CONTROL, b"", device_type=2, cmd_type=0x22
        )
        faulted = PROTOCOL.build_frame(
            PROTOCOL.CMD_QUERY_STATE,
            bytes([0, 0, 1, 0, 0, 0, 0, 1, 1, 5, 1, 1, 0, 0, 8, 0]),
            device_type=2,
        )

        def reply(data: bytes) -> None:
            frame = PROTOCOL.parse_frame(data)
            client._on_notify(
                None,
                bytearray(refused if frame.cmd == PROTOCOL.CMD_CONTROL else faulted),
            )

        transport.on_write = reply
        with self.assertRaises(CLIENT.NetleaCommandError) as ctx:
            await client.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        self.assertEqual(ctx.exception.code, PROTOCOL.CODE_ALARM)
        self.assertEqual(client.state.error_code, 8)


if __name__ == "__main__":
    unittest.main()
