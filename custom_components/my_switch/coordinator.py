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

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .broker import async_device_broker_target
from .const import (
    BOOTSTRAP_SETTLE_SECONDS,
    CONF_CONFIG_BOOTSTRAP_DONE,
    DEFAULT_AVAILABILITY_TIMEOUT,
    DEFAULT_CONFIG_BOOTSTRAP,
    DEVICE_TYPE_TIMER,
    DEVICE_TYPE_WATER_HEATER,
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
        # While a device-type pulse is in flight the writable entities are
        # locked out (see MySwitchEntity._async_require_pulse_idle) so the
        # user can neither toggle the output nor change any setting while
        # the device briefly flips to Timer and back.
        self.pulse_in_flight: bool = False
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
        default); see ``async_device_broker_target``.
        """
        try:
            await asyncio.wait_for(
                self._config_rx_seen.wait(), timeout=BOOTSTRAP_SETTLE_SECONDS
            )
        except TimeoutError:
            pass
        target = await async_device_broker_target(self.hass, self.config_entry)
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
        1883 by default - see ``async_device_broker_target``), so a device
        (re)boot points it back at this broker instead of whatever it was
        configured with before. ``include_broker=None`` includes the pair
        when that target is known, omits it when it is not (both or
        neither - see ``DeviceConfig.to_payload``).
        """
        from homeassistant.components.mqtt import async_publish

        target = await async_device_broker_target(self.hass, self.config_entry)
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

    async def _async_pulse_device_type(self, delay: float) -> None:
        """Force the firmware to re-apply ``safetyTimeout``.

        Firmware <26.7 only re-reads ``safetyTimeout`` when its device
        *type* changes (the eco/safety FreeRTOS tasks are torn down and
        recreated inside that branch); a plain ``safetyTimeout`` change is
        stored but never applied to the running task until a reboot. To
        apply it without asking the user to power-cycle, flip the device to
        Timer and back after ``delay`` seconds - each transition rebuilds
        the tasks and picks up the new value. Only meaningful while the
        device is a water heater (the only mode with a cutoff); the mirror
        is restored to the original type so the UI is unchanged.

        The restore runs as a tracked background task (cancellable and
        awaitable) stored on the coordinator, so a caller - or a test - can
        wait for it or cancel it deterministically.
        """
        original = self.data.config.values.get("deviceType", DEVICE_TYPE_WATER_HEATER)
        config = self.data.config

        # A pulse already in flight: cancel it so the new one starts fresh.
        pending = getattr(self, "_device_type_restore_task", None)
        if pending is not None and not pending.done():
            pending.cancel()

        try:
            config.values["deviceType"] = DEVICE_TYPE_TIMER
            self.pulse_in_flight = True
            await self.publish_config()
        except Exception:  # pragma: no cover - publish failure is non-fatal
            self.pulse_in_flight = False
            self.logger.warning(
                "Could not start the device-type pulse for %s",
                self.data.serial,
                exc_info=True,
            )
            return

        async def _restore() -> None:
            try:
                await asyncio.sleep(delay)
            finally:
                # Always unlock, even if the task is cancelled mid-pulse.
                self.pulse_in_flight = False
            config.values["deviceType"] = original
            await self.publish_config()

        self._device_type_restore_task = self.hass.async_create_background_task(
            _restore(), f"my_switch-{self.data.serial}-restore-type"
        )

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
