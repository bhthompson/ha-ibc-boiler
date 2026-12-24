"""Tests for the fault history saved in Home Assistant."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.ibc_boiler.const import HISTORY_STORE_VERSION, history_store_key

from .conftest import FakeBoiler, load_fixture

LAST_FAULT = "sensor.ibc_vx_150_last_logged_fault"
LOG_ENTRIES = "sensor.ibc_vx_150_fault_log_entries"
I2C_FAULT = "Control board error: I2C bus 0 communication (no burner fault)"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _flush(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the store's queued save."""
    freezer.tick(15)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _saved(hass_storage: dict[str, Any], entry: MockConfigEntry) -> list[dict[str, Any]]:
    return hass_storage[history_store_key(entry.entry_id)]["data"]["entries"]


def _preload(hass_storage: dict[str, Any], entry: MockConfigEntry, raw: list[dict]) -> None:
    hass_storage[history_store_key(entry.entry_id)] = {
        "version": HISTORY_STORE_VERSION,
        "key": history_store_key(entry.entry_id),
        "data": {"entries": raw},
    }


def _fixture_entries() -> list[dict[str, Any]]:
    """The boiler's log as raw entries without log numbers, as they are saved."""
    return [{k: v for k, v in e.items() if k != "log_no"} for e in load_fixture("req_7_log.json")]


async def test_boiler_log_is_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The first read saves every entry, raw and without the boiler's numbering."""
    await _setup(hass, config_entry)
    await _flush(hass, freezer)
    assert _saved(hass_storage, config_entry) == _fixture_entries()
    data = config_entry.runtime_data.data
    assert len(data.history) == 28
    assert [e["log_no"] for e in data.history] == list(range(1, 29))
    assert hass.states.get(LOG_ENTRIES).attributes["saved_in_home_assistant"] == 28


async def test_history_outlives_a_cleared_log(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """A firmware update clears the boiler's log; the history and sensors keep it."""
    await _setup(hass, config_entry)
    fake_boiler.log = []
    await _poll(hass, config_entry)

    data = config_entry.runtime_data.data
    assert data.log == []
    assert len(data.history) == 28
    assert all(e["log_no"] is None for e in data.history)
    assert len(data.incidents) == 14
    assert hass.states.get(LAST_FAULT).state == I2C_FAULT
    assert hass.states.get(LAST_FAULT).attributes["log_no"] is None
    assert hass.states.get(LOG_ENTRIES).state == "0"
    assert hass.states.get(LOG_ENTRIES).attributes["saved_in_home_assistant"] == 28


async def test_history_is_loaded_at_startup(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """A history saved before a restart is there even when the boiler's log is empty."""
    _preload(hass_storage, config_entry, _fixture_entries())
    fake_boiler.log = []
    await _setup(hass, config_entry)
    assert len(config_entry.runtime_data.data.history) == 28
    assert hass.states.get(LAST_FAULT).state == I2C_FAULT


async def test_entries_already_saved_are_not_duplicated(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Reading the same entries again, after a restart, adds nothing."""
    _preload(hass_storage, config_entry, _fixture_entries())
    await _setup(hass, config_entry)
    assert len(config_entry.runtime_data.data.history) == 28
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(config_entry.runtime_data.data.history) == 28
    assert len(_saved(hass_storage, config_entry)) == 28


async def test_new_entries_after_a_clear_go_on_top(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An entry logged after a clear is the newest; the boiler numbers only what it holds."""
    await _setup(hass, config_entry)
    newest = fake_boiler.add_log_entry(Date="12/20/2026", Time="06:00:00", MajErr=1, SysErr=0)
    fake_boiler.log = [newest]
    await _poll(hass, config_entry)
    await _flush(hass, freezer)

    history = config_entry.runtime_data.data.history
    assert len(history) == 29
    assert history[0]["faults"] == ["Ignition trials exceeded"]
    assert history[0]["log_no"] == 1
    assert all(e["log_no"] is None for e in history[1:])
    assert len(_saved(hass_storage, config_entry)) == 29
    assert hass.states.get(LAST_FAULT).state.startswith("Ignition trials exceeded")


async def test_history_is_capped(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """The oldest entries go once the history is full."""
    with patch("custom_components.ibc_boiler.coordinator.HISTORY_MAX_ENTRIES", 30):
        await _setup(hass, config_entry)
        for minute in range(5):
            fake_boiler.add_log_entry(Date="12/20/2026", Time=f"06:0{minute}:00")
            await _poll(hass, config_entry)
    history = config_entry.runtime_data.data.history
    assert len(history) == 30
    assert history[0]["raw"]["Time"] == "06:04:00"


async def test_history_saved_on_unload(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Unloading writes the history at once rather than waiting for the queued save."""
    await _setup(hass, config_entry)
    assert history_store_key(config_entry.entry_id) not in hass_storage
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(_saved(hass_storage, config_entry)) == 28


async def test_history_in_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Diagnostics include the saved history, beyond what the boiler still holds."""
    await _setup(hass, config_entry)
    fake_boiler.log = []
    await _poll(hass, config_entry)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    assert diag["data"]["log"] == []
    assert len(diag["data"]["history"]) == 28
    assert diag["data"]["history"][0]["signature"] == "**REDACTED**"


async def test_history_removed_with_the_boiler(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Removing the boiler deletes its saved history."""
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert history_store_key(config_entry.entry_id) in hass_storage
    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert history_store_key(config_entry.entry_id) not in hass_storage


async def test_identical_snapshots_are_both_kept(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """The boiler can write the same snapshot twice (log entries 19 and 20 are); keep both.

    Here the second copy arrives a poll after the first, so it can only be
    told apart by its position.
    """
    await _setup(hass, config_entry)
    assert len(config_entry.runtime_data.data.history) == 28
    fake_boiler.add_log_entry(Date="12/20/2026", Time="06:00:00")
    await _poll(hass, config_entry)
    fake_boiler.add_log_entry()  # An exact copy of the entry above.
    await _poll(hass, config_entry)
    history = config_entry.runtime_data.data.history
    assert len(history) == 30
    assert history[0]["signature"] == history[1]["signature"]
    assert [e["log_no"] for e in history] == list(range(1, 31))


async def test_full_log_rotation_keeps_dropped_entries(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    """Once the boiler's log is full, entries it pushes out stay in the history."""
    fake_boiler.log = [
        {**fake_boiler.log[0], "Time": f"{i // 60:02d}:{i % 60:02d}:00"} for i in range(250)
    ]
    await _setup(hass, config_entry)
    fake_boiler.add_log_entry(Date="12/20/2026", Time="23:59:59")
    await _poll(hass, config_entry)
    history = config_entry.runtime_data.data.history
    assert len(fake_boiler.log) == 250
    assert len(history) == 251
    assert history[-1]["log_no"] is None
    assert history[0]["raw"]["Time"] == "23:59:59"
