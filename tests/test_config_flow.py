"""Config flow tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.unifi_fan_monitor.const import CONF_HOST_KEY, DOMAIN
from custom_components.unifi_fan_monitor.ssh import (
    SshAuthError,
    SshConnectError,
    describe_host_key,
)

from .const import HOST_KEY, SENSORS_OUTPUT

USER_INPUT = {
    CONF_HOST: " 192.168.1.1 ",
    CONF_PORT: 22,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "secret",
}
FLOW = "custom_components.unifi_fan_monitor.config_flow"


@pytest.fixture
def mock_setup_entry():
    with patch(
        "custom_components.unifi_fan_monitor.async_setup_entry", return_value=True
    ) as mock:
        yield mock


async def test_full_flow_pins_host_key(hass: HomeAssistant, mock_setup_entry) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    run = AsyncMock(return_value=SENSORS_OUTPUT)
    with (
        patch(f"{FLOW}.fetch_host_key", return_value=describe_host_key(HOST_KEY)),
        patch(f"{FLOW}.ConsoleSshClient.run", run),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        # Nothing has logged in yet: the fingerprint is shown first.
        assert result["step_id"] == "confirm_host_key"
        assert result["description_placeholders"]["fingerprint"].startswith("SHA256:")
        run.assert_not_called()

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test-UDW"
    assert result["data"] == {
        CONF_HOST: "192.168.1.1",
        CONF_PORT: 22,
        CONF_USERNAME: "root",
        CONF_PASSWORD: "secret",
        CONF_HOST_KEY: HOST_KEY,
    }
    assert result["result"].unique_id == "192.168.1.1"
    run.assert_awaited_once()


async def test_cannot_reach_host(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(f"{FLOW}.fetch_host_key", side_effect=SshConnectError("down")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_bad_password_returns_to_user_step(
    hass: HomeAssistant, mock_setup_entry
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        patch(f"{FLOW}.fetch_host_key", return_value=describe_host_key(HOST_KEY)),
        patch(f"{FLOW}.ConsoleSshClient.run", side_effect=SshAuthError("no")),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}

    with (
        patch(f"{FLOW}.fetch_host_key", return_value=describe_host_key(HOST_KEY)),
        patch(f"{FLOW}.ConsoleSshClient.run", return_value=SENSORS_OUTPUT),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_PASSWORD: "right"}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "right"


async def test_no_sensors(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        patch(f"{FLOW}.fetch_host_key", return_value=describe_host_key(HOST_KEY)),
        patch(f"{FLOW}.ConsoleSshClient.run", return_value="host\tswitch\n"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "no_sensors"}


async def test_reauth_with_changed_host_key(
    hass: HomeAssistant, mock_setup_entry
) -> None:
    import asyncssh

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.168.1.1",
        data={**USER_INPUT, CONF_HOST: "192.168.1.1", CONF_HOST_KEY: HOST_KEY},
    )
    entry.add_to_hass(hass)
    new_key = (
        asyncssh.generate_private_key("ssh-ed25519")
        .export_public_key("openssh")
        .decode()
        .strip()
    )

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with (
        patch(f"{FLOW}.fetch_host_key", return_value=describe_host_key(new_key)),
        patch(f"{FLOW}.ConsoleSshClient.run", return_value=SENSORS_OUTPUT),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
        assert result["step_id"] == "reauth_host_key"
        placeholders = result["description_placeholders"]
        assert placeholders["old_fingerprint"] != placeholders["fingerprint"]
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_HOST_KEY] == new_key


async def test_options_flow(hass: HomeAssistant, mock_setup_entry) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.168.1.1",
        data={**USER_INPUT, CONF_HOST_KEY: HOST_KEY},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"]({})
    # Fan control stays off unless the user turns it on.
    assert schema["allow_control"] is False
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "scan_interval": 15.0,
            "disk_interval": 600.0,
            "allow_control": True,
            "min_speed": 25.0,
            "guard_temperature": 80.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "scan_interval": 15,
        "disk_interval": 600,
        "allow_control": True,
        "min_speed": 25,
        "guard_temperature": 80,
    }
