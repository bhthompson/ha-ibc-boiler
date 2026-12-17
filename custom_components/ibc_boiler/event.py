"""Fault events for the IBC Boiler integration.

Fault log: each new incident in the boiler's own fault log fires one event.
The boiler often logs two snapshots of one fault in the same second; those
are merged into one event.

Fault alert: fires when a live fault starts. The boiler does not log every
fault (ignition lockouts are missing from its log), so this is the one to
use for notifications.

Both show up in the logbook and can trigger automations.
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

# "other": the boiler set an error code but no error bits.
ALERT_EVENT_TYPES = ["major_error", "minor_error", "system_error", "other"]

FAULT_ALERT = EventEntityDescription(
    key="fault_alert",
    translation_key="fault_alert",
    event_types=ALERT_EVENT_TYPES,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IBCBoilerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the fault event entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            IBCBoilerFaultLogEvent(coordinator, FAULT_LOG),
            IBCBoilerFaultAlertEvent(coordinator, FAULT_ALERT),
        ]
    )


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
        # A failed poll notifies entities again with the previous data.
        incidents = (
            self.coordinator.data.new_incidents if self.coordinator.last_update_success else []
        )
        for entry in incidents:
            severity = entry.get("severity")
            event_type = severity if severity in EVENT_TYPES else "info"
            self._trigger_event(event_type, event_attributes(entry))
            # Write each event, or only the last of several would be recorded.
            self.async_write_ha_state()
        super()._handle_coordinator_update()


class IBCBoilerFaultAlertEvent(IBCBoilerEntity, EventEntity):
    """Fires when a live fault starts."""

    async def async_added_to_hass(self) -> None:
        """Alert on a fault that was already active at the first poll."""
        await super().async_added_to_hass()
        self._fire_alert()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Fire an event if a fault started at this poll."""
        self._fire_alert()
        super()._handle_coordinator_update()

    @callback
    def _fire_alert(self) -> None:
        # A failed poll notifies entities again with the previous data.
        if not self.coordinator.last_update_success:
            return
        alert = self.coordinator.data.fault_alert
        if alert is None:
            return
        attrs = {key: value for key, value in alert.items() if key != "severity"}
        self._trigger_event(alert["severity"], attrs)
        self.async_write_ha_state()
