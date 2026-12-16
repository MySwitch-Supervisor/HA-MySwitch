"""Number platform: the safety cut-off.

The device-side manual countdown (``Timer duration``) is intentionally
disabled: on/off scheduling is done in Home Assistant and the
integration always sends ``timer:0, duration:0`` with its ``manual/rx``
toggles, so the firmware never starts a countdown and the relay stays
on until HA turns it off.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .const import (
    DEFAULT_SAFETY_TIMEOUT_MINUTES,
    DEVICE_TYPE_PULSE_SECONDS,
    DEVICE_TYPE_WATER_HEATER,
    SAFETY_MAX_MINUTES,
    SAFETY_MIN_MINUTES,
)
from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity


class MySwitchSafetyTimeout(MySwitchEntity, NumberEntity):
    """Firmware safety cut-off: max continuous heating before auto-off.

    Minutes, stored on the device as ``safetyTimeout`` and enforced by the
    firmware safety task (water-heater device type only - the task that
    trips on this timeout is only started for deviceType 2). The counter
    resets whenever the relay opens, so this is a continuous-on fuse, not
    a per-day budget. Raising it is expected for large water heaters whose
    cold fill takes longer than the 60 minute default (e.g. 150-240 min
    for a 160 L unit).
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = SAFETY_MIN_MINUTES
    _attr_native_max_value = SAFETY_MAX_MINUTES
    _attr_native_step_value = 5
    _attr_icon = "mdi:clock-alert-outline"

    def __init__(self, coordinator: MySwitchCoordinator) -> None:
        super().__init__(coordinator, "safety-timeout", "Safety cut-off")

    @property
    def native_unit_of_measurement(self) -> str:
        from homeassistant.const import UnitOfTime

        return UnitOfTime.MINUTES

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Concise note on what this guards against (shown in More info)."""
        return {
            "description": (
                "Safety net in case the heater's own thermostat fails: "
                "without it, a broken thermostat would keep the element "
                "heating the water indefinitely. This trips the output OFF "
                "after the given continuous heating minutes (the timer "
                "resets only when the output turns off). Set it just above "
                "your longest heat-up - a 160 L unit takes roughly 150-240 "
                "min - but no higher: a heater stuck ON would otherwise "
                "heat right up to this limit."
            )
        }

    @property
    def native_value(self) -> float | None:
        return float(
            int(self.coordinator.data.config.values.get("safetyTimeout"))
            or DEFAULT_SAFETY_TIMEOUT_MINUTES
        )

    async def async_set_native_value(self, value: float) -> None:
        """Apply the new cut-off and re-publish the full config.

        While the device is a water heater, briefly flip it to Timer so the
        firmware re-reads ``safetyTimeout`` (it only applies a new value
        when its device type changes - see the coordinator's pulse); the
        device type is restored shortly afterwards. Other modes have no
        cut-off task, so the plain re-publish is enough there.
        """
        self._async_raise_if_pulse_locked()
        self.coordinator.data.config.values["safetyTimeout"] = round(value)
        await self.coordinator.publish_config()
        if self.coordinator.data.config.device_type == DEVICE_TYPE_WATER_HEATER:
            await self.coordinator._async_pulse_device_type(DEVICE_TYPE_PULSE_SECONDS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the safety cut-off number."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities([MySwitchSafetyTimeout(coordinator)])
