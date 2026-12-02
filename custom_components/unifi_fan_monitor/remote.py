"""Read-only shell scripts run on the console, and parsers for their output.

Nothing here writes to the device: the scripts only read files under
/sys/class/hwmon, run `ubnt-systool cputemp`, `systemctl cat/is-active`,
`hostname` and `smartctl -n standby -A`.
"""

from __future__ import annotations

import re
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
