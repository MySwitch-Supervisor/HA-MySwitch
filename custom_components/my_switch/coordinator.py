"""MQTT coordinator for a single MySwitch device.

Subscribes to every device topic, mirrors the wire state into
:class:`~.models.MySwitchData`, derives availability from the 30 s firmware
keepalive and the retained LWT on ``ota/tx``, and publishes the normalised
full ``config/rx`` document (retained) so HA becomes the config authority -
the same convergence mechanism the production cloud egress uses.

Every real state change is pushed to the entities through
``async_set_updated_data``; the coordinator's periodic refresh only
re-evaluates liveness (no network I/O).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_CONFIG_BOOTSTRAP_DONE,
    DEFAULT_AVAILABILITY_TIMEOUT,
    DEFAULT_CONFIG_BOOTSTRAP,
    MQTT_QOS,
    OPT_AVAILABILITY_TIMEOUT,
    OPT_CONFIG_BOOTSTRAP,
    REFRESH_INTERVAL_SECONDS,
    TOPIC_CONFIG_RX,
)
from .models import MySwitchData

_LOGGER = logging.getLogger(__name__)


def _availability_timeout(entry: ConfigEntry) -> int:
    return float(
        entry.options.get(OPT_AVAILABILITY_TIMEOUT, DEFAULT_AVAILABILITY_TIMEOUT)
    )


class MySwitchCoordinator(DataUpdateCoordinator[MySwitchData]):
    """Coordinate all MQTT traffic for one MySwitch device (by serial)."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        data: MySwitchData,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"my_switch_{entry.unique_id}",
            config_entry=entry,
            update_interval=timedelta(seconds=REFRESH_INTERVAL_SECONDS),
            setup_method=self._async_setup_subscriptions,
            update_method=self._async_refresh_data,
        )
        self.data = data
        self._unsubscribers: list[Callable[[], None]] = []
        # Platform name -> listener unsubscribe for dynamic entity sets.
        self.dynamic_subscriptions: dict[str, Callable[[], None]] = {}
        # The base class already hooks async_shutdown() to entry unload.
        entry.async_on_unload(self._unsub_all_mqtt)

    @callback
    def async_register_dynamic_platform(
        self,
        platform: Any,
        platform_name: str,
        wanted_ids: Callable[[], set[int]],
        entity_factory: Any,
    ) -> None:
        """Wire up native dynamic add/remove of entities for a platform."""
        from .dynamic import register_dynamic_platform

        register_dynamic_platform(
            self, platform, platform_name, wanted_ids, entity_factory
        )

    # ------------------------------------------------------------------ #
    # Setup / teardown                                                    #
    # ------------------------------------------------------------------ #

    async def _async_setup_subscriptions(self) -> None:
        """Subscribe to every device topic (idempotent)."""
        if self._unsubscribers:
            return
        from homeassistant.components.mqtt import async_subscribe

        serial = self.data.serial
        base = self.data.base_topic()
        topics = {
            f"{base}/status/tx": self._on_status,
            f"{base}/info/tx": self._on_info,
            f"{base}/manual/tx": self._on_manual_tx,
            f"{base}/keepalive": self._on_keepalive,
            f"{base}/ota/tx": self._on_ota_tx,
            TOPIC_CONFIG_RX.format(serial=serial): self._on_config_rx,
        }
        for topic, handler in topics.items():
            self._unsubscribers.append(
                await async_subscribe(self.hass, topic, handler, qos=MQTT_QOS)
            )
        # Become config authority: publish the full normalised config as a
        # retained QoS-1 document (mirrors the production egress behaviour).
        # Only for the first setup (or after the option is re-enabled), and
        # only while the config_bootstrap option is on.
        if not self.data.config_bootstrap_done and self.config_entry.options.get(
            OPT_CONFIG_BOOTSTRAP, DEFAULT_CONFIG_BOOTSTRAP
        ):
            await self.publish_config()

    @callback
    def async_mark_offline(self, reason: str) -> None:
        """Set the device offline immediately (e.g. LWT)."""
        if self.data.online:
            self.data.online = False
            self.logger.info(
                "MySwitch %s marked offline (%s)", self.data.serial, reason
            )
            self.async_set_updated_data(self.data)

    @callback
    def async_mark_live(self) -> None:
        """Note a live (non-retained) device message."""
        self.data.last_live_ts = time.monotonic()
        if not self.data.online:
            self.data.online = True
            self.data.lwt_seen = False
            self.logger.info("MySwitch %s online", self.data.serial)
        self.async_set_updated_data(self.data)

    async def publish_config(self) -> None:
        """Publish the full 15-key config/rx document (retained, QoS 1)."""
        from homeassistant.components.mqtt import async_publish

        await async_publish(
            self.hass,
            self.data.config_rx_topic(),
            self.data.config_payload(),
            qos=MQTT_QOS,
            retain=True,
        )
        self.data.config_bootstrap_done = True
        if not self.config_entry.data.get(CONF_CONFIG_BOOTSTRAP_DONE):
            new_data = {**self.config_entry.data, CONF_CONFIG_BOOTSTRAP_DONE: True}
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=new_data
            )
        self.logger.debug(
            "Published config/rx for %s: %s",
            self.data.serial,
            self.data.config_payload(),
        )
        # The broker will echo nothing back (device topics are not
        # subscribed by HA here), but the device applies the config on
        # its next connect - refresh state so diagnostics reflect intent.
        self.async_set_updated_data(self.data)

    @callback
    def _unsub_all_mqtt(self) -> None:
        """Unsubscribe every topic on entry unload."""
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()

    # ------------------------------------------------------------------ #
    # Coordinator refresh (liveness only)                                 #
    # ------------------------------------------------------------------ #

    async def _async_refresh_data(self) -> MySwitchData:
        """Re-evaluate liveness; no network I/O."""
        if self.data.online and self.data.last_live_ts is not None:
            elapsed = time.monotonic() - self.data.last_live_ts
            if elapsed > _availability_timeout(self.config_entry):
                self.data.online = False
                self.logger.info(
                    "MySwitch %s offline: no message for %.0f s",
                    self.data.serial,
                    elapsed,
                )
        return self.data

    # ------------------------------------------------------------------ #
    # Message handlers                                                    #
    # ------------------------------------------------------------------ #

    def _parse(self, msg) -> dict[str, Any] | None:
        # 2026.x MQTT clients deliver payloads already decoded to str
        # (utf-8); tolerate raw bytes for robustness.
        raw = msg.payload
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            self.logger.warning(
                "Bad JSON from %s on %s: %s",
                self.data.serial,
                msg.topic,
                err,
            )
            return None
        if not isinstance(payload, dict):
            self.logger.warning(
                "Non-object JSON on %s from %s", msg.topic, self.data.serial
            )
            return None
        return payload

    @callback
    def _on_status(self, msg) -> None:
        payload = self._parse(msg)
        if payload is None:
            return
        status = self.data.status
        prev_output = status.output_status
        status.update_from(payload)
        if status.output_status != prev_output:
            # The water-heater eco task (deviceType 2) force-cuts the output
            # when the load current stays below 5 A for 10 s after an ON,
            # so the power switch flips back off without any HA action.
            # Log the transition so that is easy to trace.
            self.logger.info(
                "MySwitch %s power output switched %s (eco mode: %s)",
                self.data.serial,
                "ON" if status.output_status else "OFF",
                "active" if status.eco else "inactive",
            )
        self.async_mark_live()

    @callback
    def _on_info(self, msg) -> None:
        payload = self._parse(msg)
        if payload is None:
            return
        self.data.info.update_from(payload)
        self.async_mark_live()

    @callback
    def _on_manual_tx(self, msg) -> None:
        payload = self._parse(msg)
        if payload is None:
            return
        self.data.manual.update_from(payload)
        # The firmware publishes manual/tx right after every relay change;
        # the authoritative relay state always arrives via status/tx.
        self.async_mark_live()

    @callback
    def _on_keepalive(self, msg) -> None:
        # Body is {keepAlive: true, timestamp}; presence is the signal.
        self.async_mark_live()

    @callback
    def _on_ota_tx(self, msg) -> None:
        """Retained LWT: the broker published it because the device dropped."""
        payload = self._parse(msg)
        if payload:
            self.data.lwt_payload = payload
        self.data.lwt_seen = True
        self.async_mark_offline("LWT received on ota/tx")

    @callback
    def _on_config_rx(self, msg) -> None:
        """Retained cloud config seed (or a cloud push while running)."""
        payload = self._parse(msg)
        if payload is None:
            return
        if self.data.config.update_from(payload):
            self.logger.info(
                "Adopted config/rx for %s from broker: %s",
                self.data.serial,
                json.dumps(self.data.config.to_payload(), separators=(",", ":")),
            )
            # Re-assert HA as authority with the (possibly merged) config.
            if not msg.retain and self.config_entry.options.get(
                OPT_CONFIG_BOOTSTRAP, DEFAULT_CONFIG_BOOTSTRAP
            ):
                self.hass.async_create_task(self.publish_config())
            self.async_set_updated_data(self.data)

    # ------------------------------------------------------------------ #
    # Commands                                                            #
    # ------------------------------------------------------------------ #

    async def async_command_toggle(self) -> None:
        """Send the manual/rx toggle with the current timer settings."""
        from homeassistant.components.mqtt import async_publish

        await async_publish(
            self.hass,
            f"{self.data.base_topic()}/manual/rx",
            self.data.manual_rx_payload(),
            qos=MQTT_QOS,
        )
        self.logger.debug(
            "Sent manual/rx toggle for %s: %s",
            self.data.serial,
            self.data.manual_rx_payload(),
        )

    async def async_command_timer(self, duration: int, timer: int = 1) -> None:
        """Persist timer/duration without toggling (manual:false)."""
        from homeassistant.components.mqtt import async_publish

        await async_publish(
            self.hass,
            f"{self.data.base_topic()}/manual/rx",
            self.data.timer_payload(duration, timer),
            qos=MQTT_QOS,
        )
        self.data.manual.duration = duration
        self.data.manual.timer = timer
        self.async_set_updated_data(self.data)
