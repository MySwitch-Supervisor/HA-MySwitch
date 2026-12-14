"""Config flow for the MySwitch (KH) integration.

The manual flow scans the MQTT broker for MySwitch devices instead of
asking the user for a serial number: the firmware publishes ``info/tx``
and ``config/rx`` as *retained* messages, so a brief wildcard subscription
reveals every device registered on the broker. If a device's retained
messages are missing from the broker, the non-retained ``keepalive``
topic (published by every live device every 30 seconds) is scanned too,
which is why the scan window is longer than the firmware keepalive
interval. The serial is carried in the topic itself, so all three sources
work. A manual serial entry remains as a fallback for devices that are
not (yet) publishing. The final step asks for the broker host and port the
device itself must reach (the device is not bridged through Home
Assistant) and stores that pair in the entry; the coordinator (re)
publishes it, retained, on the device's config/rx on every change.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

import probatio
from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .broker import async_mqtt_entry_hass, async_suggested_device_broker_host
from .const import (
    CONF_CONFIG_BOOTSTRAP_DONE,
    CONF_DEVICE_BROKER,
    CONF_DEVICE_PORT,
    CONF_DEVICE_SELECT,
    CONF_SERIAL,
    DEFAULT_AVAILABILITY_TIMEOUT,
    DEFAULT_BROKER_PORT,
    DEFAULT_CONFIG_BOOTSTRAP,
    DEFAULT_DEVICE_BROKER_HOST,
    DOMAIN,
    FIRMWARE_KEEPALIVE_SECONDS,
    MAX_AVAILABILITY_TIMEOUT,
    MIN_AVAILABILITY_TIMEOUT,
    MQTT_QOS,
    OPT_AVAILABILITY_TIMEOUT,
    OPT_CONFIG_BOOTSTRAP,
    OPT_DEVICE_BROKER_HOST,
    SERIAL_PATTERN,
    TOPIC_CONFIG_DISCOVERY,
    TOPIC_DISCOVERY,
    TOPIC_KEEPALIVE_DISCOVERY,
)

_LOGGER = logging.getLogger(__name__)

# The select option that sends the user to the manual serial step.
_MANUAL = "manual"

# How long to listen for retained messages: settle briefly after the first
# *retained* hit (all retained messages for a wildcard subscription arrive
# within a few milliseconds). If only non-retained keepalive traffic
# arrives, listen until the timeout, which is longer than one full
# firmware keepalive cycle so a live device is guaranteed to be caught.
_SCAN_SETTLE_SECONDS = 1.5
_SCAN_TIMEOUT_SECONDS = FIRMWARE_KEEPALIVE_SECONDS + 5


def _serial_from_topic(topic: str) -> str | None:
    """Extract the serial from a my_switch_kh/<serial>/.../... topic."""
    parts = topic.split("/")
    if len(parts) >= 3:
        serial = parts[1].upper()
        if re.fullmatch(SERIAL_PATTERN, serial):
            return serial
    return None


async def _broker_schema(hass: HomeAssistant) -> probatio.Schema:
    """The broker the device itself must reach (pairing step).

    Pre-filled where sensible: the MQTT integration's broker host when it
    is resolvable on the LAN, otherwise the machine's own LAN IP - a
    single-label add-on name such as ``core-mosquitto`` (the HAOS
    Mosquitto add-on) only resolves inside Docker's internal network and
    the device would not be able to dial it. Port defaults to the
    standard plaintext LAN port 1883 (what local mosquitto/EMQX
    deployments serve; enter 8883 only for a TLS-only setup).
    """
    mqtt_entry = async_mqtt_entry_hass(hass)
    host = await async_suggested_device_broker_host(hass, mqtt_entry)
    return probatio.Schema(
        {
            probatio.Required(CONF_DEVICE_BROKER, default=host): probatio.All(
                str, probatio.Length(min=1)
            ),
            probatio.Required(CONF_DEVICE_PORT, default=DEFAULT_BROKER_PORT): probatio.All(
                int, probatio.Range(min=1, max=65535)
            ),
        }
    )


def _select_schema(serials: list[str]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_DEVICE_SELECT): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=serial, label=f"MySwitch {serial}")
                        for serial in serials
                    ]
                    + [
                        SelectOptionDict(
                            value=_MANUAL,
                            label="Enter serial manually",
                        )
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


_MANUAL_SCHEMA = probatio.Schema({probatio.Required(CONF_SERIAL): str})


class MySwitchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle manual setup (broker scan) plus MQTT auto-discovery."""

    def __init__(self) -> None:
        self._scan_task: asyncio.Task | None = None

    async def async_step_user(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Scan the broker for devices, then hand over to the picker."""
        if not mqtt.mqtt_config_entry_enabled(self.hass):
            return self.async_abort(reason="mqtt_not_setup")

        if self._scan_task is None:
            self._scan_task = self.hass.async_create_task(self._async_scan_broker())
            return self.async_show_progress(
                step_id="user",
                progress_action="scanning_broker",
                progress_task=self._scan_task,
            )

        if self._scan_task.done():
            if exception := self._scan_task.exception():
                _LOGGER.warning("Broker scan failed: %s", exception, exc_info=exception)
            return self.async_show_progress_done(next_step_id="user_select")

        # Task still running: keep showing progress.
        return self.async_show_progress(
            step_id="user",
            progress_action="scanning_broker",
            progress_task=self._scan_task,
        )

    async def async_step_user_select(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Offer the found devices, or fall back to manual entry."""
        if user_input is not None:
            if user_input[CONF_DEVICE_SELECT] == _MANUAL:
                return self.async_show_form(
                    step_id="user_manual", data_schema=_MANUAL_SCHEMA
                )
            serial = user_input[CONF_DEVICE_SELECT]
            return await self._async_broker_step(serial)

        serials = self.context.get("scan_serials", [])
        if not serials:
            return self.async_show_form(
                step_id="user_manual", data_schema=_MANUAL_SCHEMA
            )
        return self.async_show_form(
            step_id="user_select", data_schema=_select_schema(serials)
        )

    async def async_step_user_manual(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Fallback: enter the serial by hand."""
        errors: dict[str, str] = {}
        if user_input is not None:
            serial = re.sub(r"[\s:.-]", "", user_input[CONF_SERIAL]).upper()
            if not re.fullmatch(SERIAL_PATTERN, serial):
                errors["base"] = "invalid_serial"
            else:
                return await self._async_broker_step(serial)
        return self.async_show_form(
            step_id="user_manual", data_schema=_MANUAL_SCHEMA, errors=errors
        )

    async def _async_broker_step(self, serial: str) -> FlowResult:
        """Validate uniqueness, then hand over to the broker step."""
        await self.async_set_unique_id(serial)
        self._abort_if_unique_id_configured()
        self.context["serial"] = serial
        return await self.async_step_broker()

    async def async_step_broker(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for the broker host/port the device itself must reach.

        The device is not bridged through Home Assistant: it dials this
        broker directly, so it must be an address the device can resolve
        on the network (e.g. the machine's LAN IP). The pair is stored in
        the entry and (re)published, retained, on config/rx by the
        coordinator on every change.
        """
        if user_input is not None:
            serial = self.context["serial"]
            return self.async_create_entry(
                title=f"MySwitch {serial}",
                data={
                    CONF_SERIAL: serial,
                    CONF_DEVICE_BROKER: str(user_input[CONF_DEVICE_BROKER]).strip(),
                    CONF_DEVICE_PORT: int(user_input[CONF_DEVICE_PORT]),
                },
            )
        return self.async_show_form(
            step_id="broker",
            data_schema=await _broker_schema(self.hass),
            description_placeholders={"serial": self.context["serial"]},
        )

    async def _async_scan_broker(self) -> None:
        """Collect serials from retained info/tx, config/rx, and keepalive.

        Retained topics (info/tx, config/rx) are delivered instantly on
        subscribe, so the scan settles shortly after the first retained
        hit. The keepalive topic is not retained: every live device
        publishes to it once every FIRMWARE_KEEPALIVE_SECONDS (30 s), so if
        the retained messages are absent from the broker the scan waits a
        full keepalive cycle instead of giving up early.
        """
        serials: set[str] = set()
        unsubscribers: list[Callable[[], None]] = []
        loop = self.hass.loop
        first_retained_seen: float | None = None

        @callback
        def _on_message(msg: mqtt.ReceiveMessage) -> None:
            nonlocal first_retained_seen
            topic = str(msg.topic)
            serial = _serial_from_topic(topic)
            if serial is None:
                return
            serials.add(serial)
            if (
                topic.endswith(("/info/tx", "/config/rx"))
                and first_retained_seen is None
            ):
                first_retained_seen = loop.time()

        for topic in (
            TOPIC_DISCOVERY,
            TOPIC_CONFIG_DISCOVERY,
            TOPIC_KEEPALIVE_DISCOVERY,
        ):
            # async_subscribe is awaitable: await it, then call the returned
            # unsubscribe callback to detach.
            unsubscribers.append(
                await mqtt.async_subscribe(self.hass, topic, _on_message, qos=MQTT_QOS)
            )

        start = loop.time()
        try:
            while True:
                now = loop.time()
                if (
                    first_retained_seen is not None
                    and now - first_retained_seen >= _SCAN_SETTLE_SECONDS
                ):
                    break
                if now - start >= _SCAN_TIMEOUT_SECONDS:
                    break
                await asyncio.sleep(0.2)
        finally:
            for unsub in unsubscribers:
                unsub()

        known = {
            entry.unique_id.upper()
            for entry in self._async_current_entries(include_ignore=True)
            if entry.unique_id
        }
        self.context["scan_serials"] = sorted(serials - known)

    async def async_step_discovery(
        self, data: dict[str, str] | None = None
    ) -> FlowResult:
        """A device announced itself on my_switch_kh/+/info/tx."""
        serial = (data or {}).get(CONF_SERIAL, "")
        if not re.fullmatch(SERIAL_PATTERN, serial):
            return self.async_abort(reason="invalid_serial")
        self.context["serial"] = serial
        await self.async_set_unique_id(serial)
        self._abort_if_unique_id_configured()
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"serial": serial},
        )

    async def async_step_discovery_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Let the user confirm the auto-discovered device."""
        if user_input is not None:
            return await self._async_broker_step(self.context["serial"])
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"serial": self.context["serial"]},
        )

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow for an existing entry."""
        return MySwitchOptionsFlow()


class MySwitchOptionsFlow(OptionsFlow):
    """Handle availability-timeout / config-bootstrap options."""

    async def async_step_init(
        self, user_input: dict[str, object] | None = None
    ) -> FlowResult:
        """Show and commit the options form."""
        entry = self.config_entry
        if user_input is not None:
            # Re-enabling the bootstrap makes the integration reseed the
            # device configuration on the next reload.
            if user_input[OPT_CONFIG_BOOTSTRAP] and not bool(
                entry.options.get(OPT_CONFIG_BOOTSTRAP, DEFAULT_CONFIG_BOOTSTRAP)
            ):
                new_data = {**entry.data, CONF_CONFIG_BOOTSTRAP_DONE: False}
                self.hass.config_entries.async_update_entry(entry, data=new_data)
            return self.async_create_entry(
                data={
                    OPT_AVAILABILITY_TIMEOUT: user_input[OPT_AVAILABILITY_TIMEOUT],
                    OPT_CONFIG_BOOTSTRAP: user_input[OPT_CONFIG_BOOTSTRAP],
                    OPT_DEVICE_BROKER_HOST: str(
                        user_input.get(OPT_DEVICE_BROKER_HOST) or ""
                    ).strip(),
                }
            )
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        OPT_AVAILABILITY_TIMEOUT,
                        default=int(
                            entry.options.get(
                                OPT_AVAILABILITY_TIMEOUT,
                                DEFAULT_AVAILABILITY_TIMEOUT,
                            )
                        ),
                    ): probatio.All(
                        int,
                        probatio.Range(
                            min=MIN_AVAILABILITY_TIMEOUT,
                            max=MAX_AVAILABILITY_TIMEOUT,
                        ),
                    ),
                    probatio.Required(
                        OPT_CONFIG_BOOTSTRAP,
                        default=bool(
                            entry.options.get(
                                OPT_CONFIG_BOOTSTRAP,
                                DEFAULT_CONFIG_BOOTSTRAP,
                            )
                        ),
                    ): bool,
                    probatio.Optional(
                        OPT_DEVICE_BROKER_HOST,
                        default=str(
                            entry.options.get(
                                OPT_DEVICE_BROKER_HOST,
                                DEFAULT_DEVICE_BROKER_HOST,
                            )
                        ),
                    ): str,
                }
            ),
        )
