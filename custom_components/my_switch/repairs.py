"""Repairs flows for MySwitch devices whose broker pair needs fixing.

Entries created before 1.2.0 carry no paired broker, so the broker
written to their device configuration is *derived*: the MQTT
integration's own broker, which on HAOS is the Mosquitto add-on's
internal name (``core-mosquitto``) - resolvable by Home Assistant but
not by devices on the LAN. The fix flow asks for the host the device
itself must dial, stores it as the ``device_broker_host`` option (which
takes precedence over the derived broker), and re-publishes the device
configuration so the fix takes effect on the device's next MQTT
(re)connect without a Home Assistant restart.
"""

from __future__ import annotations

import asyncio
import logging
import typing

import probatio
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .broker import async_device_broker_target
from .const import DOMAIN, OPT_DEVICE_BROKER_HOST
from .coordinator import MySwitchCoordinator

_LOGGER = logging.getLogger(__name__)

# How long to retry the fix-flow re-publish while the MQTT client is
# transiently disconnected (a fix is usually applied right after connecting,
# when the client may still be coming up). The option is persisted regardless;
# any later device-config change re-asserts it, so we never fail the flow over
# a publish we can still land.
_REPUBLISH_ATTEMPTS = 5
_REPUBLISH_DELAY_S = 1.0


async def _republish_resilient(coordinator: MySwitchCoordinator) -> None:
    """Re-publish the device config, retrying while MQTT is disconnected.

    ``publish_config`` raises ``HomeAssistantError`` when the MQTT client is
    not connected; that must not 500 the fix flow (the option is already
    stored). Retry briefly, then log and carry on.
    """
    for attempt in range(_REPUBLISH_ATTEMPTS):
        try:
            await coordinator.publish_config()
            return
        except Exception:  # a publish failure must not 500 the fix
            if attempt == _REPUBLISH_ATTEMPTS - 1:
                _LOGGER.warning(
                    "Re-publishing the device config after broker fix failed "
                    "(is the MQTT integration connected?); the pinned host is "
                    "stored and will be applied on the next config change",
                    exc_info=True,
                )
            else:
                await _republish_delay()


async def _republish_delay() -> None:
    """Between retries (separate so tests can patch it)."""
    await asyncio.sleep(_REPUBLISH_DELAY_S)


class DeviceBrokerRepairFlow(RepairsFlow):
    """Collect the broker host the device must dial."""

    def __init__(self, data: dict[str, str | int | float | None] | None) -> None:
        """Initialize with the issue data (carries ``entry_id``)."""
        self._data = data or {}
        super().__init__()

    @property
    def entry_id(self) -> str:
        """Return the config entry id."""
        return typing.cast(str, self._data["entry_id"])

    def _entry(self) -> ConfigEntry | None:
        """Return the config entry, or None when it has been removed."""
        return self.hass.config_entries.async_get_entry(self.entry_id)

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        # The manager also passes data (issue_id) on the initial call, so
        # only treat the call as a submission when the host field is present.
        if user_input is not None and OPT_DEVICE_BROKER_HOST in user_input:
            host = str(user_input[OPT_DEVICE_BROKER_HOST]).strip()
            entry = self._entry()
            if entry is None:
                return self.async_abort(reason="entry_gone")
            new_options = {**entry.options, OPT_DEVICE_BROKER_HOST: host}
            self.hass.config_entries.async_update_entry(entry, options=new_options)
            # The entry stays loaded (repair flows do not unload it), so the
            # coordinator can re-publish the config with the pinned host
            # immediately; the device applies it on its next (re)connect.
            coordinator = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
            if isinstance(coordinator, MySwitchCoordinator):
                await _republish_resilient(coordinator)
            return self.async_create_entry(data={})

        entry = self._entry()
        default = ""
        if entry is not None:
            default = str(entry.options.get(OPT_DEVICE_BROKER_HOST, "") or "").strip()
            if not default:
                # Suggest what would be written right now, so the user sees
                # the (possibly bad) derived value before replacing it.
                target = await async_device_broker_target(self.hass, entry)
                if target is not None:
                    default = target[0]
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        OPT_DEVICE_BROKER_HOST, default=default
                    ): probatio.All(str, probatio.Length(min=1)),
                }
            ),
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the fix flow matching the given issue id."""
    if issue_id.startswith("device_broker_"):
        return DeviceBrokerRepairFlow(data)
    raise ValueError(f"unknown repair {issue_id}")
