"""Tests for the IBC Boiler config flow."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ibc_boiler.api import IBCBoilerConnectionError, IBCBoilerResponseError
from custom_components.ibc_boiler.const import DOMAIN

from .conftest import HOST, MAC, FakeBoiler


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result["flow_id"]


async def test_user_flow_creates_entry(hass: HomeAssistant, fake_boiler: FakeBoiler) -> None:
    """A reachable boiler is added, keyed by its MAC address."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: f" {HOST} "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "IBC VX 150"
    assert result["data"] == {CONF_HOST: HOST}
    assert result["result"].unique_id == MAC


async def test_user_flow_errors_then_recovers(hass: HomeAssistant, fake_boiler: FakeBoiler) -> None:
    """Connection and response errors show a message and the form again."""
    flow_id = await _start(hass)

    fake_boiler.fail = IBCBoilerConnectionError("refused")
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    fake_boiler.fail = IBCBoilerResponseError("request 34: HTTP 500")
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: HOST})
    assert result["errors"] == {"base": "invalid_response"}

    fake_boiler.fail = RuntimeError("boom")
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: HOST})
    assert result["errors"] == {"base": "unknown"}

    fake_boiler.fail = None
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: HOST})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_missing_mac(hass: HomeAssistant, fake_boiler: FakeBoiler) -> None:
    """A device that reports no MAC address is not accepted."""
    fake_boiler.responses["site"]["mac"] = ""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: HOST})
    assert result["errors"] == {"base": "invalid_response"}


async def test_user_flow_already_configured_updates_host(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Adding the same boiler again aborts and records its new address."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_HOST: "10.0.0.9"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == "10.0.0.9"


async def test_reconfigure_changes_host(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Reconfigure moves the entry to a new address for the same boiler."""
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "10.0.0.9"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == "10.0.0.9"


async def test_reconfigure_rejects_other_boiler(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Reconfigure refuses an address where a different boiler answers."""
    fake_boiler.responses["site"]["mac"] = "7c:6a:b3:00:00:02"
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "10.0.0.9"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert config_entry.data[CONF_HOST] == HOST


async def test_reconfigure_error(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Reconfigure shows an error when the new address does not answer."""
    result = await config_entry.start_reconfigure_flow(hass)
    fake_boiler.fail = IBCBoilerConnectionError("timeout")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "10.0.0.9"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
