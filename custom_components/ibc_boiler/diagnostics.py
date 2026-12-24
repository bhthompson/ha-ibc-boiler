"""Diagnostics for the IBC Boiler integration.

The download includes every raw reading, the boiler's decoded fault log and
the fault history saved in Home Assistant (which keeps entries the boiler has
since dropped), so it is the most detailed view of what the boiler recorded.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .api import IBCBoilerError
from .coordinator import IBCBoilerConfigEntry

TO_REDACT = {CONF_HOST, "mac", "ipaddr", "ipgate", "ipdns", "signature"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IBCBoilerConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = asdict(coordinator.data) if coordinator.data else {}

    loads: dict[str, Any] = {}
    for load_no in range(1, 6):
        try:
            loads[str(load_no)] = await coordinator.client.async_get_load_settings(load_no)
        except IBCBoilerError as err:
            loads[str(load_no)] = f"unavailable: {err}"

    return async_redact_data(
        {
            "entry": entry.data,
            "boiler_info": coordinator.info,
            "site": coordinator.site,
            "data": data,
            "ignition_health": coordinator.ignition_health,
            "load_settings": loads,
        },
        TO_REDACT,
    )
