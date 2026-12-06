"""Data update coordinator for the IBC Boiler integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ERROR_LOG_MAX_INDEX, IBCBoilerClient, IBCBoilerError
from .const import DOMAIN, SCAN_INTERVAL
from .decode import decode_log_entry, group_log_incidents, same_incident

_LOGGER = logging.getLogger(__name__)

type IBCBoilerConfigEntry = ConfigEntry[IBCBoilerCoordinator]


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

    @property
    def model(self) -> str | None:
        """Return the boiler model string, e.g. 'VX 150'."""
        return self.info.get("model")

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
        )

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
