"""Data update coordinator for the IBC Boiler integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ERROR_LOG_MAX_INDEX, IBCBoilerClient, IBCBoilerError
from .const import DOMAIN, SCAN_INTERVAL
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

_LOGGER = logging.getLogger(__name__)

type IBCBoilerConfigEntry = ConfigEntry[IBCBoilerCoordinator]

# A live fault that clears and comes back within this time is the same fault.
# After an ignition lockout the boiler retries every few minutes, clearing the
# fault for about a minute each time; this keeps that to a single alert.
FAULT_REARM = timedelta(minutes=30)


@dataclass
class IBCBoilerData:
    """One poll of the boiler."""

    status: dict[str, Any]
    detail: dict[str, Any]
    sensors: dict[str, Any]
    usage: dict[str, Any]
    # Decoded fault log, newest first (index 0 is the boiler's log entry 1).
    log: list[dict[str, Any]] = field(default_factory=list)
    # The same log with snapshots of one incident merged, newest first.
    incidents: list[dict[str, Any]] = field(default_factory=list)
    # Incidents that appeared since the previous poll, oldest first.
    new_incidents: list[dict[str, Any]] = field(default_factory=list)
    # Ignition module (SIM) state, request 44; empty for boilers without one.
    ignition: dict[str, Any] = field(default_factory=dict)
    # Set when a live fault started at this poll (see FAULT_REARM), else None.
    fault_alert: dict[str, Any] | None = None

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
        # When each live fault name was last seen active.
        self._fault_seen: dict[str, datetime] = {}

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

        return IBCBoilerData(
            status=status,
            detail=detail,
            sensors=sensors,
            usage=usage,
            log=list(self._log or []),
            incidents=group_log_incidents(self._log or []),
            new_incidents=new_incidents,
            ignition=ignition,
            fault_alert=self._fault_alert(status, ignition.get("SIP_Status")),
        )

    def _fault_alert(self, status: dict[str, Any], sim_status: int | None) -> dict[str, Any] | None:
        """Return alert details if a live fault started at this poll.

        The boiler's own log does not record every fault (ignition lockouts,
        for one, are missing from it), so alerts come from the live bits.
        A fault already active when Home Assistant starts is alerted too.
        """
        now = dt_util.utcnow()
        faults = live_faults(status, sim_status, self.model)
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

    async def _async_fetch_entry(self, index: int) -> dict[str, Any]:
        """Fetch and decode one log entry (1 = newest)."""
        raw = await self.client.async_get_log_entry(index)
        return decode_log_entry(raw, self.model, dt_util.get_default_time_zone())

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
