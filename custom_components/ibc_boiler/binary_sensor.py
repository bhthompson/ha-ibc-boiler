"""Binary sensors for the IBC Boiler integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import IBCBoilerConfigEntry, IBCBoilerData
from .entity import IBCBoilerEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class IBCBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes an IBC boiler binary sensor."""

    is_on_fn: Callable[[IBCBoilerData], bool | None]


def _fault(data: IBCBoilerData) -> bool:
    status = data.status
    return bool(
        (status.get("MajorError") or 0)
        or (status.get("MinorError") or 0)
        or (status.get("SystemError") or 0)
        or (status.get("ErrorCode") or 0)
    )


def _burner(data: IBCBoilerData) -> bool | None:
    mbh = data.status.get("MBH")
    return None if mbh is None else mbh > 0


def _pump(data: IBCBoilerData) -> bool | None:
    pumps = data.status.get("Pumps")
    return None if pumps is None else bool(pumps)


BINARY_SENSORS: tuple[IBCBinarySensorEntityDescription, ...] = (
    IBCBinarySensorEntityDescription(
        key="fault",
        translation_key="fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=_fault,
    ),
    IBCBinarySensorEntityDescription(
        key="warning",
        translation_key="warning",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda data: bool(data.status.get("WarnFlags") or 0),
    ),
    IBCBinarySensorEntityDescription(
        key="burner",
        translation_key="burner",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=_burner,
    ),
    IBCBinarySensorEntityDescription(
        key="pump",
        translation_key="pump",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=_pump,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IBCBoilerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors for a boiler."""
    coordinator = entry.runtime_data
    async_add_entities(IBCBoilerBinarySensor(coordinator, d) for d in BINARY_SENSORS)


class IBCBoilerBinarySensor(IBCBoilerEntity, BinarySensorEntity):
    """A boiler binary sensor."""

    entity_description: IBCBinarySensorEntityDescription

    @property
    def is_on(self) -> bool | None:
        """Return the sensor state."""
        return self.entity_description.is_on_fn(self.coordinator.data)
