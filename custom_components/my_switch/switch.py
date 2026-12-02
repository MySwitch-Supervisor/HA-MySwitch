"""Switch platform: the device relay (single power output)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


class MySwitchPower(MySwitchEntity, SwitchEntity):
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

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send one ``manual/rx`` toggle pulse (firmware inverts the relay).

        Only when the mirrored state says OFF - a second pulse would flip it
        back (the firmware has no absolute ON command). The firmware resets
        eco/safety/energy/over-current on ON; mirrored here for immediate UI.
        The authoritative relay state follows via ``status/tx``.
        """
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
