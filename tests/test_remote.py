"""Run the real shell scripts against a fake Dream Wall sysfs tree, then parse."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from custom_components.unifi_fan_monitor.remote import (
    DISKS_SCRIPT,
    RELEASE_SCRIPT,
    SENSORS_SCRIPT,
    control_script,
    is_pwm_path,
    parse_control_output,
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


# --- fan control scripts ------------------------------------------------------

SYSTEMCTL_STUB = r"""
echo "systemctl $*" >> "$STATE/log"
case "$1" in
  cat) [ -f "$STATE/has_ufcd" ];;
  is-active)
    if [ "$2" = --quiet ]; then unit=$3; quiet=1; else unit=$2; quiet=; fi
    case "$unit" in
      *.timer) if [ -f "$STATE/timer" ]; then s=active; else s=inactive; fi;;
      *) s=$(cat "$STATE/ufcd" 2>/dev/null || echo inactive);;
    esac
    [ -z "$quiet" ] && echo "$s"
    [ "$s" = active ];;
  stop)
    if [ "$2" = ufcd.service ] && [ ! -f "$STATE/stuck" ]; then echo inactive > "$STATE/ufcd"; fi
    case "$2" in *.timer) rm -f "$STATE/timer";; esac
    exit 0;;
  start)
    if [ "$2" = ufcd.service ] && [ ! -f "$STATE/broken" ]; then echo active > "$STATE/ufcd"; fi
    exit 0;;
  *) exit 0;;
esac
"""

SYSTEMD_RUN_STUB = r"""
echo "systemd-run $*" >> "$STATE/log"
[ -f "$STATE/timer" ] && { echo "Unit already exists" >&2; exit 1; }
echo "$*" > "$STATE/timer"
"""


@pytest.fixture
def console(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    """A pwm chip plus systemctl/systemd-run stubs that keep ufcd's state."""
    device = tmp_path / "sys/class/hwmon/hwmon0/device"
    for name, value in (("pwm1", "96"), ("pwm2", "96"), ("pwm3", "25")):
        _write(device / name, value + "\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "has_ufcd").touch()
    (state / "ufcd").write_text("active\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "systemctl", SYSTEMCTL_STUB)
    _stub(bin_dir, "systemd-run", SYSTEMD_RUN_STUB)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE": str(state)}
    return tmp_path, env, state


PWM1 = "/sys/class/hwmon/hwmon0/device/pwm1"
PWM2 = "/sys/class/hwmon/hwmon0/device/pwm2"


def test_control_stops_ufcd_arms_failsafe_and_writes(console) -> None:
    root, env, state = console
    script = control_script({PWM1: 128, PWM2: 300}, 300)
    result = parse_control_output(_run(script, root, env))

    assert result.error is None
    assert result.ufcd_state == "inactive"
    assert result.failsafe_seconds == 300
    assert result.pwm == {f"{root}{PWM1}": 128, f"{root}{PWM2}": 255}
    assert (root / PWM1.lstrip("/")).read_text() == "128\n"
    assert (root / "sys/class/hwmon/hwmon0/device/pwm3").read_text() == "25\n"

    log = (state / "log").read_text().splitlines()
    # The fail-safe is armed before ufcd is stopped.
    assert log.index(next(l for l in log if l.startswith("systemd-run"))) < log.index(
        "systemctl stop ufcd.service"
    )
    timer = (state / "timer").read_text()
    assert "--unit=unifi-fan-monitor-failsafe" in timer
    assert "--on-active=300" in timer
    assert timer.rstrip().endswith("start ufcd.service")


def test_control_rearms_an_existing_failsafe(console) -> None:
    root, env, state = console
    _run(control_script({PWM1: 128}, 300), root, env)
    script = control_script({PWM1: 140}, 600, renew=True)
    result = parse_control_output(_run(script, root, env))
    assert result.error is None
    assert result.failsafe_seconds == 600
    assert "--on-active=600" in (state / "timer").read_text()
    assert result.pwm == {f"{root}{PWM1}": 140}


def test_control_keeps_a_running_failsafe_unless_told_to_renew(console) -> None:
    root, env, state = console
    _run(control_script({PWM1: 128}, 300), root, env)
    (state / "ufcd").write_text("active\n")  # something started ufcd again
    script = control_script({PWM1: 140}, 600, renew=False)
    result = parse_control_output(_run(script, root, env))

    assert result.error is None
    assert result.failsafe_seconds is None
    assert "--on-active=300" in (state / "timer").read_text()
    log = (state / "log").read_text().splitlines()
    assert sum(line.startswith("systemd-run") for line in log) == 1
    assert result.ufcd_state == "inactive"
    assert result.pwm == {f"{root}{PWM1}": 140}


def test_control_arms_a_missing_failsafe_even_without_renew(console) -> None:
    root, env, state = console
    script = control_script({PWM1: 140}, 300, renew=False)
    result = parse_control_output(_run(script, root, env))
    assert result.error is None
    assert result.failsafe_seconds == 300
    assert "--on-active=300" in (state / "timer").read_text()


def test_control_changes_nothing_without_systemd_run(console) -> None:
    root, env, state = console
    bin_dir = Path(env["PATH"].split(":")[0])
    (bin_dir / "systemd-run").unlink()
    # Only the stubs: the CI runner has a real systemd-run elsewhere on PATH.
    env = {**env, "PATH": str(bin_dir)}
    result = parse_control_output(_run(control_script({PWM1: 200}, 300), root, env))
    assert result.error == "no_systemd_run"
    assert (state / "ufcd").read_text() == "active\n"
    assert (root / PWM1.lstrip("/")).read_text() == "96\n"


def test_control_changes_nothing_without_ufcd(console) -> None:
    root, env, state = console
    (state / "has_ufcd").unlink()
    result = parse_control_output(_run(control_script({PWM1: 200}, 300), root, env))
    assert result.error == "no_ufcd"
    assert not (state / "timer").exists()
    assert (root / PWM1.lstrip("/")).read_text() == "96\n"


def test_control_does_not_write_while_ufcd_keeps_running(console) -> None:
    root, env, state = console
    (state / "stuck").touch()
    result = parse_control_output(_run(control_script({PWM1: 200}, 300), root, env))
    assert result.error == "ufcd_running"
    assert result.ufcd_state == "active"
    assert (root / PWM1.lstrip("/")).read_text() == "96\n"


# Puts 89 back into pwm1 for the next $STATE/fights reads, like another
# process on the console writing an old speed between our write and read.
FIGHTING_CAT = r"""
case "$1" in
  */pwm1)
    n=$(/bin/cat "$STATE/fights" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$STATE/fights"; echo 89; exit 0; fi;;
esac
exec /bin/cat "$@"
"""


def test_control_writes_again_when_something_puts_an_old_value_back(console) -> None:
    root, env, state = console
    _stub(Path(env["PATH"].split(":")[0]), "cat", FIGHTING_CAT)
    (state / "fights").write_text("1\n")
    result = parse_control_output(_run(control_script({PWM1: 140}, 300), root, env))

    assert result.error is None
    assert result.pwm == {f"{root}{PWM1}": 140}
    assert result.rewritten == {f"{root}{PWM1}": (1, 89)}


def test_control_gives_up_after_writing_twice_more(console) -> None:
    root, env, state = console
    _stub(Path(env["PATH"].split(":")[0]), "cat", FIGHTING_CAT)
    (state / "fights").write_text("9\n")
    result = parse_control_output(_run(control_script({PWM1: 140}, 300), root, env))

    assert result.pwm == {f"{root}{PWM1}": 89}
    assert result.rewritten == {f"{root}{PWM1}": (2, 89)}
    assert (state / "fights").read_text().strip() == "6"  # read three times


def test_control_reports_what_each_pwm_reads_back_and_its_mode(console) -> None:
    root, env, _ = console
    _write(root / (PWM1.lstrip("/") + "_enable"), "2\n")
    result = parse_control_output(
        _run(control_script({PWM1: 89, PWM2: 89}, 300), root, env)
    )
    assert result.pwm == {f"{root}{PWM1}": 89, f"{root}{PWM2}": 89}
    # pwm2 has no pwm2_enable in this tree, so nothing is reported for it.
    assert result.pwm_enable == {f"{root}{PWM1}": 2}
    assert result.rewritten == {}


def test_parse_control_output_without_a_mode_column() -> None:
    result = parse_control_output("pwm\t/sys/class/hwmon/hwmon0/pwm1\t89\n")
    assert result.pwm == {"/sys/class/hwmon/hwmon0/pwm1": 89}
    assert result.pwm_enable == {}


def test_control_reports_a_refused_write(console) -> None:
    root, env, _ = console
    missing = "/sys/class/hwmon/hwmon0/device/pwm9"
    (root / "sys/class/hwmon/hwmon0/device/pwm9").mkdir()  # a directory refuses writes
    result = parse_control_output(_run(control_script({missing: 100}, 300), root, env))
    assert result.failed == [f"{root}{missing}"]


def test_release_starts_ufcd_then_disarms(console) -> None:
    root, env, state = console
    _run(control_script({PWM1: 128}, 300), root, env)
    result = parse_control_output(_run(RELEASE_SCRIPT, root, env))
    assert result.error is None
    assert result.ufcd_state == "active"
    assert not (state / "timer").exists()


def test_release_keeps_failsafe_when_ufcd_will_not_start(console) -> None:
    root, env, state = console
    _run(control_script({PWM1: 128}, 300), root, env)
    (state / "broken").touch()
    result = parse_control_output(_run(RELEASE_SCRIPT, root, env))
    assert result.error == "ufcd_start"
    assert (state / "timer").exists()


def test_control_script_only_writes_pwm_files() -> None:
    assert is_pwm_path(PWM1)
    assert is_pwm_path("/sys/class/hwmon/hwmon2/pwm10")
    for bad in (
        "/sys/class/hwmon/hwmon0/device/pwm1_enable",
        "/sys/class/hwmon/hwmon0/device/fan1_input",
        "/etc/passwd",
        "/sys/class/hwmon/hwmon0/../../../../etc/pwm1",
    ):
        assert not is_pwm_path(bad)
        with pytest.raises(ValueError):
            control_script({bad: 1}, 300)
