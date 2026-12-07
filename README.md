# UniFi Fan Monitor for Home Assistant

[![Validate](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[中文说明](README.zh-CN.md)

A Home Assistant integration that monitors the temperatures and fan speeds of UniFi OS consoles (Dream Wall, UDM-Pro, UDM-SE and similar) over SSH, and can optionally set the fan speeds. Use the sensors for history graphs and overheating alerts.

**Out of the box it is read-only.** Until you turn on [fan control](#fan-control) in the options, nothing is written to the console and the fans stay under UniFi OS's own fan daemon, `ufcd`.

## What you get

Readings from a UniFi Dream Wall:

| Entity | Source | Example |
|---|---|---|
| CPU temperature | `ubnt-systool cputemp` | 64.2 °C |
| Board temperature 1 / 2 / 3 | `/sys/class/hwmon/hwmon0/device/temp*_input` | 64.3 / 67.3 / 62.0 °C |
| Fan 1 speed / Fan 2 speed | `fan*_input` | 1606 / 2523 rpm |
| Fan 1 PWM / Fan 2 PWM | `pwm*`, shown as %, with the raw 0–255 value as an attribute | 37.6 % |
| PSU 1 temperature | hwmon chip named `g1320_psu1` | 44.8 °C |
| Disk sda temperature | `smartctl -n standby -A /dev/sda` | 60 °C |
| Stock fan daemon (ufcd) | `systemctl is-active ufcd` | Running |

- Sensors are **discovered automatically**: whatever the console exposes becomes an entity, so other UniFi OS models usually work too.
- Some entities start **disabled**, and you can enable them under the entity's settings:
  - fans reading 0 rpm at setup, such as the unused fan3 and fan4;
  - temperatures below 10 °C at setup, such as the Dream Wall's unused `g1320_psu0`, which reads 3.6 °C.
- Disk temperatures are read every 5 minutes by default. `smartctl` runs with `-n standby`, so a sleeping disk is skipped rather than woken up.

## Fan control

Turn it on under **Settings → Devices & services → UniFi Fan Monitor → Configure → Allow Home Assistant to control the fans**. It is offered on consoles where UniFi OS drives the fans with `ufcd`. It has been tried on a Dream Wall running UniFi OS 6.0.19. You then get:

| Entity | What it does |
|---|---|
| Fan control (select) | **UniFi OS (automatic)**: `ufcd` drives the fans as usual. **Home Assistant (manual)**: `ufcd` is stopped and the fans hold the speeds you set. Switching to manual keeps the speeds `ufcd` last chose. |
| Fan 1 / Fan 2 / … (fan) | One per PWM channel, as a percentage. Setting a speed switches to manual by itself. |

While Home Assistant drives the fans:

- **Every poll reasserts the speeds.** If `ufcd` came back (after a console reboot, for example), it is stopped again and the speeds are rewritten.
- **A fail-safe timer on the console** gives the fans back to UniFi OS if Home Assistant stops renewing it: within 3 polling intervals (or 5 minutes, if that is longer) the console starts `ufcd` again by itself. Home Assistant renews it once half of that time has run out. This covers Home Assistant going offline, the network dropping, or the integration being disabled. It is a transient systemd timer: nothing is installed on the console, and a console reboot always brings `ufcd` back.
- **A temperature limit** (default 85 °C) hands the fans back to UniFi OS when the CPU or any board or PSU sensor reaches it.
- **A minimum speed** (default 30 %) applies to every speed Home Assistant sets. Set it to 0 to let the fans stop.
- Choosing **UniFi OS (automatic)**, turning fan control off, or removing the integration starts `ufcd` again.

The manual speeds survive Home Assistant restarts. Disk temperatures do not count toward the limit; to tie fan speed to a disk, write an automation that sets a fan's speed from the disk temperature sensor.

## Installation (HACS)

1. In HACS, open the ⋮ menu (top right) → **Custom repositories**.
2. Enter `https://github.com/JoeFu/ha-unifi-fan-monitor`, choose type **Integration**, and click **Add**.
3. Search HACS for **UniFi Fan Monitor** and click **Download**.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration** and search for **UniFi Fan Monitor**.

**Manual installation:** copy `custom_components/unifi_fan_monitor` into the `custom_components/` folder of your Home Assistant configuration directory, then restart.

## Setup

1. In the UniFi OS web UI, enable **SSH** under the console settings and set a password. The username is always `root`.
2. When adding the integration, enter the console's address (for example `192.168.1.1`), port 22, username `root` and the SSH password.
3. The next step shows the console's **SSH host key fingerprint** (`SHA256:...`). Compare it with the `ED25519 key fingerprint is SHA256:...` line you saw the first time you ran `ssh root@<console>` yourself. **Submit only if they match.**

After you submit, that key is pinned. If the console's key ever changes, the integration refuses to connect and asks you to re-authenticate and check the new fingerprint. A key can change after a factory reset, after some firmware updates, or because someone is intercepting the connection.

**The password is only sent after you confirm the fingerprint.** Reading the fingerprint does not log in.

### Options

Go to **Settings → Devices & services → UniFi Fan Monitor → Configure**:

- **Temperature and fan polling interval:** default 30 s, range 10–3600 s
- **Disk SMART polling interval:** default 300 s, range 60–86400 s
- **Allow Home Assistant to control the fans:** default off. See [Fan control](#fan-control).
- **Lowest fan speed Home Assistant may set:** default 30 %, range 0–100 %
- **Hand the fans back to UniFi OS at:** default 85 °C, range 50–110 °C

## Security

The integration runs only fixed scripts on the console (see [`remote.py`](custom_components/unifi_fan_monitor/remote.py)). For monitoring, two scripts that only read:

- files under `/sys/class/hwmon`
- `ubnt-systool cputemp`
- `systemctl cat` and `systemctl is-active ufcd.service`
- `hostname`
- `/etc/board.info` and `/usr/lib/version`, when present
- `smartctl -n standby -A`

Only with fan control turned on, and only once you choose a speed or manual mode, two more:

- taking control: `systemd-run` arms the transient `unifi-fan-monitor-failsafe` timer (which runs `systemctl start ufcd.service`) unless one is still running and not yet due for renewal, then `systemctl stop ufcd.service`, then a number from 0 to 255 is written to each `/sys/class/hwmon/hwmonN/[device/]pwmN` file. No other path can be written: the integration refuses any path that is not a `pwmN` file.
- handing back: `systemctl start ufcd.service`, then the fail-safe timer is removed.

Other points:

- Nothing is installed or persisted on the console, and no configuration is changed.
- UniFi OS only offers the `root` SSH account, so the integration logs in as root. The password is stored in Home Assistant's config entry storage (`.storage/core.config_entries`), like other integrations' passwords.
- No keys from `~/.ssh`, no ssh-agent, and no `~/.ssh/config` are used.
- Diagnostics (device page → **Download diagnostics**) redact the address, username, password and hostname.

## Known limitations

- Entities are created from what the console reports when the integration is added. If you add a disk or change hardware later, reload the integration to pick up new entities.
- UniFi does not document which component each of the three board temperature sensors measures, so they are named Board temperature 1/2/3.
- The device model and firmware version are read from `/etc/board.info` and `/usr/lib/version`. When those cannot be read, the model shows as "UniFi OS console".
- Brand icons inside the integration need Home Assistant 2026.3 or later. Older versions work, but show no icon.
- UniFi switches (USW) are not supported. Their fans are firmware-controlled and expose no hwmon interface.
- Which PWM channel drives which fan is not documented. Fan entities are named after their channel (Fan 1 is `pwm1`); on the Dream Wall `pwm1` and `pwm2` drive fans 1 and 2. A channel whose same-numbered fan reads 0 rpm at setup, such as the Dream Wall's `pwm3`, starts disabled.
- While Home Assistant drives the fans, the console's system journal records each renewal of the fail-safe timer: with the default 30 second polling, about every 2.5 minutes.
- Now and then another program on the console (UniFi OS's LCM daemon `ulcmd` has fan code too) puts an old speed back just after Home Assistant wrote a new one. The integration then writes it again, at most twice, a second apart, and only reports an error if it still does not hold. The diagnostics count these rewrites.

## Development

```bash
pip install -r requirements_test.txt
python -m pytest -v
```

The tests:

- run the shell scripts against a fake Dream Wall sysfs tree, with stand-ins for `systemctl` and `systemd-run` that keep `ufcd`'s state;
- test host key pinning, password login and reconnection against a local asyncssh server;
- run the config flow, entity setup and fan control (taking over, reasserting, the temperature limit, handing back) with the Home Assistant test harness.

## Credits

[iMike78/udm_pwm](https://github.com/iMike78/udm_pwm) and [iceteaSA/unifi-fan-control](https://github.com/iceteaSA/unifi-fan-control) documented the UniFi fan interfaces this integration reads. The code here was written independently.

The icon is the Ubiquiti brand icon from [home-assistant/brands](https://github.com/home-assistant/brands/tree/master/core_brands/ubiquiti). Ubiquiti, UniFi and the U logo are trademarks of Ubiquiti Inc. **This project is not affiliated with or endorsed by Ubiquiti.**

## License

[MIT](LICENSE)
