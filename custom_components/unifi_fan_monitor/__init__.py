"""UniFi Fan Monitor: temperature and fan monitoring, and opt-in fan control, over SSH."""

from __future__ import annotations

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant

from .const import CONF_HOST_KEY, LOGGER
from .coordinator import (
    UnifiFanMonitorConfigEntry,
    UnifiFanMonitorCoordinator,
    control_store,
)
from .remote import RELEASE_SCRIPT, parse_control_output
from .ssh import ConsoleSshClient, SshError

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.FAN,
    Platform.SELECT,
]


def _client(entry: UnifiFanMonitorConfigEntry) -> ConsoleSshClient:
    return ConsoleSshClient(
        entry.data[CONF_HOST],
        int(entry.data[CONF_PORT]),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_HOST_KEY],
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> bool:
    """Set up from a config entry."""
    client = _client(entry)
    coordinator = UnifiFanMonitorCoordinator(hass, entry, client)
    await coordinator.async_load_control_state()
    try:
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await client.close()
        raise
    if coordinator.allow_control and not coordinator.can_control():
        LOGGER.warning(
            "Fan control is turned on, but this console has no ufcd service or no "
            "PWM files, so there are no fans to control"
        )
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
    """Unload a config entry.

    Manual fan speeds stay in place across a reload or restart; the console's
    fail-safe timer gives the fans back to UniFi OS if Home Assistant does not
    return to renew it.
    """
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.close()
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: UnifiFanMonitorConfigEntry
) -> None:
    """Hand the fans back to UniFi OS if Home Assistant was driving them."""
    store = control_store(hass, entry.entry_id)
    stored = await store.async_load()
    await store.async_remove()
    if not stored or not stored.get("manual"):
        return
    client = _client(entry)
    try:
        result = parse_control_output(await client.run(RELEASE_SCRIPT))
    except SshError as err:
        LOGGER.warning(
            "Could not hand the fans back to UniFi OS (%s); the console's "
            "fail-safe timer will start ufcd again",
            err,
        )
        return
    finally:
        await client.close()
    if result.error:
        LOGGER.warning("Handing the fans back to UniFi OS failed: %s", result.error)
