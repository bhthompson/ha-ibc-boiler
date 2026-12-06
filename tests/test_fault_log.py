"""Tests for fault log tracking, events and diagnostics."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.ibc_boiler.api import ERROR_LOG_MAX_INDEX, IBCBoilerConnectionError

from .conftest import FakeBoiler

EVENT_ENTITY = "event.ibc_vx_150_fault_log"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _record_events(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Collect every state the fault log event entity writes."""
    seen: list[dict[str, Any]] = []

    @callback
    def _listener(event: Event) -> None:
        new = event.data["new_state"]
        if event.data["entity_id"] == EVENT_ENTITY and new is not None:
            seen.append(dict(new.attributes))

    hass.bus.async_listen(EVENT_STATE_CHANGED, _listener)
    return seen


async def test_initial_read_loads_whole_log_without_events(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Startup reads every entry once and does not replay them as new faults."""
    await _setup(hass, config_entry)
    data = config_entry.runtime_data.data
    assert fake_boiler.log_requests == list(range(1, 29))
    assert len(data.log) == 28
    assert data.new_incidents == []
    # The boiler logs each of these faults twice in the same second.
    assert len(data.incidents) == 14
    assert data.incidents[0]["log_nos"] == [1, 2]
    assert data.incidents[0]["snapshots"] == 2
    assert data.incidents[0]["sim_status_raw"] == "0x07000000"
    assert [e["log_no"] for e in data.log] == list(range(1, 29))
    assert hass.states.get(EVENT_ENTITY).attributes.get("event_type") is None


async def test_unchanged_count_skips_log_requests(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """While the log is not full, an unchanged count means nothing to fetch."""
    await _setup(hass, config_entry)
    fake_boiler.log_requests.clear()
    await _poll(hass, config_entry)
    assert fake_boiler.log_requests == []


async def test_new_entries_fire_events_oldest_first(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """New entries are fetched until a known one and fired in log order."""
    await _setup(hass, config_entry)
    events = _record_events(hass)
    fake_boiler.add_log_entry(MinErr=0x0008, SysErr=0, Time="10:00:00", Date="12/01/2026")
    fake_boiler.add_log_entry(MajErr=0x01, MinErr=0, SysErr=0, Time="11:00:00", Date="12/01/2026")
    fake_boiler.log_requests.clear()

    await _poll(hass, config_entry)

    assert fake_boiler.log_requests == [1, 2, 3]
    assert [e["event_type"] for e in events] == ["minor_error", "major_error"]
    assert events[0]["description"] == "No/low water flow"
    assert events[1]["description"] == "Ignition trials exceeded"
    assert events[1]["log_no"] == 1
    assert events[1]["logged_at"].startswith("2026-12-01T11:00:00")

    data = config_entry.runtime_data.data
    assert len(data.log) == 30
    assert [e["log_no"] for e in data.log] == list(range(1, 31))
    assert data.log[2]["description"] == (
        "Control board error: I2C bus 0 communication (no burner fault)"
    )
    assert hass.states.get("sensor.ibc_vx_150_last_logged_fault").state == (
        "Ignition trials exceeded"
    )

    # The next poll with nothing new fires nothing more.
    await _poll(hass, config_entry)
    assert len(events) == 2


async def test_full_log_rotation_is_detected(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """At 250 entries the count stops changing; entry 1 is checked every poll."""
    base = fake_boiler.log[0]
    fake_boiler.log = [
        {**base, "Time": f"{i // 60:02d}:{i % 60:02d}:00"} for i in range(ERROR_LOG_MAX_INDEX)
    ]
    await _setup(hass, config_entry)
    events = _record_events(hass)

    fake_boiler.log_requests.clear()
    await _poll(hass, config_entry)
    assert fake_boiler.log_requests == [1]
    assert events == []

    fake_boiler.add_log_entry(SysErr=0x10, Time="23:59:59")
    fake_boiler.log_requests.clear()
    await _poll(hass, config_entry)
    assert fake_boiler.log_requests == [1, 2]
    assert [e["description"] for e in events] == [
        "Control board error: BACnet task (no burner fault)"
    ]
    assert len(config_entry.runtime_data.data.log) == ERROR_LOG_MAX_INDEX


async def test_cleared_log_is_reread_without_events(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """If the count drops, the log was cleared; re-read it quietly."""
    await _setup(hass, config_entry)
    events = _record_events(hass)
    fake_boiler.log = fake_boiler.log[:2]
    await _poll(hass, config_entry)
    assert len(config_entry.runtime_data.data.log) == 2
    assert events == []

    fake_boiler.log = []
    await _poll(hass, config_entry)
    assert config_entry.runtime_data.data.log == []
    assert hass.states.get("sensor.ibc_vx_150_last_logged_fault").state == "unknown"


async def test_log_failure_keeps_live_data(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A log read error is logged; live sensors stay available, old log kept."""
    await _setup(hass, config_entry)
    fake_boiler.add_log_entry(MajErr=0x01, SysErr=0)
    fake_boiler.fail_log = IBCBoilerConnectionError("timeout")
    await _poll(hass, config_entry)

    data = config_entry.runtime_data.data
    assert config_entry.runtime_data.last_update_success
    assert len(data.log) == 28
    assert hass.states.get("sensor.ibc_vx_150_supply_temperature").state == "54.0"

    # Recovers on the next poll and reports the entry it missed.
    events = _record_events(hass)
    fake_boiler.fail_log = None
    await _poll(hass, config_entry)
    assert [e["event_type"] for e in events] == ["major_error"]


async def test_diagnostics_include_decoded_log(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Diagnostics carry raw data and the decoded log, with addresses redacted."""
    await _setup(hass, config_entry)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    assert diag["entry"]["host"] == "**REDACTED**"
    assert diag["site"]["mac"] == "**REDACTED**"
    assert diag["boiler_info"]["model"] == "VX 150"
    assert diag["data"]["status"]["Status"] == "Heating"
    assert len(diag["data"]["log"]) == 28
    assert diag["data"]["log"][0]["faults"] == ["I2C bus 0 communication"]
    assert diag["data"]["log"][0]["signature"] == "**REDACTED**"
    assert diag["load_settings"]["1"]["DesignSupply"] == 249


async def test_replaced_log_does_not_flood_events(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """If no known entry is found (log replaced), adopt it without firing events."""
    await _setup(hass, config_entry)
    events = _record_events(hass)
    base = fake_boiler.log[0]
    fake_boiler.log = [{**base, "Date": "12/02/2026", "Time": f"10:{i:02d}:00"} for i in range(30)]
    await _poll(hass, config_entry)
    assert events == []
    log = config_entry.runtime_data.data.log
    assert len(log) == 30
    assert log[0]["timestamp"].minute == 0


async def test_paired_snapshots_fire_one_event(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Two entries with the same time and error bits are one incident."""
    await _setup(hass, config_entry)
    events = _record_events(hass)
    when = {"SysErr": 4, "MajErr": 0, "MinErr": 0, "Date": "12/03/2026", "Time": "07:00:00"}
    fake_boiler.add_log_entry(**when, SIM_Status=0, FanTargetRPM=0)
    fake_boiler.add_log_entry(**when, SIM_Status=0x07000000, FanTargetRPM=350)
    await _poll(hass, config_entry)

    assert len(events) == 1
    assert events[0]["event_type"] == "system_error"
    assert events[0]["log_nos"] == [1, 2]
    assert events[0]["snapshots"] == 2
    assert events[0]["fan_target_rpm"] == 350
    assert events[0]["sim_status_raw"] == "0x07000000"
    assert len(config_entry.runtime_data.data.incidents) == 15


async def test_pair_split_across_polls_fires_once(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A second snapshot that arrives a poll later is not a new incident."""
    await _setup(hass, config_entry)
    events = _record_events(hass)
    when = {"MajErr": 0x01, "MinErr": 0, "SysErr": 0, "Date": "12/03/2026", "Time": "07:00:00"}
    fake_boiler.add_log_entry(**when)
    await _poll(hass, config_entry)
    fake_boiler.add_log_entry(**when, FanRPM=0)
    await _poll(hass, config_entry)

    assert [e["event_type"] for e in events] == ["major_error"]
    assert config_entry.runtime_data.data.incidents[0]["log_nos"] == [1, 2]


async def test_recent_faults_counts_incidents(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The 30-day sensor counts incidents, not raw log entries."""
    # Fixture incidents fall on 11/29 and twice on 10/18 (boiler local time).
    freezer.move_to("2026-12-06T12:00:00+00:00")
    await _setup(hass, config_entry)
    state = hass.states.get("sensor.ibc_vx_150_faults_in_the_last_30_days")
    assert state.state == "1"
    assert state.attributes["control_board_errors"] == 1
    assert state.attributes["major_errors"] == 0

    fake_boiler.add_log_entry(MajErr=0x01, SysErr=0, Date="12/03/2026", Time="07:00:00")
    await _poll(hass, config_entry)
    state = hass.states.get("sensor.ibc_vx_150_faults_in_the_last_30_days")
    assert state.state == "2"
    assert state.attributes["major_errors"] == 1

    # Thirty days after the newest fault, nothing is recent any more.
    freezer.move_to("2027-01-03T12:00:00+00:00")
    await _poll(hass, config_entry)
    state = hass.states.get("sensor.ibc_vx_150_faults_in_the_last_30_days")
    assert state.state == "0"
