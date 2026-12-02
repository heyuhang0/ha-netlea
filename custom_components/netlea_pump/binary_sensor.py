"""Binary sensor platform: pump problem state."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import NetleaPumpCoordinator
from .entity import NetleaPumpEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaPumpCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([NetleaPumpProblemBinarySensor(coordinator)])


class NetleaPumpProblemBinarySensor(NetleaPumpEntity, BinarySensorEntity):
    """On while the pump reports a non-zero errorCode."""

    _attr_translation_key = "problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "problem")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.state.error_code != 0

    @property
    def extra_state_attributes(self) -> dict[str, int | str]:
        state = self.coordinator.data.state
        return {"error_code": state.error_code, "description": state.error_text}
