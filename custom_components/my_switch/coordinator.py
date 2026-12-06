"""MQTT coordinator for a single MySwitch device.

Subscribes to every device topic, mirrors the wire state into
:class:`~.models.MySwitchData`, and derives availability from the 30 s
firmware keepalive and the retained LWT on ``ota/tx``.

Config authority: on every entry load the coordinator first waits briefly
for the broker's retained ``config/rx`` replay and adopts it into the
mirror, then re-publishes it - now carrying the broker pair the user
entered at pairing time (plaintext LAN port 1883 by default). This matters
because the firmware re-applies whatever is retained on ``config/rx`` at
every MQTT (re)connect: a stale pair in the retained document (e.g. the
cloud broker's) would otherwise steer the device back to that broker at
every (re)boot. A device whose config the broker does not hold is seeded
with a fresh document instead.

Every real state change is pushed to the entities through
``async_set_updated_data``; the coordinator's periodic refresh only
re-evaluates liveness (no network I/O).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.components.mqtt.const import CONF_BROKER
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    BOOTSTRAP_SETTLE_SECONDS,
    CONF_CONFIG_BOOTSTRAP_DONE,
    CONF_DEVICE_BROKER,
    CONF_DEVICE_PORT,
    DEFAULT_AVAILABILITY_TIMEOUT,
    DEFAULT_BROKER_PORT,
    DEFAULT_CONFIG_BOOTSTRAP,
    MQTT_QOS,
    OPT_AVAILABILITY_TIMEOUT,
    OPT_CONFIG_BOOTSTRAP,
    OPT_DEVICE_BROKER_HOST,
    REFRESH_INTERVAL_SECONDS,
    TOPIC_CONFIG_RX,
)
from .models import MySwitchData

_LOGGER = logging.getLogger(__name__)


def _availability_timeout(entry: ConfigEntry) -> int:
    return float(
        entry.options.get(OPT_AVAILABILITY_TIMEOUT, DEFAULT_AVAILABILITY_TIMEOUT)
    )


def _mqtt_entry_port(mqtt_entry: ConfigEntry) -> int:
    """Fallback broker port: prefer the plaintext LAN port 1883.

    0, 1883, and 8883 all map to 1883 - local brokers (mosquitto/EMQX)
    serve plain 1883 and TLS 8883 on the same instance, and a device on
    the LAN should use the plain pair. A different port is kept as-is.
    """
    try:
        port = int(mqtt_entry.data.get(CONF_PORT) or DEFAULT_BROKER_PORT)
    except (TypeError, ValueError):
        return DEFAULT_BROKER_PORT
    if port in (0, DEFAULT_BROKER_PORT, 8883):
        return DEFAULT_BROKER_PORT
    return port


def _entry_port(value: Any, default: int) -> int:
    """A stored broker port, or ``default`` when absent or invalid."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 0 < port <= 65535 else default


def _device_broker_target(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[str, int] | None:
    """The (host, port) the device's config document should store.

    The device dials this broker directly (Home Assistant is not in the
    path), so it is asked at pairing time and stored in the entry data.
    Entries predating that step fall back to the ``device_broker_host``
    option override, then to the broker of the MQTT integration
    (1883 preferred). ``None`` = the broker is unknown (pair omitted).
    """
    from homeassistant.components import mqtt as mqtt_component

    fallback_host = ""
    fallback_port = DEFAULT_BROKER_PORT
    for candidate in hass.config_entries.async_entries(mqtt_component.DOMAIN):
        host = str(candidate.data.get(CONF_BROKER) or "").strip()
        if host:
            fallback_host = host
            fallback_port = _mqtt_entry_port(candidate)
            break

    host = str(entry.data.get(CONF_DEVICE_BROKER) or "").strip()
    if not host:
        host = str(entry.options.get(OPT_DEVICE_BROKER_HOST, "") or "").strip()
    if not host:
        host = fallback_host
    if not host:
        return None
    return (host, _entry_port(entry.data.get(CONF_DEVICE_PORT), fallback_port))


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
        # Set when any config/rx message (typically the broker's retained
        # replay) arrives - unblocks the bootstrap wait in setup.
        self._config_rx_seen: asyncio.Event = asyncio.Event()
        # The base class already hooks async_shutdown() to entry unload.
        entry.async_on_unload(self._unsub_all_mqtt)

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
        # Become config authority - first setup (or after the option is
        # re-enabled) only, and only while the config_bootstrap option is on.
        if not self.data.config_bootstrap_done and self.config_entry.options.get(
            OPT_CONFIG_BOOTSTRAP, DEFAULT_CONFIG_BOOTSTRAP
        ):
            await self._async_adopt_or_seed_config()

    async def _async_adopt_or_seed_config(self) -> None:
        """Adopt the broker's retained config, then re-assert it.

        The device re-applies whatever is retained on ``config/rx`` at every
        MQTT (re)connect, so an *old broker pair* in that document steers
        the device back to that broker (e.g. the cloud) on every (re)boot.
        The retained replay arrives within milliseconds of the subscription
        made above, so wait briefly for it: if it arrives it is adopted
        into the mirror by ``_on_config_rx``; either way the document is
        then re-published with the broker pair from the entry - either the
        adopted document (stale pair replaced) or a fresh seed for a
        device whose config the broker does not hold. The pair comes from
        the values entered at pairing time (plaintext LAN port 1883 by
        default); see ``_device_broker_target``.
        """
        try:
            await asyncio.wait_for(
                self._config_rx_seen.wait(), timeout=BOOTSTRAP_SETTLE_SECONDS
            )
        except TimeoutError:
            pass
        target = _device_broker_target(self.hass, self.config_entry)
        broker = f"{target[0]}:{target[1]}" if target else "unknown, pair omitted"
        if self.data.config_bootstrap_done:
            self.logger.info(
                "Retained config/rx for %s adopted - re-publishing it with "
                "the paired broker (%s)",
                self.data.serial,
                broker,
            )
        else:
            self.logger.info(
                "No retained config/rx on the broker for %s - seeding the "
                "device (broker: %s)",
                self.data.serial,
                broker,
            )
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

    async def publish_config(self, include_broker: bool | None = None) -> None:
        """Publish the normalised config/rx document (retained, QoS 1).

        The payload's ``mqttServer``/``mqttPort`` pair always names the
        broker the device was paired with at setup (plaintext LAN port
        1883 by default - see ``_device_broker_target``), so a device
        (re)boot points it back at this broker instead of whatever it was
        configured with before. ``include_broker=None`` includes the pair
        when that target is known, omits it when it is not (both or
        neither - see ``DeviceConfig.to_payload``).
        """
        from homeassistant.components.mqtt import async_publish

        target = _device_broker_target(self.hass, self.config_entry)
        if include_broker is None:
            include_broker = target is not None
        if target is not None:
            # Keep the mirror consistent with what is being published.
            self.data.config.values["mqttServer"] = target[0]
            self.data.config.values["mqttPort"] = target[1]
        payload = self.data.config_payload(include_broker)
        await async_publish(
            self.hass,
            self.data.config_rx_topic(),
            payload,
            qos=MQTT_QOS,
            retain=True,
        )
        self._mark_bootstrap_done()
        self.logger.debug(
            "Published config/rx for %s (broker: %s): %s",
            self.data.serial,
            f"{target[0]}:{target[1]}" if include_broker and target else "omitted",
            payload,
        )
        # The broker will echo nothing back (device topics are not
        # subscribed by HA here), but the device applies the config on
        # its next connect - refresh state so diagnostics reflect intent.
        self.async_set_updated_data(self.data)

    @callback
    def _mark_bootstrap_done(self) -> None:
        """Record that the device's config is established (persisted)."""
        self.data.config_bootstrap_done = True
        if not self.config_entry.data.get(CONF_CONFIG_BOOTSTRAP_DONE):
            new_data = {**self.config_entry.data, CONF_CONFIG_BOOTSTRAP_DONE: True}
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=new_data
            )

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
        self.data.status_seen = True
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
        """Retained device config replay (or a push while running)."""
        # Any message unblocks the bootstrap wait: a retained document that
        # is still invalid JSON means the broker *does* hold one, so we must
        # not seed on top of it either.
        self._config_rx_seen.set()
        payload = self._parse(msg)
        if payload is None:
            return
        if self.data.config.update_from(payload):
            self.logger.info(
                "Adopted config/rx for %s from broker: %s",
                self.data.serial,
                json.dumps(self.data.config.to_payload(), separators=(",", ":")),
            )
        if not self.data.config_bootstrap_done and self.config_entry.options.get(
            OPT_CONFIG_BOOTSTRAP, DEFAULT_CONFIG_BOOTSTRAP
        ):
            if msg.retain:
                # A retained document on the broker IS the device's current
                # config - the firmware re-applies it on every MQTT
                # (re)connect. Never clobber it: adopt silently (the device
                # already has it) instead of publishing over it.
                self._mark_bootstrap_done()
                self.logger.info(
                    "Using the broker's retained config/rx for %s as the "
                    "authoritative device config (bootstrap publish skipped)",
                    self.data.serial,
                )
            else:
                # A live push while running: re-assert HA as authority with
                # the (possibly merged) config.
                self.hass.async_create_task(self.publish_config())
        self.async_set_updated_data(self.data)

    # ------------------------------------------------------------------ #
    # Commands                                                            #
    # ------------------------------------------------------------------ #

    async def async_command_toggle(self) -> None:
        """Send the manual/rx toggle (timer/duration always 0).

        Scheduling is Home Assistant's job, so the device-side manual
        countdown stays disabled: the firmware only arms a countdown
        when it receives ``timer:1`` with ``duration>0``.
        """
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
