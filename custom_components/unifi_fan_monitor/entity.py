"""Base entity for UniFi Fan Monitor."""

from __future__ import annotations

import re

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import UnifiFanMonitorCoordinator

_PSU = re.compile(r"psu(\d+)$")


def chip_label(chip_name: str) -> str:
    """A short label for a named hwmon chip, or "" for the unnamed board chip."""
    if not chip_name:
        return ""
    if match := _PSU.search(chip_name):
        return f"PSU {match.group(1)}"
    return chip_name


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
