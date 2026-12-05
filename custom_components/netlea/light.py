"""Light platform: a Netlea light's main light."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGBW_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from .catalog import CustomSetting, LightSetting, SceneSetting
from .const import DOMAIN
from .entity import NetleaEntity
from .light_coordinator import NetleaLightCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaLightCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([NetleaLight(coordinator)])


class NetleaLight(NetleaEntity, LightEntity, RestoreEntity):
    """Scenes are effects (brightness = scene level); a colour is custom mode.

    The fan is not exposed: it follows the app's rule (the scene table, or
    the minimum the app enforces for a custom colour's power).
    """

    _attr_name = None
    _attr_translation_key = "light"
    _attr_supported_features = LightEntityFeature.EFFECT

    coordinator: NetleaLightCoordinator

    def __init__(self, coordinator: NetleaLightCoordinator) -> None:
        super().__init__(coordinator, "light")
        caps = coordinator.capabilities
        self._color_mode = ColorMode.RGBW if caps.supports_custom else ColorMode.BRIGHTNESS
        self._attr_supported_color_modes = {self._color_mode}
        self._attr_color_mode = self._color_mode
        self._attr_effect_list = list(caps.effect_keys)

    # -- remembered setting ---------------------------------------------------

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        return RestoredExtraData(_encode(self.coordinator.last_on))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator.last_on is not None:
            return
        extra = await self.async_get_last_extra_data()
        if extra is not None:
            self.coordinator.last_on = _decode(self.coordinator, extra.as_dict())

    # -- state ----------------------------------------------------------------

    @property
    def is_on(self) -> bool:
        return self.coordinator.is_on

    @property
    def _setting(self) -> LightSetting | None:
        return self.coordinator.setting if self.coordinator.is_on else None

    @property
    def brightness(self) -> int | None:
        setting = self._setting
        return self.coordinator.capabilities.brightness(setting) if setting else None

    @property
    def effect(self) -> str | None:
        setting = self._setting
        if isinstance(setting, SceneSetting):
            scene = self.coordinator.capabilities.scene(setting.mode_id)
            return scene.key if scene is not None else None
        return None

    @property
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        setting = self._setting
        if setting is None or self._color_mode != ColorMode.RGBW:
            return None
        caps = self.coordinator.capabilities
        custom = caps.as_custom(setting)
        return caps.rgbw(custom) if custom is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The raw channel bytes the light reports, e.g. R, W, G, B, F."""
        channels = self.coordinator.channels
        return {"channels": channels} if channels is not None else None

    # -- commands -------------------------------------------------------------

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_on(
            effect=kwargs.get(ATTR_EFFECT),
            brightness=kwargs.get(ATTR_BRIGHTNESS),
            rgbw=kwargs.get(ATTR_RGBW_COLOR),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_off()


def _encode(setting: LightSetting | None) -> dict[str, Any]:
    if isinstance(setting, SceneSetting):
        return {"scene": [setting.mode_id, setting.position]}
    if isinstance(setting, CustomSetting):
        return {"custom": list(setting.sliders)}
    return {}


def _decode(coordinator: NetleaLightCoordinator, data: dict[str, Any]) -> LightSetting | None:
    caps = coordinator.capabilities
    try:
        if "scene" in data:
            mode_id, position = int(data["scene"][0]), float(data["scene"][1])
            scene = caps.scene(mode_id)
            return SceneSetting(mode_id, scene.clamp(position)) if scene else None
        if "custom" in data and caps.supports_custom:
            sliders = tuple(int(v) for v in data["custom"])
            if len(sliders) == len(caps.colours) and any(sliders):
                return CustomSetting(caps.fit_custom(sliders))
    except (TypeError, ValueError):
        return None
    return None
