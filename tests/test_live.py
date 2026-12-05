"""Optional end-to-end test against a real boiler (read-only).

Skipped unless IBC_BOILER_HOST is set, e.g.:

    IBC_BOILER_HOST=192.168.1.50 .venv/bin/pytest -q tests/test_live.py -s
"""

from __future__ import annotations

import os

import pytest
import pytest_socket
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ibc_boiler.const import DOMAIN

LIVE_HOST = os.environ.get("IBC_BOILER_HOST")

pytestmark = pytest.mark.skipif(not LIVE_HOST, reason="set IBC_BOILER_HOST to run")


async def test_live_boiler(hass: HomeAssistant, socket_enabled: None) -> None:
    """Add the real boiler through the config flow and print every entity."""
    pytest_socket.socket_allow_hosts(["127.0.0.1", LIVE_HOST])

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: LIVE_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    data = entry.runtime_data.data
    assert data.status.get("Status")
    assert len(data.log) == data.usage["LogEntries"]

    for state in sorted(hass.states.async_all(), key=lambda s: s.entity_id):
        unit = state.attributes.get("unit_of_measurement", "")
        print(f"{state.entity_id:55} {state.state} {unit}")
    for entry_ in data.log[:5]:
        print(entry_["log_no"], entry_["timestamp"], entry_["severity"], entry_["description"])

    # A second poll must not replay the log as new events.
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.new_log_entries == []

    assert await hass.config_entries.async_unload(entry.entry_id)
