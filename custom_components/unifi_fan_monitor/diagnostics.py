"""Diagnostics: the raw readings, with credentials and address removed."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .coordinator import UnifiFanMonitorConfigEntry

TO_REDACT = {CONF_HOST, CONF_PASSWORD, CONF_USERNAME, "hostname"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "control": {
            "available": coordinator.can_control(),
            "manual": coordinator.manual,
            "targets": coordinator.targets,
            "min_raw": coordinator.min_raw,
            "guard_temperature": coordinator.guard_temperature,
            "failsafe_seconds": coordinator.failsafe_seconds,
            "rewrites": coordinator.rewrites,
            "last_rewrite": coordinator.last_rewrite,
        },
        "sensors": async_redact_data(asdict(data.sensors), TO_REDACT),
        "disks": {name: asdict(disk) for name, disk in data.disks.items()},
    }
