"""Light codec, capability and coordinator tests.

Frames are the ones captured from an SG-600-YDw11 while probing it.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_coordinator import BASE, LIGHT, PROTOCOL

CATALOG = sys.modules[f"{BASE.__name__.rsplit('.', 1)[0]}.catalog"]
CONNECTION = sys.modules[f"{BASE.__name__.rsplit('.', 1)[0]}.connection"]

TOKEN = 1796480442


def frame(cmd: int, body: bytes) -> str:
    return PROTOCOL.build_frame(
        cmd, body, device_type=PROTOCOL.DEVICE_TYPE_LAMP, cmd_type=PROTOCOL.CMD_TYPE_WRITE
    ).hex(" ")


class LightProtocolTests(unittest.TestCase):
    def test_control_frames_match_capture(self) -> None:
        custom = PROTOCOL.encode_light_control(
            lamp_on=True, channels=(26, 11, 27, 36, 110), mode_id=12, grade=0
        )
        self.assertEqual(
            frame(PROTOCOL.CMD_LIGHT_CONTROL, custom),
            "5a 17 01 10 10 00 01 01 00 00 1a 0b 1b 24 6e e8 03 0c 00 00 00 00 5d",
        )
        off = PROTOCOL.encode_light_control(
            lamp_on=False, channels=(17, 5, 5, 3, 100), mode_id=2, grade=1
        )
        self.assertEqual(
            frame(PROTOCOL.CMD_LIGHT_CONTROL, off),
            "5a 17 01 10 10 00 00 01 00 00 11 05 05 03 64 e8 03 02 01 00 00 00 03",
        )

    def test_token_and_query_frames_match_capture(self) -> None:
        bind = PROTOCOL.encode_set_token(TOKEN, token_type=PROTOCOL.TOKEN_BIND, head=0)
        login = PROTOCOL.encode_set_token(TOKEN, token_type=PROTOCOL.TOKEN_LOGIN, head=0x6A)
        self.assertEqual(
            frame(PROTOCOL.CMD_SET_TOKEN, bind), "5a 0d 01 06 10 00 00 6b 14 1d ba 00 d4"
        )
        self.assertEqual(
            frame(PROTOCOL.CMD_SET_TOKEN, login), "5a 0d 01 06 10 00 01 6b 14 1d ba 6a 3f"
        )
        self.assertEqual(frame(PROTOCOL.CMD_LIGHT_QUERY, b"\x00"), "5a 08 01 15 10 00 00 88")

    def test_parse_state_and_token_reply(self) -> None:
        raw = bytes.fromhex(
            "5a 26 01 14 00 00 01 00 00 01 00 01 11 05 05 03 64 00 00 01 00 00 00"
            " 00 01 00 00 00 01 00 00 00 00 01 00 00 00 1e"
        )
        parsed = PROTOCOL.parse_frame(raw)
        self.assertEqual(parsed.cmd, PROTOCOL.CMD_LIGHT_STATE)
        state = PROTOCOL.parse_light_state(parsed.payload)
        self.assertTrue(state.lamp_on)
        self.assertEqual(state.lamp_mode, 0)
        self.assertEqual(state.channels, (17, 5, 5, 3, 100))

        self.assertTrue(PROTOCOL.parse_token_reply(bytes([1, 0])).accepted)
        self.assertTrue(PROTOCOL.parse_token_reply(bytes([0, 0])).accepted)
        self.assertFalse(PROTOCOL.parse_token_reply(bytes([1, 1])).accepted)


class LightCapabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = CATALOG.get_catalog()
        model = self.catalog.detect_model("SG-600-YDw11")
        assert model is not None
        self.caps = self.catalog.capabilities(model)
        assert self.caps is not None

    def test_sg600_structure(self) -> None:
        caps = self.caps
        self.assertEqual(caps.channels, ("R", "W", "G", "B", "F"))
        self.assertEqual(len(caps.scenes), 12)
        self.assertEqual(caps.effect_keys[:3], ("stream", "paludarium", "south_america"))
        self.assertTrue(caps.supports_custom)
        self.assertTrue(caps.has_fan)
        self.assertEqual(caps.power_max, 61.0)
        self.assertEqual(caps.default_setting, CATALOG.SceneSetting(0, 9))

    def test_every_light_model_is_supported(self) -> None:
        lights = [model for model in self.catalog.models if model.is_light]
        for model in lights:
            self.assertIsNotNone(self.catalog.capabilities(model), model.name)
        # A model with another channel order and no custom tables.
        spot = self.catalog.capabilities(self.catalog.detect_model("SG-120-SDw11"))
        self.assertEqual(spot.channels, ("W", "R", "B", "G", "F"))
        self.assertFalse(spot.supports_custom)

    def test_every_scene_is_translated(self) -> None:
        import json

        root = Path(__file__).resolve().parents[1] / "custom_components" / "netlea"
        files = ("strings.json", "translations/en.json", "translations/zh-Hans.json")
        translated = [
            json.loads((root / name).read_text(encoding="utf-8"))["entity"]["light"]
            ["light"]["state_attributes"]["effect"]["state"]
            for name in files
        ]
        for model in self.catalog.models:
            if not model.is_light:
                continue
            caps = self.catalog.capabilities(model)
            self.assertEqual(len(set(caps.effect_keys)), len(caps.effect_keys), model.name)
            for key in caps.effect_keys:
                for name, states in zip(files, translated):
                    self.assertIn(key, states, f"{model.name}: {key} not in {name}")

    def test_scene_output_matches_capture(self) -> None:
        out = self.caps.output(CATALOG.SceneSetting(1, 2))  # Paludarium level 2
        self.assertEqual(out.channels, (11, 9, 16, 7, 100))
        self.assertEqual((out.mode_id, out.grade, out.fan_level), (1, 2, 1))

    def test_identify_scene_and_custom(self) -> None:
        self.assertEqual(
            self.caps.identify((17, 5, 5, 3, 100)), CATALOG.SceneSetting(2, 1)
        )
        self.assertIsNone(self.caps.identify((0, 0, 0, 0, 0)))
        custom = self.caps.identify((26, 11, 27, 36, 110))
        self.assertEqual(custom, CATALOG.CustomSetting((20, 10, 20, 30)))
        out = self.caps.output(custom)
        # Same bytes back; the fan is the app's floor for 15 W (level 2).
        self.assertEqual(out.channels, (26, 11, 27, 36, 110))
        self.assertEqual((out.mode_id, out.grade, out.fan_level), (12, 0, 2))
        self.assertEqual(out.power, 15.0)

    def test_identify_prefers_remembered_row(self) -> None:
        moonlight = self.caps.scene_by_key("moonlight")
        # Moonlight levels 2-5 share one row; the fan byte is ignored.
        row = moonlight.row(3).colours
        by_name = dict(zip(self.caps.colours, row))
        wire = tuple(by_name.get(name, 100) for name in self.caps.channels)
        prefer = CATALOG.SceneSetting(moonlight.mode_id, 4)
        self.assertEqual(self.caps.identify(wire, prefer=prefer), prefer)
        self.assertNotEqual(self.caps.identify(wire), prefer)

    def test_custom_power_is_capped(self) -> None:
        setting = self.caps.custom_from_rgbw((255, 255, 255, 255), 255)
        out = self.caps.output(setting)
        self.assertLessEqual(out.power, self.caps.power_max)
        self.assertGreater(out.power, self.caps.power_max - 3)
        self.assertEqual(len(set(setting.sliders)), 1)  # colour kept

    def test_lowest_brightness_keeps_colour_on(self) -> None:
        for rgbw in ((255, 255, 255, 255), (255, 0, 0, 0), (255, 200, 100, 50)):
            for brightness in (1, 2, 3):
                setting = self.caps.custom_from_rgbw(rgbw, brightness)
                self.assertTrue(any(setting.sliders), (rgbw, brightness))

    def test_custom_fan_follows_app_floor(self) -> None:
        for sliders in ((0, 0, 0, 5), (20, 10, 20, 30), (60, 51, 45, 39)):
            out = self.caps.output(CATALOG.CustomSetting(sliders))
            expected = self.caps.min_fan_level(out.power)
            self.assertGreaterEqual(out.fan_level, expected, sliders)

    def test_brightness_round_trips(self) -> None:
        for scene in self.caps.scenes:
            for brightness in range(1, 256):
                position = scene.position_for_brightness(brightness)
                self.assertEqual(scene.brightness(position), brightness, scene.key)
            for row in scene.levels:
                position = scene.position_of_level(row.level)
                self.assertEqual(scene.point(position).colours, row.colours)
        custom = CATALOG.CustomSetting((20, 10, 20, 30))
        back = self.caps.custom_from_rgbw(self.caps.rgbw(custom), self.caps.brightness(custom))
        self.assertEqual(back, custom)

    def test_percent_steps_send_the_app_rows(self) -> None:
        for scene in self.caps.scenes:
            levels = len(scene.levels)
            for index, row in enumerate(scene.levels, start=1):
                # Home Assistant: brightness = round(percent * 255 / 100).
                percent = index * 100 / levels
                brightness = round(percent * 255 / 100)
                setting = CATALOG.SceneSetting(
                    scene.mode_id, scene.position_for_brightness(brightness)
                )
                out = self.caps.output(setting)
                self.assertEqual(setting.position, float(index), (scene.key, index))
                self.assertEqual(out.grade, row.level)
                self.assertEqual(out.fan_level, row.fan_level)
                self.assertEqual(self.caps._colours_of(out.channels), row.colours)

    def test_scene_interpolates_between_levels(self) -> None:
        stream = self.caps.scene_by_key("stream")
        l9, l10 = stream.levels[8], stream.levels[9]
        mid = self.caps.output(CATALOG.SceneSetting(stream.mode_id, 9.5))
        colours = mid.channels[:4]  # R W G B (fan last)
        for value, low, high in zip(colours, l9.colours, l10.colours):
            self.assertTrue(min(low, high) <= value <= max(low, high))
        self.assertEqual(mid.power, round((l9.power + l10.power) / 2, 1))
        self.assertEqual(mid.fan_level, l10.fan_level)  # the brighter row's fan
        self.assertEqual(mid.grade, l10.level)

    def test_scene_dims_below_first_level(self) -> None:
        stream = self.caps.scene_by_key("stream")
        first = stream.levels[0].colours
        previous = None
        for position in (0.01, 0.2, 0.5, 0.8, 1.0):
            colours = self.caps.output(CATALOG.SceneSetting(stream.mode_id, position)).channels[:4]
            self.assertTrue(any(colours), position)
            self.assertTrue(all(v <= f for v, f in zip(colours, first)), position)
            if previous is not None:
                self.assertGreaterEqual(sum(colours), sum(previous))
            previous = colours
        self.assertEqual(stream.brightness(0.01), 1)

    def test_identify_interpolated_positions(self) -> None:
        for scene in self.caps.scenes:
            steps = int(scene.top * 10)
            for step in range(1, steps + 1):
                setting = CATALOG.SceneSetting(scene.mode_id, step / 10)
                channels = self.caps.output(setting).channels
                # Without a hint: some scene position with the same output.
                found = self.caps.identify(channels)
                self.assertIsInstance(found, CATALOG.SceneSetting, (scene.key, step))
                self.assertEqual(
                    self.caps.output(found).channels[:4], channels[:4], (scene.key, step)
                )
                # With the last sent setting as a hint: exactly that.
                self.assertEqual(self.caps.identify(channels, prefer=setting), setting)

    def test_fan_level_from_pwm(self) -> None:
        caps = self.caps
        self.assertEqual(caps.fan_level_for_pwm(0), 0)
        self.assertEqual(caps.fan_level_for_pwm(100), 1)
        self.assertEqual(caps.fan_level_for_pwm(130), 4)
        self.assertEqual(caps.fan_level_for_pwm(230), 10)
        self.assertEqual(caps.fan_pwm_of((17, 5, 5, 3, 100)), 100)


class LightClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_while_waiting_leaves_no_unhandled_future(self) -> None:
        import asyncio
        import gc

        client_module = sys.modules[f"{BASE.__name__.rsplit('.', 1)[0]}.light_client"]
        conn = client_module.LightConnection("fake", "light")
        unhandled: list[dict] = []
        asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))

        class FakeClient:
            is_connected = True

            async def write_gatt_char(self, *_args, **_kwargs):
                conn._fail_pending("disconnected")  # the link drops mid-command

        conn._client = FakeClient()
        with self.assertRaises(CONNECTION.NetleaNotConnected):
            await conn.async_control(
                lamp_on=True, channels=(1, 1, 1, 1, 100), mode_id=0, grade=1
            )
        gc.collect()
        await asyncio.sleep(0)
        self.assertEqual(unhandled, [])


class LightStateTests(unittest.TestCase):
    def test_control_status(self) -> None:
        def control(lamp_mode, pattern):
            return PROTOCOL.LightState(1, True, lamp_mode, pattern, (0,) * 5).control

        self.assertEqual(control(1, 2), "manual")
        self.assertEqual(control(0, 1), "manual")
        self.assertEqual(control(0, 5), "manual")
        self.assertEqual(control(0, 2), "schedule")
        self.assertEqual(control(0, 3), "temporary")
        self.assertEqual(control(0, 6), "temporary")

    def test_ota_version(self) -> None:
        # The values read from the SG-2500 pump and SG-600 light (app shows 18, 75).
        self.assertEqual(PROTOCOL.parse_ota_version(bytes.fromhex("aa8112000000")), "18")
        self.assertEqual(PROTOCOL.parse_ota_version(bytes.fromhex("aa814b000000")), "75")
        self.assertIsNone(PROTOCOL.parse_ota_version(bytes.fromhex("aa82")))
        self.assertIsNone(PROTOCOL.parse_ota_version(b""))


def _entry() -> SimpleNamespace:
    return SimpleNamespace(
        title="Tank light",
        entry_id="entry-light",
        data={
            "address": "E8:06:90:BE:9B:9A",
            "name": "Tank light",
            "model": "SG-600-YDw11",
            "sys_config_id": 235,
            "device_type": 1,
            "token": TOKEN,
        },
        reauth_started=0,
    )


class FakeLightConnection:
    def __init__(self, state) -> None:
        self.is_connected = True
        self.state = state
        self.state_received_at = None
        self.writes: list[dict] = []
        self.refuse = False

    async def async_control(self, *, lamp_on, channels, mode_id, grade) -> None:
        if self.refuse:
            raise CONNECTION.NetleaTokenRejected("not owner")
        self.writes.append(
            {"lamp_on": lamp_on, "channels": channels, "mode_id": mode_id, "grade": grade}
        )
        self.state = PROTOCOL.LightState(
            state_type=1,
            lamp_on=lamp_on,
            lamp_mode=1,
            pattern=1,
            channels=channels if lamp_on else (0, 0, 0, 0, 0),
        )

    async def async_query_state(self):
        return self.state

    async def async_disconnect(self) -> None:
        self.is_connected = False


def _state(channels, on=True):
    return PROTOCOL.LightState(
        state_type=1, lamp_on=on, lamp_mode=1, pattern=1, channels=channels
    )


class LightCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        entry = _entry()

        def start_reauth(_hass):
            entry.reauth_started += 1

        entry.async_start_reauth = start_reauth
        self.entry = entry
        self.coordinator = LIGHT.NetleaLightCoordinator(object(), entry)

    def _attach(self, state) -> FakeLightConnection:
        conn = FakeLightConnection(state)
        self.coordinator._conn = conn
        self.coordinator._handle_push(conn, "state")
        return conn

    async def test_snapshot_identifies_scene(self) -> None:
        self._attach(_state((17, 5, 5, 3, 100)))
        self.assertEqual(self.coordinator.setting, CATALOG.SceneSetting(2, 1.0))
        self.assertEqual(self.coordinator.last_on, CATALOG.SceneSetting(2, 1.0))
        self.assertEqual(self.coordinator.estimated_power, 3.0)
        self.assertEqual(self.coordinator.fan_level, 1)
        self.assertEqual(self.coordinator.control, "manual")
        self.assertEqual(
            self.coordinator.channels, {"R": 17, "W": 5, "G": 5, "B": 3, "F": 100}
        )

    async def test_brightness_keeps_scene(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        await self.coordinator.async_turn_on(brightness=255)
        self.assertEqual(conn.writes[-1]["mode_id"], 2)
        self.assertEqual(conn.writes[-1]["grade"], 20)
        self.assertEqual(self.coordinator.setting, CATALOG.SceneSetting(2, 20.0))

    async def test_brightness_between_levels(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        await self.coordinator.async_turn_on(brightness=134)  # between levels 10 and 11
        write = conn.writes[-1]
        self.assertEqual(write["mode_id"], 2)
        self.assertEqual(self.coordinator.setting.mode_id, 2)
        self.assertAlmostEqual(self.coordinator.setting.position, 134 / 255 * 20)
        await self.coordinator.async_turn_on(brightness=128)  # 50 % = level 10
        self.assertEqual(self.coordinator.setting.position, 10.0)
        self.assertEqual(conn.writes[-1]["grade"], 10)

    async def test_effect_keeps_level(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        await self.coordinator.async_turn_on(effect="paludarium")
        self.assertEqual(conn.writes[-1]["channels"], (7, 4, 8, 5, 100))
        self.assertEqual((conn.writes[-1]["mode_id"], conn.writes[-1]["grade"]), (1, 1))

    async def test_off_then_on_restores(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        await self.coordinator.async_turn_off()
        self.assertEqual(
            conn.writes[-1],
            {"lamp_on": False, "channels": (17, 5, 5, 3, 100), "mode_id": 2, "grade": 1},
        )
        self.assertFalse(self.coordinator.is_on)
        self.assertEqual(self.coordinator.estimated_power, 0.0)
        await self.coordinator.async_turn_on()
        self.assertEqual(conn.writes[-1]["lamp_on"], True)
        self.assertEqual(conn.writes[-1]["channels"], (17, 5, 5, 3, 100))

    async def test_colour_switches_to_custom(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        await self.coordinator.async_turn_on(rgbw=(255, 0, 0, 0), brightness=128)
        write = conn.writes[-1]
        self.assertEqual((write["mode_id"], write["grade"]), (12, 0))
        self.assertGreater(write["channels"][0], 0)
        self.assertEqual(write["channels"][1:4], (0, 0, 0))
        self.assertIsInstance(self.coordinator.setting, CATALOG.CustomSetting)

    async def test_colour_from_scene_keeps_brightness(self) -> None:
        # Stream level 10 is brightness 128; a colour without one keeps it.
        self._attach(_state((39, 31, 36, 52, 130)))
        await self.coordinator.async_turn_on(rgbw=(255, 255, 255, 255))
        caps = self.coordinator.capabilities
        self.assertIsInstance(self.coordinator.setting, CATALOG.CustomSetting)
        self.assertAlmostEqual(caps.brightness(self.coordinator.setting), 128, delta=2)

    async def test_effect_colour_keeps_the_light(self) -> None:
        # South America level 10 (50 %), then its own colour.
        self._attach(_state((101, 53, 34, 6, 130)))
        caps = self.coordinator.capabilities
        await self.coordinator.async_turn_on(rgbw=caps.rgbw(caps.as_custom(self.coordinator.setting)))
        colour = caps.output(self.coordinator.setting).channels[:4]
        for got, was in zip(colour, (101, 53, 34, 6)):
            self.assertAlmostEqual(got, was, delta=max(1, was * 0.1))
        await self.coordinator.async_turn_on(effect="south_america")
        self.assertEqual(caps.output(self.coordinator.setting).channels[:4], (101, 53, 34, 6))

    async def test_single_colour_stops_at_its_maximum(self) -> None:
        self._attach(_state((39, 31, 36, 52, 130)))
        await self.coordinator.async_turn_on(rgbw=(0, 255, 0, 0), brightness=255)
        caps = self.coordinator.capabilities
        self.assertEqual(caps.output(self.coordinator.setting).channels[2], 177)  # green full
        self.assertLess(caps.brightness(self.coordinator.setting), 100)

    async def test_effect_from_colour_keeps_brightness(self) -> None:
        self._attach(_state((39, 31, 36, 52, 130)))
        await self.coordinator.async_turn_on(rgbw=(0, 255, 0, 0), brightness=64)
        caps = self.coordinator.capabilities
        colour = caps.brightness(self.coordinator.setting)
        await self.coordinator.async_turn_on(effect="high_cri")
        self.assertEqual(self.coordinator.setting.mode_id, 5)
        self.assertEqual(caps.brightness(self.coordinator.setting), colour)

    async def test_unknown_effect_is_rejected(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        with self.assertRaises(BASE.HomeAssistantError):
            await self.coordinator.async_turn_on(effect="Disco")
        self.assertEqual(conn.writes, [])

    async def test_not_owner_starts_reauth(self) -> None:
        conn = self._attach(_state((17, 5, 5, 3, 100)))
        conn.refuse = True
        with self.assertRaises(BASE.HomeAssistantError) as ctx:
            await self.coordinator.async_turn_on(brightness=10)
        self.assertEqual(ctx.exception.translation_key, "not_owner")
        self.assertEqual(self.entry.reauth_started, 1)


if __name__ == "__main__":
    unittest.main()
