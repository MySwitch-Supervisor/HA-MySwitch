"""Constants for the MySwitch integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "my_switch"

CONF_SERIAL = "serial"
CONF_DEVICE_INFO = "device_info"
CONF_DEVICE_SELECT = "device"
# Persisted on the config entry once the config document has been published.
CONF_CONFIG_BOOTSTRAP_DONE = "config_bootstrap_done"

# Options
OPT_AVAILABILITY_TIMEOUT = "availability_timeout"
OPT_CONFIG_BOOTSTRAP = "config_bootstrap"
DEFAULT_AVAILABILITY_TIMEOUT = 90  # 3x the 30 s firmware keepalive
MIN_AVAILABILITY_TIMEOUT = 30
MAX_AVAILABILITY_TIMEOUT = 3600
DEFAULT_CONFIG_BOOTSTRAP = True

# Coordinator refresh (liveness re-evaluation) cadence.
REFRESH_INTERVAL_SECONDS = 30

# Firmware keepalive interval (30 s in the ESP firmware, verified).
FIRMWARE_KEEPALIVE_SECONDS = 30

# Platform.TIME is intentionally absent: scheduling is handled by Home
# Assistant itself (native schedule/automation helpers); the firmware's
# 14 schedule slots are not exposed by this integration.
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Topic builders. Base topic: my_switch_kh/{serial}
TOPIC_BASE = "my_switch_kh/{serial}"

TOPIC_INFO_TX = "my_switch_kh/{serial}/info/tx"
TOPIC_STATUS_TX = "my_switch_kh/{serial}/status/tx"
TOPIC_MANUAL_TX = "my_switch_kh/{serial}/manual/tx"
TOPIC_MANUAL_RX = "my_switch_kh/{serial}/manual/rx"
TOPIC_CONFIG_RX = "my_switch_kh/{serial}/config/rx"
TOPIC_OTA_TX = "my_switch_kh/{serial}/ota/tx"
TOPIC_KEEPALIVE = "my_switch_kh/{serial}/keepalive"
# Global wildcard used for auto-discovery of new devices via info/tx.
TOPIC_DISCOVERY = "my_switch_kh/+/info/tx"
# Global wildcard over retained config/rx (also carries the serial in the
# topic) - used as a second source for the config-flow broker scan.
TOPIC_CONFIG_DISCOVERY = "my_switch_kh/+/config/rx"
# Global wildcard over the non-retained keepalive, which every device
# publishes every FIRMWARE_KEEPALIVE_SECONDS - used as a third source for
# the config-flow broker scan when the retained topics are missing from
# the broker.
TOPIC_KEEPALIVE_DISCOVERY = "my_switch_kh/+/keepalive"

# QoS used for all publishes (firmware uses QoS 1).
MQTT_QOS = 1

# Firmware defaults (global.cpp / global.h, verified) - used to seed the
# normalised config when the device holds no retained cloud config.
FIRMWARE_DEFAULT_CONFIG: dict[str, object] = {
    "name": "",
    "debug": False,
    "schedulesEnabled": True,
    "notificationsEnabled": False,
    "timezone": 0,
    "deviceType": 2,
    "deviceCreated": True,
    "safetyTimeout": 60,
    "timerTimeout": 15,
    "maxCurrentWH": 25,
    "maxCurrentOther": 20,
    "mqttServer": "",
    "mqttPort": 1883,
    "debugTask": False,
    "debugRAM": False,
}

CONFIG_KEYS: tuple[str, ...] = (
    "name",
    "debug",
    "schedulesEnabled",
    "notificationsEnabled",
    "timezone",
    "deviceType",
    "deviceCreated",
    "safetyTimeout",
    "timerTimeout",
    "maxCurrentWH",
    "maxCurrentOther",
    "mqttServer",
    "mqttPort",
    "debugTask",
    "debugRAM",
)

DEVICE_TYPE_TIMER = 1
DEVICE_TYPE_WATER_HEATER = 2

# Selectable device types: user-facing label -> numeric ``deviceType``
# value (the enum the V2 app and server backend use: 1 "Timer",
# 2 "Water Heater"). Only the two supported operating modes are
# offered; the numeric value is what the integration transmits in the
# config/rx document.
DEVICE_TYPE_OPTIONS: dict[str, int] = {
    "Water Heater": DEVICE_TYPE_WATER_HEATER,
    "Timer": DEVICE_TYPE_TIMER,
}

# Signed whole-hour UTC offsets offered by the app; the firmware additionally
# applies EU summer time on top of the stored offset.
TIMEZONE_MIN = -11
TIMEZONE_MAX = 12

# Timer duration (manual/rx "duration") bounds in seconds.
TIMER_MIN_SECONDS = 1
TIMER_MAX_SECONDS = 86400

SERIAL_PATTERN = r"^[0-9A-Fa-f]{12}$"
