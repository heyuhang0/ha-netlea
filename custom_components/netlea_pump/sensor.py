"""Sensors: feed end time, estimated power, wave period, error code."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfPower, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import NetleaPumpCoordinator
from .entity import NetleaPumpEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaPumpCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        NetleaPumpFeedEndTimeSensor(coordinator),
        NetleaPumpErrorCodeSensor(coordinator),
    ]
    if (
        coordinator.capabilities.flow is not None
        or coordinator.capabilities.wave is not None
    ):
        entities.append(NetleaPumpEstimatedPowerSensor(coordinator))
    if coordinator.capabilities.wave_period_spec is not None:
        entities.append(NetleaPumpWavePeriodSensor(coordinator))
    async_add_entities(entities)


class NetleaPumpFeedEndTimeSensor(NetleaPumpEntity, SensorEntity):
    """End of the active feed pause; unknown when not feeding."""

    _attr_translation_key = "feed_end_time"
    _attr_icon = "mdi:fish"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "feed_end_time")

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.feed_end_time


class NetleaPumpEstimatedPowerSensor(NetleaPumpEntity, SensorEntity):
    """App-style estimated power: Flow/Wave table, otherwise 0 W."""

    _attr_translation_key = "estimated_power"
    _attr_icon = "mdi:flash"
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


class NetleaPumpWavePeriodSensor(NetleaPumpEntity, SensorEntity):
    """Full-cycle wave period derived from the raw wave level."""

    _attr_translation_key = "wave_period"
    _attr_icon = "mdi:sine-wave"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "wave_period")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.wave_period_seconds


class NetleaPumpErrorCodeSensor(NetleaPumpEntity, SensorEntity):
    """Raw errorCode; 0 means normal."""

    _attr_translation_key = "error_code"
    _attr_icon = "mdi:alert-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "error_code")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.state.error_code

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {"description": self.coordinator.data.state.error_text}
