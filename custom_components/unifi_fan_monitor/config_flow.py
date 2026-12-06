"""Config flow: connect, show the SSH host key fingerprint, pin it on confirmation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ALLOW_CONTROL,
    CONF_DISK_INTERVAL,
    CONF_GUARD_TEMPERATURE,
    CONF_HOST_KEY,
    CONF_MIN_SPEED,
    CONF_SCAN_INTERVAL,
    DEFAULT_ALLOW_CONTROL,
    DEFAULT_DISK_INTERVAL,
    DEFAULT_GUARD_TEMPERATURE,
    DEFAULT_MIN_SPEED,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_USERNAME,
    DOMAIN,
    LOGGER,
    MAX_DISK_INTERVAL,
    MAX_GUARD_TEMPERATURE,
    MAX_SCAN_INTERVAL,
    MIN_DISK_INTERVAL,
    MIN_GUARD_TEMPERATURE,
    MIN_SCAN_INTERVAL,
)
from .remote import SENSORS_SCRIPT, parse_sensor_output
from .ssh import (
    ConsoleSshClient,
    HostKeyInfo,
    SshAuthError,
    SshConnectError,
    SshHostKeyError,
    describe_host_key,
    fetch_host_key,
)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): NumberSelector(
            NumberSelectorConfig(min=1, max=65535, mode=NumberSelectorMode.BOX)
        ),
        vol.Required(CONF_USERNAME, default=DEFAULT_USERNAME): TextSelector(),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)

PASSWORD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


class NoSensorsError(Exception):
    """The console answered but exposed no hwmon readings or CPU temperature."""


async def validate_connection(data: Mapping[str, Any], host_key: str) -> str:
    """Log in with the pinned key, run the read-only script, return a title."""
    client = ConsoleSshClient(
        data[CONF_HOST],
        int(data[CONF_PORT]),
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        host_key,
    )
    try:
        output = await client.run(SENSORS_SCRIPT)
    finally:
        await client.close()
    snapshot = parse_sensor_output(output)
    if not snapshot.readings and snapshot.cpu_temperature is None:
        raise NoSensorsError
    return snapshot.hostname or data[CONF_HOST]


class UnifiFanMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._host_key: HostKeyInfo | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return UnifiFanMonitorOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for host and credentials, then read the host key (no login yet)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = {
                **user_input,
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_PORT: int(user_input[CONF_PORT]),
            }
            await self.async_set_unique_id(user_input[CONF_HOST].lower())
            self._abort_if_unique_id_configured()
            try:
                self._host_key = await fetch_host_key(
                    user_input[CONF_HOST], user_input[CONF_PORT]
                )
            except SshConnectError as err:
                LOGGER.debug("Host key fetch failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                self._data = user_input
                return await self.async_step_confirm_host_key()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_confirm_host_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the fingerprint; only after confirmation is the password sent."""
        assert self._host_key is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                title = await validate_connection(self._data, self._host_key.public_key)
            except SshAuthError:
                return self.async_show_form(
                    step_id="user",
                    data_schema=self.add_suggested_values_to_schema(
                        USER_SCHEMA,
                        {k: v for k, v in self._data.items() if k != CONF_PASSWORD},
                    ),
                    errors={"base": "invalid_auth"},
                )
            except SshHostKeyError:
                errors["base"] = "host_key_changed"
            except SshConnectError as err:
                LOGGER.debug("Validation failed: %s", err)
                errors["base"] = "cannot_connect"
            except NoSensorsError:
                errors["base"] = "no_sensors"
            else:
                return self.async_create_entry(
                    title=title,
                    data={**self._data, CONF_HOST_KEY: self._host_key.public_key},
                )

        return self.async_show_form(
            step_id="confirm_host_key",
            data_schema=vol.Schema({}),
            description_placeholders={
                "host": self._data[CONF_HOST],
                "algorithm": self._host_key.algorithm,
                "fingerprint": self._host_key.fingerprint,
            },
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication (password or host key changed)."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again and re-check the host key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            try:
                key = await fetch_host_key(data[CONF_HOST], int(data[CONF_PORT]))
            except SshConnectError:
                errors["base"] = "cannot_connect"
            else:
                self._data = data
                self._host_key = key
                pinned = describe_host_key(entry.data[CONF_HOST_KEY]).fingerprint
                if key.fingerprint != pinned:
                    return await self.async_step_reauth_host_key()
                return await self._finish_reauth(errors)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PASSWORD_SCHEMA,
            description_placeholders={"host": entry.data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_reauth_host_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The host key differs from the pinned one: show both, ask to accept."""
        assert self._host_key is not None
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._finish_reauth(errors)
            if not errors:
                return result
        return self.async_show_form(
            step_id="reauth_host_key",
            data_schema=vol.Schema({}),
            description_placeholders={
                "host": self._data[CONF_HOST],
                "old_fingerprint": describe_host_key(
                    entry.data[CONF_HOST_KEY]
                ).fingerprint,
                "algorithm": self._host_key.algorithm,
                "fingerprint": self._host_key.fingerprint,
            },
            errors=errors,
        )

    async def _finish_reauth(self, errors: dict[str, str]) -> ConfigFlowResult:
        assert self._host_key is not None
        entry = self._get_reauth_entry()
        try:
            await validate_connection(self._data, self._host_key.public_key)
        except SshAuthError:
            errors["base"] = "invalid_auth"
        except SshHostKeyError:
            errors["base"] = "host_key_changed"
        except SshConnectError:
            errors["base"] = "cannot_connect"
        except NoSensorsError:
            errors["base"] = "no_sensors"
        else:
            return self.async_update_reload_and_abort(
                entry,
                data_updates={
                    CONF_PASSWORD: self._data[CONF_PASSWORD],
                    CONF_HOST_KEY: self._host_key.public_key,
                },
            )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PASSWORD_SCHEMA,
            description_placeholders={"host": entry.data[CONF_HOST]},
            errors=errors,
        )


class UnifiFanMonitorOptionsFlow(OptionsFlow):
    """Polling intervals and fan control."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit polling intervals and fan control."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    key: bool(value) if key == CONF_ALLOW_CONTROL else int(value)
                    for key, value in user_input.items()
                }
            )
        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_DISK_INTERVAL,
                    default=options.get(CONF_DISK_INTERVAL, DEFAULT_DISK_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_DISK_INTERVAL,
                        max=MAX_DISK_INTERVAL,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_ALLOW_CONTROL,
                    default=options.get(CONF_ALLOW_CONTROL, DEFAULT_ALLOW_CONTROL),
                ): BooleanSelector(),
                vol.Required(
                    CONF_MIN_SPEED,
                    default=options.get(CONF_MIN_SPEED, DEFAULT_MIN_SPEED),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        max=100,
                        unit_of_measurement="%",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_GUARD_TEMPERATURE,
                    default=options.get(
                        CONF_GUARD_TEMPERATURE, DEFAULT_GUARD_TEMPERATURE
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_GUARD_TEMPERATURE,
                        max=MAX_GUARD_TEMPERATURE,
                        unit_of_measurement="°C",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
