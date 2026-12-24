"""Ignition attempts and burns, followed through the SIM status word.

The coordinator samples the SIM ignition module (request 44) every few
seconds, and every second while it is trying to light, and feeds each sample
to an IgnitionTracker. A normal start, as recorded on a VX 150:

    0x07000000  idle
    0x27000000  calling for heat (purge, about 15 s)
    0xE7000000  calling, gas valve open, flame detected: lit

A failed trial opens the valve (0x67000000) for 2 to 5 s without a flame and
closes it again; the SIM tries three times, then locks out with "max trials"
(0x04) set for about five minutes before it tries again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .decode import flame_current_ua

SIM_MAX_TRIALS = 0x00000004
SIM_CALL = 0x20000000
SIM_VALVE = 0x40000000
SIM_FLAME = 0x80000000

# An attempt that neither lights nor locks out in this time is given up on.
ATTEMPT_TIMEOUT = timedelta(minutes=3)

# How an attempt ended.
LIT = "lit"
LOCKOUT = "lockout"
ABANDONED = "abandoned"  # The call ended first, e.g. the demand went away.
TIMED_OUT = "timed_out"


@dataclass
class IgnitionAttempt:
    """One try at lighting the burner, from the SIM's call to its result."""

    started: datetime
    trials: int = 0
    ended: datetime | None = None
    result: str | None = None
    # Flame current when the flame was first seen, in µA.
    flame_current_ua: float | None = None

    @property
    def failed_trials(self) -> int:
        """Return the trials that opened the gas valve without lighting."""
        return self.trials - 1 if self.result == LIT else self.trials

    def as_dict(self) -> dict[str, Any]:
        """Return the attempt as plain data, for storage and attributes."""
        return {
            "started": self.started.isoformat(),
            "ended": self.ended.isoformat() if self.ended else None,
            "result": self.result,
            "trials": self.trials,
            "failed_trials": self.failed_trials,
            "seconds": (self.ended - self.started).total_seconds() if self.ended else None,
            "flame_current_ua": self.flame_current_ua,
        }


@dataclass
class Burn:
    """One period with the flame on, and its flame current."""

    started: datetime
    ended: datetime | None = None
    samples: int = 0
    total_ua: float = 0.0
    min_ua: float | None = None
    max_ua: float | None = None

    def add(self, current_ua: float) -> None:
        """Add one flame current reading."""
        self.samples += 1
        self.total_ua += current_ua
        self.min_ua = current_ua if self.min_ua is None else min(self.min_ua, current_ua)
        self.max_ua = current_ua if self.max_ua is None else max(self.max_ua, current_ua)

    @property
    def average_ua(self) -> float | None:
        """Return the mean flame current, or None without readings."""
        return round(self.total_ua / self.samples, 2) if self.samples else None

    def as_dict(self) -> dict[str, Any]:
        """Return the burn as plain data, for storage and attributes."""
        return {
            "started": self.started.isoformat(),
            "ended": self.ended.isoformat() if self.ended else None,
            "minutes": (
                round((self.ended - self.started).total_seconds() / 60, 1) if self.ended else None
            ),
            "samples": self.samples,
            "average_ua": self.average_ua,
            "min_ua": self.min_ua,
            "max_ua": self.max_ua,
        }


@dataclass
class TrackerResult:
    """What one sample completed, if anything."""

    attempt: IgnitionAttempt | None = None
    burn: Burn | None = None


class IgnitionTracker:
    """Follows ignition attempts and burns through SIM status samples."""

    def __init__(self) -> None:
        """Start with no attempt or burn under way."""
        self.attempt: IgnitionAttempt | None = None
        self.burn: Burn | None = None
        self._valve_open = False

    @property
    def attempting(self) -> bool:
        """Return True while an attempt is under way (sample faster)."""
        return self.attempt is not None

    def feed(
        self, now: datetime, sim_status: int, flame_current_raw: int | float | None
    ) -> TrackerResult:
        """Take one sample; return an attempt or burn that it completed."""
        value = sim_status & 0xFFFFFFFF
        call = bool(value & SIM_CALL)
        valve = bool(value & SIM_VALVE)
        flame = bool(value & SIM_FLAME)
        max_trials = bool(value & SIM_MAX_TRIALS)
        current = flame_current_ua(flame_current_raw)
        result = TrackerResult()

        if flame:
            if self.burn is None:
                self.burn = Burn(started=now)
            if current is not None:
                self.burn.add(current)
        elif self.burn is not None:
            self.burn.ended = now
            result.burn, self.burn = self.burn, None

        if self.attempt is None:
            # A call without a flame or a lockout is a new attempt. A call
            # with the flame already on is a burn whose start was missed
            # (Home Assistant started mid-burn), not an attempt.
            if call and not flame and not max_trials:
                self.attempt = IgnitionAttempt(started=now, trials=int(valve))
                self._valve_open = valve
            return result

        attempt = self.attempt
        if valve and not self._valve_open:
            attempt.trials += 1
        self._valve_open = valve

        if flame:
            attempt.result = LIT
            # The valve opened and the flame lit between two samples.
            attempt.trials = max(attempt.trials, 1)
            attempt.flame_current_ua = current
        elif max_trials:
            attempt.result = LOCKOUT
        elif not call:
            attempt.result = ABANDONED
        elif now - attempt.started > ATTEMPT_TIMEOUT:
            attempt.result = TIMED_OUT
        else:
            return result

        attempt.ended = now
        result.attempt, self.attempt = attempt, None
        self._valve_open = False
        return result
