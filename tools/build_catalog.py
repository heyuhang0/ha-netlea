#!/usr/bin/env python3
"""Build the model catalog from the Netlea app's BasePairData.json.

The integration bundles only the WiFi-flag pumps and lights and their configs.
This keeps the catalog small while preserving the app's
name -> sysConfigId -> config logic. Light configs are reduced to the parts the
integration uses (scene tables, custom channel tables, fan table).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

LIGHT_PRODUCT_ID = 1
PUMP_PRODUCT_ID = 2
PRODUCT_IDS = (LIGHT_PRODUCT_ID, PUMP_PRODUCT_ID)

COLOUR_CHANNELS = ("R", "W", "G", "B")
FAN_CHANNEL = "F"


def _int(value: Any) -> int:
    return int(float(value))


def _product_id(model: dict[str, Any]) -> int | None:
    value = model.get("equipmentProductId")
    if value is None:
        value = (model.get("equipmentType") or {}).get("equipmentProductId")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _compact_model(model: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": model["name"],
        "short_name": model.get("shortName") or model["name"],
        "sys_config_id": model["sysConfigId"],
        "product_id": _product_id(model),
        "equipment_type_id": model.get("equipmentTypeId"),
        "wifi_flag": model.get("wifiFlag"),
        "wifi_allow": model.get("wifiAllow"),
    }


def _compact_light_config(config: dict[str, Any]) -> dict[str, Any]:
    """Reduce a light config to the tables the integration uses.

    - channels: the wire order of the control/state channel bytes
      (``custom1_text``..), e.g. ``["R", "W", "G", "B", "F"]``.
    - scenes: ``[group, name, rows]`` in app order (modeId = index); each row is
      ``[level, fan_level, power_w, <colour values in channel order>]``.
    - custom: per colour, ``[slider, wire_value, power_w]`` rows (the app's
      ``cSpectrums`` number/proportion/value); only present for colours the
      app lets you set.
    - fans: ``[level, pwm, power_w]`` rows (``fansConfig.fansList``).
    """
    custom_config = (config.get("mcustomConfig") or [{}])[0]
    custom = custom_config.get("custom") or {}
    channels = [
        custom[f"custom{i}_text"]
        for i in range(1, 7)
        if custom.get(f"custom{i}_text")
    ]
    colours = [name for name in channels if name != FAN_CHANNEL]
    scenes = []
    for group in config.get("zhudengConfig") or []:
        for tab in group.get("tabList") or []:
            rows = [
                [_int(row["number"]), _int(row.get("F", 0)), _int(row.get("P", 0))]
                + [_int(row.get(name, 0)) for name in colours]
                for row in tab.get("spectrums") or []
            ]
            scenes.append([group.get("name"), tab.get("tabName"), rows])
    tables = {}
    for spectrum in (custom_config.get("cSpectrums") or {}).values():
        name = spectrum.get("name")
        if name in colours:
            tables[name] = [
                [_int(link["number"]), _int(link["proportion"]), _int(link["value"])]
                for link in spectrum.get("links") or []
            ]
    fans = []
    for fan_config in (config.get("fansConfig") or [])[:1]:
        fans = [
            [_int(row["number"]), _int(row["pwm"]), _int(row.get("p", 0))]
            for row in fan_config.get("fansList") or []
        ]
    return {
        "light": {
            "channels": channels,
            "power_max": custom.get("customPowMax"),
            "default_level": custom.get("lightDefaultSlider1"),
            "scenes": scenes,
            "custom": tables,
            "fans": fans,
        }
    }


def _dump(catalog: dict[str, Any]) -> str:
    """JSON with one model / config per line (small, diff-friendly)."""

    def one(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    models = ",\n  ".join(one(model) for model in catalog["models"])
    configs = ",\n  ".join(
        f"{one(key)}:{one(value)}" for key, value in catalog["configs"].items()
    )
    return (
        f'{{"source":{one(catalog["source"])},\n'
        f' "models":[\n  {models}\n ],\n'
        f' "configs":{{\n  {configs}\n }}\n}}\n'
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Path to the app's BasePairData.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("custom_components/netlea/catalog.json"),
    )
    args = parser.parse_args()

    raw = json.loads(args.source.read_text(encoding="utf-8"))
    data = raw["data"]

    models: list[dict[str, Any]] = []
    product_of: dict[int, int] = {}
    for model in data["equSysVos"]:
        product_id = _product_id(model)
        if product_id not in PRODUCT_IDS:
            continue
        if str(model.get("wifiFlag")) != "1":
            # The link handshake is the WiFi-flag variant. Models without it
            # are not supported by this integration.
            continue
        models.append(_compact_model(model))
        product_of[int(model["sysConfigId"])] = product_id

    configs: dict[str, Any] = {}
    for sys_config_id in sorted(product_of):
        config = data["mapCongfig"].get(str(sys_config_id))
        if config is None:
            continue
        if product_of[sys_config_id] == LIGHT_PRODUCT_ID:
            config = _compact_light_config(config)
        configs[str(sys_config_id)] = config

    catalog = {
        "source": "Netlea Smart BasePairData.json",
        "models": models,
        "configs": configs,
    }
    args.output.write_text(_dump(catalog), encoding="utf-8")
    counts = {
        pid: sum(1 for m in models if m["product_id"] == pid) for pid in PRODUCT_IDS
    }
    print(
        f"wrote {args.output}: {counts[PUMP_PRODUCT_ID]} pumps, "
        f"{counts[LIGHT_PRODUCT_ID]} lights, {len(configs)} configs, "
        f"{args.output.stat().st_size} bytes"
    )


if __name__ == "__main__":
    main()
