"""Binary sensors: eco, safety, over-current, timer, power outage."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


class MySwitchBinary(MySwitchEntity, BinarySensorEntity):
    """Generic boolean state from the coordinator data."""

    def __init__(
        self,
        coordinator: MySwitchCoordinator,
        key: str,
        name: str,
        value_fn,
        icon: str | None = None,
        entity_category: EntityCategory | None = None,
    ) -> None:
        super().__init__(coordinator, key, name)
        self._attr_native_value_fn = value_fn
        self._attr_icon = icon
        if entity_category is not None:
            self._attr_entity_category = entity_category

    @property
    def is_on(self) -> bool:
        return bool(self._attr_native_value_fn(self.coordinator.data))


def _eco(data) -> bool:
    return data.status.eco


def _safety(data) -> bool:
    return data.status.safety


def _over_current(data) -> bool:
    return data.status.over_current


def _timer(data) -> bool:
    return data.status.timer


def _power_outage(data) -> bool:
    return data.status.power_outage


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the device state binary sensors."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities(
        [
            MySwitchBinary(
                coordinator,
                "eco",
                "Eco mode",
                _eco,
                icon="mdi:leaf",
            ),
            MySwitchBinary(
                coordinator,
                "safety",
                "Safety cut-off",
                _safety,
                icon="mdi:shield-alert",
            ),
            MySwitchBinary(
                coordinator,
                "over_current",
                "Over current",
                _over_current,
                icon="mdi:current-ac",
            ),
            MySwitchBinary(
                coordinator,
                "timer",
                "Timer finished",
                _timer,
                icon="mdi:timer-cog",
            ),
            MySwitchBinary(
                coordinator,
                "power_outage",
                "Power outage reported",
                _power_outage,
                icon="mdi:flash-off",
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        ]
    )
