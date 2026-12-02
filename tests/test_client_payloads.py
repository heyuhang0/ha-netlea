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
    package.__path__ = [str(ROOT / "custom_components" / "netlea_pump")]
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
            f"{PACKAGE}.{name}", ROOT / "custom_components" / "netlea_pump" / filename
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    protocol = load("protocol", "protocol.py")
    load("const", "const.py")
    client = load("pump_client", "pump_client.py")
    return protocol, client, bleak_exc


PROTOCOL, CLIENT, _ = _load_package()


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
        await client.async_set_wave_level(0)

        self.assertEqual(sent[0]["grade"], 0)
        self.assertEqual(sent[0]["wave_level"], 0)
        self.assertEqual(sent[1]["wave_level"], 0)


if __name__ == "__main__":
    unittest.main()
