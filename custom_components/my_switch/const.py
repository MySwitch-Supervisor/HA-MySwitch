"""Constants for the MySwitch integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "my_switch"

CONF_SERIAL = "serial"
CONF_DEVICE_INFO = "device_info"
CONF_DEVICE_SELECT = "device"
# Broker host/port the device dials directly (asked at pairing time, the
# config flow's "broker" step). The integration stores this pair in every
# config/rx document it publishes so the device always (re)connects to the
# local broker - the firmware 26.6 that is out in the field cannot cope
# with a missing/zero port, so the pair is never left out.
CONF_DEVICE_BROKER = "device_broker"
CONF_DEVICE_PORT = "device_port"
# Persisted on the config entry once the config document has been published.
CONF_CONFIG_BOOTSTRAP_DONE = "config_bootstrap_done"

# Options
OPT_AVAILABILITY_TIMEOUT = "availability_timeout"
OPT_CONFIG_BOOTSTRAP = "config_bootstrap"
DEFAULT_AVAILABILITY_TIMEOUT = 90  # 3x the 30 s firmware keepalive
MIN_AVAILABILITY_TIMEOUT = 30
MAX_AVAILABILITY_TIMEOUT = 3600
DEFAULT_CONFIG_BOOTSTRAP = True

# How long first setup waits for the broker's retained config/rx to be
# replayed (it arrives within milliseconds of the subscription when the
# broker already holds the device's config). After the timeout the
# integration seeds a fresh device instead of publishing defaults over it.
BOOTSTRAP_SETTLE_SECONDS = 5.0

# Option-level override of the paired broker host, for entries created
# before the pairing step asked for it. OPT_DEVICE_BROKER_HOST is a host
# only - the port stays the one paired (or the 1883-preferred fallback).
OPT_DEVICE_BROKER_HOST = "device_broker_host"
# Empty = derive from the MQTT config entry. Set it when the device must
# reach the broker under a different name than HA uses (e.g. the HAOS
# Mosquitto add-on host is not resolvable from LAN devices - use the
# machine's LAN IP instead).
DEFAULT_DEVICE_BROKER_HOST = ""
DEFAULT_BROKER_PORT = 1883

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

# Safety cut-off (config/rx "safetyTimeout") bounds in minutes. The firmware
# keeps the value as uint32 in NVS but the runtime field is a C int holding
# milliseconds, so values above ~35 790 min would overflow; 720 (12 h) leaves
# a wide margin while still behaving like a fuse.
SAFETY_MIN_MINUTES = 5
SAFETY_MAX_MINUTES = 720
DEFAULT_SAFETY_TIMEOUT_MINUTES = 60

# How long the device is held in Timer mode when the cut-off is changed, so
# the firmware rebuilds its eco/safety tasks and re-reads the new value.
DEVICE_TYPE_PULSE_SECONDS = 15.0

SERIAL_PATTERN = r"^[0-9A-Fa-f]{12}$"
