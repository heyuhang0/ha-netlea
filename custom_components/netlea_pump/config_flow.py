"""Config flow for the Netlea pump integration."""

from __future__ import annotations

import time
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
    async_request_active_scan,
    async_scanner_devices_by_address,
)
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .catalog import (
    WAVE_PERIOD_MAX_SECONDS,
    WAVE_PERIOD_MIN_SECONDS,
    PumpCapabilities,
    PumpCatalog,
    PumpModel,
    get_catalog,
)
from .const import (
    CONF_ADDRESS,
    CONF_DEVICE_TYPE,
    CONF_MODEL,
    CONF_NAME,
    CONF_SYS_CONFIG_ID,
    CONF_TOKEN,
    DOMAIN,
)


class NetleaPumpConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle discovery and manual setup of a Netlea pump."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._advertised_name: str | None = None
        self._model: PumpModel | None = None
        self._capabilities: PumpCapabilities | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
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
    ) -> FlowResult:
        """Confirm a discovered pump."""
        assert self._discovery is not None
        assert self._advertised_name is not None
        assert self._model is not None
        assert self._capabilities is not None

        if user_input is not None:
            name = str(user_input.get(CONF_NAME, "")).strip()
            return self._async_create_entry(name or self._advertised_name)

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema(
                {vol.Required(CONF_NAME, default=self._advertised_name): str}
            ),
            description_placeholders=_placeholders(
                self._discovery.address,
                self._advertised_name,
                self._model,
                self._capabilities,
            ),
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user pick a pump seen by any Bluetooth adapter/proxy."""
        pumps = await self._async_discovered_pumps(scan=user_input is None)
        if not pumps:
            return self.async_abort(reason="no_devices_found")

        if user_input is not None:
            discovered = pumps.get(user_input[CONF_ADDRESS])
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

        options = [
            SelectOptionDict(value=address, label=name)
            for address, (_info, name, _model) in sorted(pumps.items())
        ]
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Re-detect the model for an existing entry."""
        entry = self._get_reconfigure_entry()
        pumps = await self._async_discovered_pumps(
            scan=user_input is None,
            include_address=entry.data.get(CONF_ADDRESS),
        )

        if user_input is not None:
            discovered = pumps.get(user_input[CONF_ADDRESS])
            if discovered is None:
                return self.async_abort(reason="no_devices_found")
            info, name, model = discovered
            if get_catalog().capabilities(model) is None:
                return self.async_abort(reason="unsupported_model")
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

        if not pumps:
            return self.async_abort(reason="no_devices_found")

        options = [
            SelectOptionDict(value=address, label=name)
            for address, (_info, name, _model) in sorted(pumps.items())
        ]
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ADDRESS,
                        default=entry.data.get(CONF_ADDRESS),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    def _set_discovery(
        self,
        info: BluetoothServiceInfoBleak,
        name: str,
        model: PumpModel,
        capabilities: PumpCapabilities,
    ) -> None:
        self._discovery = info
        self._advertised_name = name
        self._model = model
        self._capabilities = capabilities
        self.context["title_placeholders"] = {"name": name}

    def _detect(
        self, catalog: PumpCatalog, address: str
    ) -> tuple[str, PumpModel] | None:
        """Match the advertised name heard by any scanner against the catalog.

        The pump sends its name only in the scan response. A passive scanner
        never receives it, and Home Assistant keeps the best-RSSI scanner's
        advertisement, so look at every scanner that heard the address.
        """
        for device in async_scanner_devices_by_address(
            self.hass, address, connectable=True
        ):
            name = device.advertisement.local_name or device.ble_device.name
            if name and (model := catalog.detect_model(name)) is not None:
                return name, model
        return None

    async def _async_discovered_pumps(
        self, *, scan: bool, include_address: str | None = None
    ) -> dict[str, tuple[BluetoothServiceInfoBleak, str, PumpModel]]:
        catalog = await self.hass.async_add_executor_job(get_catalog)
        if scan:
            # Proxies in auto mode scan passively; scan responses carry the name.
            await async_request_active_scan(self.hass)
        configured = {
            entry.data.get(CONF_ADDRESS)
            for entry in self._async_current_entries(include_ignore=False)
        }
        pumps: dict[str, tuple[BluetoothServiceInfoBleak, str, PumpModel]] = {}
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in configured and info.address != include_address:
                continue
            detected = self._detect(catalog, info.address)
            if detected is None:
                continue
            name, model = detected
            if catalog.capabilities(model) is None:
                continue
            pumps[info.address] = (info, name, model)
        return pumps

    def _async_create_entry(self, name: str | None = None) -> FlowResult:
        assert self._discovery is not None
        assert self._model is not None
        name = name or self._advertised_name or self._model.name
        return self.async_create_entry(
            title=name,
            data={
                CONF_ADDRESS: self._discovery.address,
                CONF_NAME: name,
                CONF_MODEL: self._model.name,
                CONF_SYS_CONFIG_ID: self._model.sys_config_id,
                CONF_DEVICE_TYPE: self._model.product_id,
                # The app generates this at add time; the pump accepts it as the
                # link token. Store it per entry so reconnects are consistent.
                CONF_TOKEN: int(time.time()),
            },
        )


def _placeholders(
    address: str,
    name: str,
    model: PumpModel,
    capabilities: PumpCapabilities,
) -> dict[str, str]:
    parts: list[str] = []
    if capabilities.flow is not None:
        parts.append(
            f"Flow {capabilities.flow.min_index}–{capabilities.flow.max_index}"
        )
    if capabilities.wave is not None:
        parts.append(
            f"Wave {capabilities.wave.min_index}–{capabilities.wave.max_index}"
        )
    if capabilities.supports_wave_period:
        parts.append(
            f"Wave period {WAVE_PERIOD_MIN_SECONDS:g}–"
            f"{WAVE_PERIOD_MAX_SECONDS:g} s"
        )
    return {
        "name": name,
        "address": address,
        "model": model.name,
        "capabilities": " · ".join(parts),
    }
