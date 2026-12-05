"""Diagnostics download: entry, model, capabilities summary and raw state."""

from __future__ import annotations

import dataclasses
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .catalog import LightCapabilities
from .const import CONF_TOKEN, DOMAIN
from .coordinator import NetleaCoordinator
from .light_coordinator import NetleaLightCoordinator

TO_REDACT = {CONF_TOKEN}


def _plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {k: _plain(v) for k, v in dataclasses.asdict(value).items()}
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: NetleaCoordinator = hass.data[DOMAIN][entry.entry_id]
    caps = coordinator.capabilities
    result: dict[str, Any] = {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "model": _plain(coordinator.model),
        "firmware_version": coordinator.firmware_version,
        "connected": coordinator._conn is not None and coordinator._conn.is_connected,
        "last_update_success": coordinator.last_update_success,
        "data": _plain(coordinator.data),
    }
    if isinstance(caps, LightCapabilities):
        result["capabilities"] = {
            "channels": caps.channels,
            "scenes": {s.key: len(s.levels) for s in caps.scenes},
            "custom": caps.supports_custom,
            "power_max": caps.power_max,
            "fans": caps.fans,
        }
    else:
        result["capabilities"] = {
            "modes": caps.mode_keys,
            "flow": _plain(caps.flow),
            "wave": _plain(caps.wave),
            "feed_minutes": _plain(caps.feed_minutes),
        }
    if isinstance(coordinator, NetleaLightCoordinator):
        result["last_on"] = _plain(coordinator.last_on)
        result["setting"] = _plain(coordinator.setting)
    return result
