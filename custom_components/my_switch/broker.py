"""Broker discovery for the device's MQTT client.

The device dials the broker *directly* (Home Assistant is not in the
path), so the address it stores must be resolvable from the device's
network - not merely from Home Assistant's own vantage point.

Resolution order for ``async_device_broker_target``:

1. The broker entered at pairing time (``data[CONF_DEVICE_BROKER]``).
2. The ``device_broker_host`` entry option - the user's manual override.
3. The broker of the MQTT integration Home Assistant itself is
   connected to - but only when that host is resolvable on the LAN: a
   single-label name (``core-mosquitto``, ``homeassistant``,
   ``mosquitto`` ...) is an internal container/add-on name that devices
   cannot resolve, so it is swapped for the machine's own LAN IP.
4. Unknown: ``None`` - the ``mqttServer``/``mqttPort`` pair is then
   omitted from the ``config/rx`` document rather than pointing the
   device at a broker it cannot reach.

The port follows the same entry data (``CONF_DEVICE_PORT``) when set,
otherwise 1883 is preferred for the MQTT integration's broker: local
brokers (mosquitto/EMQX) serve plain 1883 and TLS 8883 on the same
instance, and a device on the LAN should use the plain pair.
"""

from __future__ import annotations

import ipaddress
import logging

from homeassistant.components.mqtt.const import CONF_BROKER
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PORT
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DEVICE_BROKER,
    CONF_DEVICE_PORT,
    DEFAULT_BROKER_PORT,
    OPT_DEVICE_BROKER_HOST,
)

_LOGGER = logging.getLogger(__name__)


def is_lan_resolvable_host(host: str) -> bool:
    """True when a device on the LAN is likely to resolve *host*.

    IP addresses are always fine; so are dotted names (``ha.local``,
    ``192.168.1.177.nip.io``). A single-label name - ``core-mosquitto``,
    ``homeassistant``, ``localhost`` - only resolves inside Docker's
    internal add-on network, so it is treated as unreachable from the
    device.
    """
    host = (host or "").strip()
    # A literal IPv6 address is written in brackets in some URIs.
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host:
        return False
    try:
        # 192.168.1.20 and ::1 both count; anything unparseable below.
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return "." in host


def _entry_port(value: object, default: int) -> int:
    """A stored broker port, or *default* when absent or invalid."""
    try:
        port = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return port if 0 < port <= 65535 else default


def mqtt_entry_broker(mqtt_entry: ConfigEntry) -> tuple[str, int]:
    """The (host, preferred port) of an MQTT integration entry."""
    try:
        port = int(mqtt_entry.data.get(CONF_PORT) or DEFAULT_BROKER_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_BROKER_PORT
    # 0/1883/8883 all map to the plaintext LAN port (see module docstring
    # for the TLS reasoning); any other explicit port is kept.
    if port in (0, DEFAULT_BROKER_PORT, 8883):
        port = DEFAULT_BROKER_PORT
    return (str(mqtt_entry.data.get(CONF_BROKER) or "").strip(), port)


async def async_ha_lan_ip(hass: HomeAssistant) -> str:
    """The Home Assistant machine's plain LAN IPv4, or ``""``.

    Prefer the IP the http server bound to (``hass.config.api.local_ip``);
    otherwise ask the ``network`` component for the default adapter's
    IPv4. Both calls are best-effort: the value is advisory, never
    required.
    """
    api = hass.config.api
    if api is not None:
        ip = (api.local_ip or "").strip()
        if ip and ip not in ("0.0.0.0", "::"):
            return ip
    try:
        from homeassistant.components.network import async_get_adapters

        adapters = await async_get_adapters(hass)
    except Exception:  # pragma: no cover - the network component is advisory
        _LOGGER.debug("Could not read network adapters for LAN IP", exc_info=True)
        return ""
    for default_first in (True, False):
        for adapter in adapters:
            if not adapter.get("enabled"):
                continue
            if bool(adapter.get("default")) != default_first:
                continue
            for iface in adapter.get("ipv4") or []:
                ip = (iface.get("address") or "").strip()
                if ip and not ip.startswith("127."):
                    return ip
    return ""


def async_mqtt_entry_hass(hass: HomeAssistant) -> ConfigEntry | None:
    """The first loaded MQTT integration entry, if any."""
    from homeassistant.components import mqtt as mqtt_component

    for candidate in hass.config_entries.async_entries(mqtt_component.DOMAIN):
        if str(candidate.data.get(CONF_BROKER) or "").strip():
            return candidate
    return None


async def async_device_broker_target(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[str, int] | None:
    """The (host, port) the device's config document should store.

    See the module docstring for the resolution order and the reasoning.
    """
    host = str(entry.data.get(CONF_DEVICE_BROKER) or "").strip()
    entry_port = entry.data.get(CONF_DEVICE_PORT)
    port = _entry_port(entry_port, DEFAULT_BROKER_PORT)

    if not host:
        host = str(entry.options.get(OPT_DEVICE_BROKER_HOST, "") or "").strip()

    mqtt_host = ""
    mqtt_port = DEFAULT_BROKER_PORT
    mqtt_entry = async_mqtt_entry_hass(hass)
    if mqtt_entry is not None:
        mqtt_host, mqtt_port = mqtt_entry_broker(mqtt_entry)

    if not host:
        host = mqtt_host
        port = mqtt_port
        if host and not is_lan_resolvable_host(host):
            lan_ip = await async_ha_lan_ip(hass)
            if len(lan_ip) > 0:
                _LOGGER.info(
                    "MQTT broker host '%s' is a single-label name the device "
                    "cannot resolve - using the machine's LAN IP '%s' for "
                    "the device's broker pair",
                    host,
                    lan_ip,
                )
            else:
                _LOGGER.warning(
                    "MQTT broker host '%s' is a single-label name the device "
                    "cannot resolve and no LAN IP could be determined - "
                    "omitting the broker pair from the config/rx document",
                    host,
                )
            host = lan_ip

    if not host:
        return None
    return (host, port)


async def async_suggested_device_broker_host(
    hass: HomeAssistant, mqtt_entry: ConfigEntry | None
) -> str:
    """Suggested broker host when asking the user (config flow).

    The MQTT integration's broker host when it is resolvable on the LAN,
    otherwise the machine's LAN IP, otherwise ``""`` (no suggestion -
    the user types it in).
    """
    if mqtt_entry is not None:
        host, _ = mqtt_entry_broker(mqtt_entry)
        if host and is_lan_resolvable_host(host):
            return host
    return await async_ha_lan_ip(hass)


def has_explicit_broker(entry: ConfigEntry) -> bool:
    """True when the entry pins a broker host of its own.

    Either the pair entered at pairing time (``data[CONF_DEVICE_BROKER]``)
    or the ``device_broker_host`` option override. Entries without one are
    the pre-1.2.0 legacy entries whose broker pair is *derived* (MQTT
    integration's broker, possibly swapped for the LAN IP) and which
    carry the Repairs issue until the user pins one.
    """
    return bool(
        str(entry.data.get(CONF_DEVICE_BROKER) or "").strip()
        or str(entry.options.get(OPT_DEVICE_BROKER_HOST, "") or "").strip()
    )


def device_broker_issue_id(unique_id: str | None) -> str:
    """The repairs issue id for a legacy entry without a paired broker."""
    return f"device_broker_{unique_id or 'entry'}"
