"""Sensors: estimated power; pumps also feed end time and error code."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import NetleaEntity
from .light_coordinator import NetleaLightCoordinator
from .pump_coordinator import NetleaPumpCoordinator

# Raw light channels (as the light reports them) -> sensor translation keys.
CHANNEL_SENSOR_KEYS = {
    "R": "red_channel",
    "W": "white_channel",
    "G": "green_channel",
    "B": "blue_channel",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    if isinstance(coordinator, NetleaLightCoordinator):
        light: list[SensorEntity] = [
            NetleaLightEstimatedPowerSensor(coordinator),
            NetleaLightControlSensor(coordinator),
        ]
        if coordinator.capabilities.has_fan:
            light.append(NetleaLightFanLevelSensor(coordinator))
        light.extend(
            NetleaLightChannelSensor(coordinator, name, key)
            for name, key in CHANNEL_SENSOR_KEYS.items()
            if name in coordinator.capabilities.channels
        )
        async_add_entities(light)
        return
    entities: list[SensorEntity] = [
        NetleaPumpFeedEndTimeSensor(coordinator),
        NetleaPumpErrorCodeSensor(coordinator),
    ]
    if (
        coordinator.capabilities.flow is not None
        or coordinator.capabilities.wave is not None
    ):
        entities.append(NetleaPumpEstimatedPowerSensor(coordinator))
    async_add_entities(entities)


class NetleaPumpFeedEndTimeSensor(NetleaEntity, SensorEntity):
    """End of the active feed pause; unknown when not feeding."""

    _attr_translation_key = "feed_end_time"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "feed_end_time")

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.feed_end_time


class NetleaPumpEstimatedPowerSensor(NetleaEntity, SensorEntity):
    """App-style estimated power: Flow/Wave table, otherwise 0 W."""

    _attr_translation_key = "estimated_power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "estimated_power")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.estimated_power

    @property
    def extra_state_attributes(self) -> dict[str, int | str]:
        state = self.coordinator.data.state
        return {
            "level": state.grade,
            "mode": state.work_mode_name,
        }


class NetleaPumpErrorCodeSensor(NetleaEntity, SensorEntity):
    """Raw errorCode; 0 means normal."""

    _attr_translation_key = "error_code"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "error_code")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.state.error_code

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {"description": self.coordinator.data.state.error_text}


class NetleaLightEstimatedPowerSensor(NetleaEntity, SensorEntity):
    """App-style estimated power: the scene or custom-colour tables; 0 W off."""

    _attr_translation_key = "estimated_power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    coordinator: NetleaLightCoordinator

    def __init__(self, coordinator: NetleaLightCoordinator) -> None:
        super().__init__(coordinator, "estimated_power")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.estimated_power


class NetleaLightFanLevelSensor(NetleaEntity, SensorEntity):
    """The fan level (0-10) the light reports; set automatically, read-only."""

    _attr_translation_key = "fan_level"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT

    coordinator: NetleaLightCoordinator

    def __init__(self, coordinator: NetleaLightCoordinator) -> None:
        super().__init__(coordinator, "fan_level")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.fan_level


class NetleaLightControlSensor(NetleaEntity, SensorEntity):
    """Who drives the light: manual, its own schedule, or a temporary override."""

    _attr_translation_key = "control"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["manual", "schedule", "temporary"]

    coordinator: NetleaLightCoordinator

    def __init__(self, coordinator: NetleaLightCoordinator) -> None:
        super().__init__(coordinator, "control")

    @property
    def native_value(self) -> str | None:
        return self.coordinator.control


class NetleaLightChannelSensor(NetleaEntity, SensorEntity):
    """One raw channel value the light reports (0 while off); for diagnosis."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.MEASUREMENT

    coordinator: NetleaLightCoordinator

    def __init__(self, coordinator: NetleaLightCoordinator, channel: str, key: str) -> None:
        super().__init__(coordinator, key)
        self._channel = channel
        self._attr_translation_key = key

    @property
    def native_value(self) -> int | None:
        channels = self.coordinator.channels
        return channels.get(self._channel) if channels is not None else None
