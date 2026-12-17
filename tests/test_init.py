"""Tests for setup, entities and unload."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ibc_boiler.api import IBCBoilerConnectionError
from custom_components.ibc_boiler.const import DOMAIN

from .conftest import MAC, FakeBoiler

PREFIX = "ibc_vx_150"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, platform: str, key: str) -> str:
    state = hass.states.get(f"{platform}.{PREFIX}_{key}")
    assert state is not None, f"{platform}.{PREFIX}_{key} missing"
    return state.state


async def test_setup_creates_device_and_entities(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Setup registers the boiler as a device with its sensors."""
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, MAC), config_entry.entry_id)
    assert device is not None
    assert device.manufacturer == "IBC Technologies"
    assert device.model == "VX 150"
    assert device.sw_version == "2.02.1"
    assert device.name == "IBC VX 150"
    assert device.configuration_url == "http://192.168.1.50/"

    ent = er.async_get(hass).async_get(f"sensor.{PREFIX}_supply_temperature")
    assert ent is not None
    assert ent.unique_id == f"{MAC}_supply_temperature"


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("status", "Heating"),
        ("supply_temperature", "54.0"),  # raw 216 = 54.0 C
        ("return_temperature", "39.0"),
        ("target_temperature", "57.5"),
        ("flue_temperature", "60.0"),
        ("outdoor_temperature", "8.75"),
        ("supply_return_difference", "15.0"),
        ("heat_output", "131000"),
        ("fan_speed", "5983"),
        ("burner_run_time", "238"),
        ("burner_starts", "306"),
        ("active_faults", "None"),
        ("active_warnings", "None"),
        ("last_logged_fault", "Control board error: I2C bus 0 communication (no burner fault)"),
        # Boiler clock is read in HA's time zone (US/Pacific in tests).
        ("last_logged_fault_time", "2026-11-29T17:47:02+00:00"),
    ],
)
async def test_sensor_values(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    key: str,
    expected: str,
) -> None:
    """Sensor states decode the boiler's raw units (test config is metric, UTC)."""
    await _setup(hass, config_entry)
    assert _state(hass, "sensor", key) == expected


async def test_unit_sensitive_sensors(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Pressure, flow and flame current carry device classes HA can convert."""
    await _setup(hass, config_entry)
    pressure = hass.states.get(f"sensor.{PREFIX}_water_pressure")
    flow = hass.states.get(f"sensor.{PREFIX}_flow_rate")
    flame = hass.states.get(f"sensor.{PREFIX}_flame_current")
    assert pressure.attributes["device_class"] == "pressure"
    assert flow.attributes["device_class"] == "volume_flow_rate"
    assert flame.state == "6.23"
    assert flame.attributes["unit_of_measurement"] == "μA"


async def test_disconnected_probes_are_not_created(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Optional probes that read 'not connected' get no entity."""
    await _setup(hass, config_entry)
    assert hass.states.get(f"sensor.{PREFIX}_indoor_temperature") is None
    assert hass.states.get(f"sensor.{PREFIX}_hot_water_tank_temperature") is None


async def test_connected_optional_probe_is_created(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """An optional probe that reads a value gets an entity."""
    fake_boiler.responses["sensors"]["IndoorTemp"] = 84  # 21.0 C
    await _setup(hass, config_entry)
    assert _state(hass, "sensor", "indoor_temperature") == "21.0"


async def test_binary_sensors(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Burner and pump follow the live status; no fault or warning."""
    await _setup(hass, config_entry)
    assert _state(hass, "binary_sensor", "burner") == STATE_ON
    assert _state(hass, "binary_sensor", "pump") == STATE_ON
    assert _state(hass, "binary_sensor", "fault") == STATE_OFF
    assert _state(hass, "binary_sensor", "warning") == STATE_OFF


async def test_active_fault_and_warning(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Live error and warning bits are decoded into readable text."""
    status = fake_boiler.responses["status"]
    status.update(MinorError=0x0008, WarnFlags=0x0080, MBH=0)
    await _setup(hass, config_entry)
    assert _state(hass, "binary_sensor", "fault") == STATE_ON
    assert _state(hass, "binary_sensor", "warning") == STATE_ON
    assert _state(hass, "binary_sensor", "burner") == STATE_OFF
    faults = hass.states.get(f"sensor.{PREFIX}_active_faults")
    assert faults.state == "No/low water flow"
    assert faults.attributes["minor_error_bits"] == 8
    assert _state(hass, "sensor", "active_warnings") == "Short cycling"


async def test_ignition_lockout_shows_sim_detail(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """The SIM's own status replaces the boiler's "see SIM status" warning."""
    fake_boiler.set_ignition_lockout()
    await _setup(hass, config_entry)

    faults = hass.states.get(f"binary_sensor.{PREFIX}_fault")
    assert faults.state == STATE_ON
    assert faults.attributes["faults"] == ["Ignition trials exceeded"]
    warning = hass.states.get(f"binary_sensor.{PREFIX}_warning")
    assert warning.state == STATE_ON
    assert warning.attributes["warnings"] == ["SIM no flame", "SIM max trials"]

    assert _state(hass, "sensor", "active_faults") == "Ignition trials exceeded"
    warnings = hass.states.get(f"sensor.{PREFIX}_active_warnings")
    assert warnings.state == "SIM no flame, SIM max trials"
    assert warnings.attributes["boiler_warning_text"] == "SIM - See SIM Status"
    assert warnings.attributes["sim_status"] == [
        "SIM no flame",
        "SIM max trials",
        "SIM burner on call",
    ]
    assert warnings.attributes["sim_status_raw"] == "0x27000006"


async def test_binary_sensors_list_nothing_when_clear(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    await _setup(hass, config_entry)
    assert hass.states.get(f"binary_sensor.{PREFIX}_fault").attributes["faults"] == []
    assert hass.states.get(f"binary_sensor.{PREFIX}_warning").attributes["warnings"] == []


async def test_bare_error_code_is_named(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A Fault from an error code alone is not shown as "None"."""
    fake_boiler.responses["status"]["ErrorCode"] = 12
    await _setup(hass, config_entry)
    assert _state(hass, "binary_sensor", "fault") == STATE_ON
    assert _state(hass, "sensor", "active_faults") == "Error code 12"


async def test_ignition_read_failure_keeps_other_data(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Without the SIM status, the boiler's own pointer is shown instead."""
    fake_boiler.set_ignition_lockout()
    fake_boiler.fail_ignition = IBCBoilerConnectionError("timeout")
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert _state(hass, "sensor", "active_warnings") == "See SIM menu/status"
    assert _state(hass, "sensor", "supply_temperature") == "54.0"


async def test_setup_retries_when_unreachable(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """An unreachable boiler puts the entry in retry, not error."""
    fake_boiler.fail = IBCBoilerConnectionError("timeout")
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_entities_unavailable_when_poll_fails(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A failed poll after setup marks entities unavailable."""
    await _setup(hass, config_entry)
    fake_boiler.fail = IBCBoilerConnectionError("timeout")
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "supply_temperature") == STATE_UNAVAILABLE


async def test_unload(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """The entry unloads cleanly."""
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_system_error_sets_fault(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A controller (system) error alone turns the Fault sensor on."""
    fake_boiler.responses["status"]["SystemError"] = 0x04
    await _setup(hass, config_entry)
    assert _state(hass, "binary_sensor", "fault") == STATE_ON
    assert _state(hass, "sensor", "active_faults") == "I2C bus 0 communication"


async def test_setup_logs_no_entity_warnings(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every entity's unit and device class combination is accepted by HA."""
    await _setup(hass, config_entry)
    problems = [
        r.getMessage()
        for r in caplog.records
        if r.levelname in ("WARNING", "ERROR") and "custom integration" not in r.getMessage()
    ]
    assert problems == []


async def test_delta_t_follows_us_customary_units(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """HA does not convert temperature deltas by unit system; we suggest °F ourselves."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup(hass, config_entry)
    state = hass.states.get(f"sensor.{PREFIX}_supply_return_difference")
    assert state.attributes["unit_of_measurement"] == "°F"
    assert float(state.state) == pytest.approx(27.0)  # 15.0 °C difference
    supply = hass.states.get(f"sensor.{PREFIX}_supply_temperature")
    assert supply.attributes["unit_of_measurement"] == "°F"
