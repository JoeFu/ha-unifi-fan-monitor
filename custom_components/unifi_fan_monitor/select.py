"""Who drives the fans: UniFi OS (ufcd) or Home Assistant."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import MODE_HOME_ASSISTANT, MODE_UNIFI_OS
from .coordinator import UnifiFanMonitorConfigEntry, UnifiFanMonitorCoordinator
from .entity import UnifiFanMonitorEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiFanMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the control mode select when fan control is turned on."""
    coordinator = entry.runtime_data
    if coordinator.can_control():
        async_add_entities([FanControlSelect(coordinator)])


class FanControlSelect(UnifiFanMonitorEntity, SelectEntity):
    """UniFi OS: ufcd runs as usual. Home Assistant: ufcd is stopped."""

    _attr_translation_key = "fan_control"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UnifiFanMonitorCoordinator) -> None:
        super().__init__(coordinator, "fan_control")
        self._attr_options = [MODE_UNIFI_OS, MODE_HOME_ASSISTANT]

    @property
    def current_option(self) -> str:
        return MODE_HOME_ASSISTANT if self.coordinator.manual else MODE_UNIFI_OS

    async def async_select_option(self, option: str) -> None:
        """Hand the fans to Home Assistant (at their current speeds) or back."""
        await self.coordinator.async_set_manual(option == MODE_HOME_ASSISTANT)
