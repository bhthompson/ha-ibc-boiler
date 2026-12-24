"""Sensors for the IBC Boiler integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import GAS_STORE_VERSION, gas_store_key
from .coordinator import IBCBoilerConfigEntry, IBCBoilerCoordinator, IBCBoilerData
from .decode import (
    decode_sim_status,
    flame_current_ua,
    flow_gpm,
    live_faults,
    live_warnings,
    temp_c,
)
from .entity import IBCBoilerEntity

PARALLEL_UPDATES = 0

# Home Assistant limits a state to 255 characters.
MAX_STATE_LENGTH = 255
NO_FAULTS = "None"
RECENT_FAULT_DAYS = 30

# The gas sensor integrates the firing rate between polls, but only across
# short gaps: longer than this, Home Assistant or the boiler was likely down
# and there is no way to know how much gas was used while blind.
GAS_GAP_LIMIT = timedelta(minutes=5)
# Decimal places of therms shown in the state (0.0001 thm = 10 BTU).
GAS_DECIMALS = 4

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


def _sim_status_attrs(data: IBCBoilerData) -> dict[str, Any]:
    sim = data.sim_status
    if not isinstance(sim, int):
        return {}
    return {"sim_status": decode_sim_status(sim), "sim_status_raw": f"0x{sim & 0xFFFFFFFF:08X}"}


def _active_faults(data: IBCBoilerData, coordinator: IBCBoilerCoordinator) -> str:
    return _join(live_faults(data.status, data.sim_status, coordinator.model))


def _active_faults_attrs(data: IBCBoilerData, coordinator: IBCBoilerCoordinator) -> dict[str, Any]:
    status = data.status
    return {
        "faults": live_faults(status, data.sim_status, coordinator.model),
        "boiler_error_text": status.get("Errors"),
        "error_code": status.get("ErrorCode"),
        "major_error_bits": status.get("MajorError"),
        "minor_error_bits": status.get("MinorError"),
        "system_error_bits": status.get("SystemError"),
        **_sim_status_attrs(data),
    }


def _active_warnings(data: IBCBoilerData, _: IBCBoilerCoordinator) -> str:
    return _join(live_warnings(data.status, data.sim_status))


def _active_warnings_attrs(data: IBCBoilerData, _: IBCBoilerCoordinator) -> dict[str, Any]:
    return {
        "warnings": live_warnings(data.status, data.sim_status),
        "boiler_warning_text": data.status.get("Warnings"),
        "warning_bits": data.status.get("WarnFlags"),
        **_sim_status_attrs(data),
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
        attrs_fn=lambda data, _: {"saved_in_home_assistant": len(data.history)},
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


def _last_attempt(coordinator: IBCBoilerCoordinator) -> dict[str, Any] | None:
    return coordinator.ignition_health.get("last_attempt")


def _last_burn(coordinator: IBCBoilerCoordinator) -> dict[str, Any] | None:
    return coordinator.ignition_health.get("last_burn")


def _without(record: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
    return {k: v for k, v in record.items() if k != key} if record else None


# Followed from the SIM between polls (see ignition.py), on SIM boilers only.
IGNITION_SENSORS: tuple[IBCSensorEntityDescription, ...] = (
    IBCSensorEntityDescription(
        key="failed_ignition_trials",
        translation_key="failed_ignition_trials",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda _, coordinator: coordinator.ignition_health.get("failed_trials"),
        attrs_fn=lambda _, coordinator: {
            "attempts": coordinator.ignition_health.get("attempts"),
            "tracking_since": coordinator.ignition_health.get("tracking_since"),
        },
    ),
    IBCSensorEntityDescription(
        key="ignition_lockouts",
        translation_key="ignition_lockouts",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda _, coordinator: coordinator.ignition_health.get("lockouts"),
        attrs_fn=lambda _, coordinator: {
            "tracking_since": coordinator.ignition_health.get("tracking_since"),
        },
    ),
    IBCSensorEntityDescription(
        key="last_ignition_trials",
        translation_key="last_ignition_trials",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda _, coordinator: (_last_attempt(coordinator) or {}).get("trials"),
        attrs_fn=lambda _, coordinator: _without(_last_attempt(coordinator), "trials"),
    ),
    IBCSensorEntityDescription(
        key="burn_flame_current",
        translation_key="burn_flame_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MICROAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda _, coordinator: (_last_burn(coordinator) or {}).get("average_ua"),
        attrs_fn=lambda _, coordinator: _without(_last_burn(coordinator), "average_ua"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IBCBoilerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors for a boiler."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        IBCBoilerSensor(coordinator, description)
        for description in SENSORS
        if description.exists_fn is None or description.exists_fn(coordinator.data)
    ]
    # Gas use is built from the firing rate, so only for boilers that report one.
    if coordinator.data.status.get("MBH") is not None:
        entities.append(IBCBoilerGasSensor(coordinator))
    if coordinator.has_sim:
        entities.extend(IBCBoilerIgnitionSensor(coordinator, d) for d in IGNITION_SENSORS)
    async_add_entities(entities)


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


class IBCBoilerIgnitionSensor(IBCBoilerSensor):
    """An ignition health sensor, updated as soon as a start or burn ends."""

    async def async_added_to_hass(self) -> None:
        """Also update when the coordinator records a start or burn."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_ignition_listener(self.async_write_ha_state)
        )


class IBCBoilerGasSensor(RestoreSensor, IBCBoilerEntity):
    """Cumulative gas use, integrated from the boiler's firing rate.

    Every poll reports the firing rate in MBH (thousands of BTU per hour).
    Between polls this sensor integrates that rate over the real elapsed
    time into a running total in therms (1 thm = 100,000 BTU), so the Energy
    dashboard can chart it like any other energy sensor. Note that this is
    gas *input*, estimated from the firing rate, not heat delivered, and not
    what the gas meter sees.

    The rate is integrated with the trapezoid rule, the average of the last
    and current MBH, rather than holding the previous rate: the boiler
    modulates between polls, so averaging the two readings approximates the
    average firing rate over the interval better than the last value alone.

    The total only integrates *good* readings and never goes down. A poll
    that failed or carried no MBH adds nothing; a gap since the last good
    reading longer than GAS_GAP_LIMIT adds nothing either, so downtime and
    blind spots are never counted as gas. The first reading after setup or
    restart only sets the baseline, so downtime is never filled in.

    The total is kept in two places. Home Assistant's restore state is saved
    only every 15 minutes and at shutdown, so after a crash it can be behind
    the last value the recorder stored. A total that comes back lower makes
    the statistics log a dip, and if it is more than 10% lower (likely while
    the total is still small) count a meter reset, which double-counts in the
    Energy dashboard. So the total is also saved to its own store each time it
    changes, which keeps it ahead of the recorder (that commits every few
    seconds), and setup takes the larger of the two.
    """

    def __init__(self, coordinator: IBCBoilerCoordinator) -> None:
        """Initialize the gas sensor."""
        super().__init__(
            coordinator,
            SensorEntityDescription(
                key="gas_used",
                translation_key="gas_used",
                device_class=SensorDeviceClass.ENERGY,
                native_unit_of_measurement=UnitOfEnergy.THERM,
                state_class=SensorStateClass.TOTAL_INCREASING,
                suggested_display_precision=2,
            ),
        )
        # The unrounded running total; the state shows it rounded.
        self._therms = 0.0
        # The last good MBH reading and when it was taken; None until one
        # arrives, so the first interval after setup adds nothing.
        self._last_mbh: float | None = None
        self._last_time: datetime | None = None
        self._store: Store[dict[str, float]] = Store(
            coordinator.hass, GAS_STORE_VERSION, gas_store_key(coordinator.config_entry.entry_id)
        )

    @property
    def native_value(self) -> float:
        """Return the accumulated gas use in therms.

        Rounded to 0.0001 thm (10 BTU), well below what the firing rate can
        resolve, so the history is not full of long float tails.
        """
        return round(self._therms, GAS_DECIMALS)

    async def async_added_to_hass(self) -> None:
        """Restore the accumulated total: the larger of restore state and the store."""
        await super().async_added_to_hass()
        totals = []
        last = await self.async_get_last_sensor_data()
        if last is not None and last.native_value is not None:
            totals.append(float(last.native_value))
        saved = await self._store.async_load()
        if saved is not None and saved.get("therms") is not None:
            totals.append(float(saved["therms"]))
        self._therms = max(totals, default=0.0)

    async def async_will_remove_from_hass(self) -> None:
        """Save the total now, rather than waiting on a pending write."""
        await self._store.async_save(self._stored())
        await super().async_will_remove_from_hass()

    def _stored(self) -> dict[str, float]:
        return {"therms": self._therms}

    @callback
    def _handle_coordinator_update(self) -> None:
        """Integrate the gas used since the last poll, save it, then write state."""
        if self._accumulate():
            # Queued before the state is written, so the store stays ahead
            # of what the recorder has.
            self._store.async_delay_save(self._stored)
        self.async_write_ha_state()

    def _accumulate(self) -> bool:
        """Add the gas used since the last good reading; return whether the total grew.

        A failed poll or a missing MBH adds nothing and leaves the baseline
        alone, so the next good reading can still integrate from it. A
        baseline that has gone stale (or the clock moving backwards) is
        replaced without adding anything: a gap never counts as gas.
        """
        now = dt_util.utcnow()
        data = self.coordinator.data if self.coordinator.last_update_success else None
        raw = data.status.get("MBH") if data is not None else None
        mbh = float(raw) if raw is not None else None

        if mbh is None:
            return False

        if self._last_mbh is None or self._last_time is None:
            # First good reading since setup or restart: set the baseline
            # without adding anything.
            self._last_mbh, self._last_time = mbh, now
            return False

        elapsed = now - self._last_time
        if elapsed.total_seconds() <= 0 or elapsed > GAS_GAP_LIMIT:
            # The clock jumped, or too much time passed to trust the old
            # baseline (Home Assistant or the boiler was down): re-baseline
            # here and add nothing for the gap.
            self._last_mbh, self._last_time = mbh, now
            return False

        # Trapezoid rule: average of the last and current firing rate.
        hours = elapsed.total_seconds() / 3600
        added = (self._last_mbh + mbh) / 2 * 1000 * hours / 100_000
        self._therms += added
        self._last_mbh, self._last_time = mbh, now
        return added > 0
