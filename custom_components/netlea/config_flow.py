"""Config flow for the Netlea integration."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
    async_request_active_scan,
    async_scanner_devices_by_address,
)
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .catalog import (
    Catalog,
    DeviceModel,
    LightCapabilities,
    PumpCapabilities,
    get_catalog,
)
from .connection import NetleaError, NetleaTokenRejected
from .const import (
    CONF_ADDRESS,
    CONF_DEVICE_TYPE,
    CONF_MODEL,
    CONF_NAME,
    CONF_SYS_CONFIG_ID,
    CONF_TOKEN,
    DOMAIN,
)
from .light_client import LightConnection

_LOGGER = logging.getLogger(__name__)

Discovered = tuple[BluetoothServiceInfoBleak, str, DeviceModel]


async def async_bind_light(hass: HomeAssistant, address: str, name: str, token: int) -> None:
    """Make Home Assistant the light's owner (replaces the app's binding)."""
    ble_device = async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is None:
        raise NetleaError(f"{address} is not in Bluetooth range")
    conn = LightConnection(ble_device, name)
    try:
        await conn.async_connect()
        await conn.async_bind(token)
    finally:
        await conn.async_disconnect()


class NetleaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle discovery and manual setup of a Netlea pump or light."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._advertised_name: str | None = None
        self._model: DeviceModel | None = None
        self._capabilities: PumpCapabilities | LightCapabilities | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """A Bluetooth device matching the manifest filters was found."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()

        catalog = await self.hass.async_add_executor_job(get_catalog)
        if not discovery_info.connectable:
            return self.async_abort(reason="unsupported_model")
        detected = self._detect(catalog, discovery_info.address)
        if detected is None:
            return self.async_abort(reason="unsupported_model")
        name, model = detected
        capabilities = catalog.capabilities(model)
        if capabilities is None:
            return self.async_abort(reason="unsupported_model")
        self._set_discovery(discovery_info, name, model, capabilities)
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered pump (lights go to light_confirm)."""
        assert self._model is not None
        if self._model.is_light:
            return await self.async_step_light_confirm()
        return await self._async_confirm("bluetooth_confirm", user_input)

    async def async_step_light_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered light; it is bound to Home Assistant here."""
        return await self._async_confirm("light_confirm", user_input)

    async def _async_confirm(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        assert self._discovery is not None
        assert self._advertised_name is not None
        assert self._model is not None
        assert self._capabilities is not None

        errors: dict[str, str] = {}
        if user_input is not None:
            name = str(user_input.get(CONF_NAME, "")).strip() or self._advertised_name
            # The app generates this at add time; store it per entry so every
            # reconnect presents the same token.
            token = int(time.time())
            if self._model.is_light:
                errors = await self._async_try_bind(self._discovery.address, name, token)
            if not errors:
                return self._async_create_entry(name, token)

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {vol.Required(CONF_NAME, default=self._advertised_name): str}
            ),
            description_placeholders=_placeholders(
                self._discovery.address,
                self._advertised_name,
                self._model,
                self._capabilities,
            ),
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a device seen by any Bluetooth adapter/proxy."""
        devices = await self._async_discovered_devices(scan=user_input is None)
        if not devices:
            return self.async_abort(reason="no_devices_found")

        if user_input is not None:
            discovered = devices.get(user_input[CONF_ADDRESS])
            if discovered is None:
                return self.async_abort(reason="no_devices_found")
            info, name, model = discovered
            capabilities = get_catalog().capabilities(model)
            if capabilities is None:
                return self.async_abort(reason="unsupported_model")
            await self.async_set_unique_id(info.address)
            self._abort_if_unique_id_configured()
            self._set_discovery(info, name, model, capabilities)
            return await self.async_step_bluetooth_confirm()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): _device_selector(devices)}),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-detect the model for an existing entry."""
        entry = self._get_reconfigure_entry()
        devices = await self._async_discovered_devices(
            scan=user_input is None,
            include_address=entry.data.get(CONF_ADDRESS),
        )

        errors: dict[str, str] = {}
        if user_input is not None:
            discovered = devices.get(user_input[CONF_ADDRESS])
            if discovered is None:
                return self.async_abort(reason="no_devices_found")
            info, name, model = discovered
            if get_catalog().capabilities(model) is None:
                return self.async_abort(reason="unsupported_model")
            if model.is_light and info.address != entry.data.get(CONF_ADDRESS):
                errors = await self._async_try_bind(
                    info.address, name, int(entry.data[CONF_TOKEN])
                )
            if not errors:
                await self.async_set_unique_id(info.address)
                self.hass.config_entries.async_update_entry(entry, title=name)
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_ADDRESS: info.address,
                        CONF_NAME: name,
                        CONF_MODEL: model.name,
                        CONF_SYS_CONFIG_ID: model.sys_config_id,
                        CONF_DEVICE_TYPE: model.product_id,
                    },
                )

        if not devices:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ADDRESS, default=entry.data.get(CONF_ADDRESS)
                    ): _device_selector(devices)
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The light rejected our token: someone re-added it in the Netlea app."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = int(time.time())
            errors = await self._async_try_bind(
                entry.data[CONF_ADDRESS], entry.title, token
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TOKEN: token}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_try_bind(self, address: str, name: str, token: int) -> dict[str, str]:
        try:
            await async_bind_light(self.hass, address, name, token)
        except NetleaTokenRejected:
            return {"base": "bind_refused"}
        except Exception as err:  # noqa: BLE001 - bleak raises many types
            _LOGGER.debug("binding %s failed: %s", address, err)
            return {"base": "cannot_connect"}
        return {}

    def _set_discovery(
        self,
        info: BluetoothServiceInfoBleak,
        name: str,
        model: DeviceModel,
        capabilities: PumpCapabilities | LightCapabilities,
    ) -> None:
        self._discovery = info
        self._advertised_name = name
        self._model = model
        self._capabilities = capabilities
        self.context["title_placeholders"] = {"name": name}

    def _detect(self, catalog: Catalog, address: str) -> tuple[str, DeviceModel] | None:
        """Match the advertised name heard by any scanner against the catalog.

        The devices send their name only in the scan response. A passive
        scanner never receives it, and Home Assistant keeps the best-RSSI
        scanner's advertisement, so look at every scanner that heard the
        address.
        """
        for device in async_scanner_devices_by_address(self.hass, address, connectable=True):
            name = device.advertisement.local_name or device.ble_device.name
            if name and (model := catalog.detect_model(name)) is not None:
                return name, model
        return None

    async def _async_discovered_devices(
        self, *, scan: bool, include_address: str | None = None
    ) -> dict[str, Discovered]:
        catalog = await self.hass.async_add_executor_job(get_catalog)
        if scan:
            # Proxies in auto mode scan passively; scan responses carry the name.
            await async_request_active_scan(self.hass)
        configured = {
            entry.data.get(CONF_ADDRESS)
            for entry in self._async_current_entries(include_ignore=False)
        }
        devices: dict[str, Discovered] = {}
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in configured and info.address != include_address:
                continue
            detected = self._detect(catalog, info.address)
            if detected is None:
                continue
            name, model = detected
            if catalog.capabilities(model) is None:
                continue
            devices[info.address] = (info, name, model)
        return devices

    def _async_create_entry(self, name: str, token: int) -> ConfigFlowResult:
        assert self._discovery is not None
        assert self._model is not None
        return self.async_create_entry(
            title=name,
            data={
                CONF_ADDRESS: self._discovery.address,
                CONF_NAME: name,
                CONF_MODEL: self._model.name,
                CONF_SYS_CONFIG_ID: self._model.sys_config_id,
                CONF_DEVICE_TYPE: self._model.product_id,
                CONF_TOKEN: token,
            },
        )


def _device_selector(devices: dict[str, Discovered]) -> SelectSelector:
    options = [
        SelectOptionDict(value=address, label=name)
        for address, (_info, name, _model) in sorted(devices.items())
    ]
    return SelectSelector(
        SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
    )


def _placeholders(
    address: str,
    name: str,
    model: DeviceModel,
    capabilities: PumpCapabilities | LightCapabilities,
) -> dict[str, str]:
    parts: list[str] = []
    if isinstance(capabilities, LightCapabilities):
        parts.append(f"{len(capabilities.scenes)} scenes")
        if capabilities.supports_custom:
            parts.append("custom RGBW colour")
    else:
        if capabilities.flow is not None:
            parts.append(f"Flow {capabilities.flow.min_index}–{capabilities.flow.max_index}")
        if capabilities.wave is not None:
            parts.append(f"Wave {capabilities.wave.min_index}–{capabilities.wave.max_index}")
    return {
        "name": name,
        "address": address,
        "model": model.name,
        "capabilities": " · ".join(parts),
    }
