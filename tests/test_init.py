"""Setup, entities and failure handling."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.unifi_fan_monitor.const import CONF_HOST_KEY, DOMAIN
from custom_components.unifi_fan_monitor.remote import DISKS_SCRIPT, SENSORS_SCRIPT
from custom_components.unifi_fan_monitor.ssh import (
    SshConnectError,
    SshHostKeyError,
)

from .const import DISKS_OUTPUT, HOST_KEY, SENSORS_OUTPUT


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Test-UDW",
        unique_id="192.168.1.1",
        data={
            CONF_HOST: "192.168.1.1",
            CONF_PORT: 22,
            CONF_USERNAME: "root",
            CONF_PASSWORD: "secret",
            CONF_HOST_KEY: HOST_KEY,
        },
    )


def _fake_run(sensors: str = SENSORS_OUTPUT, disks: str = DISKS_OUTPUT) -> AsyncMock:
    async def run(command: str) -> str:
        return sensors if command == SENSORS_SCRIPT else disks

    return AsyncMock(side_effect=run)


@pytest.fixture
def run() -> AsyncMock:
    mock = _fake_run()
    with (
        patch("custom_components.unifi_fan_monitor.ssh.ReadOnlySshClient.run", mock),
        patch(
            "custom_components.unifi_fan_monitor.ssh.ReadOnlySshClient.close",
            AsyncMock(),
        ),
    ):
        yield mock


async def test_entities(hass: HomeAssistant, run: AsyncMock) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    commands = [call.args[0] for call in run.await_args_list]
    assert commands == [SENSORS_SCRIPT, DISKS_SCRIPT]

    def state(entity_id: str) -> str:
        return hass.states.get(entity_id).state

    assert state("sensor.test_udw_cpu_temperature") == "64.2"
    assert state("sensor.test_udw_board_temperature_2") == "67.25"
    assert state("sensor.test_udw_fan_1_speed") == "1606"
    assert state("sensor.test_udw_fan_2_speed") == "2523"
    assert state("sensor.test_udw_fan_1_pwm") == "37.6"
    assert hass.states.get("sensor.test_udw_fan_1_pwm").attributes["raw_pwm"] == 96
    assert state("sensor.test_udw_psu_1_temperature") == "44.8"
    assert state("sensor.test_udw_disk_sda_temperature") == "60.0"
    assert state("binary_sensor.test_udw_stock_fan_daemon_ufcd") == STATE_ON
    assert hass.states.get("sensor.test_udw_disk_sdq_temperature") is None

    registry = er.async_get(hass)
    disabled = {
        e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.disabled_by is not None
    }
    assert disabled == {
        "sensor.test_udw_fan_3_speed",
        "sensor.test_udw_fan_4_speed",
        "sensor.test_udw_fan_3_pwm",
        "sensor.test_udw_psu_0_temperature",
    }

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_disks_polled_less_often(hass: HomeAssistant, run: AsyncMock) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    run.reset_mock()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert [c.args[0] for c in run.await_args_list] == [SENSORS_SCRIPT]
    assert state_of(hass, "sensor.test_udw_disk_sda_temperature") == "60.0"


def state_of(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


async def test_connection_loss_makes_entities_unavailable(
    hass: HomeAssistant, run: AsyncMock
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    run.side_effect = SshConnectError("gone")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert state_of(hass, "sensor.test_udw_fan_1_speed") == STATE_UNAVAILABLE


async def test_host_key_change_starts_reauth(
    hass: HomeAssistant, run: AsyncMock
) -> None:
    run.side_effect = SshHostKeyError("changed")
    entry = _entry()
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_diagnostics_redacts(hass: HomeAssistant, run: AsyncMock) -> None:
    from custom_components.unifi_fan_monitor.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"][CONF_PASSWORD] == "**REDACTED**"
    assert diag["entry"][CONF_HOST] == "**REDACTED**"
    assert diag["sensors"]["hostname"] == "**REDACTED**"
    assert diag["sensors"]["cpu_temperature"] == 64.2


async def test_ships_brand_icon(hass: HomeAssistant) -> None:
    from homeassistant.loader import async_get_integration

    integration = await async_get_integration(hass, DOMAIN)
    assert integration.has_branding
