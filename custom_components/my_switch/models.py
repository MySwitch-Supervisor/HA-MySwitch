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

    @property
    def has_explicit_broker(self) -> bool:
        """True when the mirror holds a real broker address.

        Devices already configured (via their web portal or a retained
        ``config/rx``) store a broker; a fresh mirror's empty ``mqttServer``
        is the marker that we do not know it.
        """
        return bool(str(self.values.get("mqttServer") or "").strip())

    def to_payload(self, include_broker: bool = True) -> dict[str, Any]:
        """Publish payload in stable key order.

        All keys must normally be present (a missing key resets that field
        on the device), with one exception: the ``mqttServer``/``mqttPort``
        *pair*. Firmware <26.7 only null-guarded ``mqttServer`` in
        ``load_config()`` and zeroed ``mqttPort`` from a missing key, so the
        two keys are either both present or both absent. (Since 26.7 the
        firmware also ignores a zero port / missing pair, which makes the
        omission safe on any device; pre-26.7 devices need the pair.) When
        absent, a device already pointed at a broker (e.g. via its web
        portal) keeps it.
        """
        payload: dict[str, Any] = {}
        for key in CONFIG_KEYS:
            if key in ("mqttServer", "mqttPort") and not include_broker:
                continue
            payload[key] = self.values[key]
        return payload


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
    # True once a live status/tx message has been received this session.
    # status/tx is event-driven and not retained, so after an HA restart
    # the mirror is stale until the first one; the switch entity restores
    # its last known state until then.
    status_seen: bool = False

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
        """Toggle command: manual:true, with the countdown always disabled.

        The firmware (re)applies ``timer``/``duration`` from every
        manual/rx message (missing also -> 0), so send 0/0 explicitly:
        scheduling is Home Assistant's job and the relay must stay on
        until HA toggles it off, never self-expire.
        """
        return json.dumps(
            {
                "manual": True,
                "timer": 0,
                "duration": 0,
            },
            separators=(",", ":"),
        )

    def config_payload(self, include_broker: bool | None = None) -> str:
        if include_broker is None:
            include_broker = self.config.has_explicit_broker
        return json.dumps(self.config.to_payload(include_broker), separators=(",", ":"))


def build_default_data(serial: str) -> MySwitchData:
    """Create a fresh per-device state container."""
    return MySwitchData(serial=serial)
