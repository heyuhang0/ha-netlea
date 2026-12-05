"""Netlea pumps and lights over Bluetooth."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .catalog import get_catalog
from .const import DOMAIN, LIGHT_PLATFORMS, PUMP_PLATFORMS
from .coordinator import NetleaCoordinator, resolve_model
from .light_coordinator import NetleaLightCoordinator
from .pump_coordinator import NetleaPumpCoordinator


def _platforms(coordinator: NetleaCoordinator) -> list[str]:
    if isinstance(coordinator, NetleaLightCoordinator):
        return LIGHT_PLATFORMS
    return PUMP_PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.async_add_executor_job(get_catalog)
    model = resolve_model(entry)
    if model is None:
        raise ConfigEntryError(f"Model {entry.data.get('model')!r} is not in the catalog")
    coordinator: NetleaCoordinator = (
        NetleaLightCoordinator(hass, entry)
        if model.is_light
        else NetleaPumpCoordinator(hass, entry)
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(coordinator))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator: NetleaCoordinator = hass.data[DOMAIN][entry.entry_id]
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, _platforms(coordinator)
    )
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when entry data (model/capabilities/token) changes."""
    await hass.config_entries.async_reload(entry.entry_id)
