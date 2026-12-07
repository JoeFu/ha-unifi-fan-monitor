"""Fan control: entities, taking the fans from ufcd, handing them back."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.unifi_fan_monitor.const import CONF_HOST_KEY, DOMAIN
from custom_components.unifi_fan_monitor.remote import (
    DISKS_SCRIPT,
    RELEASE_SCRIPT,
    SENSORS_SCRIPT,
)

from .const import DISKS_OUTPUT, HOST_KEY

PWM = "/sys/class/hwmon/hwmon0/device/pwm{}"
FAN_1 = "fan.test_udw_fan_1"
FAN_2 = "fan.test_udw_fan_2"
SELECT = "select.test_udw_fan_control"
UFCD = "binary_sensor.test_udw_stock_fan_daemon_ufcd"
_WRITE = re.compile(r"^w (\S+) (\d+)$", re.MULTILINE)


class FakeConsole:
    """A Dream Wall whose ufcd and pwm files react to the control scripts."""

    def __init__(self) -> None:
        self.pwm = {PWM.format(1): 96, PWM.format(2): 96, PWM.format(3): 25}
        self.ufcd = "active"
        self.cpu = 64.2
        self.failsafe: int | None = None
        self.arms = 0  # how often a fail-safe timer was (re)armed
        self.error: str | None = None  # make the next control scripts fail
        self.ignore_writes = False
        self.enable = 1  # what every pwmN_enable reads back
        self.fights = 0  # next writes to pwm1 that first read back the old value
        self.log: list[str] = []

    async def run(self, command: str) -> str:
        if command == SENSORS_SCRIPT:
            self.log.append("sensors")
            return self._sensors()
        if command == DISKS_SCRIPT:
            self.log.append("disks")
            return DISKS_OUTPUT
        if command == RELEASE_SCRIPT:
            self.log.append("release")
            self.ufcd, self.failsafe = "active", None
            return "ufcd\tactive\n"
        assert "systemd-run" in command
        writes = {path: int(value) for path, value in _WRITE.findall(command)}
        self.log.append(f"control {sorted(writes.items())}")
        if self.error:
            return f"error\t{self.error}\n"
        renew = re.search(r"^r=([01])$", command, re.MULTILINE).group(1) == "1"
        if renew or self.failsafe is None:
            self.failsafe = int(re.search(r"--on-active=(\d+)", command).group(1))
            self.arms += 1
            out = f"failsafe\t{self.failsafe}\n"
        else:
            out = "failsafe\tkept\n"
        self.ufcd = "inactive"
        out += "ufcd\tinactive\n"
        old_pwm1 = self.pwm[PWM.format(1)]
        for path, value in writes.items():
            if not self.ignore_writes:
                self.pwm[path] = value
            again = ""
            if path == PWM.format(1) and self.fights and not self.ignore_writes:
                self.fights -= 1
                again = f"\t1\t{old_pwm1}"
            out += f"pwm\t{path}\t{self.pwm[path]}\t{self.enable}{again}\n"
        return out

    def _sensors(self) -> str:
        pwm = "".join(
            f"val\thwmon0\tdevice/pwm{i}\t{self.pwm[PWM.format(i)]}\n"
            for i in (1, 2, 3)
        )
        return (
            "chip\thwmon0\t\t0-002e\n"
            "val\thwmon0\tdevice/temp1_input\t64250\n"
            "val\thwmon0\tdevice/temp2_input\t67250\n"
            "val\thwmon0\tdevice/fan1_input\t1606\n"
            "val\thwmon0\tdevice/fan2_input\t2523\n"
            "val\thwmon0\tdevice/fan3_input\t0\n"
            f"{pwm}"
            f"cpu\t{self.cpu}\n"
            f"ufcd\t{self.ufcd}\n"
            "host\tTest-UDW\n"
        )

    @property
    def controls(self) -> list[str]:
        return [line for line in self.log if line != "sensors" and line != "disks"]


@pytest.fixture
def console() -> FakeConsole:
    fake = FakeConsole()
    with (
        patch(
            "custom_components.unifi_fan_monitor.ssh.ConsoleSshClient.run",
            AsyncMock(side_effect=fake.run),
        ),
        patch(
            "custom_components.unifi_fan_monitor.ssh.ConsoleSshClient.close",
            AsyncMock(),
        ),
    ):
        yield fake


def _entry(**options: Any) -> MockConfigEntry:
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
        options={"allow_control": True, **options},
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, percentage: int) -> None:
    await hass.services.async_call(
        "fan",
        "set_percentage",
        {"entity_id": entity_id, "percentage": percentage},
        blocking=True,
    )


async def _select(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": SELECT, "option": option},
        blocking=True,
    )


async def _poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()


def _stored(hass_storage: dict[str, Any], entry: MockConfigEntry) -> dict[str, Any]:
    return hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]


async def test_no_control_entities_unless_turned_on(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    entry = _entry(allow_control=False)
    await _setup(hass, entry)
    assert hass.states.get(FAN_1) is None
    assert hass.states.get(SELECT) is None
    assert console.controls == []


async def test_entities_start_under_unifi_os(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    entry = _entry()
    await _setup(hass, entry)

    assert hass.states.get(SELECT).state == "unifi_os"
    fan = hass.states.get(FAN_1)
    assert fan.attributes["percentage"] == 38  # 96 / 255
    assert fan.attributes["raw_pwm"] == 96
    registry = er.async_get(hass)
    # pwm3 drives no spinning fan, like the fan 3 speed sensor.
    assert registry.async_get("fan.test_udw_fan_3").disabled_by is not None
    assert console.controls == []


async def test_setting_a_speed_takes_the_fans_from_ufcd(
    hass: HomeAssistant, console: FakeConsole, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    await _setup(hass, entry)

    await _set(hass, FAN_1, 50)

    # Fan 2 and 3 are held where ufcd left them.
    assert console.pwm == {PWM.format(1): 128, PWM.format(2): 96, PWM.format(3): 25}
    assert console.ufcd == "inactive"
    assert console.failsafe == 300
    assert hass.states.get(FAN_1).attributes["percentage"] == 50
    assert hass.states.get(SELECT).state == "home_assistant"
    assert hass.states.get(UFCD).state == "off"
    assert _stored(hass_storage, entry) == {
        "manual": True,
        "targets": {"0-002e/pwm1": 128, "0-002e/pwm2": 96, "0-002e/pwm3": 25},
    }

    await _set(hass, FAN_2, 100)
    assert console.pwm[PWM.format(1)] == 128
    assert console.pwm[PWM.format(2)] == 255


async def test_speed_never_goes_under_the_minimum(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    await _setup(hass, _entry(min_speed=30))
    await _set(hass, FAN_1, 0)
    assert console.pwm[PWM.format(1)] == 77  # 30 %
    assert hass.states.get(FAN_1).attributes["percentage"] == 30


async def test_each_poll_reasserts_the_speeds_and_rearms_the_failsafe(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    await _setup(hass, _entry(scan_interval=30))
    await _set(hass, FAN_1, 50)

    # The fail-safe fired (or the console rebooted): ufcd runs again.
    console.ufcd, console.failsafe = "active", None
    console.pwm[PWM.format(1)] = 200
    await _poll(hass)

    assert console.ufcd == "inactive"
    assert console.failsafe == 300
    assert console.pwm[PWM.format(1)] == 128
    assert hass.states.get(FAN_1).attributes["percentage"] == 50
    assert hass.states.get(UFCD).state == "off"


async def test_polls_renew_the_failsafe_once_half_of_it_has_run(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    clock = [1000.0]
    with patch(
        "custom_components.unifi_fan_monitor.coordinator._monotonic",
        side_effect=lambda: clock[0],
    ):
        await _setup(hass, _entry(scan_interval=30))
        await _set(hass, FAN_1, 50)
        assert console.arms == 1

        clock[0] += 120
        console.pwm[PWM.format(1)] = 200
        await _poll(hass)
        assert console.arms == 1  # the running timer is kept
        assert console.pwm[PWM.format(1)] == 128  # but the speed is reasserted

        clock[0] += 30  # half of the 300 s fail-safe has run out
        await _poll(hass)
        assert console.arms == 2
        assert console.failsafe == 300

        clock[0] += 30
        await _poll(hass)
        assert console.arms == 2


async def test_selecting_unifi_os_hands_the_fans_back(
    hass: HomeAssistant, console: FakeConsole, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    await _setup(hass, entry)
    await _select(hass, "home_assistant")
    assert console.controls[-1].startswith("control")
    assert console.pwm[PWM.format(1)] == 96  # current speeds are held

    await _select(hass, "unifi_os")
    assert console.controls[-1] == "release"
    assert console.ufcd == "active"
    assert console.failsafe is None
    assert hass.states.get(SELECT).state == "unifi_os"
    assert _stored(hass_storage, entry) == {"manual": False, "targets": {}}

    console.log.clear()
    await _poll(hass)
    assert console.controls == []


async def test_too_hot_hands_the_fans_back(
    hass: HomeAssistant, console: FakeConsole, caplog: pytest.LogCaptureFixture
) -> None:
    await _setup(hass, _entry(guard_temperature=85))
    await _set(hass, FAN_1, 20)

    console.cpu = 86.0
    await _poll(hass)
    assert console.controls[-1] == "release"
    assert console.ufcd == "active"
    assert hass.states.get(SELECT).state == "unifi_os"
    assert "86.0 °C reached the 85 °C limit" in caplog.text


async def test_manual_speeds_survive_a_restart(
    hass: HomeAssistant, console: FakeConsole, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"manual": True, "targets": {"0-002e/pwm1": 150}},
    }
    await _setup(hass, entry)

    assert console.pwm[PWM.format(1)] == 150
    assert console.ufcd == "inactive"
    assert hass.states.get(SELECT).state == "home_assistant"


async def test_turning_control_off_hands_the_fans_back(
    hass: HomeAssistant, console: FakeConsole, hass_storage: dict[str, Any]
) -> None:
    entry = _entry(allow_control=False)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"manual": True, "targets": {"0-002e/pwm1": 150}},
    }
    console.ufcd = "inactive"
    await _setup(hass, entry)

    assert console.controls == ["release"]
    assert console.ufcd == "active"
    assert _stored(hass_storage, entry)["manual"] is False
    assert hass.states.get(FAN_1) is None


async def test_a_refusal_before_ufcd_stops_changes_nothing(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    await _setup(hass, _entry())
    console.error = "no_systemd_run"

    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, FAN_1, 50)
    assert err.value.translation_key == "control_no_systemd_run"
    assert console.ufcd == "active"
    assert hass.states.get(SELECT).state == "unifi_os"

    console.log.clear()
    await _poll(hass)
    assert console.controls == []


async def test_a_write_that_does_not_stick_is_reported(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    await _setup(hass, _entry())
    # The chip is in automatic mode: the driver takes the write and ignores it.
    console.ignore_writes, console.enable = True, 2

    with pytest.raises(HomeAssistantError) as err:
        await _set(hass, FAN_1, 50)
    assert err.value.translation_key == "control_not_applied"
    detail = err.value.translation_placeholders["detail"]
    assert detail == "pwm1 128 → 96, pwm1_enable=2"
    # ufcd is stopped now, so Home Assistant keeps driving (and retrying).
    assert hass.states.get(SELECT).state == "home_assistant"
    assert hass.states.get(FAN_1).attributes["percentage"] == 38


async def test_removing_the_integration_hands_the_fans_back(
    hass: HomeAssistant, console: FakeConsole, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    await _setup(hass, entry)
    await _set(hass, FAN_1, 50)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert console.controls[-1] == "release"
    assert console.ufcd == "active"
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


async def test_diagnostics_show_control_state(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    from custom_components.unifi_fan_monitor.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = _entry()
    await _setup(hass, entry)
    await _set(hass, FAN_1, 50)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["control"]["manual"] is True
    assert diag["control"]["targets"]["0-002e/pwm1"] == 128
    assert diag["control"]["failsafe_seconds"] == 300
    assert diag["control"]["rewrites"] == 0


async def test_a_speed_that_had_to_be_written_again_is_not_an_error(
    hass: HomeAssistant, console: FakeConsole
) -> None:
    from custom_components.unifi_fan_monitor.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = _entry()
    await _setup(hass, entry)
    console.fights = 1
    await _set(hass, FAN_1, 50)

    assert hass.states.get(FAN_1).attributes["raw_pwm"] == 128
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["control"]["rewrites"] == 1
    assert diag["control"]["last_rewrite"] == (
        "pwm1 128: read back 96, written again 1x, now 128"
    )
