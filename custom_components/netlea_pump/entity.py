"""Shared entity base for the Netlea pump integration."""

from __future__ import annotations

from homeassistant.const import CONNECTION_BLUETOOTH
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import NetleaPumpCoordinator


class NetleaPumpEntity(CoordinatorEntity[NetleaPumpCoordinator]):
    """Base entity; one HA device per pump."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: NetleaPumpCoordinator, unique_key: str
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry_id}_{unique_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer=MANUFACTURER,
            model=coordinator.model.name,
        )
