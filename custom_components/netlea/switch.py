"""Switch platform: pump power and configuration switches."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .pump_coordinator import NetleaPumpCoordinator
from .entity import NetleaEntity


@dataclass(frozen=True)
class SettingSwitchDescription:
    key: str
    field: str


SETTING_SWITCHES = (
    SettingSwitchDescription("screen_sleep", "dormancy"),
    SettingSwitchDescription("button_lock", "key_light_enable"),
    SettingSwitchDescription("buzzer", "buzzing_enable"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaPumpCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = [NetleaPumpPowerSwitch(coordinator)]
    entities.extend(
        NetleaPumpSettingSwitch(coordinator, description)
        for description in SETTING_SWITCHES
    )
    async_add_entities(entities)


class NetleaPumpPowerSwitch(NetleaEntity, SwitchEntity):
    """Pump on/off (`isSwitch`); the main entity uses the device name."""

    _attr_name = None
    _attr_translation_key = "power"

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "power")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.state.is_on

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_turn_on()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_turn_off()


class NetleaPumpSettingSwitch(NetleaEntity, SwitchEntity):
    """A 0/1 field in the cmd 34 settings block."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: NetleaPumpCoordinator,
        description: SettingSwitchDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self._field = description.field
        self._attr_translation_key = description.key

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.settings is not None

    @property
    def is_on(self) -> bool:
        settings = self.coordinator.data.settings
        return bool(settings and getattr(settings, self._field))

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_update_settings(**{self._field: 1})

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_update_settings(**{self._field: 0})
