"""Config flow for the IBC Boiler integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac

from .api import IBCBoilerClient, IBCBoilerConnectionError, IBCBoilerError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})


class IBCBoilerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an IBC boiler by its address on the local network."""

    VERSION = 1

    async def _async_probe(self, host: str) -> tuple[str, str]:
        """Return (mac, model) for the boiler at host, or raise IBCBoilerError."""
        client = IBCBoilerClient(host, async_get_clientsession(self.hass))
        site = await client.async_get_site()
        info = await client.async_get_boiler_info()
        mac = site.get("mac")
        if not mac:
            raise IBCBoilerError("boiler did not report a MAC address")
        return format_mac(mac), info.get("model") or "Boiler"

    async def _async_validate(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> tuple[str, str] | None:
        try:
            return await self._async_probe(user_input[CONF_HOST])
        except IBCBoilerConnectionError:
            errors["base"] = "cannot_connect"
        except IBCBoilerError:
            errors["base"] = "invalid_response"
        except Exception:
            _LOGGER.exception("Unexpected error probing the boiler")
            errors["base"] = "unknown"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the boiler's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            user_input = {CONF_HOST: host}
            if (result := await self._async_validate(user_input, errors)) is not None:
                mac, model = result
                await self.async_set_unique_id(mac)
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                return self.async_create_entry(title=f"IBC {model}", data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address, e.g. after the boiler got a new DHCP lease."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            user_input = {CONF_HOST: host}
            if (result := await self._async_validate(user_input, errors)) is not None:
                await self.async_set_unique_id(result[0])
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data_updates=user_input)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(STEP_SCHEMA, user_input or entry.data),
            errors=errors,
        )
