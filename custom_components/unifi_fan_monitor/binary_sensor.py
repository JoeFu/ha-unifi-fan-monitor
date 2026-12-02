"""Whether UniFi OS's own fan daemon (ufcd) is running."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import UnifiFanMonitorConfigEntry, UnifiFanMonitorCoordinator
from .entity import UnifiFanMonitorEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiFanMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the ufcd sensor when the console has that service."""
    coordinator = entry.runtime_data
    state = coordinator.data.sensors.ufcd_state
    if state is not None and state != "missing":
        async_add_entities([StockFanDaemonSensor(coordinator)])


class StockFanDaemonSensor(UnifiFanMonitorEntity, BinarySensorEntity):
    """On while ufcd.service is active, i.e. UniFi OS is driving the fans."""

    _attr_name = "Stock fan daemon (ufcd)"
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: UnifiFanMonitorCoordinator) -> None:
        super().__init__(coordinator, "ufcd_running")

    @property
    def is_on(self) -> bool | None:
        state = self.coordinator.data.sensors.ufcd_state
        if state is None:
            return None
        return state == "active"

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"systemd_state": self.coordinator.data.sensors.ufcd_state}
