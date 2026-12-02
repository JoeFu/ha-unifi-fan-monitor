"""Polling coordinator for UniFi Fan Monitor."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_DISK_INTERVAL,
    CONF_SCAN_INTERVAL,
    DEFAULT_DISK_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
)
from .remote import (
    DISKS_SCRIPT,
    SENSORS_SCRIPT,
    DiskReading,
    SensorSnapshot,
    parse_disk_output,
    parse_sensor_output,
)
from .ssh import ReadOnlySshClient, SshAuthError, SshError, SshHostKeyError

type UnifiFanMonitorConfigEntry = ConfigEntry[UnifiFanMonitorCoordinator]


@dataclass(slots=True)
class MonitorData:
    """Latest readings from the console."""

    sensors: SensorSnapshot
    disks: dict[str, DiskReading] = field(default_factory=dict)


class UnifiFanMonitorCoordinator(DataUpdateCoordinator[MonitorData]):
    """Reads temperatures and fan speeds over SSH. Never writes to the device."""

    config_entry: UnifiFanMonitorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: UnifiFanMonitorConfigEntry,
        client: ReadOnlySshClient,
    ) -> None:
        scan = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan),
        )
        self.client = client
        self._disk_interval = int(
            entry.options.get(CONF_DISK_INTERVAL, DEFAULT_DISK_INTERVAL)
        )
        self._disks: dict[str, DiskReading] = {}
        self._last_disk_poll: float | None = None

    async def _async_update_data(self) -> MonitorData:
        try:
            sensors = parse_sensor_output(await self.client.run(SENSORS_SCRIPT))
            now = time.monotonic()
            if (
                self._last_disk_poll is None
                or now - self._last_disk_poll >= self._disk_interval
            ):
                self._disks = parse_disk_output(await self.client.run(DISKS_SCRIPT))
                self._last_disk_poll = now
        except SshHostKeyError as err:
            raise ConfigEntryAuthFailed(
                "The console's SSH host key changed. Re-authenticate to confirm the new key."
            ) from err
        except SshAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SshError as err:
            raise UpdateFailed(str(err)) from err

        if not sensors.readings and sensors.cpu_temperature is None:
            raise UpdateFailed("The console returned no hwmon readings")
        return MonitorData(sensors=sensors, disks=self._disks)
