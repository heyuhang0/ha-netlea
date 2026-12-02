"""Number platform: flow level and wave period level."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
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
    entities: list[NumberEntity] = []
    if coordinator.capabilities.flow is not None:
        entities.append(NetleaPumpFlowLevelNumber(coordinator))
    if coordinator.capabilities.wave is not None:
        entities.append(NetleaPumpWavePeriodLevelNumber(coordinator))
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


