"""Switch platform: the device relay (single power output)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


class MySwitchPower(MySwitchEntity, SwitchEntity, RestoreEntity):
    """The device relay (the single power output).

    Firmware behaviour (verified live against the device):
    * ``manual/rx manual:true`` is a *toggle* - the firmware applies it
      against its real relay state, so this entity works as a switch.
    * In water-heater mode (deviceType 2) the eco task cuts the output
      again if the element current stays below 5 A for 10 s (element not
      heating). The switch then flips back off and the "Eco mode" sensor
      turns on - see the "Eco mode" binary sensor and the coordinator
      log line "power output switched OFF (eco mode: active)".
    * In timer mode (deviceType 3) there is no eco task, so the output
      latches until toggled off.
    """

    def __init__(self, coordinator: MySwitchCoordinator) -> None:
        super().__init__(coordinator, "power", "Power")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.status.output_status

    async def async_added_to_hass(self) -> None:
        """Restore the last known relay state after an HA restart.

        ``status/tx`` is event-driven and not retained, so after a restart
        the mirrored relay state is False (and any safety/eco trip that
        happened while HA was down is invisible) until the device's next
        state event. Adopt the state HA last saw instead, so automations
        and the first command after a restart act on the truth.
        """
        await super().async_added_to_hass()
        data = self.coordinator.data
        if data.status_seen:
            return
        last_state = await self.async_get_last_state()
        if data.status_seen:
            # A live status/tx landed while the restore state was being
            # read - it is authoritative.
            return
        if last_state is None:
            return
        restored_on = last_state.state == STATE_ON
        if restored_on != data.status.output_status:
            # Seed the coordinator mirror too: async_turn_on/off guard on
            # it, so a restored-ON switch needs the mirror ON or the next
            # "off" press would be swallowed.
            data.status.output_status = restored_on
            _LOGGER.info(
                "Home Assistant restarted - restored power switch to %s "
                "from its last state (next status/tx from the device is "
                "authoritative)",
                "ON" if restored_on else "OFF",
            )
            self.coordinator.async_set_updated_data(data)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send one ``manual/rx`` toggle pulse (firmware inverts the relay).

        Only when the mirrored state says OFF - a second pulse would flip it
        back (the firmware has no absolute ON command). The firmware resets
        eco/safety/energy/over-current on ON; mirrored here for immediate UI.
        The authoritative relay state follows via ``status/tx``.
        """
        self._async_raise_if_pulse_locked()
        data = self.coordinator.data
        if data.status.output_status:
            return
        await self.coordinator.async_command_toggle()
        data.status.output_status = True
        data.status.eco = False
        data.status.safety = False
        data.status.timer = False
        data.status.over_current = False
        data.status.energy_kwh = 0.0
        data.status.power_outage = False
        data.status.schedule_active = False
        self.coordinator.async_set_updated_data(data)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send one ``manual/rx`` toggle pulse to drop the relay."""
        self._async_raise_if_pulse_locked()
        data = self.coordinator.data
        if not data.status.output_status:
            return
        await self.coordinator.async_command_toggle()
        data.status.output_status = False
        self.coordinator.async_set_updated_data(data)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the relay power switch."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities([MySwitchPower(coordinator)])
