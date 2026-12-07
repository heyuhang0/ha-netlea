"""Light coordinator: state and commands for one light's main light."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import protocol as p
from .catalog import (
    CustomSetting,
    LightCapabilities,
    LightSetting,
    SceneSetting,
)
from .const import DOMAIN
from .coordinator import Action, NetleaCoordinator
from .light_client import LightConnection


@dataclass
class LightData:
    """A published snapshot of the light's observations."""

    state: p.LightState
    # The scene level or custom colour the reported channels come from;
    # None while off (the light reports zeros then).
    setting: LightSetting | None = None
    state_received_at: datetime | None = None


class NetleaLightCoordinator(NetleaCoordinator[LightConnection, LightData, p.LightState]):
    """Maintain the BLE session and expose light state/commands."""

    capabilities: LightCapabilities

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, entry, kind="light")
        # What the light shows when turned on. The light forgets it when off
        # (it reports zeros), so it is kept here and restored by the entity.
        self.last_on: LightSetting | None = None

    # -- session hooks --------------------------------------------------------

    def _new_connection(self, ble_device: Any) -> LightConnection:
        return LightConnection(ble_device, self.device_name)

    async def _async_open(self, conn: LightConnection) -> None:
        await conn.async_ota_query()
        await conn.async_login(self.token)
        await conn.async_query_state()

    async def _async_poll(self, conn: LightConnection) -> None:
        await conn.async_query_state()

    def _snapshot(self, conn: LightConnection) -> LightData | None:
        if conn.state is None:
            return None
        setting = None
        if conn.state.lamp_on:
            setting = self.capabilities.identify(conn.state.channels, prefer=self.last_on)
        return LightData(
            state=conn.state,
            setting=setting,
            state_received_at=conn.state_received_at,
        )

    def _follow_device(self, data: LightData) -> None:
        if data.setting is not None:
            self.last_on = data.setting

    # -- published snapshot ------------------------------------------------

    @property
    def is_on(self) -> bool:
        return self.data is not None and self.data.state.lamp_on

    @property
    def setting(self) -> LightSetting | None:
        return self.data.setting if self.data is not None else None

    @property
    def channels(self) -> dict[str, int] | None:
        """The raw channel bytes the light reports (zeros while off)."""
        if self.data is None:
            return None
        return self.capabilities.channel_values(self.data.state.channels)

    @property
    def fan_level(self) -> int | None:
        if self.data is None:
            return None
        pwm = self.capabilities.fan_pwm_of(self.data.state.channels)
        return self.capabilities.fan_level_for_pwm(pwm) if pwm is not None else None

    @property
    def control(self) -> str | None:
        return self.data.state.control if self.data is not None else None

    @property
    def estimated_power(self) -> float | None:
        """App-style power: the scene table, or the custom channel tables."""
        if self.data is None:
            return None
        if not self.data.state.lamp_on:
            return 0.0
        setting = self.data.setting
        return self.capabilities.output(setting).power if setting is not None else None

    # -- commands -------------------------------------------------------------

    def _base_setting(self, state: p.LightState) -> LightSetting:
        """What is on now, else what was on last, else the app's default."""
        if state.lamp_on:
            current = self.capabilities.identify(state.channels, prefer=self.last_on)
            if current is not None:
                return current
        return self.last_on or self.capabilities.default_setting

    def resolve(
        self,
        base: LightSetting,
        *,
        effect: str | None = None,
        brightness: int | None = None,
        rgbw: tuple[int, int, int, int] | None = None,
    ) -> LightSetting:
        """The setting a turn_on call asks for, starting from ``base``."""
        caps = self.capabilities
        if rgbw is not None:
            if not caps.supports_custom:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="no_custom_colour"
                )
            if brightness is None:
                brightness = caps.brightness(base)  # keep it, from a scene too
            return caps.custom_from_rgbw(rgbw, brightness)
        if effect is not None:
            scene = caps.scene_by_key(effect)
            if scene is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_effect",
                    translation_placeholders={"effect": effect},
                )
            if brightness is not None:
                position = scene.position_for_brightness(brightness)
            elif isinstance(base, SceneSetting):
                # Keep the brightness; scenes have 5, 10 or 20 levels.
                current = caps.scene(base.mode_id) or caps.scenes[0]
                position = scene.clamp(base.position / current.top * scene.top)
            else:
                # From a custom colour: keep the brightness.
                position = scene.position_for_brightness(caps.brightness(base))
            return SceneSetting(scene.mode_id, position)
        if brightness is not None:
            if isinstance(base, SceneSetting):
                scene = caps.scene(base.mode_id) or caps.scenes[0]
                return SceneSetting(scene.mode_id, scene.position_for_brightness(brightness))
            return caps.custom_from_rgbw(caps.rgbw(base), brightness)
        return base

    def _write(self, setting: LightSetting, *, lamp_on: bool) -> Action:
        output = self.capabilities.output(setting)
        return lambda conn: conn.async_control(
            lamp_on=lamp_on,
            channels=output.channels,
            mode_id=output.mode_id,
            grade=output.grade,
        )

    async def async_turn_on(
        self,
        *,
        effect: str | None = None,
        brightness: int | None = None,
        rgbw: tuple[int, int, int, int] | None = None,
    ) -> None:
        def decide(conn: LightConnection, state: p.LightState) -> Action:
            setting = self.resolve(
                self._base_setting(state), effect=effect, brightness=brightness, rgbw=rgbw
            )
            if isinstance(setting, CustomSetting) and not any(setting.sliders):
                return self._write(self._base_setting(state), lamp_on=False)
            # Prefer this setting when the report matches several scene rows.
            self.last_on = setting
            return self._write(setting, lamp_on=True)

        await self._async_execute(decide)

    async def async_turn_off(self) -> None:
        # Like the app: the current values with lampState 0.
        await self._async_execute(
            lambda conn, state: self._write(self._base_setting(state), lamp_on=False)
        )
