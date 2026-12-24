"""The IBC Boiler integration.

Reads live status, metrics and the fault log from an IBC boiler's local web
interface. Read-only: it never changes boiler settings.
"""

from __future__ import annotations

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .api import IBCBoilerClient
from .const import (
    GAS_STORE_VERSION,
    HISTORY_STORE_VERSION,
    IGNITION_STORE_VERSION,
    gas_store_key,
    history_store_key,
    ignition_store_key,
)
from .coordinator import IBCBoilerConfigEntry, IBCBoilerCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: IBCBoilerConfigEntry) -> bool:
    """Set up a boiler from a config entry."""
    client = IBCBoilerClient(entry.data[CONF_HOST], async_get_clientsession(hass))
    coordinator = IBCBoilerCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_ignition_sampling()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IBCBoilerConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: IBCBoilerConfigEntry) -> None:
    """Delete the boiler's saved gas total, fault history and ignition counters."""
    await Store(hass, GAS_STORE_VERSION, gas_store_key(entry.entry_id)).async_remove()
    await Store(hass, HISTORY_STORE_VERSION, history_store_key(entry.entry_id)).async_remove()
    await Store(hass, IGNITION_STORE_VERSION, ignition_store_key(entry.entry_id)).async_remove()
