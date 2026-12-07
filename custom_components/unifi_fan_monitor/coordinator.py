"""Polling coordinator for UniFi Fan Monitor, and the opt-in fan control."""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ALLOW_CONTROL,
    CONF_DISK_INTERVAL,
    CONF_GUARD_TEMPERATURE,
    CONF_MIN_SPEED,
    CONF_SCAN_INTERVAL,
    DEFAULT_ALLOW_CONTROL,
    DEFAULT_DISK_INTERVAL,
    DEFAULT_GUARD_TEMPERATURE,
    DEFAULT_MIN_SPEED,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAILSAFE_POLLS,
    LOGGER,
    MIN_FAILSAFE_SECONDS,
)
from .remote import (
    DISKS_SCRIPT,
    RELEASE_SCRIPT,
    SENSORS_SCRIPT,
    ControlResult,
    DiskReading,
    SensorSnapshot,
    control_script,
    is_pwm_path,
    parse_control_output,
    parse_disk_output,
    parse_sensor_output,
)
from .ssh import ConsoleSshClient, SshAuthError, SshError, SshHostKeyError

type UnifiFanMonitorConfigEntry = ConfigEntry[UnifiFanMonitorCoordinator]

STORAGE_VERSION = 1

# Some PWM chips round what is written; allow that much difference on read-back.
PWM_TOLERANCE = 2

# Failures that happen before ufcd is stopped leave the console as it was.
_NOTHING_CHANGED = {
    "no_systemd",
    "no_ufcd",
    "no_systemd_run",
    "failsafe",
    "ufcd_running",
}


def _monotonic() -> float:
    return time.monotonic()


def control_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Where the manual-control state of one console is kept across restarts."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def raw_to_percentage(raw: float) -> int:
    """0..255 PWM to a whole percentage."""
    return round(raw * 100 / 255)


def percentage_to_raw(percentage: float) -> int:
    """A percentage to 0..255 PWM."""
    return round(percentage * 255 / 100)


class FanControlError(HomeAssistantError):
    """The console did not take a fan control command."""

    def __init__(
        self,
        reason: str,
        detail: str = "",
        sensors: SensorSnapshot | None = None,
    ) -> None:
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=f"control_{reason}",
            translation_placeholders={"detail": detail},
        )
        self.reason = reason
        self.detail = detail
        # What the console reported, when it got far enough to report anything.
        self.sensors = sensors

    @property
    def summary(self) -> str:
        """Short text for the log."""
        return f"{self.reason} {self.detail}".strip()


@dataclass(slots=True)
class MonitorData:
    """Latest readings from the console."""

    sensors: SensorSnapshot
    disks: dict[str, DiskReading] = field(default_factory=dict)


def _hottest(sensors: SensorSnapshot) -> float | None:
    temps = [r.value for r in sensors.readings.values() if r.kind == "temp"]
    if sensors.cpu_temperature is not None:
        temps.append(sensors.cpu_temperature)
    return max(temps, default=None)


def _current_pwm(sensors: SensorSnapshot) -> dict[str, int]:
    return {key: int(r.value) for key, r in sensors.readings.items() if r.kind == "pwm"}


def _readback_detail(
    paths: list[str], writes: dict[str, int], result: ControlResult
) -> str:
    """'pwm1 89 → 128, pwm1_enable=2' for each pwm file that did not take its value."""
    parts = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        got = result.pwm.get(path)
        text = f"{name} {writes[path]} → {'?' if got is None else got}"
        if (mode := result.pwm_enable.get(path)) is not None:
            text += f", {name}_enable={mode}"
        parts.append(text)
    return "; ".join(parts)


def _patched(sensors: SensorSnapshot, result: ControlResult) -> SensorSnapshot:
    """The snapshot with what the control script read back applied to it."""
    readings = dict(sensors.readings)
    by_path = {r.path: key for key, r in readings.items()}
    for path, value in result.pwm.items():
        if (key := by_path.get(path)) is not None:
            readings[key] = replace(readings[key], value=float(value))
    return replace(
        sensors,
        readings=readings,
        ufcd_state=result.ufcd_state or sensors.ufcd_state,
    )


class UnifiFanMonitorCoordinator(DataUpdateCoordinator[MonitorData]):
    """Reads temperatures and fan speeds over SSH.

    Writes to the console only when the user turned fan control on and then
    chose a fan speed: from then on every poll stops ufcd if it runs and
    rewrites the chosen PWM values, and once half of the console-side
    fail-safe timer has run out, renews it.
    """

    config_entry: UnifiFanMonitorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: UnifiFanMonitorConfigEntry,
        client: ConsoleSshClient,
    ) -> None:
        options = entry.options
        scan = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan),
        )
        self.client = client
        self._disk_interval = int(
            options.get(CONF_DISK_INTERVAL, DEFAULT_DISK_INTERVAL)
        )
        self._disks: dict[str, DiskReading] = {}
        self._last_disk_poll: float | None = None

        self.allow_control = bool(
            options.get(CONF_ALLOW_CONTROL, DEFAULT_ALLOW_CONTROL)
        )
        min_speed = float(options.get(CONF_MIN_SPEED, DEFAULT_MIN_SPEED))
        self.min_raw = min(255, math.ceil(min_speed * 255 / 100))
        self.guard_temperature = float(
            options.get(CONF_GUARD_TEMPERATURE, DEFAULT_GUARD_TEMPERATURE)
        )
        self.failsafe_seconds = max(MIN_FAILSAFE_SECONDS, FAILSAFE_POLLS * scan)
        self._armed_at: float | None = None  # when this process last armed it
        # A pwm file that read back another value and was written again.
        self.rewrites = 0
        self.last_rewrite: str | None = None
        self.manual = False
        self.targets: dict[str, int] = {}  # reading key -> PWM 0..255
        self._store = control_store(hass, entry.entry_id)
        self._control_lock = asyncio.Lock()

    async def async_load_control_state(self) -> None:
        """Restore whether Home Assistant was driving the fans before a restart."""
        stored = await self._store.async_load() or {}
        self.manual = bool(stored.get("manual"))
        self.targets = {
            str(key): int(value) for key, value in stored.get("targets", {}).items()
        }

    async def _async_save_control_state(self) -> None:
        await self._store.async_save({"manual": self.manual, "targets": self.targets})

    def can_control(self, sensors: SensorSnapshot | None = None) -> bool:
        """Whether fan control is turned on and the console can hand fans back."""
        if sensors is None:
            sensors = self.data.sensors
        return (
            self.allow_control
            and sensors.ufcd_state not in (None, "missing")
            and any(r.kind == "pwm" for r in sensors.readings.values())
        )

    async def _async_update_data(self) -> MonitorData:
        try:
            sensors = parse_sensor_output(await self.client.run(SENSORS_SCRIPT))
            now = _monotonic()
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
        if self.manual:
            sensors = await self._async_keep_control(sensors)
        return MonitorData(sensors=sensors, disks=self._disks)

    async def _async_keep_control(self, sensors: SensorSnapshot) -> SensorSnapshot:
        """Each poll in manual mode: hand back if needed, else reassert the speeds."""
        async with self._control_lock:
            if not self.manual:
                return sensors
            try:
                if not self.can_control(sensors):
                    LOGGER.info("Fan control is off; handing the fans back to UniFi OS")
                    return await self._async_release(sensors)
                hottest = _hottest(sensors)
                if hottest is not None and hottest >= self.guard_temperature:
                    LOGGER.warning(
                        "%.1f °C reached the %.0f °C limit; handing the fans back to UniFi OS",
                        hottest,
                        self.guard_temperature,
                    )
                    return await self._async_release(sensors)
                return await self._async_apply(sensors)
            except FanControlError as err:
                LOGGER.warning("Fan control failed: %s", err.summary)
                return err.sensors or sensors

    async def _async_run_control(self, script: str) -> ControlResult:
        try:
            return parse_control_output(await self.client.run(script))
        except SshError as err:
            raise FanControlError("connection", str(err)) from err

    async def _async_apply(self, sensors: SensorSnapshot) -> SensorSnapshot:
        """Stop ufcd and write self.targets; raise FanControlError on any failure."""
        writes: dict[str, int] = {}
        for key, value in self.targets.items():
            reading = sensors.readings.get(key)
            if reading is not None and is_pwm_path(reading.path):
                writes[reading.path] = value
        renew = (
            self._armed_at is None
            or _monotonic() - self._armed_at >= self.failsafe_seconds / 2
        )
        result = await self._async_run_control(
            control_script(writes, self.failsafe_seconds, renew)
        )
        if result.failsafe_seconds is not None:
            self._armed_at = _monotonic()
        if result.rewritten:
            self._note_rewrites(writes, result)
        patched = _patched(sensors, result)
        if result.error:
            raise FanControlError(result.error, sensors=patched)
        if result.failed:
            raise FanControlError(
                "write_failed", ", ".join(result.failed), sensors=patched
            )
        wrong = [
            path
            for path, value in writes.items()
            if abs(result.pwm.get(path, -255) - value) > PWM_TOLERANCE
        ]
        if wrong:
            raise FanControlError(
                "not_applied", _readback_detail(wrong, writes, result), sensors=patched
            )
        return patched

    def _note_rewrites(self, writes: dict[str, int], result: ControlResult) -> None:
        parts = []
        for path, (again, first) in result.rewritten.items():
            self.rewrites += again
            name = path.rsplit("/", 1)[-1]
            parts.append(
                f"{name} {writes.get(path, '?')}: read back {first}, written again "
                f"{again}x, now {result.pwm.get(path, '?')}"
            )
        self.last_rewrite = "; ".join(parts)
        LOGGER.info("Fan speed had to be written again: %s", self.last_rewrite)

    async def _async_release(self, sensors: SensorSnapshot) -> SensorSnapshot:
        """Start ufcd again and forget the manual speeds."""
        result = await self._async_run_control(RELEASE_SCRIPT)
        # Record the user's choice even if ufcd will not start: the fail-safe
        # timer then stays armed and keeps trying.
        if result.error in (None, "no_ufcd", "no_systemd", "ufcd_start"):
            self.manual = False
            self.targets = {}
            self._armed_at = None
            await self._async_save_control_state()
        patched = _patched(sensors, result)
        if result.error:
            raise FanControlError(result.error, sensors=patched)
        return patched

    async def async_set_speed(self, key: str, percentage: float) -> None:
        """Set one fan's speed; the first call takes the fans from UniFi OS."""
        value = max(self.min_raw, min(255, percentage_to_raw(percentage)))
        async with self._control_lock:
            sensors = self.data.sensors
            if not self.can_control(sensors):
                raise FanControlError("unavailable")
            targets = dict(self.targets) if self.manual else _current_pwm(sensors)
            targets[key] = value
            await self._async_take_control(sensors, targets)

    async def async_set_manual(self, manual: bool) -> None:
        """Choose who drives the fans: Home Assistant (True) or UniFi OS."""
        async with self._control_lock:
            sensors = self.data.sensors
            if manual == self.manual:
                return
            if not manual:
                try:
                    sensors = await self._async_release(sensors)
                except FanControlError as err:
                    self._async_publish(err.sensors)
                    raise
                self._async_publish(sensors)
                return
            if not self.can_control(sensors):
                raise FanControlError("unavailable")
            # Hold the speeds ufcd last chose until the user picks new ones.
            await self._async_take_control(sensors, _current_pwm(sensors))

    async def _async_take_control(
        self, sensors: SensorSnapshot, targets: dict[str, int]
    ) -> None:
        previous = (self.manual, self.targets)
        self.manual, self.targets = True, targets
        try:
            sensors = await self._async_apply(sensors)
        except FanControlError as err:
            if err.reason in _NOTHING_CHANGED or err.reason == "connection":
                # ufcd still runs (or the fail-safe will restart it): roll back.
                self.manual, self.targets = previous
            else:
                # ufcd is stopped: keep reasserting these speeds every poll.
                await self._async_save_control_state()
            self._async_publish(err.sensors)
            raise
        await self._async_save_control_state()
        self._async_publish(sensors)

    def _async_publish(self, sensors: SensorSnapshot | None) -> None:
        """Show the result of a user action now, without waiting for a poll."""
        self.async_set_updated_data(
            MonitorData(sensors or self.data.sensors, self._disks)
        )
