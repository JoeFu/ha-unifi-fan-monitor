"""Temperature, fan speed and PWM sensors."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import UnifiFanMonitorConfigEntry, UnifiFanMonitorCoordinator
from .entity import UnifiFanMonitorEntity
from .remote import HwmonReading

PARALLEL_UPDATES = 0

# A sensor reading below this at setup is almost certainly not wired to anything
# (the Dream Wall's g1320_psu0 reports 3.6 °C); it starts disabled.
IMPLAUSIBLE_TEMPERATURE = 10.0

_PSU = re.compile(r"psu(\d+)$")


def _chip_label(chip_name: str) -> str:
    if not chip_name:
        return ""
    if match := _PSU.search(chip_name):
        return f"PSU {match.group(1)}"
    return chip_name


def _reading_name(reading: HwmonReading, temps_in_chip: int) -> str:
    label = _chip_label(reading.chip_name)
    i = reading.index
    if reading.kind == "temp":
        if not label:
            return f"Board temperature {i}"
        return (
            f"{label} temperature" if temps_in_chip == 1 else f"{label} temperature {i}"
        )
    prefix = f"{label} fan" if label else "Fan"
    return f"{prefix} {i} speed" if reading.kind == "fan" else f"{prefix} {i} PWM"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UnifiFanMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create sensors for everything the console reported at setup."""
    coordinator = entry.runtime_data
    data = coordinator.data
    readings = data.sensors.readings
    temps_per_chip = Counter(r.chip for r in readings.values() if r.kind == "temp")
    stopped_fans = {
        (r.chip, r.index) for r in readings.values() if r.kind == "fan" and r.value == 0
    }

    entities: list[SensorEntity] = []
    if data.sensors.cpu_temperature is not None:
        entities.append(CpuTemperatureSensor(coordinator))

    for reading in readings.values():
        enabled = True
        if reading.kind == "temp":
            enabled = reading.value >= IMPLAUSIBLE_TEMPERATURE
        elif (reading.chip, reading.index) in stopped_fans:
            enabled = False
        entities.append(
            HwmonSensor(
                coordinator,
                reading,
                _reading_name(reading, temps_per_chip[reading.chip]),
                enabled,
            )
        )

    for disk in data.disks.values():
        if disk.status != "unsupported":
            entities.append(DiskTemperatureSensor(coordinator, disk.name))

    async_add_entities(entities)


class CpuTemperatureSensor(UnifiFanMonitorEntity, SensorEntity):
    """CPU temperature from `ubnt-systool cputemp`."""

    _attr_name = "CPU temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: UnifiFanMonitorCoordinator) -> None:
        super().__init__(coordinator, "cpu_temperature")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.sensors.cpu_temperature


class HwmonSensor(UnifiFanMonitorEntity, SensorEntity):
    """A temperature, fan speed or PWM value from /sys/class/hwmon."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: UnifiFanMonitorCoordinator,
        reading: HwmonReading,
        name: str,
        enabled: bool,
    ) -> None:
        super().__init__(coordinator, f"hwmon_{reading.key}")
        self._key = reading.key
        self._kind = reading.kind
        self._attr_name = name
        self._attr_entity_registry_enabled_default = enabled
        if reading.kind == "temp":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_suggested_display_precision = 1
        elif reading.kind == "fan":
            self._attr_native_unit_of_measurement = REVOLUTIONS_PER_MINUTE
            self._attr_icon = "mdi:fan"
        else:
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_suggested_display_precision = 0
            self._attr_icon = "mdi:fan-chevron-up"
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def _reading(self) -> HwmonReading | None:
        return self.coordinator.data.sensors.readings.get(self._key)

    @property
    def available(self) -> bool:
        return super().available and self._reading is not None

    @property
    def native_value(self) -> float | None:
        reading = self._reading
        if reading is None:
            return None
        if self._kind == "pwm":
            return round(reading.value / 255 * 100, 1)
        if self._kind == "fan":
            return int(reading.value)
        return reading.value

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        reading = self._reading
        if reading is None:
            return None
        attributes: dict[str, Any] = {"path": reading.path}
        if self._kind == "pwm":
            attributes["raw_pwm"] = int(reading.value)
        return attributes


class DiskTemperatureSensor(UnifiFanMonitorEntity, SensorEntity):
    """SMART temperature of a disk; unavailable while the disk sleeps."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: UnifiFanMonitorCoordinator, disk: str) -> None:
        super().__init__(coordinator, f"disk_{disk}_temperature")
        self._disk = disk
        self._attr_name = f"Disk {disk} temperature"

    @property
    def available(self) -> bool:
        disk = self.coordinator.data.disks.get(self._disk)
        return super().available and disk is not None and disk.temperature is not None

    @property
    def native_value(self) -> float | None:
        disk = self.coordinator.data.disks.get(self._disk)
        return disk.temperature if disk else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        disk = self.coordinator.data.disks.get(self._disk)
        if disk is None:
            return None
        return {"model": disk.model, "status": disk.status}
