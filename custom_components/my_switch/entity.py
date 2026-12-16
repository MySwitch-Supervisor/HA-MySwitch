"""Shared entity base for the MySwitch integration."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import MySwitchCoordinator
from .models import MySwitchData


def get_device_info(data: MySwitchData, name_fallback: str) -> DeviceInfo:
    """Device registry info; identifiers by serial, connection by MAC when known."""
    info: dict[str, Any] = {
        "identifiers": {("my_switch", data.serial)},
        "name": name_fallback,
        "manufacturer": "MySwitch",
        "model": "MySwitch",
    }
    if data.info.firmware_version:
        info["sw_version"] = data.info.firmware_version
    if data.info.mac:
        info["connections"] = {(CONNECTION_NETWORK_MAC, data.info.mac)}
    return DeviceInfo(**info)


class MySwitchEntity(CoordinatorEntity):
    """Base entity bound to one device's coordinator data.

    State is push-driven: the coordinator calls ``async_set_updated_data``
    on every device message, and the ``CoordinatorEntity`` listener wires
    that into ``async_write_ha_state`` for this entity (no polling).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: MySwitchCoordinator,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self.data: MySwitchData = coordinator.data
        self._attr_name = name
        self._attr_unique_id = f"{coordinator.data.serial}-{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return get_device_info(self.data, self._name_fallback_name())

    def _name_fallback_name(self) -> str:
        """Prefer the configured device name; fall back to the serial."""
        name = self.data.config.name
        if name:
            return f"MySwitch {name}"
        return f"MySwitch {self.data.serial}"

    @property
    def available(self) -> bool:
        return self.coordinator.data.online

    @property
    def _pulse_locked(self) -> bool:
        """True while a device-type pulse locks out user control.

        The firmware briefly flips the device to Timer and back to re-apply
        a new ``safetyTimeout``; during that window the relay state and the
        device type are both in flux, so every writable entity is disabled
        (see each entity's available/service methods).
        """
        return self.coordinator.pulse_in_flight

    @callback
    def _async_raise_if_pulse_locked(self) -> None:
        if self.coordinator.pulse_in_flight:
            raise HomeAssistantError(
                "The device is briefly switching mode to apply a setting; "
                "try again in a few seconds."
            )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return None
