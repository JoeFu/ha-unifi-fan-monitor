"""UniFi Fan Monitor: read-only temperature and fan monitoring over SSH."""

from __future__ import annotations

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant

from .const import CONF_HOST_KEY
from .coordinator import UnifiFanMonitorConfigEntry, UnifiFanMonitorCoordinator
from .ssh import ReadOnlySshClient

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> bool:
    """Set up from a config entry."""
    client = ReadOnlySshClient(
        entry.data[CONF_HOST],
        int(entry.data[CONF_PORT]),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_HOST_KEY],
    )
    coordinator = UnifiFanMonitorCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await client.close()
        raise
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload_on_options(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.close()
    return unloaded
