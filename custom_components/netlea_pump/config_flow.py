"""Config flow for the Netlea pump integration."""

from __future__ import annotations

import time
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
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
        self._model: PumpModel | None = None
        self._capabilities: PumpCapabilities | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """A Bluetooth device matching the manifest filters was found."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()

        model, capabilities = self._resolve(discovery_info)
        if model is None or capabilities is None:
            return self.async_abort(reason="unsupported_model")

        self._discovery = discovery_info
        self._model = model
        self._capabilities = capabilities
        self.context["title_placeholders"] = {
            "name": _display_name(discovery_info, model)
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm a discovered pump."""
        assert self._discovery is not None
        assert self._model is not None
        assert self._capabilities is not None

        if user_input is not None:
            name = str(user_input.get(CONF_NAME, "")).strip()
            return self._async_create_entry(
                name or _display_name(self._discovery, self._model)
            )

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_NAME,
                        default=_display_name(self._discovery, self._model),
                    ): str
                }
            ),
            description_placeholders=_placeholders(
                self._discovery, self._model, self._capabilities
            ),
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user pick a pump seen by any Bluetooth adapter/proxy."""
        pumps = self._discovered_pumps()
        if not pumps:
            return self.async_abort(reason="no_devices_found")

        if user_input is not None:
            discovered = pumps.get(user_input[CONF_ADDRESS])
            if discovered is None:
                return self.async_abort(reason="no_devices_found")
            info, model = discovered
            capabilities = get_catalog().capabilities(model)
            if capabilities is None:
                return self.async_abort(reason="unsupported_model")
            await self.async_set_unique_id(info.address)
            self._abort_if_unique_id_configured()
            self._discovery = info
            self._model = model
            self._capabilities = capabilities
            self.context["title_placeholders"] = {
                "name": _display_name(info, model)
            }
            return await self.async_step_bluetooth_confirm()

        options = [
            SelectOptionDict(value=address, label=_display_name(info, model))
            for address, (info, model) in sorted(
                pumps.items(), key=lambda item: item[0]
            )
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
        pumps = self._discovered_pumps(
            include_address=entry.data.get(CONF_ADDRESS)
        )

        if user_input is not None:
            discovered = pumps.get(user_input[CONF_ADDRESS])
            if discovered is None:
                return self.async_abort(reason="no_devices_found")
            info, model = discovered
            if get_catalog().capabilities(model) is None:
                return self.async_abort(reason="unsupported_model")
            await self.async_set_unique_id(info.address)
            self.hass.config_entries.async_update_entry(
                entry, title=_display_name(info, model)
            )
            return self.async_update_reload_and_abort(
                entry,
                data_updates={
                    CONF_ADDRESS: info.address,
                    CONF_NAME: _display_name(info, model),
                    CONF_MODEL: model.name,
                    CONF_SYS_CONFIG_ID: model.sys_config_id,
                    CONF_DEVICE_TYPE: model.product_id,
                },
            )

        if not pumps:
            return self.async_abort(reason="no_devices_found")

        options = [
            SelectOptionDict(
                value=address,
                label=_display_name(info, model),
            )
            for address, (info, model) in sorted(
                pumps.items(), key=lambda item: item[0]
            )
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

    def _resolve(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> tuple[PumpModel | None, PumpCapabilities | None]:
        catalog = get_catalog()
        model = catalog.detect_model(
            discovery_info.name
            or getattr(discovery_info, "local_name", None)
        )
        if model is None or not discovery_info.connectable:
            return None, None
        capabilities = catalog.capabilities(model)
        if capabilities is None:
            return None, None
        return model, capabilities

    def _discovered_pumps(
        self, *, include_address: str | None = None
    ) -> dict[str, tuple[BluetoothServiceInfoBleak, PumpModel]]:
        catalog = get_catalog()
        configured = {
            entry.data.get(CONF_ADDRESS)
            for entry in self._async_current_entries(include_ignore=False)
        }
        pumps: dict[str, tuple[BluetoothServiceInfoBleak, PumpModel]] = {}
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in configured and info.address != include_address:
                continue
            model = catalog.detect_model(
                info.name or getattr(info, "local_name", None)
            )
            if model is None or catalog.capabilities(model) is None:
                continue
            pumps[info.address] = (info, model)
        return pumps

    def _async_create_entry(self, name: str | None = None) -> FlowResult:
        assert self._discovery is not None
        assert self._model is not None
        name = name or _display_name(self._discovery, self._model)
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


def _display_name(
    discovery_info: BluetoothServiceInfoBleak, model: PumpModel
) -> str:
    return (
        discovery_info.name
        or getattr(discovery_info, "local_name", None)
        or model.name
    )


def _placeholders(
    discovery_info: BluetoothServiceInfoBleak,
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
        "name": _display_name(discovery_info, model),
        "address": discovery_info.address,
        "model": model.name,
        "capabilities": " · ".join(parts),
    }
