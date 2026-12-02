"""Number platform: manual timer duration (Timer devices only).

The firmware applies ``timer``/``duration`` from any ``manual/rx`` message.
Sending ``manual:false`` updates them **without toggling the relay** - that is
what this entity uses, so changing the duration never flips the output.

The entity is added/removed dynamically when the configured ``deviceType``
is (or becomes) Timer (1). Because the platform hosts no permanent entity, a
short-lived anchor entity (removed right after registration) is used to
obtain the platform reference.
"""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
)

from .const import (
    DEVICE_TYPE_TIMER,
    TIMER_MAX_SECONDS,
    TIMER_MIN_SECONDS,
)
from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)

_TIMER_ID = 0
_NO_TIMER_ID = -1


class _NumberAnchor(NumberEntity):
    """Obtain the platform reference, then remove itself.

    Registry-enabled (hidden via ``name=None``) because 2026.x aborts the
    add of registry-disabled entities before ``async_added_to_hass`` runs.
    """

    _attr_name = None
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MySwitchCoordinator) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.data.serial}-timer-anchor"

    @property
    def native_value(self) -> float | None:  # pragma: no cover - never visible
        return None

    async def async_set_native_value(self, value: float) -> None:
        """Unused anchor entity."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        assert self.platform is not None
        self.coordinator.async_register_dynamic_platform(
            self.platform,
            "number-timer",
            lambda: {
                _TIMER_ID
                if self.coordinator.data.config.device_type == DEVICE_TYPE_TIMER
                else _NO_TIMER_ID
            },
            _timer_factory,
        )
        self.hass.async_create_task(
            self.async_remove(), name=f"my_switch remove {self.entity_id}"
        )


class MySwitchTimerDuration(MySwitchEntity, NumberEntity):
    """Countdown duration (seconds) started by a manual ON."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = TIMER_MIN_SECONDS
    _attr_native_max_value = TIMER_MAX_SECONDS
    _attr_native_step_value = 1
    _attr_icon = "mdi:timer-outline"

    def __init__(self, coordinator: MySwitchCoordinator, slot: int) -> None:
        super().__init__(coordinator, "timer-duration", "Timer duration")
        self.dynamic_platform = "number-timer"
        self.dynamic_id = _TIMER_ID

    @property
    def native_unit_of_measurement(self) -> str:
        from homeassistant.const import UnitOfTime

        return UnitOfTime.SECONDS

    @property
    def native_value(self) -> float | None:
        return float(self.coordinator.data.manual.duration)

    async def async_set_native_value(self, value: float) -> None:
        """Persist via manual/rx with manual:false (no relay toggle)."""
        duration = round(value)  # one-arg round() returns an int
        await self.coordinator.async_command_timer(duration, timer=1)


def _timer_factory(
    coordinator: MySwitchCoordinator, slot: int
) -> MySwitchTimerDuration:
    return MySwitchTimerDuration(coordinator, _TIMER_ID)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Anchor entity; the timer number appears for device type 3."""
    coordinator: MySwitchCoordinator = hass.data["my_switch"][entry.entry_id]
    async_add_entities([_NumberAnchor(coordinator)])
