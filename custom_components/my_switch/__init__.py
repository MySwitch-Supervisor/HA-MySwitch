"""The MySwitch integration.

Connects MySwitch V2 (ESP32-C3) devices straight onto Home Assistant's own
Mosquitto broker - no cloud, no extra broker, no firmware changes:

* device -> broker: status/info/manual/keepalive messages + LWT
* broker -> device: commands (relay toggle, timer, config)

Scheduling is left to Home Assistant itself (native schedules/automations);
the firmware's ``schedules/*`` slots are intentionally not exposed.

A device is identified by its serial (12-hex-digit WiFi MAC), which the
firmware uses as its MQTT client id and in every topic.

Docs: docs/MYSWITCH_ARCHITECTURE.md, docs/MQTT_PROTOCOL.md
"""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import (
    Event,
    HomeAssistant,
    ServiceCall,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir

from .broker import device_broker_issue_id, has_explicit_broker
from .const import (
    CONF_CONFIG_BOOTSTRAP_DONE,
    CONF_SERIAL,
    DOMAIN,
    MQTT_QOS,
    PLATFORMS,
    SERIAL_PATTERN,
    TOPIC_DISCOVERY,
)
from .coordinator import MySwitchCoordinator
from .models import build_default_data

_LOGGER = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Component setup: discovery watcher + services                                #
# --------------------------------------------------------------------------- #


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the MySwitch component (services + device discovery)."""
    hass.data[DOMAIN] = {}
    await _register_services(hass)
    _maybe_start_discovery(hass)

    @callback
    def _on_component_loaded(event: Event) -> None:
        """Start discovery if MQTT finishes loading after us."""
        if event.data.get("component") == "mqtt":
            _maybe_start_discovery(hass)

    hass.bus.async_listen(EVENT_COMPONENT_LOADED, _on_component_loaded)
    return True


def _maybe_start_discovery(hass: HomeAssistant) -> None:
    """Subscribe to info/tx once, when the MQTT client is usable."""
    if hass.data[DOMAIN].get("_discovery_started"):
        return
    if not mqtt.mqtt_config_entry_enabled(hass):
        return
    hass.data[DOMAIN]["_discovery_started"] = True

    @callback
    def _on_info(msg: mqtt.ReceiveMessage) -> None:
        """Auto-create a config entry for a serial we do not know yet."""
        parts = msg.topic.split("/")
        # my_switch_kh/{serial}/info/tx  ->  4 parts
        if len(parts) != 4:
            return
        serial = parts[1].upper()
        if not re.fullmatch(SERIAL_PATTERN, serial):
            return
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.unique_id == serial:
                return
        for progress in hass.config_entries.flow.async_progress(DOMAIN):
            if progress["context"].get("unique_id") == serial:
                return
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": "discovery"},
                data={CONF_SERIAL: serial},
            )
        )

    async def _subscribe_discovery() -> None:
        await mqtt.async_subscribe(hass, TOPIC_DISCOVERY, _on_info, qos=MQTT_QOS)

    hass.async_create_task(_subscribe_discovery())


# --------------------------------------------------------------------------- #
# Services                                                                     #
# --------------------------------------------------------------------------- #


def _coordinator_for_entry(hass: HomeAssistant, entry_id: str) -> MySwitchCoordinator:
    try:
        return hass.data[DOMAIN][entry_id]
    except KeyError as err:
        raise HomeAssistantError(
            f"No loaded MySwitch entry with id {entry_id!r} (is it configured?)"
        ) from err


async def _service_set_device_name(call: ServiceCall) -> None:
    """Rename the device (firmware ``name`` field; full config re-publish)."""
    coordinator = _coordinator_for_entry(call.hass, call.data["entry_id"])
    if coordinator.pulse_in_flight:
        raise HomeAssistantError(
            "The device is briefly switching mode to apply a setting; "
            "try again in a few seconds."
        )
    coordinator.data.config.values["name"] = call.data["name"]
    await coordinator.publish_config()


async def _register_services(hass: HomeAssistant) -> None:
    """Register the device-name service."""
    hass.services.async_register(
        DOMAIN,
        "set_device_name",
        _service_set_device_name,
        schema=vol.Schema(
            {
                vol.Required("entry_id"): cv.string,
                vol.Required("name"): cv.string,
            }
        ),
    )


# --------------------------------------------------------------------------- #
# Repairs: legacy entries without a paired broker                              #
# --------------------------------------------------------------------------- #


@callback
def _async_sync_device_broker_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Create/remove the repairs issue for a missing paired broker.

    Entries created before 1.2.0 carry no broker pair of their own, so the
    device's config document names the broker HA itself is connected to.
    On HAOS that is the Mosquitto add-on's internal name (``core-mosquitto``),
    which the device cannot resolve on the LAN - a device reboot can leave
    it on a broker it can no longer reach. The issue asks the user to pin
    the host the device should actually dial; it disappears as soon as an
    explicit broker exists in the entry (the fix flow or the options flow
    both set the ``device_broker_host`` option).
    """
    issue_id = device_broker_issue_id(entry.unique_id)
    if has_explicit_broker(entry):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    # No early out for an existing issue: non-persistent issues are reloaded
    # from storage with active=False after a restart, and would stay hidden
    # from the repairs list until re-created. async_create_issue maps to
    # get_or_create, which re-activates a leftover entry in place.
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="device_broker",
        translation_placeholders={"serial": entry.data.get(CONF_SERIAL, "?")},
    )


async def _async_on_entry_update(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Keep the repairs issue in sync with option changes."""
    _async_sync_device_broker_issue(hass, entry)


# --------------------------------------------------------------------------- #
# Config entry lifecycle                                                       #
# --------------------------------------------------------------------------- #


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a MySwitch device from its config entry."""
    serial = entry.data[CONF_SERIAL]
    data = build_default_data(serial)
    if entry.data.get(CONF_CONFIG_BOOTSTRAP_DONE):
        # Already seeded the device in an earlier session; no re-bootstrap.
        data.config_bootstrap_done = True
    coordinator = MySwitchCoordinator(hass, entry, data)
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN][entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_on_entry_update))
    _async_sync_device_broker_issue(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry (coordinator hooks fire on entry unload)."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data[DOMAIN].pop(entry.entry_id, None)
    return True
