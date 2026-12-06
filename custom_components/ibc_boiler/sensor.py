"""Sensors for the IBC Boiler integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import IBCBoilerConfigEntry, IBCBoilerCoordinator, IBCBoilerData
from .decode import decode_faults, decode_warnings, flame_current_ua, flow_gpm, temp_c
from .entity import IBCBoilerEntity

PARALLEL_UPDATES = 0

# Home Assistant limits a state to 255 characters.
MAX_STATE_LENGTH = 255
NO_FAULTS = "None"
RECENT_FAULT_DAYS = 30

# Values copied from the newest incident into the "Last fault" attributes.
LOG_SNAPSHOT_KEYS = (
    "log_no",
    "log_nos",
    "snapshots",
    "severity",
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


@dataclass(frozen=True, kw_only=True)
class IBCSensorEntityDescription(SensorEntityDescription):
    """Describes an IBC boiler sensor."""

    value_fn: Callable[[IBCBoilerData, IBCBoilerCoordinator], Any]
    attrs_fn: Callable[[IBCBoilerData, IBCBoilerCoordinator], dict[str, Any] | None] | None = None
    # Created only if this returns True on the first poll (for optional probes).
    exists_fn: Callable[[IBCBoilerData], bool] | None = None


def _temp(source: str, key: str) -> Callable[[IBCBoilerData, IBCBoilerCoordinator], Any]:
    return lambda data, _: temp_c(getattr(data, source).get(key))


def _optional_probe(key: str) -> Callable[[IBCBoilerData], bool]:
    return lambda data: temp_c(data.sensors.get(key)) is not None


def _delta_t(data: IBCBoilerData, _: IBCBoilerCoordinator) -> float | None:
    supply = temp_c(data.status.get("SupplyT"))
    ret = temp_c(data.status.get("ReturnT"))
    if supply is None or ret is None:
        return None
    return supply - ret


def _heat_output(data: IBCBoilerData, _: IBCBoilerCoordinator) -> int | None:
    mbh = data.status.get("MBH")
    return None if mbh is None else int(mbh) * 1000


def _join(items: list[str]) -> str:
    text = ", ".join(items) if items else NO_FAULTS
    return text if len(text) <= MAX_STATE_LENGTH else text[: MAX_STATE_LENGTH - 1] + "…"


def _active_faults(data: IBCBoilerData, coordinator: IBCBoilerCoordinator) -> str:
    status = data.status
    return _join(
        decode_faults(
            status.get("MajorError"),
            status.get("MinorError"),
            status.get("SystemError"),
            coordinator.model,
        )
    )


def _active_faults_attrs(data: IBCBoilerData, coordinator: IBCBoilerCoordinator) -> dict[str, Any]:
    status = data.status
    return {
        "faults": decode_faults(
            status.get("MajorError"),
            status.get("MinorError"),
            status.get("SystemError"),
            coordinator.model,
        ),
        "boiler_error_text": status.get("Errors"),
        "error_code": status.get("ErrorCode"),
        "major_error_bits": status.get("MajorError"),
        "minor_error_bits": status.get("MinorError"),
        "system_error_bits": status.get("SystemError"),
    }


def _active_warnings(data: IBCBoilerData, _: IBCBoilerCoordinator) -> str:
    return _join(decode_warnings(data.status.get("WarnFlags")))


def _active_warnings_attrs(data: IBCBoilerData, _: IBCBoilerCoordinator) -> dict[str, Any]:
    return {
        "warnings": decode_warnings(data.status.get("WarnFlags")),
        "boiler_warning_text": data.status.get("Warnings"),
        "warning_bits": data.status.get("WarnFlags"),
    }


def _last_fault(data: IBCBoilerData, _: IBCBoilerCoordinator) -> str | None:
    return _join([data.incidents[0]["description"]]) if data.incidents else None


def _last_fault_attrs(data: IBCBoilerData, _: IBCBoilerCoordinator) -> dict[str, Any] | None:
    if not data.incidents:
        return None
    newest = data.incidents[0]
    attrs = {key: newest.get(key) for key in LOG_SNAPSHOT_KEYS}
    attrs["logged_at"] = newest["timestamp"].isoformat() if newest.get("timestamp") else None
    return attrs


def _last_fault_time(data: IBCBoilerData, _: IBCBoilerCoordinator) -> datetime | None:
    return data.incidents[0].get("timestamp") if data.incidents else None


def _recent_incidents(data: IBCBoilerData) -> list[dict[str, Any]]:
    since = dt_util.now() - timedelta(days=RECENT_FAULT_DAYS)
    return [i for i in data.incidents if i.get("timestamp") and i["timestamp"] >= since]


def _recent_faults(data: IBCBoilerData, _: IBCBoilerCoordinator) -> int:
    return len(_recent_incidents(data))


def _recent_faults_attrs(data: IBCBoilerData, _: IBCBoilerCoordinator) -> dict[str, Any]:
    recent = _recent_incidents(data)
    return {
        "days": RECENT_FAULT_DAYS,
        "major_errors": sum(i["severity"] == "major_error" for i in recent),
        "minor_errors": sum(i["severity"] == "minor_error" for i in recent),
        "control_board_errors": sum(i["severity"] == "system_error" for i in recent),
    }


def _temperature(key: str, source: str, field: str, **kwargs: Any) -> IBCSensorEntityDescription:
    return IBCSensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_temp(source, field),
        **kwargs,
    )


def _counter(
    key: str, field: str, *, hours: bool = False, **kwargs: Any
) -> IBCSensorEntityDescription:
    return IBCSensorEntityDescription(
        key=key,
        translation_key=key,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.DURATION if hours else None,
        native_unit_of_measurement=UnitOfTime.HOURS if hours else None,
        value_fn=lambda data, _: data.usage.get(field),
        **kwargs,
    )


SENSORS: tuple[IBCSensorEntityDescription, ...] = (
    IBCSensorEntityDescription(
        key="status",
        translation_key="status",
        value_fn=lambda data, _: data.status.get("Status"),
    ),
    _temperature("supply_temperature", "status", "SupplyT"),
    _temperature("return_temperature", "status", "ReturnT"),
    _temperature("target_temperature", "status", "TargetT"),
    _temperature("flue_temperature", "status", "StackT"),
    _temperature("outdoor_temperature", "sensors", "OutdoorTemp"),
    _temperature(
        "board_temperature",
        "sensors",
        "BoardTemp",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    _temperature(
        "indoor_temperature", "sensors", "IndoorTemp", exists_fn=_optional_probe("IndoorTemp")
    ),
    _temperature("air_temperature", "sensors", "AirTemp", exists_fn=_optional_probe("AirTemp")),
    _temperature(
        "secondary_loop_temperature",
        "sensors",
        "SecLoopTemp",
        exists_fn=_optional_probe("SecLoopTemp"),
    ),
    _temperature("dhw_temperature", "sensors", "DHWTemp", exists_fn=_optional_probe("DHWTemp")),
    _temperature(
        "vessel_temperature", "sensors", "VesselTemp", exists_fn=_optional_probe("VesselTemp")
    ),
    IBCSensorEntityDescription(
        key="delta_t",
        translation_key="delta_t",
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_delta_t,
    ),
    IBCSensorEntityDescription(
        key="heat_output",
        translation_key="heat_output",
        # No device class: HA's power class does not accept BTU/h, and
        # BTU/h is how this boiler (and its installers) rate output.
        native_unit_of_measurement=UnitOfPower.BTU_PER_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_heat_output,
    ),
    IBCSensorEntityDescription(
        key="water_pressure",
        translation_key="water_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.PSI,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data, _: data.status.get("InletPressure"),
    ),
    IBCSensorEntityDescription(
        key="flow_rate",
        translation_key="flow_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.GALLONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data, _: flow_gpm(data.detail.get("FlowRate")),
    ),
    IBCSensorEntityDescription(
        key="fan_speed",
        translation_key="fan_speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data, _: data.detail.get("FanSpeed"),
    ),
    IBCSensorEntityDescription(
        key="fan_target_speed",
        translation_key="fan_target_speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data, _: data.detail.get("FanTarget"),
    ),
    IBCSensorEntityDescription(
        key="flame_current",
        translation_key="flame_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MICROAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        value_fn=lambda data, _: flame_current_ua(data.detail.get("SICC_Flame")),
    ),
    _counter("burner_hours", "BurnerOnHrs", hours=True),
    _counter("burner_starts", "Starts"),
    _counter("power_on_hours", "PowerOnHrs", hours=True, entity_category=EntityCategory.DIAGNOSTIC),
    _counter("lifetime_errors", "Errors", entity_category=EntityCategory.DIAGNOSTIC),
    IBCSensorEntityDescription(
        key="log_entries",
        translation_key="log_entries",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data, _: data.usage.get("LogEntries"),
    ),
    IBCSensorEntityDescription(
        key="active_faults",
        translation_key="active_faults",
        value_fn=_active_faults,
        attrs_fn=_active_faults_attrs,
    ),
    IBCSensorEntityDescription(
        key="active_warnings",
        translation_key="active_warnings",
        value_fn=_active_warnings,
        attrs_fn=_active_warnings_attrs,
    ),
    IBCSensorEntityDescription(
        key="last_fault",
        translation_key="last_fault",
        value_fn=_last_fault,
        attrs_fn=_last_fault_attrs,
    ),
    IBCSensorEntityDescription(
        key="recent_faults",
        translation_key="recent_faults",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_recent_faults,
        attrs_fn=_recent_faults_attrs,
    ),
    IBCSensorEntityDescription(
        key="last_fault_time",
        translation_key="last_fault_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_last_fault_time,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IBCBoilerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors for a boiler."""
    coordinator = entry.runtime_data
    async_add_entities(
        IBCBoilerSensor(coordinator, description)
        for description in SENSORS
        if description.exists_fn is None or description.exists_fn(coordinator.data)
    )


class IBCBoilerSensor(IBCBoilerEntity, SensorEntity):
    """A boiler sensor."""

    entity_description: IBCSensorEntityDescription

    @property
    def suggested_unit_of_measurement(self) -> str | None:
        """Show temperature differences in the user's unit system.

        HA converts temperatures to the unit system automatically but not
        temperature deltas, which would otherwise stay in °C for °F users.
        """
        if self.entity_description.device_class == SensorDeviceClass.TEMPERATURE_DELTA:
            return self.hass.config.units.temperature_unit
        return super().suggested_unit_of_measurement

    @property
    def native_value(self) -> Any:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data, self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return decoded detail for fault sensors."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data, self.coordinator)
