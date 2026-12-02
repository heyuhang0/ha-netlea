#!/usr/bin/env python3
"""Build the pump-only model catalog from the Netlea app's BasePairData.json.

The integration bundles only pump models and their configs. This keeps the
catalog small while preserving the app's name -> sysConfigId -> config logic.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

PUMP_PRODUCT_ID = 2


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
        default=Path("custom_components/netlea_pump/pump_catalog.json"),
    )
    args = parser.parse_args()

    raw = json.loads(args.source.read_text(encoding="utf-8"))
    data = raw["data"]

    models: list[dict[str, Any]] = []
    sys_config_ids: set[int] = set()
    for model in data["equSysVos"]:
        if _product_id(model) != PUMP_PRODUCT_ID:
            continue
        if str(model.get("wifiFlag")) != "1":
            # The link handshake is the WiFi-flag variant. Models without it
            # are not supported by this integration.
            continue
        models.append(_compact_model(model))
        sys_config_ids.add(int(model["sysConfigId"]))

    configs = {
        str(sys_config_id): data["mapCongfig"][str(sys_config_id)]
        for sys_config_id in sorted(sys_config_ids)
        if str(sys_config_id) in data["mapCongfig"]
    }

    catalog = {
        "source": "Netlea Smart 2.0.2 BasePairData.json",
        "product_id": PUMP_PRODUCT_ID,
        "models": models,
        "configs": configs,
    }
    args.output.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    print(
        f"wrote {args.output}: {len(models)} models, "
        f"{len(configs)} configs, {args.output.stat().st_size} bytes"
    )


if __name__ == "__main__":
    main()
