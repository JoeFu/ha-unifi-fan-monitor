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
