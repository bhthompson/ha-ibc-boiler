"""Tests for following ignition attempts and burns through the SIM status."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.ibc_boiler.ignition import (
    ABANDONED,
    LIT,
    LOCKOUT,
    TIMED_OUT,
    IgnitionTracker,
    TrackerResult,
)

# SIM status words as the real boiler reported them.
IDLE = 0x07000000
CALLING = 0x27000000
VALVE_OPEN = 0x67000000
LIT_WORD = 0xE7000000
LOCKED_OUT = 0x27000006

START = datetime(2026, 12, 17, 4, 40, 59, tzinfo=UTC)


def _run(
    tracker: IgnitionTracker, words: list[int], flame_raw: int = 0, step: float = 1.0
) -> list[TrackerResult]:
    """Feed one sample per word, a step apart; return the results with something in them."""
    results = []
    for i, word in enumerate(words):
        result = tracker.feed(START + timedelta(seconds=i * step), word, flame_raw)
        if result.attempt or result.burn:
            results.append(result)
    return results


def test_lit_on_the_first_trial() -> None:
    """The normal start from the capture: 16 s of purge, then the flame."""
    tracker = IgnitionTracker()
    results = _run(tracker, [IDLE] + [CALLING] * 16 + [LIT_WORD], flame_raw=795)
    attempt = results[0].attempt
    assert attempt.result == LIT
    assert attempt.trials == 1
    assert attempt.failed_trials == 0
    assert attempt.as_dict()["seconds"] == 16
    assert attempt.flame_current_ua == 3.19  # 795 / 249
    assert not tracker.attempting


def test_lit_on_the_second_trial() -> None:
    """A trial that opens the valve without a flame is a failed trial."""
    tracker = IgnitionTracker()
    words = [CALLING] * 15 + [VALVE_OPEN] * 3 + [CALLING] * 15 + [VALVE_OPEN, LIT_WORD]
    attempt = _run(tracker, words)[0].attempt
    assert attempt.result == LIT
    assert attempt.trials == 2
    assert attempt.failed_trials == 1


def test_valve_and_flame_in_one_sample_is_one_trial() -> None:
    tracker = IgnitionTracker()
    attempt = _run(tracker, [CALLING, CALLING, LIT_WORD])[0].attempt
    assert attempt.trials == 1


def test_lockout_after_three_trials() -> None:
    """The December lockout cycle: three failed trials, then max trials."""
    tracker = IgnitionTracker()
    trial = [VALVE_OPEN] * 3 + [CALLING] * 15
    words = [CALLING] * 15 + trial * 3 + [LOCKED_OUT]
    attempt = _run(tracker, words)[0].attempt
    assert attempt.result == LOCKOUT
    assert attempt.trials == 3
    assert attempt.failed_trials == 3


def test_locked_out_is_not_a_new_attempt_until_the_retry() -> None:
    """While max trials is set nothing starts; the SIM's retry starts a new attempt."""
    tracker = IgnitionTracker()
    _run(tracker, [CALLING, VALVE_OPEN, CALLING, LOCKED_OUT])
    assert not tracker.attempting
    assert _run(tracker, [LOCKED_OUT] * 300) == []
    assert not tracker.attempting
    _run(tracker, [CALLING])
    assert tracker.attempting


def test_call_ending_before_a_flame_is_abandoned() -> None:
    """The demand went away during purge: not a failure."""
    tracker = IgnitionTracker()
    attempt = _run(tracker, [CALLING] * 5 + [IDLE])[0].attempt
    assert attempt.result == ABANDONED
    assert attempt.failed_trials == 0


def test_an_attempt_that_never_ends_times_out() -> None:
    tracker = IgnitionTracker()
    results = _run(tracker, [CALLING] * 40, step=5)
    assert results[0].attempt.result == TIMED_OUT
    # Still calling, so the next sample starts again.
    assert tracker.attempting


def test_burn_flame_current_is_averaged() -> None:
    """Every sample with the flame on counts; the burn ends when the flame does."""
    tracker = IgnitionTracker()
    for i, raw in enumerate([747, 996, 1245]):  # 3, 4 and 5 µA
        assert tracker.feed(START + timedelta(seconds=5 * i), LIT_WORD, raw).burn is None
    burn = tracker.feed(START + timedelta(minutes=42), IDLE, 0).burn
    assert burn is not None
    assert burn.average_ua == pytest.approx(4.0)
    assert (burn.min_ua, burn.max_ua) == (3.0, 5.0)
    assert burn.as_dict()["minutes"] == 42.0
    assert burn.samples == 3


def test_starting_mid_burn_is_a_burn_not_an_attempt() -> None:
    """Home Assistant started while the burner was lit: no attempt to count."""
    tracker = IgnitionTracker()
    results = _run(tracker, [LIT_WORD] * 3 + [IDLE])
    assert len(results) == 1
    assert results[0].attempt is None
    assert results[0].burn.samples == 3


def test_signed_status_words() -> None:
    """The boiler sends the status word as a signed 32-bit integer."""
    tracker = IgnitionTracker()
    _run(tracker, [CALLING])
    attempt = tracker.feed(START + timedelta(seconds=20), -419430400, 800).attempt  # 0xE7000000
    assert attempt.result == LIT
