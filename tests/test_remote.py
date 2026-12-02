"""Run the real shell scripts against a fake Dream Wall sysfs tree, then parse."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from custom_components.unifi_fan_monitor.remote import (
    DISKS_SCRIPT,
    SENSORS_SCRIPT,
    parse_disk_output,
    parse_sensor_output,
)

from .const import DISKS_OUTPUT, SENSORS_OUTPUT

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

SMART_SSD = """\
=== START OF READ SMART DATA SECTION ===
ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE
  9 Power_On_Hours          0x0032   100   100   000    Old_age   Always       -       8812
194 Temperature_Celsius     0x0022   060   070   000    Old_age   Always       -       60 (Min/Max 14/70)
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def fake_udw(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """Build hwmon/block trees and command stubs shaped like a Dream Wall."""
    hwmon = tmp_path / "sys/class/hwmon"
    i2c = tmp_path / "sys/devices/platform/i2c/0-002e"
    values = {
        "temp1_input": "64250",
        "temp2_input": "67250",
        "temp3_input": "62000",
        "fan1_input": "1606",
        "fan2_input": "2523",
        "fan3_input": "0",
        "fan4_input": "0",
        "pwm1": "96",
        "pwm2": "96",
        "pwm3": "25",
        # Files that must be ignored.
        "pwm1_enable": "1",
        "pwm1_freq": "22500",
        "temp1_max": "80000",
    }
    for name, value in values.items():
        _write(i2c / name, value + "\n")
    (hwmon / "hwmon0").mkdir(parents=True)
    _write(hwmon / "hwmon0/name", "\n")
    (hwmon / "hwmon0/device").symlink_to(i2c)
    for idx, (name, temp) in enumerate(
        (("g1320_psu1", "44800"), ("g1320_psu0", "3600")), 1
    ):
        _write(hwmon / f"hwmon{idx}/name", name + "\n")
        _write(hwmon / f"hwmon{idx}/temp1_input", temp + "\n")

    block = tmp_path / "sys/block"
    _write(block / "sda/device/model", "KINGSTON OM4P0S3128B-A0 \n")
    _write(block / "sdq/device/model", "MassStorageClass\n")
    _write(block / "sdb/device/model", "WDC WD40EFRX\n")
    (block / "mtdblock0").mkdir(parents=True)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "ubnt-systool", '[ "$1" = cputemp ] && echo 64.2')
    _stub(
        bin_dir, "systemctl", 'case "$1" in cat) exit 0;; is-active) echo active;; esac'
    )
    _stub(bin_dir, "hostname", "echo Test-UDW")
    (tmp_path / "ssd.txt").write_text(SMART_SSD)
    _stub(
        bin_dir,
        "smartctl",
        'case "$4" in '
        f'/dev/sda) cat "{tmp_path}/ssd.txt";; '
        '/dev/sdb) echo "Device is in STANDBY mode, exit(2)"; exit 2;; '
        '*) echo "Unknown USB bridge"; exit 1;; esac',
    )
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    return tmp_path, env


def _run(script: str, root: Path, env: dict[str, str]) -> str:
    script = script.replace("/sys/", f"{root}/sys/")
    script = script.replace("/etc/board.info", f"{root}/none").replace(
        "/usr/lib/version", f"{root}/none"
    )
    result = subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True, env=env, check=True
    )
    assert result.stderr == ""
    return result.stdout


def test_sensor_script_output(fake_udw) -> None:
    root, env = fake_udw
    snapshot = parse_sensor_output(_run(SENSORS_SCRIPT, root, env))

    assert snapshot.cpu_temperature == 64.2
    assert snapshot.ufcd_state == "active"
    assert snapshot.hostname == "Test-UDW"
    values = {key: r.value for key, r in snapshot.readings.items()}
    assert values == {
        "0-002e/temp1_input": 64.25,
        "0-002e/temp2_input": 67.25,
        "0-002e/temp3_input": 62.0,
        "0-002e/fan1_input": 1606,
        "0-002e/fan2_input": 2523,
        "0-002e/fan3_input": 0,
        "0-002e/fan4_input": 0,
        "0-002e/pwm1": 96,
        "0-002e/pwm2": 96,
        "0-002e/pwm3": 25,
        "g1320_psu1/temp1_input": 44.8,
        "g1320_psu0/temp1_input": 3.6,
    }
    pwm1 = snapshot.readings["0-002e/pwm1"]
    assert (pwm1.kind, pwm1.index, pwm1.chip_name) == ("pwm", 1, "")
    assert pwm1.path.endswith("/hwmon0/device/pwm1")


def test_disk_script_output(fake_udw) -> None:
    root, env = fake_udw
    disks = parse_disk_output(_run(DISKS_SCRIPT, root, env))

    assert disks["sda"].status == "ok"
    assert disks["sda"].temperature == 60
    assert disks["sda"].model == "KINGSTON OM4P0S3128B-A0"
    assert disks["sdb"].status == "standby"
    assert disks["sdb"].temperature is None
    assert disks["sdq"].status == "unsupported"
    assert "mtdblock0" not in disks


def test_disk_script_without_smartctl(tmp_path: Path) -> None:
    env = {**os.environ, "PATH": str(tmp_path)}
    (tmp_path / "sh").symlink_to(shutil.which("sh"))
    for tool in ("cat", "tr", "awk", "grep"):
        (tmp_path / tool).symlink_to(shutil.which(tool))
    result = subprocess.run(
        [BASH, "-c", DISKS_SCRIPT], capture_output=True, text=True, env=env, check=True
    )
    assert result.stdout == "nosmart\n"
    assert parse_disk_output(result.stdout) == {}


def test_parse_sample_output() -> None:
    snapshot = parse_sensor_output(SENSORS_OUTPUT)
    assert len(snapshot.readings) == 12
    disks = parse_disk_output(DISKS_OUTPUT)
    assert disks["sda"].temperature == 60


def test_parse_ignores_garbage_and_duplicate_chip_names() -> None:
    output = (
        "chip\thwmon0\tcoretemp\t\n"
        "val\thwmon0\ttemp1_input\tnot-a-number\n"
        "val\thwmon0\ttemp2_input\t45000\n"
        "chip\thwmon1\tcoretemp\t\n"
        "val\thwmon1\ttemp1_input\t50000\n"
        "val\thwmon9\ttemp1_input\t50000\n"
        "random noise\n"
        "cpu\t\n"
    )
    snapshot = parse_sensor_output(output)
    assert set(snapshot.readings) == {
        "coretemp/temp2_input",
        "coretemp_hwmon1/temp1_input",
    }
    assert snapshot.cpu_temperature is None
