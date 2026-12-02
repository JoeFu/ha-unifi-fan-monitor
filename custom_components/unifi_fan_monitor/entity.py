"""Base entity for UniFi Fan Monitor."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import UnifiFanMonitorCoordinator


class UnifiFanMonitorEntity(CoordinatorEntity[UnifiFanMonitorCoordinator]):
    """An entity attached to the monitored console."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: UnifiFanMonitorCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        sensors = coordinator.data.sensors
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=sensors.hostname or entry.title,
            manufacturer="Ubiquiti",
            model=sensors.model or "UniFi OS console",
            sw_version=sensors.firmware,
        )
