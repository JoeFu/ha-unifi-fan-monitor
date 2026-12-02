# UniFi Fan Monitor for Home Assistant

[![Validate](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[中文说明](README.zh-CN.md)

A **read-only** Home Assistant integration that monitors the temperatures and fan speeds of UniFi OS consoles (Dream Wall, UDM-Pro, UDM-SE and similar) over SSH. Use the sensors for history graphs and overheating alerts.

**It never changes fan settings.** The integration contains no code that writes to the device. The fans stay under the control of UniFi OS's own fan daemon, `ufcd`.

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

## Security

The integration runs only two fixed scripts on the console (see [`remote.py`](custom_components/unifi_fan_monitor/remote.py)). They only read:

- files under `/sys/class/hwmon`
- `ubnt-systool cputemp`
- `systemctl cat` and `systemctl is-active ufcd.service`
- `hostname`
- `/etc/board.info` and `/usr/lib/version`, when present
- `smartctl -n standby -A`

Other points:

- There is no code that writes to `/sys`, stops services or changes configuration.
- UniFi OS only offers the `root` SSH account, so the integration logs in as root. The password is stored in Home Assistant's config entry storage (`.storage/core.config_entries`), like other integrations' passwords.
- No keys from `~/.ssh`, no ssh-agent, and no `~/.ssh/config` are used.
- Diagnostics (device page → **Download diagnostics**) redact the address, username, password and hostname.

## Known limitations

- Entities are created from what the console reports when the integration is added. If you add a disk or change hardware later, reload the integration to pick up new entities.
- UniFi does not document which component each of the three board temperature sensors measures, so they are named Board temperature 1/2/3.
- The device model and firmware version are read from `/etc/board.info` and `/usr/lib/version`. When those cannot be read, the model shows as "UniFi OS console".
- Brand icons inside the integration need Home Assistant 2026.3 or later. Older versions work, but show no icon.
- UniFi switches (USW) are not supported. Their fans are firmware-controlled and expose no hwmon interface.

## Development

```bash
pip install -r requirements_test.txt
python -m pytest -v
```

The tests:

- run the two shell scripts against a fake Dream Wall sysfs tree;
- test host key pinning, password login and reconnection against a local asyncssh server;
- run the config flow and entity setup with the Home Assistant test harness.

## Credits

[iMike78/udm_pwm](https://github.com/iMike78/udm_pwm) and [iceteaSA/unifi-fan-control](https://github.com/iceteaSA/unifi-fan-control) documented the UniFi fan interfaces this integration reads. The code here was written independently.

The icon is the Ubiquiti brand icon from [home-assistant/brands](https://github.com/home-assistant/brands/tree/master/core_brands/ubiquiti). Ubiquiti, UniFi and the U logo are trademarks of Ubiquiti Inc. **This project is not affiliated with or endorsed by Ubiquiti.**

## License

[MIT](LICENSE)
