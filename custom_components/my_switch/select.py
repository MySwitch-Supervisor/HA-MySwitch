"""Select platform: device type and timezone (UTC whole-hour offset).

Both are firmware ``config/rx`` fields. Changing them re-publishes the full
15-key config document (retained) - a missing key would reset that field on
the device, so the document is always complete.

Firmware notes (see docs/MQTT_PROTOCOL.md):
* ``deviceType`` 2 (water heater) starts the eco/safety tasks; any other
  value stops them.
* ``timezone`` is a signed whole-hour UTC offset; the firmware adds European
  summer time (+1 h) automatically during DST.
* ``mqttServer``/``mqttPort`` changes only take effect when the device
  re-initialises its MQTT client (next reboot).
"""

from __future__ import annotations

import logging
from typing import ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .const import (
    DEVICE_TYPE_OPTIONS,
    TIMEZONE_MAX,
    TIMEZONE_MIN,
)
from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


class MySwitchDeviceType(MySwitchEntity, SelectEntity):
    """Firmware device type (1 Timer / 2 Water heater).

    Options present the user-facing labels; on selection the matching
    numeric ``deviceType`` (the enum the firmware and the server backend
    expect) is stored, and the full 15-key config document is re-published.
    """

    _attr_name = "Device type"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options: ClassVar[list[str]] = list(DEVICE_TYPE_OPTIONS)

    def __init__(self, coordinator: MySwitchCoordinator) -> None:
        super().__init__(coordinator, "device-type", "Device type")

    @property
    def icon(self) -> str:
        if self.current_option == "Timer":
            return "mdi:timer-outline"
        return "mdi:water-boiler"

    @property
    def current_option(self) -> str | None:
        """Map the numeric deviceType back to its offered label."""
        wanted = int(self.coordinator.data.config.device_type)
        for label, value in DEVICE_TYPE_OPTIONS.items():
            if value == wanted:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        """Map the label to the backend enum value and re-publish config."""
        self._async_raise_if_pulse_locked()
        self.coordinator.data.config.values["deviceType"] = DEVICE_TYPE_OPTIONS[option]
        await self.coordinator.publish_config()


def _timezone_options() -> list[str]:
    return [str(value) for value in range(TIMEZONE_MIN, TIMEZONE_MAX + 1)]


def _timezone_label(option: str) -> str:
    value = int(option)
    if value < 0:
        return f"UTC{value}"
    return f"UTC+{value}"


class MySwitchTimezone(MySwitchEntity, SelectEntity):
    """UTC whole-hour offset stored in the firmware."""

    _attr_name = "Timezone"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = _timezone_options()
    _attr_icon = "mdi:weather-night"

    def __init__(self, coordinator: MySwitchCoordinator) -> None:
        super().__init__(coordinator, "timezone", "Timezone")

    @property
    def current_option(self) -> str | None:
        return str(int(self.coordinator.data.config.values.get("timezone", 0)))

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {
            "name": _timezone_label(
                str(int(self.coordinator.data.config.values.get("timezone", 0)))
            ),
        }

    async def async_select_option(self, option: str) -> None:
        """Apply the new offset and re-publish the full config."""
        self._async_raise_if_pulse_locked()
        self.coordinator.data.config.values["timezone"] = int(option)
        await self.coordinator.publish_config()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the configuration selects."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities(
        [
            MySwitchDeviceType(coordinator),
            MySwitchTimezone(coordinator),
        ]
    )
