"""Data update coordinator for the IBC Boiler integration."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ERROR_LOG_MAX_INDEX, IBCBoilerClient, IBCBoilerError
from .const import (
    DOMAIN,
    HISTORY_MAX_ENTRIES,
    HISTORY_STORE_VERSION,
    IGNITION_ATTEMPT_INTERVAL,
    IGNITION_ERROR_INTERVAL,
    IGNITION_IDLE_INTERVAL,
    IGNITION_STORE_VERSION,
    SCAN_INTERVAL,
    history_store_key,
    ignition_store_key,
)
from .decode import (
    decode_log_entry,
    decode_sim_faults,
    decode_sim_status,
    describe_fault,
    fault_severity,
    group_log_incidents,
    is_sim_model,
    live_faults,
    same_incident,
)
from .ignition import LOCKOUT, IgnitionTracker, TrackerResult

_LOGGER = logging.getLogger(__name__)

type IBCBoilerConfigEntry = ConfigEntry[IBCBoilerCoordinator]

# A live fault that clears and comes back within this time is the same fault.
# After an ignition lockout the boiler retries every few minutes, clearing the
# fault for about a minute each time; this keeps that to a single alert.
FAULT_REARM = timedelta(minutes=30)

# The ignition module (SIM) is calling for heat: its "burner on call" bit.
SIM_CALL = 0x20000000
# The controller's Status_Enum when it has no demand.
STATUS_STANDBY = 0
# How long the SIM must call while the controller is in Standby before it
# counts as stuck. Normally the call starts only after the controller leaves
# Standby and ends the moment a burn does, so they never overlap; in the
# December 2026 lockouts the call stayed on in Standby for over an hour.
STUCK_CALL_DELAY = timedelta(minutes=2)
STUCK_CALL_FAULT = "Ignition call without demand"


@dataclass
class IBCBoilerData:
    """One poll of the boiler."""

    status: dict[str, Any]
    detail: dict[str, Any]
    sensors: dict[str, Any]
    usage: dict[str, Any]
    # Decoded fault log, newest first (index 0 is the boiler's log entry 1).
    log: list[dict[str, Any]] = field(default_factory=list)
    # Every log entry Home Assistant has read, newest first, including ones
    # the boiler no longer holds; those have a log_no of None.
    history: list[dict[str, Any]] = field(default_factory=list)
    # The history with snapshots of one incident merged, newest first.
    incidents: list[dict[str, Any]] = field(default_factory=list)
    # Incidents that appeared since the previous poll, oldest first.
    new_incidents: list[dict[str, Any]] = field(default_factory=list)
    # Ignition module (SIM) state, request 44; empty for boilers without one.
    ignition: dict[str, Any] = field(default_factory=dict)
    # Set when a live fault started at this poll (see FAULT_REARM), else None.
    fault_alert: dict[str, Any] | None = None
    # The SIM has called for heat with the controller in Standby for at least
    # STUCK_CALL_DELAY; None when either status is unknown.
    stuck_call: bool | None = None
    # When the SIM started calling with the controller in Standby.
    stuck_call_since: datetime | None = None

    @property
    def sim_status(self) -> int | None:
        """Return the ignition module's live status word, if read."""
        return self.ignition.get("SIP_Status")


class IBCBoilerCoordinator(DataUpdateCoordinator[IBCBoilerData]):
    """Polls the boiler and tracks its fault log."""

    config_entry: IBCBoilerConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: IBCBoilerConfigEntry, client: IBCBoilerClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = client
        self.info: dict[str, Any] = {}
        self.site: dict[str, Any] = {}
        self._log: list[dict[str, Any]] | None = None
        self._log_count: int | None = None
        # Saved fault history: raw entries (without log_no) and their
        # decoded form, both newest first.
        self._history_store: Store[dict[str, Any]] = Store(
            hass, HISTORY_STORE_VERSION, history_store_key(entry.entry_id)
        )
        self._history_raw: list[dict[str, Any]] = []
        self._history: list[dict[str, Any]] = []
        # When each live fault name was last seen active.
        self._fault_seen: dict[str, datetime] = {}
        self._stuck_call_since: datetime | None = None
        # Ignition health, from sampling the SIM between polls.
        self._ignition_store: Store[dict[str, Any]] = Store(
            hass, IGNITION_STORE_VERSION, ignition_store_key(entry.entry_id)
        )
        self.ignition_health: dict[str, Any] = {}
        self._tracker = IgnitionTracker()
        self._ignition_job = HassJob(
            self._async_sample_ignition, "IBC boiler ignition sample", cancel_on_shutdown=True
        )
        self._ignition_unsub: CALLBACK_TYPE | None = None
        self._ignition_listeners: list[Callable[[], None]] = []
        self._ignition_stopped = False

    @property
    def model(self) -> str | None:
        """Return the boiler model string, e.g. 'VX 150'."""
        return self.info.get("model")

    @property
    def has_sim(self) -> bool:
        """Return True if the boiler has a SIM ignition module."""
        return bool(self.info.get("sicc_module")) or is_sim_model(self.model)

    @property
    def mac(self) -> str:
        """Return the boiler's MAC address, used for unique IDs."""
        return format_mac(self.site["mac"])

    async def _async_setup(self) -> None:
        """Fetch static boiler information once."""
        try:
            self.info = await self.client.async_get_boiler_info()
            self.site = await self.client.async_get_site()
        except IBCBoilerError as err:
            raise UpdateFailed(f"Error communicating with boiler: {err}") from err
        if not self._history_raw:
            saved = await self._history_store.async_load()
            self._set_history((saved or {}).get("entries", []))
        if self.has_sim and not self.ignition_health:
            saved = await self._ignition_store.async_load()
            self.ignition_health = saved or {
                "tracking_since": dt_util.utcnow().isoformat(),
                "attempts": 0,
                "failed_trials": 0,
                "lockouts": 0,
                "last_attempt": None,
                "last_burn": None,
            }

    async def async_shutdown(self) -> None:
        """Stop polling and sampling, and write what is saved now rather than later."""
        await super().async_shutdown()
        self._ignition_stopped = True
        if self._ignition_unsub is not None:
            self._ignition_unsub()
            self._ignition_unsub = None
        if self._history_raw:
            await self._history_store.async_save(self._history_data())
        if self.ignition_health:
            await self._ignition_store.async_save(self.ignition_health)

    @callback
    def async_start_ignition_sampling(self) -> None:
        """Start sampling the SIM between polls, on boilers that have one."""
        if self.has_sim and not self._ignition_stopped and self._ignition_unsub is None:
            self._ignition_unsub = async_call_later(
                self.hass, IGNITION_IDLE_INTERVAL, self._ignition_job
            )

    @callback
    def async_add_ignition_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call update when the ignition health changes; return a remover.

        Separate from the coordinator's listeners, which would also re-run
        everything that reacts to a poll (fault events, the gas total).
        """
        self._ignition_listeners.append(update)
        return lambda: self._ignition_listeners.remove(update)

    async def _async_sample_ignition(self, _now: datetime) -> None:
        """Read the SIM once, follow any start, and schedule the next read."""
        self._ignition_unsub = None
        delay = IGNITION_IDLE_INTERVAL
        try:
            ignition = await self.client.async_get_ignition()
        except IBCBoilerError as err:
            _LOGGER.debug("Could not sample the ignition module: %s", err)
            delay = IGNITION_ERROR_INTERVAL
        else:
            sim_status = ignition.get("SIP_Status")
            if isinstance(sim_status, int):
                result = self._tracker.feed(
                    dt_util.utcnow(), sim_status, ignition.get("SIP_FlameCurrent")
                )
                self._record_ignition(result)
                if self._tracker.attempting:
                    delay = IGNITION_ATTEMPT_INTERVAL
        if not self._ignition_stopped:
            self._ignition_unsub = async_call_later(self.hass, delay, self._ignition_job)

    def _record_ignition(self, result: TrackerResult) -> None:
        """Add a finished attempt or burn to the ignition health, and save it."""
        if result.attempt is None and result.burn is None:
            return
        health = self.ignition_health
        if (attempt := result.attempt) is not None:
            health["attempts"] += 1
            health["failed_trials"] += attempt.failed_trials
            health["lockouts"] += int(attempt.result == LOCKOUT)
            health["last_attempt"] = attempt.as_dict()
            if attempt.failed_trials:
                _LOGGER.info(
                    "Ignition %s after %d trials (%d failed)",
                    attempt.result,
                    attempt.trials,
                    attempt.failed_trials,
                )
        if result.burn is not None:
            health["last_burn"] = result.burn.as_dict()
        self._ignition_store.async_delay_save(lambda: self.ignition_health, 1)
        for update in list(self._ignition_listeners):
            update()

    async def _async_update_data(self) -> IBCBoilerData:
        """Fetch live data, then any new fault log entries."""
        try:
            status = await self.client.async_get_status()
            detail = await self.client.async_get_detail()
            sensors = await self.client.async_get_sensors()
            usage = await self.client.async_get_usage()
        except IBCBoilerError as err:
            raise UpdateFailed(f"Error communicating with boiler: {err}") from err

        ignition: dict[str, Any] = {}
        if self.has_sim:
            try:
                ignition = await self.client.async_get_ignition()
            except IBCBoilerError as err:
                # Only adds detail to faults and warnings; the rest still works.
                _LOGGER.debug("Could not read the ignition module status: %s", err)

        new_incidents: list[dict[str, Any]] = []
        try:
            new_incidents = await self._async_update_log(usage.get("LogEntries"))
        except IBCBoilerError as err:
            # Live data is still good; keep the previous log and retry next poll.
            _LOGGER.warning("Could not read the boiler fault log: %s", err)
        else:
            self._archive_log()

        history = self._current_history()
        sim_status = ignition.get("SIP_Status")
        stuck_call = self._update_stuck_call(status, sim_status)
        return IBCBoilerData(
            status=status,
            detail=detail,
            sensors=sensors,
            usage=usage,
            log=list(self._log or []),
            history=history,
            incidents=group_log_incidents(history),
            new_incidents=new_incidents,
            ignition=ignition,
            fault_alert=self._fault_alert(status, sim_status, stuck_call=bool(stuck_call)),
            stuck_call=stuck_call,
            stuck_call_since=self._stuck_call_since,
        )

    def _update_stuck_call(self, status: dict[str, Any], sim_status: int | None) -> bool | None:
        """Track the SIM calling for heat while the controller is in Standby.

        Returns whether it has done so for STUCK_CALL_DELAY, or None when the
        SIM or controller status is unknown (the timer then keeps running).
        """
        controller = status.get("Status_Enum")
        if not isinstance(sim_status, int) or controller is None:
            return None
        now = dt_util.utcnow()
        if controller == STATUS_STANDBY and sim_status & SIM_CALL:
            if self._stuck_call_since is None:
                self._stuck_call_since = now
        else:
            self._stuck_call_since = None
        return self._stuck_call_since is not None and (
            now - self._stuck_call_since >= STUCK_CALL_DELAY
        )

    def _fault_alert(
        self, status: dict[str, Any], sim_status: int | None, *, stuck_call: bool = False
    ) -> dict[str, Any] | None:
        """Return alert details if a live fault started at this poll.

        The boiler's own log does not record every fault (ignition lockouts,
        for one, are missing from it), so alerts come from the live bits.
        A fault already active when Home Assistant starts is alerted too.
        A stuck ignition call has no fault bit of its own but alerts as a fault.
        """
        now = dt_util.utcnow()
        faults = live_faults(status, sim_status, self.model)
        if stuck_call:
            faults.append(STUCK_CALL_FAULT)
        new = [
            name
            for name in faults
            if (seen := self._fault_seen.get(name)) is None or now - seen > FAULT_REARM
        ]
        for name in faults:
            self._fault_seen[name] = now
        if not new:
            return None

        major, minor, system = (
            status.get("MajorError"),
            status.get("MinorError"),
            status.get("SystemError"),
        )
        severity = fault_severity(major, minor, system)
        # The ignition module often says why, e.g. "no flame" behind
        # "Ignition trials exceeded"; add what the fault names do not cover.
        sim_extra = [name for name in decode_sim_faults(sim_status) if name not in faults]
        return {
            "severity": severity if severity != "none" else "other",
            "description": describe_fault(severity, faults, sim_extra),
            "faults": faults,
            "new_faults": new,
            "sim_status": decode_sim_status(sim_status) if sim_status is not None else [],
            "sim_status_raw": (
                f"0x{sim_status & 0xFFFFFFFF:08X}" if isinstance(sim_status, int) else None
            ),
            "error_code": status.get("ErrorCode"),
            "major_error_bits": major,
            "minor_error_bits": minor,
            "system_error_bits": system,
        }

    def _decode(self, raw: dict[str, Any]) -> dict[str, Any]:
        return decode_log_entry(raw, self.model, dt_util.get_default_time_zone())

    def _set_history(self, raw_entries: list[dict[str, Any]]) -> None:
        """Replace the saved history with these raw entries, newest first."""
        self._history_raw = raw_entries[:HISTORY_MAX_ENTRIES]
        self._history = [self._decode(raw) for raw in self._history_raw]

    def _history_data(self) -> dict[str, Any]:
        return {"entries": self._history_raw}

    def _archive_log(self) -> None:
        """Add the log entries the saved history lacks to its top, and save it.

        The boiler adds entries only at the top of its log and drops them from
        the bottom, so the part of its log already saved matches the top of
        the history, and the entries above that part are new. Entries are
        matched by position, not only content: the boiler sometimes writes
        two identical snapshots, and both are kept.
        """
        log = self._log or []
        signatures = [entry["signature"] for entry in log]
        saved = [entry["signature"] for entry in self._history[: len(log)]]
        new = next(k for k in range(len(log) + 1) if signatures[k:] == saved[: len(log) - k])
        if not new:
            return
        raw = [{k: v for k, v in entry["raw"].items() if k != "log_no"} for entry in log[:new]]
        self._history_raw = (raw + self._history_raw)[:HISTORY_MAX_ENTRIES]
        self._history = ([self._decode(r) for r in raw] + self._history)[:HISTORY_MAX_ENTRIES]
        self._history_store.async_delay_save(self._history_data, 10)

    def _current_history(self) -> list[dict[str, Any]]:
        """Return the history, numbered as the boiler numbers what it still holds.

        After archiving, the boiler's log is the top of the history.
        """
        held = (self._log or [])[: len(self._history)]
        return held + [{**entry, "log_no": None} for entry in self._history[len(held) :]]

    async def _async_fetch_entry(self, index: int) -> dict[str, Any]:
        """Fetch and decode one log entry (1 = newest)."""
        return self._decode(await self.client.async_get_log_entry(index))

    async def _async_update_log(self, count: Any) -> list[dict[str, Any]]:
        """Bring the local copy of the fault log up to date.

        Returns the incidents that are new since the last poll, oldest first.
        The first read and a read after the log was cleared return nothing,
        so restarting Home Assistant does not replay old faults as new events.
        """
        count = max(0, min(int(count or 0), ERROR_LOG_MAX_INDEX))
        previous = self._log

        if count == 0:
            self._log, self._log_count = [], 0
            return []

        if previous is None or self._log_count is None or count < self._log_count:
            # First read, or the log was cleared on the boiler: read it all.
            self._log = [await self._async_fetch_entry(i) for i in range(1, count + 1)]
            self._log_count = count
            return []

        # The count only grows until the log is full; once full, new entries
        # push old ones out without changing the count, so check entry 1.
        if count == self._log_count and count < ERROR_LOG_MAX_INDEX:
            return []

        newest_known = previous[0]["signature"] if previous else None
        fresh: list[dict[str, Any]] = []
        if count < ERROR_LOG_MAX_INDEX:
            # Not full yet, so the count grew by the number of new entries.
            # Counting, rather than reading down to the newest known entry,
            # keeps a new entry that is an exact copy of the one below it:
            # the boiler sometimes writes the same snapshot twice.
            added = count - self._log_count
            fresh = [await self._async_fetch_entry(i) for i in range(1, added + 1)]
            if newest_known is not None:
                below = await self._async_fetch_entry(added + 1)
                if below["signature"] != newest_known:
                    # Not the entry we knew: the log was replaced.
                    rest = [await self._async_fetch_entry(i) for i in range(added + 2, count + 1)]
                    fresh = [*fresh, below, *rest]
        else:
            for index in range(1, count + 1):
                entry = await self._async_fetch_entry(index)
                if entry["signature"] == newest_known:
                    break
                fresh.append(entry)

        if len(fresh) == count and newest_known is not None:
            # Never found the last entry we knew; the log changed under us.
            # Treat everything as already seen rather than flooding events.
            self._log, self._log_count = fresh, count
            return []

        # Older entries moved down the boiler's list; renumber to match it.
        merged = (fresh + previous)[:count]
        self._log = [{**entry, "log_no": i} for i, entry in enumerate(merged, start=1)]
        self._log_count = count
        new_incidents = group_log_incidents(fresh)
        if new_incidents and previous and same_incident(new_incidents[-1], previous[0]):
            # A later snapshot of the incident already reported last poll.
            new_incidents.pop()
        return list(reversed(new_incidents))
