"""Shell scripts run on the console, and parsers for their output.

SENSORS_SCRIPT and DISKS_SCRIPT only read: files under /sys/class/hwmon,
`ubnt-systool cputemp`, `systemctl cat/is-active`, `hostname` and
`smartctl -n standby -A`.

The control scripts run only when the user has turned fan control on:
control_script() stops ufcd, writes pwmN files and arms a transient systemd
timer that starts ufcd again if Home Assistant stops renewing it;
RELEASE_SCRIPT starts ufcd and removes that timer. Nothing is installed or
persisted on the console: a reboot always brings ufcd back.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field

SENSORS_SCRIPT = r"""
for h in /sys/class/hwmon/hwmon*; do
  [ -d "$h" ] || continue
  hn=${h##*/}
  name=$(cat "$h/name" 2>/dev/null)
  dev=""
  if [ -e "$h/device" ]; then dev=$(readlink -f "$h/device" 2>/dev/null); dev=${dev##*/}; fi
  printf 'chip\t%s\t%s\t%s\n' "$hn" "$name" "$dev"
  for f in "$h"/temp*_input "$h"/fan*_input "$h"/pwm[0-9] "$h"/pwm[0-9][0-9] \
           "$h"/device/temp*_input "$h"/device/fan*_input "$h"/device/pwm[0-9] "$h"/device/pwm[0-9][0-9]; do
    [ -f "$f" ] || continue
    v=$(cat "$f" 2>/dev/null) || continue
    printf 'val\t%s\t%s\t%s\n' "$hn" "${f#"$h"/}" "$v"
  done
done
if command -v ubnt-systool >/dev/null 2>&1; then
  printf 'cpu\t%s\n' "$(ubnt-systool cputemp 2>/dev/null)"
fi
if command -v systemctl >/dev/null 2>&1; then
  if systemctl cat ufcd.service >/dev/null 2>&1; then
    printf 'ufcd\t%s\n' "$(systemctl is-active ufcd.service 2>/dev/null)"
  else
    printf 'ufcd\tmissing\n'
  fi
fi
printf 'host\t%s\n' "$(hostname 2>/dev/null)"
if [ -r /etc/board.info ]; then
  printf 'model\t%s\n' "$(sed -n 's/^board\.name=//p' /etc/board.info | head -n 1)"
fi
if [ -r /usr/lib/version ]; then
  printf 'fw\t%s\n' "$(head -n 1 /usr/lib/version)"
fi
exit 0
"""

# `-n standby` makes smartctl skip a sleeping drive instead of spinning it up.
DISKS_SCRIPT = r"""
command -v smartctl >/dev/null 2>&1 || { printf 'nosmart\n'; exit 0; }
for d in /sys/block/sd* /sys/block/nvme*; do
  [ -e "$d" ] || continue
  n=${d##*/}
  model=$(cat "$d/device/model" 2>/dev/null | tr -s ' \t' '  ')
  out=$(smartctl -n standby -A "/dev/$n" 2>&1)
  if printf '%s\n' "$out" | grep -qi 'standby mode'; then
    printf 'disk\t%s\tstandby\t\t%s\n' "$n" "$model"
    continue
  fi
  t=$(printf '%s\n' "$out" | awk '
    $1 == "194" { if (t194 == "") t194 = $10 }
    $1 == "190" { if (t190 == "") t190 = $10 }
    /^Temperature:/ { if (tn == "") tn = $2 }
    END { if (t194 != "") print t194; else if (t190 != "") print t190; else print tn }')
  if [ -n "$t" ]; then
    printf 'disk\t%s\tok\t%s\t%s\n' "$n" "$t" "$model"
  else
    printf 'disk\t%s\tunsupported\t\t%s\n' "$n" "$model"
  fi
done
exit 0
"""

FAILSAFE_UNIT = "unifi-fan-monitor-failsafe"

# Shared by both control scripts: give up early on a console without systemd
# or without ufcd, since handing the fans back relies on both.
_CONTROL_PRELUDE = (
    r"""
command -v systemctl >/dev/null 2>&1 || { printf 'error\tno_systemd\n'; exit 0; }
systemctl cat ufcd.service >/dev/null 2>&1 || { printf 'error\tno_ufcd\n'; exit 0; }
"""
    + f"u={FAILSAFE_UNIT}\n"
)

# Arm the fail-safe before ufcd is stopped, so it covers every later step.
# Each renewal adds lines to the console's journal, so a timer that is still
# running is kept unless r=1; one that already fired (or is gone after a
# reboot) is always armed again.
_TAKE_CONTROL = r"""
command -v systemd-run >/dev/null 2>&1 || { printf 'error\tno_systemd_run\n'; exit 0; }
r=%(renew)d
if [ "$r" = 1 ] || ! systemctl is-active --quiet "$u.timer"; then
  systemctl stop "$u.timer" >/dev/null 2>&1
  systemctl reset-failed "$u.timer" "$u.service" >/dev/null 2>&1
  if ! systemd-run --quiet --unit="$u" --on-active=%(seconds)d \
       --timer-property=AccuracySec=5s "$(command -v systemctl)" start ufcd.service >/dev/null 2>&1; then
    printf 'error\tfailsafe\n'; exit 0
  fi
  printf 'failsafe\t%(seconds)d\n'
else
  printf 'failsafe\tkept\n'
fi
if systemctl is-active --quiet ufcd.service; then systemctl stop ufcd.service >/dev/null 2>&1; fi
s=$(systemctl is-active ufcd.service 2>/dev/null)
printf 'ufcd\t%%s\n' "$s"
case "$s" in inactive|failed) ;; *) printf 'error\tufcd_running\n'; exit 0;; esac
# Something else on the console (UniFi OS's LCM daemon has fan code too) can
# put an old value back between the write and the read: write again, twice at
# most, a second apart. Prints the value read last, pwmN_enable, how many
# times it wrote again and what it read the first time.
w() {
  n=0; first=
  while :; do
    if ! { printf '%%s\n' "$2" > "$1"; } 2>/dev/null; then printf 'fail\t%%s\n' "$1"; return; fi
    r=$(cat "$1" 2>/dev/null); [ -n "$first" ] || first=$r
    case "$r" in ''|*[!0-9]*) d=999;; *) d=$((r - $2));; esac
    if [ "${d#-}" -le 2 ] || [ "$n" -ge 2 ]; then break; fi
    n=$((n + 1)); sleep 1
  done
  printf 'pwm\t%%s\t%%s\t%%s\t%%s\t%%s\n' "$1" "$r" "$(cat "${1}_enable" 2>/dev/null)" "$n" "$first"
}
"""

# ufcd first: the fail-safe timer is only removed once ufcd runs again.
RELEASE_SCRIPT = (
    _CONTROL_PRELUDE
    + r"""
systemctl start ufcd.service >/dev/null 2>&1
s=$(systemctl is-active ufcd.service 2>/dev/null)
printf 'ufcd\t%s\n' "$s"
if [ "$s" = active ]; then
  systemctl stop "$u.timer" >/dev/null 2>&1
  systemctl reset-failed "$u.timer" "$u.service" >/dev/null 2>&1
else
  printf 'error\tufcd_start\n'
fi
exit 0
"""
)

_PWM_PATH = re.compile(r"^/sys/class/hwmon/hwmon\d+/(?:device/)?pwm\d+$")


def is_pwm_path(path: str) -> bool:
    """Whether a path is a hwmon pwmN file, the only kind control_script writes."""
    return _PWM_PATH.match(path) is not None


def control_script(
    writes: Mapping[str, int], failsafe_seconds: int, renew: bool = True
) -> str:
    """Script that stops ufcd and sets each pwm file (path -> 0..255).

    With renew=False a fail-safe timer that is still running is left alone.
    """
    lines = [
        _CONTROL_PRELUDE,
        _TAKE_CONTROL % {"seconds": int(failsafe_seconds), "renew": int(renew)},
    ]
    for path, value in writes.items():
        if not is_pwm_path(path):
            raise ValueError(f"Not a hwmon pwm file: {path}")
        lines.append(f"w {shlex.quote(path)} {max(0, min(255, int(value)))}\n")
    lines.append("exit 0\n")
    return "".join(lines)


_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_TEMP_OR_FAN = re.compile(r"^(temp|fan)(\d+)_input$")
_PWM = re.compile(r"^pwm(\d+)$")


@dataclass(frozen=True, slots=True)
class HwmonReading:
    """One value read from a hwmon chip."""

    key: str
    chip: str
    chip_name: str
    kind: str  # "temp", "fan" or "pwm"
    index: int
    value: float
    path: str


@dataclass(slots=True)
class SensorSnapshot:
    """Everything read by SENSORS_SCRIPT in one poll."""

    readings: dict[str, HwmonReading] = field(default_factory=dict)
    cpu_temperature: float | None = None
    ufcd_state: str | None = None
    hostname: str | None = None
    model: str | None = None
    firmware: str | None = None


@dataclass(frozen=True, slots=True)
class DiskReading:
    """SMART temperature of one disk."""

    name: str
    status: str  # "ok", "standby" or "unsupported"
    temperature: float | None
    model: str | None


@dataclass(slots=True)
class ControlResult:
    """What control_script() or RELEASE_SCRIPT reported."""

    ufcd_state: str | None = None
    failsafe_seconds: int | None = None  # set when the fail-safe was (re)armed
    pwm: dict[str, int] = field(default_factory=dict)  # path -> value read back
    # path -> pwmN_enable read back (1 = manual), when the chip has one
    pwm_enable: dict[str, int] = field(default_factory=dict)
    # path -> (times written again, value read back the first time)
    rewritten: dict[str, tuple[int, int | None]] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)  # paths that refused the write
    error: str | None = None


def _number(text: str) -> float | None:
    match = _NUMBER.search(text)
    return float(match.group()) if match else None


def _clean(text: str) -> str | None:
    text = text.strip()
    return text or None


def parse_sensor_output(output: str) -> SensorSnapshot:
    """Parse the tab-separated output of SENSORS_SCRIPT."""
    snapshot = SensorSnapshot()
    chips: dict[str, tuple[str, str]] = {}  # hwmonN -> (chip id, chip name)
    used_ids: set[str] = set()

    for line in output.splitlines():
        parts = line.split("\t")
        tag = parts[0]

        if tag == "chip" and len(parts) >= 4:
            hwmon, name, device = parts[1], parts[2].strip(), parts[3].strip()
            chip_id = name or device or hwmon
            if chip_id in used_ids:
                chip_id = f"{chip_id}_{hwmon}"
            used_ids.add(chip_id)
            chips[hwmon] = (chip_id, name)

        elif tag == "val" and len(parts) >= 4 and parts[1] in chips:
            chip_id, chip_name = chips[parts[1]]
            path = parts[2]
            filename = path.rsplit("/", 1)[-1]
            raw = _number(parts[3])
            if raw is None:
                continue
            if match := _TEMP_OR_FAN.match(filename):
                kind, index = match.group(1), int(match.group(2))
                value = raw / 1000 if kind == "temp" else raw
            elif match := _PWM.match(filename):
                kind, index, value = "pwm", int(match.group(1)), raw
            else:
                continue
            key = f"{chip_id}/{filename}"
            if key in snapshot.readings:
                continue
            snapshot.readings[key] = HwmonReading(
                key=key,
                chip=chip_id,
                chip_name=chip_name,
                kind=kind,
                index=index,
                value=value,
                path=f"/sys/class/hwmon/{parts[1]}/{path}",
            )

        elif tag == "cpu" and len(parts) >= 2:
            snapshot.cpu_temperature = _number(parts[1])
        elif tag == "ufcd" and len(parts) >= 2:
            snapshot.ufcd_state = _clean(parts[1])
        elif tag == "host" and len(parts) >= 2:
            snapshot.hostname = _clean(parts[1])
        elif tag == "model" and len(parts) >= 2:
            snapshot.model = _clean(parts[1])
        elif tag == "fw" and len(parts) >= 2:
            snapshot.firmware = _clean(parts[1])

    return snapshot


def parse_disk_output(output: str) -> dict[str, DiskReading]:
    """Parse the tab-separated output of DISKS_SCRIPT."""
    disks: dict[str, DiskReading] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if parts[0] != "disk" or len(parts) < 5:
            continue
        name, status = parts[1], parts[2]
        temperature = _number(parts[3]) if status == "ok" else None
        if status == "ok" and temperature is None:
            status = "unsupported"
        disks[name] = DiskReading(
            name=name,
            status=status,
            temperature=temperature,
            model=_clean(parts[4]),
        )
    return disks


def parse_control_output(output: str) -> ControlResult:
    """Parse the tab-separated output of the control scripts."""
    result = ControlResult()
    for line in output.splitlines():
        parts = line.split("\t")
        tag = parts[0]
        if tag == "error" and len(parts) >= 2:
            result.error = result.error or _clean(parts[1])
        elif tag == "ufcd" and len(parts) >= 2:
            result.ufcd_state = _clean(parts[1])
        elif tag == "failsafe" and len(parts) >= 2:
            if (seconds := _number(parts[1])) is not None:
                result.failsafe_seconds = int(seconds)
        elif tag == "pwm" and len(parts) >= 3:
            if (value := _number(parts[2])) is not None:
                result.pwm[parts[1]] = int(value)
            else:
                result.failed.append(parts[1])
            if len(parts) >= 4 and (mode := _number(parts[3])) is not None:
                result.pwm_enable[parts[1]] = int(mode)
            if len(parts) >= 6 and (again := _number(parts[4])):
                first = _number(parts[5])
                result.rewritten[parts[1]] = (
                    int(again),
                    None if first is None else int(first),
                )
        elif tag == "fail" and len(parts) >= 2:
            result.failed.append(parts[1])
    return result
