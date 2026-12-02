"""Number platform: flow level, wave period level, and feed duration."""

from __future__ import annotations

import math

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import NetleaPumpCoordinator
from .entity import NetleaPumpEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaPumpCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = []
    if coordinator.capabilities.flow is not None:
        entities.append(NetleaPumpFlowLevelNumber(coordinator))
    if coordinator.capabilities.wave is not None:
        entities.append(NetleaPumpWavePeriodLevelNumber(coordinator))
    entities.append(NetleaPumpFeedDurationNumber(coordinator))
    async_add_entities(entities)


class NetleaPumpFlowLevelNumber(NetleaPumpEntity, NumberEntity):
    """Shared `grade` field: Flow level and Wave peak flow."""

    _attr_translation_key = "flow_level"
    _attr_icon = "mdi:speedometer"
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "flow_level")
        spec = coordinator.capabilities.flow
        assert spec is not None
        self._spec = spec
        self._attr_native_min_value = spec.min_index
        self._attr_native_max_value = spec.max_index

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.data.state.grade
        return value if value in self._spec.indices else None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_flow_level(int(value))


class NetleaPumpWavePeriodLevelNumber(NetleaPumpEntity, NumberEntity):
    """Raw `waveLevel`; the app calls this Wave duration."""

    _attr_translation_key = "wave_period_level"
    _attr_icon = "mdi:waves-arrow-up"
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "wave_period_level")
        spec = coordinator.capabilities.wave
        assert spec is not None
        self._spec = spec
        self._attr_native_min_value = spec.min_index
        self._attr_native_max_value = spec.max_index

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.data.state.wave_level
        return value if value in self._spec.indices else None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_wave_level(int(value))


class NetleaPumpFeedDurationNumber(NetleaPumpEntity, NumberEntity):
    """Feed pause duration in minutes; does not start a feed."""

    _attr_translation_key = "feed_duration"
    _attr_icon = "mdi:fish"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "feed_duration")
        values = coordinator.capabilities.feed_minutes_values
        self._attr_native_min_value = min(values)
        self._attr_native_max_value = max(values)
        self._attr_native_step = _step(values)

    @property
    def native_value(self) -> float | None:
        level = self.coordinator.data.state.feeding_level
        return self.coordinator.capabilities.feed_minutes_for_level(level)

    async def async_set_native_value(self, value: float) -> None:
        level = self.coordinator.capabilities.feed_level_for_minutes(int(value))
        await self.coordinator.async_set_feed_duration(level)


def _step(values: tuple[int, ...]) -> int:
    if len(values) < 2:
        return 1
    step = 0
    for previous, current in zip(values, values[1:]):
        step = math.gcd(step, current - previous)
    return step or 1
