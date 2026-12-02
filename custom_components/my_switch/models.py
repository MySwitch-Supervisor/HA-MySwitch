"""Runtime data models for the MySwitch integration.

All state mirrors what the firmware publishes or stores; units match the wire
protocol (see docs/MQTT_PROTOCOL.md).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .const import (
    CONFIG_KEYS,
    FIRMWARE_DEFAULT_CONFIG,
    TOPIC_BASE,
    TOPIC_CONFIG_RX,
    TOPIC_INFO_TX,
    TOPIC_OTA_TX,
)


@dataclass
class DeviceInfoState:
    """Identity data from info/tx."""

    firmware_version: str = ""
    mac: str = ""
    rssi: int | None = None
    ssid: str = ""

    def update_from(self, payload: dict[str, Any]) -> None:
        """Populate from an info/tx payload (missing keys tolerated)."""
        if "firmwareVersion" in payload:
            self.firmware_version = str(payload["firmwareVersion"])
        if "macAddress" in payload:
            self.mac = str(payload["macAddress"])
        if "wifiRSSI" in payload:
            self.rssi = int(payload["wifiRSSI"])
        if "wifiSSID" in payload:
            self.ssid = str(payload["wifiSSID"])


@dataclass
class DeviceStatus:
    """Mirror of the firmware status/tx document."""

    boot: bool = False
    eco: bool = False
    output_status: bool = False
    safety: bool = False
    timer: bool = False
    over_current: bool = False
    power_kw: float = 0.0
    voltage: float = 0.0
    energy_kwh: float = 0.0  # session cumulative (resets on every relay ON)
    power_outage: bool = False
    schedule_active: bool = False

    def update_from(self, payload: dict[str, Any]) -> None:
        if "boot" in payload:
            self.boot = bool(payload["boot"])
        if "eco" in payload:
            self.eco = bool(payload["eco"])
        if "outputStatus" in payload:
            self.output_status = bool(payload["outputStatus"])
        if "safety" in payload:
            self.safety = bool(payload["safety"])
        if "timer" in payload:
            self.timer = bool(payload["timer"])
        if "overCurrent" in payload:
            self.over_current = bool(payload["overCurrent"])
        if "currentPowerConsumption" in payload:
            self.power_kw = float(payload["currentPowerConsumption"])
        if "lineVoltage" in payload:
            self.voltage = float(payload["lineVoltage"])
        if "lastPowerConsumption" in payload:
            self.energy_kwh = float(payload["lastPowerConsumption"])
        if "powerOutage" in payload:
            self.power_outage = bool(payload["powerOutage"])
        if "schedule" in payload:
            self.schedule_active = bool(payload["schedule"])


@dataclass
class ManualState:
    """Mirror of manual/tx (the last manual command the device applied)."""

    timer: int = 0  # 0/1
    duration: int = 0  # seconds
    timestamp: int = 0  # epoch seconds of output enable, 0 otherwise

    def update_from(self, payload: dict[str, Any]) -> None:
        if "timer" in payload:
            self.timer = int(payload["timer"])
        if "duration" in payload:
            self.duration = int(payload["duration"])
        if "timestamp" in payload:
            self.timestamp = int(payload["timestamp"])


@dataclass
class DeviceConfig:
    """Normalised firmware configuration (the full 15-key config/rx object).

    Any field not explicitly set keeps the firmware default. Publishing must
    always send every key (a missing key resets the field on the device).
    """

    values: dict[str, Any] = field(
        default_factory=lambda: dict(FIRMWARE_DEFAULT_CONFIG)
    )

    def update_from(self, payload: dict[str, Any]) -> bool:
        """Merge a config/rx payload; returns True when anything changed."""
        changed = False
        for key in CONFIG_KEYS:
            if (
                key in payload
                and payload[key] is not None
                and self.values.get(key) != payload[key]
            ):
                self.values[key] = payload[key]
                changed = True
        return changed

    @property
    def device_type(self) -> int:
        return int(self.values.get("deviceType", 2))

    @property
    def name(self) -> str:
        return str(self.values.get("name", ""))

    def to_payload(self) -> dict[str, Any]:
        """Full 15-key publish payload in stable key order."""
        return {key: self.values[key] for key in CONFIG_KEYS}


@dataclass
class MySwitchData:
    """Per-device runtime state held by the coordinator."""

    serial: str
    info: DeviceInfoState = field(default_factory=DeviceInfoState)
    status: DeviceStatus = field(default_factory=DeviceStatus)
    manual: ManualState = field(default_factory=ManualState)
    config: DeviceConfig = field(default_factory=DeviceConfig)
    online: bool = False
    last_live_ts: float | None = None
    lwt_seen: bool = False
    lwt_payload: dict[str, Any] = field(default_factory=dict)
    config_bootstrap_done: bool = False

    # ------------------------------------------------------------------ #
    # Commands (exact wire payloads - see docs/MQTT_PROTOCOL.md §5)       #
    # ------------------------------------------------------------------ #

    def base_topic(self) -> str:
        return TOPIC_BASE.format(serial=self.serial)

    def info_tx_topic(self) -> str:
        return TOPIC_INFO_TX.format(serial=self.serial)

    def ota_tx_topic(self) -> str:
        return TOPIC_OTA_TX.format(serial=self.serial)

    def config_rx_topic(self) -> str:
        return TOPIC_CONFIG_RX.format(serial=self.serial)

    def manual_rx_payload(self) -> str:
        """Toggle command: manual:true + last known timer/duration.

        The firmware toggles the relay on manual:true and always (re)applies
        timer+duration from the same message; re-sending the current values
        matches the production app's behaviour (updateManual always carries
        the stored timer settings).
        """
        return json.dumps(
            {
                "manual": True,
                "timer": self.manual.timer,
                "duration": self.manual.duration,
            },
            separators=(",", ":"),
        )

    def timer_payload(self, duration: int, timer: int = 1) -> str:
        """manual:false updates timer/duration without toggling the relay."""
        return json.dumps(
            {"manual": False, "timer": timer, "duration": duration},
            separators=(",", ":"),
        )

    def config_payload(self) -> str:
        return json.dumps(self.config.to_payload(), separators=(",", ":"))


def build_default_data(serial: str) -> MySwitchData:
    """Create a fresh per-device state container."""
    return MySwitchData(serial=serial)
