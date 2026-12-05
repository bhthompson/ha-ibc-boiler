"""Base entity for the IBC Boiler integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import IBCBoilerCoordinator


class IBCBoilerEntity(CoordinatorEntity[IBCBoilerCoordinator]):
    """An entity that belongs to one boiler."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IBCBoilerCoordinator, description: EntityDescription) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        mac = coordinator.mac
        model = coordinator.model
        self._attr_unique_id = f"{mac}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            connections={(CONNECTION_NETWORK_MAC, mac)},
            manufacturer=MANUFACTURER,
            model=model,
            name=f"IBC {model}" if model else "IBC Boiler",
            sw_version=coordinator.info.get("fwversion"),
            configuration_url=f"http://{coordinator.client.host}/",
        )
