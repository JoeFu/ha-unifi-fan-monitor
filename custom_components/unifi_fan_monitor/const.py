"""Constants for UniFi Fan Monitor."""

from __future__ import annotations

import logging

DOMAIN = "unifi_fan_monitor"
LOGGER = logging.getLogger(__package__)

CONF_HOST_KEY = "host_key"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_DISK_INTERVAL = "disk_interval"

DEFAULT_PORT = 22
DEFAULT_USERNAME = "root"
DEFAULT_SCAN_INTERVAL = 30
DEFAULT_DISK_INTERVAL = 300
MIN_SCAN_INTERVAL = 10
MAX_SCAN_INTERVAL = 3600
MIN_DISK_INTERVAL = 60
MAX_DISK_INTERVAL = 86400

# Fan control (opt-in; off by default so the integration stays read-only).
CONF_ALLOW_CONTROL = "allow_control"
CONF_MIN_SPEED = "min_speed"
CONF_GUARD_TEMPERATURE = "guard_temperature"

DEFAULT_ALLOW_CONTROL = False
DEFAULT_MIN_SPEED = 30
DEFAULT_GUARD_TEMPERATURE = 85
MIN_GUARD_TEMPERATURE = 50
MAX_GUARD_TEMPERATURE = 110

# If Home Assistant stops renewing it, the console restarts ufcd on its own
# after this long, so the fans never stay on a manual speed nobody watches.
MIN_FAILSAFE_SECONDS = 300
FAILSAFE_POLLS = 3

MODE_UNIFI_OS = "unifi_os"
MODE_HOME_ASSISTANT = "home_assistant"
