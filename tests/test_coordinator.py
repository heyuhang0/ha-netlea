"""Coordinator ownership and session tests with a fake BLE connection."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "netlea_coordinator_test"


def _load_package() -> tuple[object, object, object]:
    # Minimal Home Assistant surface used by coordinator.py.
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []
    components = types.ModuleType("homeassistant.components")
    components.__path__ = []
    bluetooth = types.ModuleType("homeassistant.components.bluetooth")
    bluetooth.async_ble_device_from_address = lambda *args, **kwargs: object()
    components.bluetooth = bluetooth

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object

    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object

    def callback(func):
        return func

    core.callback = callback

    exceptions = types.ModuleType("homeassistant.exceptions")

    class ConfigEntryError(Exception):
        pass

    class ConfigEntryAuthFailed(Exception):
        pass

    class HomeAssistantError(Exception):
        def __init__(self, *args, translation_key=None, **kwargs):
            super().__init__(*args)
            self.translation_key = translation_key

    class ServiceValidationError(HomeAssistantError):
        pass

    exceptions.ConfigEntryError = ConfigEntryError
    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exceptions.HomeAssistantError = HomeAssistantError
    exceptions.ServiceValidationError = ServiceValidationError

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        @classmethod
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, hass, logger, *, name, update_interval):
            self.hass = hass
            self.data = None
            self.last_update_success = True
            self.update_error = None

        def async_set_updated_data(self, data):
            self.data = data
            self.last_update_success = True

        def async_update_listeners(self):
            pass

        def async_set_update_error(self, error):
            self.update_error = error
            self.last_update_success = False

        async def async_shutdown(self):
            pass

    update_coordinator.DataUpdateCoordinator = DataUpdateCoordinator
    update_coordinator.UpdateFailed = UpdateFailed
    helpers.update_coordinator = update_coordinator

    util = types.ModuleType("homeassistant.util")
    util.__path__ = []
    dt = types.ModuleType("homeassistant.util.dt")
    dt.now = lambda tz=None: datetime.now(timezone.utc)
    util.dt = dt

    for name, module in {
        "homeassistant": ha,
        "homeassistant.components": components,
        "homeassistant.components.bluetooth": bluetooth,
        "homeassistant.config_entries": config_entries,
        "homeassistant.core": core,
        "homeassistant.exceptions": exceptions,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.update_coordinator": update_coordinator,
        "homeassistant.util": util,
        "homeassistant.util.dt": dt,
    }.items():
        sys.modules[name] = module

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

    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT / "custom_components" / "netlea")]
    sys.modules[PACKAGE] = package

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
    load("light_client", "light_client.py")
    load("catalog", "catalog.py")
    base = load("coordinator", "coordinator.py")
    coordinator = load("pump_coordinator", "pump_coordinator.py")
    light = load("light_coordinator", "light_coordinator.py")
    return protocol, client, base, coordinator, light


PROTOCOL, CLIENT, BASE, COORDINATOR, LIGHT = _load_package()


def _entry() -> SimpleNamespace:
    return SimpleNamespace(
        title="Test Pump",
        entry_id="entry-1",
        data={
            "address": "AA:BB:CC:DD:EE:FF",
            "name": "Test Pump",
            "model": "SG-2500-SP1w21",
            "sys_config_id": 138,
            "device_type": 2,
            "token": 123,
        },
    )


class FakeConnection:
    def __init__(self, coordinator: object) -> None:
        self.is_connected = True
        self.state = PROTOCOL.PumpState(
            is_on=True,
            work_mode=PROTOCOL.WORK_MODE_CONSTANT,
            grade=5,
            wave_level=1,
            wave_mode=1,
            feeding_level=1,
        )
        self.settings = PROTOCOL.PumpSettings(dormancy=0, buzzing_enable=1)
        self.state_received_at = datetime.now(timezone.utc)
        self.coordinator = coordinator
        self.work_mode_calls: list[tuple[int, dict]] = []

    async def async_set_work_mode(self, work_mode, **levels) -> None:
        self.work_mode_calls.append((work_mode, levels))

    async def async_disconnect(self) -> None:
        self.is_connected = False

    async def async_query_state(self):
        return self.state

    async def async_query_settings(self):
        return self.settings

    async def async_turn_on(self, **_levels) -> None:
        pass

    async def async_set_settings(self, settings) -> None:
        pass


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.coordinator = COORDINATOR.NetleaPumpCoordinator(object(), _entry())

    def _attach(self, conn: FakeConnection) -> None:
        self.coordinator._conn = conn

    def test_republishing_observation_keeps_feed_deadline(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True,
            work_mode=PROTOCOL.WORK_MODE_FEED,
            remain_feeding_seconds=600,
        )
        conn.state_received_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        self._attach(conn)

        self.coordinator._handle_push(conn, "state")
        first = self.coordinator.feed_end_time
        self.coordinator._handle_push(conn, "state")
        second = self.coordinator.feed_end_time

        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    def test_late_old_connection_callback_is_ignored(self) -> None:
        old = FakeConnection(self.coordinator)
        old.state = PROTOCOL.PumpState(is_on=False, grade=1)
        new = FakeConnection(self.coordinator)
        new.state = PROTOCOL.PumpState(is_on=True, grade=9)
        self._attach(old)
        self.coordinator._handle_push(old, "state")
        self._attach(new)
        self.coordinator._handle_push(new, "state")
        self.coordinator._handle_push(old, "state")
        self.assertTrue(self.coordinator.data.state.is_on)
        self.assertEqual(self.coordinator.data.state.grade, 9)

        self.coordinator._handle_disconnect(old)
        self.assertIs(self.coordinator._conn, new)
        self.assertTrue(self.coordinator.last_update_success)

    async def test_polling_disconnect_fails_update(self) -> None:
        conn = FakeConnection(self.coordinator)

        async def ensure_connected():
            self.coordinator._conn = conn

        async def query_state():
            conn.is_connected = False
            return conn.state

        conn.async_query_state = query_state
        self.coordinator._async_ensure_connected = ensure_connected

        with self.assertRaises(BASE.UpdateFailed):
            await self.coordinator._async_update_data()
        self.assertIsNone(self.coordinator._conn)
        self.assertFalse(self.coordinator.last_update_success)

    async def test_command_disconnect_does_not_publish_success(self) -> None:
        conn = FakeConnection(self.coordinator)
        self._attach(conn)
        self.coordinator.data = COORDINATOR.PumpData(
            state=conn.state,
            settings=conn.settings,
            state_received_at=conn.state_received_at,
        )

        async def turn_on(**_levels):
            conn.is_connected = False

        conn.async_turn_on = turn_on
        self.coordinator._async_ensure_connected = lambda: _noop()

        with self.assertRaises(BASE.HomeAssistantError):
            await self.coordinator.async_turn_on()
        self.assertFalse(self.coordinator.last_update_success)

    async def test_settings_write_publishes_observation_not_request(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.settings = PROTOCOL.PumpSettings(dormancy=0, buzzing_enable=1)
        self._attach(conn)
        self.coordinator.data = COORDINATOR.PumpData(
            state=conn.state,
            settings=conn.settings,
            state_received_at=conn.state_received_at,
        )

        async def set_settings(settings):
            # The device reports a newer value than the requested one.
            conn.settings = PROTOCOL.PumpSettings(dormancy=1, buzzing_enable=1)

        conn.async_set_settings = set_settings
        self.coordinator._async_ensure_connected = lambda: _noop()
        await self.coordinator.async_update_settings(dormancy=0)

        self.assertEqual(self.coordinator.data.settings.dormancy, 1)

    async def test_settings_disconnect_fails_without_publication(self) -> None:
        conn = FakeConnection(self.coordinator)
        self._attach(conn)
        previous = COORDINATOR.PumpData(
            state=conn.state,
            settings=conn.settings,
            state_received_at=conn.state_received_at,
        )
        self.coordinator.data = previous

        async def set_settings(settings):
            conn.is_connected = False

        conn.async_set_settings = set_settings
        self.coordinator._async_ensure_connected = lambda: _noop()
        with self.assertRaises(BASE.HomeAssistantError):
            await self.coordinator.async_update_settings(dormancy=1)
        self.assertIs(self.coordinator.data, previous)
        self.assertFalse(self.coordinator.last_update_success)

    def _publish(self, conn: FakeConnection) -> None:
        self._attach(conn)
        self.coordinator._handle_push(conn, "state")
        self.coordinator._async_ensure_connected = lambda: _noop()

    async def test_feed_duration_outside_feed_is_kept_for_next_feed(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, feeding_level=2
        )
        self._publish(conn)

        await self.coordinator.async_set_feed_duration(4)
        self.assertEqual(conn.work_mode_calls, [])
        self.assertEqual(self.coordinator.selected_feed_level, 4)

        await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_FEED)
        mode, levels = conn.work_mode_calls[0]
        self.assertEqual((mode, levels["feeding_level"]), (PROTOCOL.WORK_MODE_FEED, 4))

    async def test_feed_duration_while_feeding_resends_feed(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True,
            work_mode=PROTOCOL.WORK_MODE_FEED,
            feeding_level=2,
            remain_feeding_seconds=300,
        )
        self._publish(conn)

        await self.coordinator.async_set_feed_duration(6)
        mode, levels = conn.work_mode_calls[0]
        self.assertEqual((mode, levels["feeding_level"]), (PROTOCOL.WORK_MODE_FEED, 6))

    async def test_flow_level_during_pause_is_kept_for_next_mode(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_PAUSE, grade=3, wave_level=5
        )
        self._publish(conn)

        await self.coordinator.async_set_flow_level(7)
        self.assertEqual(conn.work_mode_calls, [])
        self.assertEqual(self.coordinator.selected_grade, 7)

        await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_CONSTANT)
        mode, levels = conn.work_mode_calls[0]
        self.assertEqual((mode, levels["grade"]), (PROTOCOL.WORK_MODE_CONSTANT, 7))

    async def test_flow_level_in_wave_keeps_wave(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_WAVE, grade=3, wave_level=5
        )
        self._publish(conn)

        await self.coordinator.async_set_flow_level(4)
        mode, levels = conn.work_mode_calls[0]
        self.assertEqual((mode, levels["grade"]), (PROTOCOL.WORK_MODE_WAVE, 4))

    async def test_wave_period_outside_wave_does_not_change_mode(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, grade=3, wave_level=5
        )
        self._publish(conn)

        await self.coordinator.async_set_wave_level(9)
        self.assertEqual(conn.work_mode_calls, [])
        self.assertEqual(self.coordinator.selected_wave_level, 9)

        await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        mode, levels = conn.work_mode_calls[0]
        self.assertEqual((mode, levels["wave_level"]), (PROTOCOL.WORK_MODE_WAVE, 9))

    async def test_levels_follow_device_while_mode_runs(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_PAUSE, grade=3, wave_level=5
        )
        self._publish(conn)
        await self.coordinator.async_set_flow_level(7)

        # The pump's own buttons change the level while Flow runs.
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, grade=2, wave_level=5
        )
        self.coordinator._handle_push(conn, "state")
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_PAUSE, grade=2, wave_level=5
        )
        self.coordinator._handle_push(conn, "state")
        self.assertEqual(self.coordinator.selected_grade, 2)

    def _refusing(self, code: int, *, fault: int = 0) -> FakeConnection:
        """A connection whose control write the pump refuses with ``code``."""
        conn = FakeConnection(self.coordinator)
        self._publish(conn)
        frame = PROTOCOL.Frame(
            device_type=2,
            cmd=PROTOCOL.CMD_CONTROL,
            code=code,
            request_state=PROTOCOL.REQUEST_STATE_REPLY,
            payload=b"",
            raw=b"",
        )

        async def set_work_mode(work_mode, **levels):
            # _control reads the state before raising the refusal.
            conn.state = PROTOCOL.PumpState(
                is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, error_code=fault
            )
            raise CLIENT.NetleaCommandError(frame)

        conn.async_set_work_mode = set_work_mode
        return conn

    async def test_alarm_refusal_keeps_session_and_publishes_fault(self) -> None:
        conn = self._refusing(PROTOCOL.CODE_ALARM, fault=8)
        with self.assertRaises(BASE.HomeAssistantError) as ctx:
            await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        self.assertEqual(ctx.exception.translation_key, "alarm")
        self.assertIs(self.coordinator._conn, conn)
        self.assertEqual(self.coordinator.data.state.error_code, 8)

    async def test_invalid_refusal_keeps_session(self) -> None:
        conn = self._refusing(PROTOCOL.CODE_INVALID)
        with self.assertRaises(BASE.HomeAssistantError) as ctx:
            await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        self.assertEqual(ctx.exception.translation_key, "refused")
        self.assertIs(self.coordinator._conn, conn)

    async def test_token_failure_closes_session(self) -> None:
        conn = self._refusing(PROTOCOL.CODE_TOKEN_FAIL)
        with self.assertRaises(BASE.HomeAssistantError):
            await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        self.assertIsNone(self.coordinator._conn)
        self.assertFalse(conn.is_connected)

    async def test_timeout_closes_session(self) -> None:
        conn = FakeConnection(self.coordinator)
        self._publish(conn)

        async def set_work_mode(work_mode, **levels):
            raise CLIENT.NetleaTimeout("no answer")

        conn.async_set_work_mode = set_work_mode
        with self.assertRaises(BASE.HomeAssistantError) as ctx:
            await self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        self.assertEqual(ctx.exception.translation_key, "no_response")
        self.assertIsNone(self.coordinator._conn)

    async def test_settings_refusal_keeps_session(self) -> None:
        conn = FakeConnection(self.coordinator)
        self._publish(conn)
        frame = PROTOCOL.Frame(
            device_type=2,
            cmd=PROTOCOL.CMD_SETTINGS,
            code=PROTOCOL.CODE_FAIL,
            request_state=PROTOCOL.REQUEST_STATE_REPLY,
            payload=b"",
            raw=b"",
        )

        async def set_settings(settings):
            raise CLIENT.NetleaCommandError(frame)

        conn.async_set_settings = set_settings
        with self.assertRaises(BASE.HomeAssistantError) as ctx:
            await self.coordinator.async_update_settings(dormancy=1)
        self.assertEqual(ctx.exception.translation_key, "refused")
        self.assertIs(self.coordinator._conn, conn)

    def _pump_like(self, conn: FakeConnection) -> asyncio.Event:
        """The first mode write waits for the returned event; every write
        then reports the state the pump would (mode and levels applied)."""
        release = asyncio.Event()

        async def set_work_mode(work_mode, **levels):
            conn.work_mode_calls.append((work_mode, levels))
            if len(conn.work_mode_calls) == 1:
                await release.wait()
            conn.state = dataclasses.replace(
                conn.state, is_on=True, work_mode=work_mode, **levels
            )

        conn.async_set_work_mode = set_work_mode
        return release

    async def test_flow_level_during_pending_switch_to_flow(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_WAVE, grade=3, wave_level=5
        )
        self._publish(conn)
        release = self._pump_like(conn)

        switch = asyncio.create_task(
            self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_CONSTANT)
        )
        await asyncio.sleep(0)
        level = asyncio.create_task(self.coordinator.async_set_flow_level(4))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(switch, level)

        modes = [mode for mode, _ in conn.work_mode_calls]
        self.assertEqual(modes, [PROTOCOL.WORK_MODE_CONSTANT] * 2)
        self.assertEqual(conn.work_mode_calls[1][1]["grade"], 4)
        self.assertEqual(self.coordinator.data.state.work_mode, PROTOCOL.WORK_MODE_CONSTANT)

    async def test_wave_level_during_pending_switch_to_wave(self) -> None:
        conn = FakeConnection(self.coordinator)
        conn.state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, grade=3, wave_level=1
        )
        self._publish(conn)
        release = self._pump_like(conn)

        switch = asyncio.create_task(
            self.coordinator.async_set_work_mode(PROTOCOL.WORK_MODE_WAVE)
        )
        await asyncio.sleep(0)
        level = asyncio.create_task(self.coordinator.async_set_wave_level(9))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(switch, level)

        self.assertEqual(conn.work_mode_calls[-1], (PROTOCOL.WORK_MODE_WAVE, conn.work_mode_calls[-1][1]))
        self.assertEqual(conn.work_mode_calls[-1][1]["wave_level"], 9)
        self.assertEqual(self.coordinator.selected_wave_level, 9)


async def _noop() -> None:
    return None


if __name__ == "__main__":
    unittest.main()
