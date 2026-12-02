"""Diagnostics platform: entry + full coordinator data + last LWT."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import MySwitchCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return all known device state for debugging."""
    coordinator: MySwitchCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    return {
        "entry": {
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "device": {
            "serial": data.serial,
            "online": data.online,
            "last_live_message_age_s": (
                -1
                if data.last_live_ts is None
                else round(time.monotonic() - data.last_live_ts, 1)
            ),
            "config_bootstrap_done": data.config_bootstrap_done,
            "info": data.info.__dict__,
            "status": data.status.__dict__,
            "manual": data.manual.__dict__,
            "config": data.config.values,
        },
        "lwt": {
            "seen": data.lwt_seen,
            "payload": data.lwt_payload,
        },
    }
