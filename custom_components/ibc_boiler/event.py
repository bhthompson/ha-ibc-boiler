"""Fault log events for the IBC Boiler integration.

Each new incident in the boiler's own fault log fires one event, so faults
show up in the logbook and can trigger automations (for example a
notification). The boiler often logs two snapshots of one fault in the same
second; those are merged into one event.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import IBCBoilerConfigEntry
from .entity import IBCBoilerEntity

PARALLEL_UPDATES = 0

EVENT_TYPES = ["major_error", "minor_error", "system_error", "info"]

# Decoded log keys passed along as event attributes.
EVENT_ATTRIBUTE_KEYS = (
    "log_no",
    "log_nos",
    "snapshots",
    "description",
    "faults",
    "sim_status",
    "sim_status_raw",
    "flame_current_ua",
    "inlet_temp_c",
    "outlet_temp_c",
    "board_temp_c",
    "inlet_pressure_psi",
    "fan_rpm",
    "fan_target_rpm",
    "heat_output_mbh",
)

FAULT_LOG = EventEntityDescription(
    key="fault_log",
    translation_key="fault_log",
    event_types=EVENT_TYPES,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IBCBoilerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the fault log event entity."""
    async_add_entities([IBCBoilerFaultLogEvent(entry.runtime_data, FAULT_LOG)])


def event_attributes(entry: dict[str, Any]) -> dict[str, Any]:
    """Build event attributes from a decoded log entry."""
    attrs = {key: entry.get(key) for key in EVENT_ATTRIBUTE_KEYS}
    timestamp = entry.get("timestamp")
    attrs["logged_at"] = timestamp.isoformat() if timestamp else None
    return attrs


class IBCBoilerFaultLogEvent(IBCBoilerEntity, EventEntity):
    """Fires when the boiler writes a new fault log entry."""

    @callback
    def _handle_coordinator_update(self) -> None:
        """Fire an event for each new incident, oldest first."""
        for entry in self.coordinator.data.new_incidents:
            severity = entry.get("severity")
            event_type = severity if severity in EVENT_TYPES else "info"
            self._trigger_event(event_type, event_attributes(entry))
            # Write each event, or only the last of several would be recorded.
            self.async_write_ha_state()
        super()._handle_coordinator_update()
