"""Offline tests for the generated pump catalog and capability logic."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "netlea_catalog_test"


def _load_package() -> tuple[object, object]:
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT / "custom_components" / "netlea_pump")]
    sys.modules[PACKAGE] = package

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
    catalog = load("catalog", "catalog.py")
    return protocol, catalog


PROTOCOL, CATALOG = _load_package()


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = CATALOG.get_catalog()
        self.model = self.catalog.detect_model("SG-2500-SP1w21")
        assert self.model is not None
        self.capabilities = self.catalog.capabilities(self.model)
        assert self.capabilities is not None

    def test_catalog_is_pump_only(self) -> None:
        self.assertEqual(len(self.catalog.models), 25)
        self.assertEqual(len(self.catalog.configs), 19)
        self.assertTrue(all(model.product_id == 2 for model in self.catalog.models))
        self.assertTrue(all(model.wifi_flag == "1" for model in self.catalog.models))

    def test_detection_uses_app_substring_order(self) -> None:
        self.assertEqual(self.model.sys_config_id, 138)
        self.assertEqual(self.catalog.model_by_name("SG-2500-SP1w21"), self.model)
        self.assertIsNone(self.catalog.detect_model("Not a pump"))
        self.assertIsNone(self.catalog.detect_model(None))
        self.assertIsNotNone(self.catalog.detect_model("prefix SG-2500-SP1w21 suffix"))

    def test_sg2500_capabilities(self) -> None:
        self.assertEqual(self.capabilities.flow.min_index, 1)
        self.assertEqual(self.capabilities.flow.max_index, 30)
        self.assertEqual(self.capabilities.flow.power[1], 5.0)
        self.assertEqual(self.capabilities.flow.power[30], 22.0)
        self.assertEqual(self.capabilities.wave_patterns, (1,))
        self.assertEqual(
            self.capabilities.mode_keys, ("flow", "wave", "feed", "pause")
        )
        self.assertEqual(
            tuple(sorted(set(self.capabilities.feed_minutes.values()))),
            (5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60),
        )

    def test_wave_period_mapping(self) -> None:
        self.assertTrue(self.capabilities.supports_wave_period)
        nl_model = self.catalog.detect_model("NL-C2500s-S1w21")
        self.assertIsNotNone(nl_model)
        nl_capabilities = self.catalog.capabilities(nl_model)
        assert nl_capabilities is not None
        self.assertFalse(nl_capabilities.supports_wave_period)
        self.assertIsNone(nl_capabilities.wave_period_seconds(1))

        self.assertAlmostEqual(self.capabilities.wave_period_seconds(1), 1.2)
        self.assertAlmostEqual(self.capabilities.wave_period_seconds(15), 6.4137931)
        self.assertAlmostEqual(self.capabilities.wave_period_seconds(30), 12.0)
        self.assertIsNone(self.capabilities.wave_period_seconds(31))

        supported = 0
        for model in self.catalog.models:
            capabilities = self.catalog.capabilities(model)
            self.assertIsNotNone(capabilities)
            assert capabilities is not None and capabilities.wave is not None
            if not capabilities.supports_wave_period:
                self.assertIsNone(
                    capabilities.wave_period_seconds(capabilities.wave.min_index)
                )
                continue
            supported += 1
            self.assertAlmostEqual(
                capabilities.wave_period_seconds(capabilities.wave.min_index),
                1.2,
            )
            self.assertAlmostEqual(
                capabilities.wave_period_seconds(capabilities.wave.max_index),
                12.0,
            )
        self.assertGreater(supported, 0)

    def test_power_mode_policy(self) -> None:
        state = PROTOCOL.PumpState(
            is_on=True, work_mode=PROTOCOL.WORK_MODE_CONSTANT, grade=10
        )
        self.assertEqual(self.capabilities.estimated_power(state), 10.3)
        state.work_mode = PROTOCOL.WORK_MODE_WAVE
        self.assertEqual(self.capabilities.estimated_power(state), 10.3)
        state.work_mode = PROTOCOL.WORK_MODE_FEED
        self.assertEqual(self.capabilities.estimated_power(state), 0.0)
        state.work_mode = PROTOCOL.WORK_MODE_PAUSE
        self.assertEqual(self.capabilities.estimated_power(state), 0.0)
        state.is_on = False
        self.assertEqual(self.capabilities.estimated_power(state), 0.0)

    def test_every_pump_model_has_capabilities(self) -> None:
        for model in self.catalog.models:
            capabilities = self.catalog.capabilities(model)
            self.assertIsNotNone(capabilities, model.name)
            self.assertIsNotNone(capabilities.flow, model.name)
            self.assertIsNotNone(capabilities.wave, model.name)


if __name__ == "__main__":
    unittest.main()
