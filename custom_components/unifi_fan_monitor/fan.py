"""One fan entity per PWM channel, created only when fan control is turned on."""

from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import (
    UnifiFanMonitorConfigEntry,
    UnifiFanMonitorCoordinator,
    raw_to_percentage,
)
from .entity import UnifiFanMonitorEntity, chip_label
from .remote import HwmonReading

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiFanMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a fan for every PWM channel the console reported at setup."""
    coordinator = entry.runtime_data
    if not coordinator.can_control():
        return
    readings = coordinator.data.sensors.readings
    stopped = {
        (r.chip, r.index) for r in readings.values() if r.kind == "fan" and r.value == 0
    }
    async_add_entities(
        UnifiFan(coordinator, reading, (reading.chip, reading.index) not in stopped)
        for reading in readings.values()
        if reading.kind == "pwm"
    )


class UnifiFan(UnifiFanMonitorEntity, FanEntity):
    """A PWM channel. Setting its speed takes the fans from UniFi OS."""

    _attr_supported_features = FanEntityFeature.SET_SPEED
    _attr_speed_count = 100
    _attr_icon = "mdi:fan"

    def __init__(
        self,
        coordinator: UnifiFanMonitorCoordinator,
        reading: HwmonReading,
        enabled: bool,
    ) -> None:
        super().__init__(coordinator, f"fan_{reading.key}")
        self._key = reading.key
        label = chip_label(reading.chip_name)
        self._attr_name = (
            f"{label} fan {reading.index}" if label else f"Fan {reading.index}"
        )
        self._attr_entity_registry_enabled_default = enabled

    @property
    def _reading(self) -> HwmonReading | None:
        return self.coordinator.data.sensors.readings.get(self._key)

    @property
    def available(self) -> bool:
        return super().available and self._reading is not None

    @property
    def percentage(self) -> int | None:
        reading = self._reading
        return None if reading is None else raw_to_percentage(reading.value)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        reading = self._reading
        if reading is None:
            return None
        return {
            "raw_pwm": int(reading.value),
            "minimum_percentage": raw_to_percentage(self.coordinator.min_raw),
        }

    async def async_set_percentage(self, percentage: int) -> None:
        """Hold this fan at a speed; anything under the minimum is raised to it."""
        await self.coordinator.async_set_speed(self._key, percentage)
