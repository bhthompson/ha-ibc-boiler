"""Tests for ignition health: sampling the SIM between polls."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.ibc_boiler.api import IBCBoilerConnectionError
from custom_components.ibc_boiler.const import IGNITION_STORE_VERSION, ignition_store_key

from .conftest import FakeBoiler

FAILED = "sensor.ibc_vx_150_failed_ignition_trials"
LOCKOUTS = "sensor.ibc_vx_150_ignition_lockouts"
LAST = "sensor.ibc_vx_150_last_ignition_trials"
BURN = "sensor.ibc_vx_150_flame_current_last_burn"

IDLE = 0x07000000
CALLING = 0x27000000
VALVE_OPEN = 0x67000000
LIT = 0xE7000000
LOCKED_OUT = 0x27000006


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _wait(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    """Let the clock run, firing the timers that come due on the way."""
    for _ in range(int(seconds)):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def _serve(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    freezer: FrozenDateTimeFactory,
    word: int,
    seconds: float,
    flame_raw: int = 0,
) -> None:
    """Serve one SIM status word for a while."""
    fake_boiler.responses["ignition"].update(SIP_Status=word, SIP_FlameCurrent=flame_raw)
    await _wait(hass, freezer, seconds)


def _signed(word: int) -> int:
    return word - (1 << 32) if word & 0x80000000 else word


async def _start(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    freezer: FrozenDateTimeFactory,
    failed_trials: int = 0,
) -> None:
    """Run a start that lights after some failed trials, as the boiler does."""
    await _serve(hass, fake_boiler, freezer, CALLING, 15)
    for _ in range(failed_trials):
        await _serve(hass, fake_boiler, freezer, VALVE_OPEN, 3)
        await _serve(hass, fake_boiler, freezer, CALLING, 15)
    await _serve(hass, fake_boiler, freezer, _signed(LIT), 10, flame_raw=1530)


def _state(hass: HomeAssistant, entity_id: str) -> Any:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


async def test_counters_start_at_zero(
    hass: HomeAssistant, fake_boiler: FakeBoiler, config_entry: MockConfigEntry
) -> None:
    await _setup(hass, config_entry)
    assert _state(hass, FAILED).state == "0"
    assert _state(hass, FAILED).attributes["attempts"] == 0
    assert _state(hass, LOCKOUTS).state == "0"
    assert _state(hass, LAST).state == STATE_UNKNOWN
    assert _state(hass, BURN).state == STATE_UNKNOWN


async def test_start_with_a_failed_trial(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A start that lights on the second trial counts one failed trial, at once."""
    fake_boiler.responses["ignition"]["SIP_Status"] = IDLE
    await _setup(hass, config_entry)
    await _wait(hass, freezer, 6)
    await _start(hass, fake_boiler, freezer, failed_trials=1)

    assert _state(hass, FAILED).state == "1"
    assert _state(hass, FAILED).attributes["attempts"] == 1
    assert _state(hass, LOCKOUTS).state == "0"
    last = _state(hass, LAST)
    assert last.state == "2"
    assert last.attributes["result"] == "lit"
    assert last.attributes["failed_trials"] == 1
    assert last.attributes["flame_current_ua"] == 6.14
    saved = hass_storage[ignition_store_key(config_entry.entry_id)]["data"]
    assert saved["failed_trials"] == 1


async def test_burn_flame_current(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """When the flame goes out, the burn's average flame current is recorded."""
    fake_boiler.responses["ignition"]["SIP_Status"] = IDLE
    await _setup(hass, config_entry)
    await _start(hass, fake_boiler, freezer)
    await _serve(hass, fake_boiler, freezer, _signed(LIT), 60, flame_raw=1530)
    await _serve(hass, fake_boiler, freezer, IDLE, 6)
    burn = _state(hass, BURN)
    assert float(burn.state) == 6.14  # 1530 / 249
    assert burn.attributes["samples"] >= 14
    assert burn.attributes["min_ua"] == burn.attributes["max_ua"] == 6.14


async def test_lockout_cycle(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Each lockout counts its failed trials, and the SIM's retry is a new attempt."""
    fake_boiler.responses["ignition"]["SIP_Status"] = IDLE
    await _setup(hass, config_entry)
    for _ in range(2):
        await _serve(hass, fake_boiler, freezer, CALLING, 15)
        for _ in range(3):
            await _serve(hass, fake_boiler, freezer, VALVE_OPEN, 3)
            await _serve(hass, fake_boiler, freezer, CALLING, 15)
        await _serve(hass, fake_boiler, freezer, LOCKED_OUT, 300)
    assert _state(hass, FAILED).state == "6"
    assert _state(hass, LOCKOUTS).state == "2"
    assert _state(hass, LAST).attributes["result"] == "lockout"


async def test_sampling_is_fast_only_during_a_start(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every 5 s when idle, every second while trying to light."""
    fake_boiler.responses["ignition"]["SIP_Status"] = IDLE
    await _setup(hass, config_entry)
    await _wait(hass, freezer, 6)
    fake_boiler.ignition_requests = 0
    await _wait(hass, freezer, 20)
    assert fake_boiler.ignition_requests in (4, 5)  # Plus none from the 30 s poll yet.

    await _serve(hass, fake_boiler, freezer, CALLING, 6)
    fake_boiler.ignition_requests = 0
    await _wait(hass, freezer, 10)
    assert fake_boiler.ignition_requests >= 9


async def test_counters_survive_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
) -> None:
    """Saved counters are loaded at startup, so the totals never go backwards."""
    hass_storage[ignition_store_key(config_entry.entry_id)] = {
        "version": IGNITION_STORE_VERSION,
        "key": ignition_store_key(config_entry.entry_id),
        "data": {
            "tracking_since": "2026-12-23T00:00:00+00:00",
            "attempts": 40,
            "failed_trials": 33,
            "lockouts": 11,
            "last_attempt": {"result": "lit", "trials": 1, "failed_trials": 0},
            "last_burn": {"average_ua": 6.15, "minutes": 41.9},
        },
    }
    await _setup(hass, config_entry)
    assert _state(hass, FAILED).state == "33"
    assert _state(hass, LOCKOUTS).state == "11"
    assert _state(hass, LAST).state == "1"
    assert _state(hass, BURN).state == "6.15"


async def test_sampling_backs_off_on_errors_and_stops_on_unload(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, config_entry)
    fake_boiler.fail_ignition = IBCBoilerConnectionError("timeout")
    await _wait(hass, freezer, 6)
    fake_boiler.ignition_requests = 0
    await _wait(hass, freezer, 25)
    assert fake_boiler.ignition_requests <= 1  # A 30 s back-off, not every 5 s.

    fake_boiler.fail_ignition = None
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    fake_boiler.ignition_requests = 0
    await _wait(hass, freezer, 60)
    assert fake_boiler.ignition_requests == 0


async def test_no_ignition_health_without_a_sim(
    hass: HomeAssistant,
    fake_boiler: FakeBoiler,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Boilers without a SIM get no ignition sensors and no extra requests."""
    fake_boiler.responses["boiler_info"].update(model="SL 20-115", sicc_module=False)
    await _setup(hass, config_entry)
    await _wait(hass, freezer, 20)
    assert fake_boiler.ignition_requests == 0
    assert hass.states.get("sensor.ibc_sl_20_115_failed_ignition_trials") is None
