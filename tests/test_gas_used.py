"""Tests for the cumulative gas used sensor."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.ibc_boiler.api import IBCBoilerConnectionError
from custom_components.ibc_boiler.const import gas_store_key

from .conftest import FakeBoiler

GAS = "sensor.ibc_vx_150_gas_used"
STEP = timedelta(seconds=30)

# 150 MBH held for one 30 s poll interval:
# 150 * 1000 BTU/h * (30/3600) h / 100000 BTU/thm = 0.0125 thm.
STEP_AT_150 = 0.0125
# The state is rounded to 4 decimals; compare non-round totals within one unit of that.
ROUNDED = 1e-4


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _gas(hass: HomeAssistant) -> float:
    state = hass.states.get(GAS)
    assert state is not None, f"{GAS} missing"
    return float(state.state)


async def _poll(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Advance the frozen clock one poll interval and refresh the coordinator."""
    freezer.tick(STEP)
    await entry.runtime_data.async_refresh()
    # Run timers that are now due, such as the store's queued save; the test
    # loop only runs them when told to.
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _baseline(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Run the first poll after setup: it sets the baseline and adds nothing."""
    await _poll(hass, entry, freezer)
    assert _gas(hass) == 0.0


async def test_gas_attributes(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """The sensor is an increasing energy total in therms."""
    await _setup(hass, config_entry)
    state = hass.states.get(GAS)
    assert state is not None
    assert state.attributes["device_class"] == "energy"
    assert state.attributes["unit_of_measurement"] == "thm"
    assert state.attributes["state_class"] == "total_increasing"


async def test_steady_firing_one_hour(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A steady 150 MBH for one hour integrates to 1.5 therms."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    assert _gas(hass) == 0.0

    await _baseline(hass, config_entry, freezer)
    for _ in range(120):  # 120 x 30 s = 1 h at a steady 150 MBH
        await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(1.5)


async def test_burner_off_adds_nothing(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A burner at 0 MBH integrates nothing, hour after hour."""
    fake_boiler.responses["status"]["MBH"] = 0
    await _setup(hass, config_entry)

    await _baseline(hass, config_entry, freezer)
    for _ in range(4):
        await _poll(hass, config_entry, freezer)
    assert _gas(hass) == 0.0


async def test_ramp_averages_the_two_rates(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The interval from 100 to 150 MBH counts the trapezoid, not the last rate."""
    fake_boiler.responses["status"]["MBH"] = 100
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)

    # The boiler ramps up; the interval between the two readings integrates
    # the average of 100 and 150 MBH: 125 * 1000 * (30/3600) / 100000 thm.
    fake_boiler.responses["status"]["MBH"] = 150
    await _poll(hass, config_entry, freezer)
    expected = (100 + 150) / 2 * 1000 * (30 / 3600) / 100_000
    assert _gas(hass) == pytest.approx(expected, abs=ROUNDED)
    # Holding the previous rate instead would have given 100/125 of this.
    held = 100 * 1000 * (30 / 3600) / 100_000
    assert _gas(hass) != pytest.approx(held, abs=ROUNDED)

    # At the new steady rate, the next interval is the full 150 MBH step.
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(expected + STEP_AT_150, abs=ROUNDED)


async def test_gap_over_limit_adds_nothing(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A gap longer than GAS_GAP_LIMIT counts nothing but does not break later polls."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    before = _gas(hass)
    assert before == pytest.approx(STEP_AT_150)

    # Ten minutes pass with no polling (Home Assistant or the boiler down).
    freezer.tick(timedelta(minutes=10))
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(before), "the gap must not be counted"

    # Polling resumes from the new baseline.
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(before + STEP_AT_150)


async def test_failed_poll_adds_nothing(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed poll adds nothing; the next good poll still integrates from it."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    before = _gas(hass)

    fake_boiler.fail = IBCBoilerConnectionError("timeout")
    await _poll(hass, config_entry, freezer)
    assert hass.states.get(GAS).state == STATE_UNAVAILABLE

    # The poll after the failure is 60 s past the last good reading, still
    # within the gap limit, so it integrates the trapezoid across the failure.
    fake_boiler.fail = None
    await _poll(hass, config_entry, freezer)
    across_failure = 150 * 1000 * (60 / 3600) / 100_000  # steady 150 MBH for 60 s
    assert _gas(hass) == pytest.approx(before + across_failure)


async def test_missing_mbh_adds_nothing(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A status without MBH adds nothing and leaves the sensor available."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    before = _gas(hass)

    del fake_boiler.responses["status"]["MBH"]
    await _poll(hass, config_entry, freezer)
    assert hass.states.get(GAS).state != STATE_UNAVAILABLE
    assert _gas(hass) == pytest.approx(before)

    fake_boiler.responses["status"]["MBH"] = 150
    await _poll(hass, config_entry, freezer)
    across_gap = 150 * 1000 * (60 / 3600) / 100_000
    assert _gas(hass) == pytest.approx(before + across_gap)


async def test_total_restored_after_restart(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The total survives an unload/re-setup and keeps increasing from it."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(2 * STEP_AT_150)

    # "Restart": unload the entry and set it up again.
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    # The restored total is kept as-is; downtime is not filled in. The first
    # poll after setup sets a fresh baseline without adding anything.
    assert _gas(hass) == pytest.approx(2 * STEP_AT_150)
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(2 * STEP_AT_150)

    # From the next poll on, accumulation continues where it left off.
    await _poll(hass, config_entry, freezer)
    assert _gas(hass) == pytest.approx(2 * STEP_AT_150 + STEP_AT_150)


def _saved(hass_storage: dict[str, Any], entry: MockConfigEntry) -> float:
    return hass_storage[gas_store_key(entry.entry_id)]["data"]["therms"]


def _preload(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entry: MockConfigEntry,
    restored: float | None,
    saved: float | None,
) -> None:
    """Put a total in restore state and/or the store, as a previous run would."""
    if restored is not None:
        mock_restore_cache_with_extra_data(
            hass,
            [
                (
                    State(GAS, str(restored)),
                    {"native_value": restored, "native_unit_of_measurement": "thm"},
                )
            ],
        )
    if saved is not None:
        key = gas_store_key(entry.entry_id)
        hass_storage[key] = {
            "version": 1,
            "minor_version": 1,
            "key": key,
            "data": {"therms": saved},
        }


async def test_store_tracks_every_change(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Each poll that adds gas also saves the unrounded total to the store."""
    fake_boiler.responses["status"]["MBH"] = 100
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    for polls in (1, 2, 3):
        await _poll(hass, config_entry, freezer)
        exact = polls * 100 * 1000 * (30 / 3600) / 100_000
        assert _saved(hass_storage, config_entry) == pytest.approx(exact)


async def test_crash_restores_the_newer_store(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """After a crash, restore state can be older than the store: the larger wins."""
    _preload(hass, hass_storage, config_entry, restored=1.0, saved=1.2)
    await _setup(hass, config_entry)
    assert _gas(hass) == pytest.approx(1.2)


async def test_restore_state_used_without_a_store(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """With no store (or an older one), the restore state total is kept."""
    _preload(hass, hass_storage, config_entry, restored=2.5, saved=None)
    await _setup(hass, config_entry)
    assert _gas(hass) == pytest.approx(2.5)


async def test_state_is_rounded_but_total_is_not(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The state has at most 4 decimals; the saved total keeps full precision."""
    fake_boiler.responses["status"]["MBH"] = 131
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    for _ in range(3):
        await _poll(hass, config_entry, freezer)
    exact = 3 * 131 * 1000 * (30 / 3600) / 100_000
    state = hass.states.get(GAS).state
    assert len(state.split(".")[1]) <= 4
    assert float(state) == pytest.approx(exact, abs=ROUNDED)
    assert _saved(hass_storage, config_entry) == pytest.approx(exact)


async def test_no_gas_sensor_without_a_firing_rate(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A boiler that reports no MBH gets no gas sensor."""
    del fake_boiler.responses["status"]["MBH"]
    await _setup(hass, config_entry)
    assert hass.states.get(GAS) is None


async def test_store_removed_with_the_boiler(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Removing the boiler deletes its saved gas total."""
    fake_boiler.responses["status"]["MBH"] = 150
    await _setup(hass, config_entry)
    await _baseline(hass, config_entry, freezer)
    await _poll(hass, config_entry, freezer)
    assert gas_store_key(config_entry.entry_id) in hass_storage

    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert gas_store_key(config_entry.entry_id) not in hass_storage
