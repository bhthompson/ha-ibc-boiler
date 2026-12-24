"""Tests for the stuck ignition call detector."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_STATE_CHANGED, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ibc_boiler.api import IBCBoilerConnectionError

from .conftest import FakeBoiler

STUCK = "binary_sensor.ibc_vx_150_ignition_call_without_demand"
ALERT = "event.ibc_vx_150_fault_alert"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll_after(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _record_alerts(hass: HomeAssistant) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    @callback
    def _listener(event: Event) -> None:
        new = event.data["new_state"]
        if event.data["entity_id"] == ALERT and new is not None:
            seen.append(dict(new.attributes))

    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)
    return seen


async def test_stuck_call_turns_on_after_two_minutes(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A call in Standby is a problem only once it has lasted two minutes."""
    freezer.move_to("2026-12-16T18:20:00+00:00")
    fake_boiler.set_stuck_call()
    await _setup(hass, config_entry)
    assert hass.states.get(STUCK).state == STATE_OFF

    await _poll_after(hass, config_entry, freezer, 90)
    assert hass.states.get(STUCK).state == STATE_OFF

    await _poll_after(hass, config_entry, freezer, 30)
    state = hass.states.get(STUCK)
    assert state.state == STATE_ON
    assert state.attributes["calling_since"] == "2026-12-16T18:20:00+00:00"
    assert state.attributes["controller_status"] == "Standby"
    assert state.attributes["sim_status_raw"] == "0x27000000"


async def test_stuck_call_alerts_once(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The fault alert fires when the call is found stuck, not on every poll."""
    fake_boiler.set_stuck_call()
    await _setup(hass, config_entry)
    alerts = _record_alerts(hass)
    for _ in range(10):
        await _poll_after(hass, config_entry, freezer, 30)
    assert len(alerts) == 1
    assert alerts[0]["event_type"] == "other"
    assert alerts[0]["faults"] == ["Ignition call without demand"]
    assert alerts[0]["description"] == "Ignition call without demand"
    assert alerts[0]["sim_status_raw"] == "0x27000000"


async def test_stuck_call_joins_a_lockout_alert(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """During a lockout in Standby the stuck call is a second, separate alert."""
    fake_boiler.set_ignition_lockout()
    fake_boiler.responses["status"]["Status_Enum"] = 0
    await _setup(hass, config_entry)
    alerts = _record_alerts(hass)
    for _ in range(4):
        await _poll_after(hass, config_entry, freezer, 30)
    assert len(alerts) == 1
    assert alerts[0]["event_type"] == "major_error"
    assert alerts[0]["new_faults"] == ["Ignition call without demand"]
    assert alerts[0]["faults"] == ["Ignition trials exceeded", "Ignition call without demand"]


async def test_normal_operation_is_not_stuck(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Heating with the call on, or Standby with it off, is normal."""
    await _setup(hass, config_entry)  # The fixture boiler is heating, SIM calling.
    for _ in range(6):
        await _poll_after(hass, config_entry, freezer, 30)
    assert hass.states.get(STUCK).state == STATE_OFF

    fake_boiler.set_standby()
    for _ in range(6):
        await _poll_after(hass, config_entry, freezer, 30)
    assert hass.states.get(STUCK).state == STATE_OFF
    assert hass.states.get(STUCK).attributes["calling_since"] is None


async def test_stuck_call_clears_and_restarts_the_timer(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Once the call drops, the sensor clears and a new call starts a new wait."""
    fake_boiler.set_stuck_call()
    await _setup(hass, config_entry)
    await _poll_after(hass, config_entry, freezer, 150)
    assert hass.states.get(STUCK).state == STATE_ON

    fake_boiler.set_standby()
    await _poll_after(hass, config_entry, freezer, 30)
    assert hass.states.get(STUCK).state == STATE_OFF

    fake_boiler.set_stuck_call()
    await _poll_after(hass, config_entry, freezer, 30)
    await _poll_after(hass, config_entry, freezer, 60)
    assert hass.states.get(STUCK).state == STATE_OFF


async def test_unknown_while_the_sim_cannot_be_read(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without the SIM's status there is no telling; the timer keeps running."""
    fake_boiler.set_stuck_call()
    await _setup(hass, config_entry)
    fake_boiler.fail_ignition = IBCBoilerConnectionError("timeout")
    await _poll_after(hass, config_entry, freezer, 60)
    assert hass.states.get(STUCK).state == STATE_UNKNOWN

    fake_boiler.fail_ignition = None
    await _poll_after(hass, config_entry, freezer, 60)
    assert hass.states.get(STUCK).state == STATE_ON


async def test_not_created_without_a_sim(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Boilers without a SIM ignition module get no stuck-call sensor."""
    fake_boiler.responses["boiler_info"].update(model="SL 20-115", sicc_module=False)
    await _setup(hass, config_entry)
    assert hass.states.get("binary_sensor.ibc_sl_20_115_fault") is not None
    assert hass.states.get("binary_sensor.ibc_sl_20_115_ignition_call_without_demand") is None
