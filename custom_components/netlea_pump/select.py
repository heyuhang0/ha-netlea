"""Select platform: mode, wave pattern, and configuration choices."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .catalog import MODE_WORK_MODES, WAVE_PATTERN_KEYS, WORK_MODE_KEYS
from .const import DOMAIN
from .coordinator import NetleaPumpCoordinator
from .entity import NetleaPumpEntity

SENSITIVITY_OPTIONS = ("off", "level_1", "level_2", "level_3", "level_4")
PAUSE_OPTIONS = ("off", "1h", "2h", "3h", "4h", "5h", "6h", "7h", "8h", "9h", "10h")


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NetleaPumpCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SelectEntity] = [
        NetleaPumpModeSelect(coordinator),
        NetleaPumpFeedDurationSelect(coordinator),
        NetleaPumpAlarmSensitivitySelect(coordinator),
        NetleaPumpPauseTimeoutSelect(coordinator),
    ]
    if len(coordinator.capabilities.wave_pattern_keys) > 1:
        entities.append(NetleaPumpWavePatternSelect(coordinator))
    async_add_entities(entities)


class NetleaPumpModeSelect(NetleaPumpEntity, SelectEntity):
    """Flow / Wave / Feed / Pause (+ Purge when present)."""

    _attr_translation_key = "mode"
    _attr_icon = "mdi:pump"

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "mode")
        self._attr_options = list(coordinator.capabilities.mode_keys)

    @property
    def current_option(self) -> str | None:
        return WORK_MODE_KEYS.get(self.coordinator.data.state.work_mode)

    async def async_select_option(self, option: str) -> None:
        work_mode = MODE_WORK_MODES.get(option)
        if work_mode is None:
            raise ValueError(f"unknown mode: {option}")
        await self.coordinator.async_set_work_mode(work_mode)


class NetleaPumpFeedDurationSelect(NetleaPumpEntity, SelectEntity, RestoreEntity):
    """Feed duration from the model's exact feed-time list."""

    _attr_translation_key = "feed_duration"
    _attr_icon = "mdi:fish"

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "feed_duration")
        self._level_by_option: dict[str, int] = {}
        for level, minutes in sorted(
            coordinator.capabilities.feed_minutes.items(),
            key=lambda item: (item[1], item[0]),
        ):
            option = f"{minutes} min"
            if option not in self._level_by_option:
                self._level_by_option[option] = level
        self._attr_options = list(self._level_by_option)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator.feed_level is not None:
            return
        last = await self.async_get_last_state()
        if last is not None and last.state in self._level_by_option:
            self.coordinator.feed_level = self._level_by_option[last.state]

    @property
    def current_option(self) -> str | None:
        minutes = self.coordinator.capabilities.feed_minutes_for_level(
            self.coordinator.selected_feed_level
        )
        option = f"{minutes} min" if minutes is not None else None
        return option if option in self.options else None

    async def async_select_option(self, option: str) -> None:
        level = self._level_by_option.get(option)
        if level is None:
            raise ValueError(f"unknown feed duration: {option}")
        await self.coordinator.async_set_feed_duration(level)


class NetleaPumpWavePatternSelect(NetleaPumpEntity, SelectEntity):
    """waveMode: pulse / tide / turbulence."""

    _attr_translation_key = "wave_pattern"
    _attr_icon = "mdi:waves"

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "wave_pattern")
        self._attr_options = list(coordinator.capabilities.wave_pattern_keys)

    @property
    def current_option(self) -> str | None:
        option = WAVE_PATTERN_KEYS.get(self.coordinator.data.state.wave_mode)
        return option if option in self.options else None

    async def async_select_option(self, option: str) -> None:
        for value, key in WAVE_PATTERN_KEYS.items():
            if key == option:
                await self.coordinator.async_set_wave_pattern(value)
                return
        raise ValueError(f"unknown wave pattern: {option}")


class NetleaPumpAlarmSensitivitySelect(NetleaPumpEntity, SelectEntity):
    """Alarm sensitivity: off or levels 1–4."""

    _attr_translation_key = "alarm_sensitivity"
    _attr_icon = "mdi:tune"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(SENSITIVITY_OPTIONS)

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "alarm_sensitivity")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.settings is not None

    @property
    def current_option(self) -> str | None:
        settings = self.coordinator.data.settings
        if settings is None:
            return None
        return "off" if settings.sensitivity == 0 else f"level_{settings.sensitivity}"

    async def async_select_option(self, option: str) -> None:
        if option == "off":
            value = 0
        elif option.startswith("level_"):
            value = int(option.removeprefix("level_"))
        else:
            raise ValueError(f"unknown alarm sensitivity: {option}")
        await self.coordinator.async_update_settings(sensitivity=value)


class NetleaPumpPauseTimeoutSelect(NetleaPumpEntity, SelectEntity):
    """Pause timeout: off or 1–10 hours."""

    _attr_translation_key = "pause_timeout"
    _attr_icon = "mdi:timer-pause-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(PAUSE_OPTIONS)

    def __init__(self, coordinator: NetleaPumpCoordinator) -> None:
        super().__init__(coordinator, "pause_timeout")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.settings is not None

    @property
    def current_option(self) -> str | None:
        settings = self.coordinator.data.settings
        if settings is None:
            return None
        return "off" if settings.pause_notice == 0 else f"{settings.pause_notice}h"

    async def async_select_option(self, option: str) -> None:
        if option == "off":
            value = 0
        elif option.endswith("h"):
            value = int(option[:-1])
        else:
            raise ValueError(f"unknown pause timeout: {option}")
        await self.coordinator.async_update_settings(pause_notice=value)
