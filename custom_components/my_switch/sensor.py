"""Sensor platform: power, voltage, session energy, Wi-Fi, firmware."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


class MySwitchSensor(MySwitchEntity, SensorEntity):
    """Generic sensor sourced from the coordinator data."""

    def __init__(
        self,
        coordinator: MySwitchCoordinator,
        key: str,
        name: str,
        device_class: SensorDeviceClass | None,
        state_class: SensorStateClass | None,
        unit: str | None,
        native_value_fn,
        entity_category: EntityCategory | None = None,
    ) -> None:
        super().__init__(coordinator, key, name)
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_native_unit_of_measurement = unit
        self._attr_native_value_fn = native_value_fn
        if entity_category is not None:
            self._attr_entity_category = entity_category

    @property
    def native_value(self) -> Any:
        return self._attr_native_value_fn(self.coordinator.data)


def _power_w(data) -> float:
    """currentPowerConsumption arrives in kW; expose watts."""
    return round(data.status.power_kw * 1000.0, 1)


def _energy_kwh(data) -> float:
    return data.status.energy_kwh


def _voltage(data) -> float:
    return data.status.voltage


def _rssi(data) -> int | None:
    return data.info.rssi


def _firmware(data) -> str:
    return data.info.firmware_version


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the device sensors."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities(
        [
            MySwitchSensor(
                coordinator,
                "power",
                "Power consumption",
                SensorDeviceClass.POWER,
                SensorStateClass.MEASUREMENT,
                UnitOfPower.WATT,
                _power_w,
            ),
            MySwitchSensor(
                coordinator,
                "energy_session",
                "Session energy",
                SensorDeviceClass.ENERGY,
                # Session energy resets on every relay ON (firmware), so the
                # total is not strictly increasing across sessions.
                SensorStateClass.TOTAL,
                UnitOfEnergy.KILO_WATT_HOUR,
                _energy_kwh,
            ),
            MySwitchSensor(
                coordinator,
                "voltage",
                "Line voltage",
                SensorDeviceClass.VOLTAGE,
                SensorStateClass.MEASUREMENT,
                UnitOfElectricPotential.VOLT,
                _voltage,
            ),
            MySwitchSensor(
                coordinator,
                "wifi_rssi",
                "Wi-Fi signal",
                SensorDeviceClass.SIGNAL_STRENGTH,
                SensorStateClass.MEASUREMENT,
                SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                _rssi,
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
            MySwitchSensor(
                coordinator,
                "firmware",
                "Firmware version",
                None,
                None,
                None,
                _firmware,
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        ]
    )
