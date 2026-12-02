"""Helpers for entities whose set changes at runtime.

The timer ``number`` exists only for Timer devices (deviceType 1); it
appears and disappears as the configured ``deviceType`` changes. This
helper keeps a platform's entity list in sync with the coordinator data
using native HA primitives
(``platform.async_add_entities`` / ``platform.async_remove_entity``).

Home Assistant 2026.x: ``platform.entities`` maps ``entity_id -> Entity``
(add/remove are coroutines, so the sync resync schedules task I/O), and
adding an entity whose ``unique_id`` already exists is an error, so
in-flight adds/removes are tracked to keep rapid resyncs idempotent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityPlatformState
from homeassistant.helpers.entity_platform import EntityPlatform

from .coordinator import MySwitchCoordinator
from .entity import MySwitchEntity

_LOGGER = logging.getLogger(__name__)


@callback
def register_dynamic_platform(
    coordinator: MySwitchCoordinator,
    platform: EntityPlatform,
    platform_name: str,
    wanted_ids: Callable[[], set[int]],
    entity_factory: Callable[[MySwitchCoordinator, int], Entity],
) -> None:
    """Keep the platform's entity list in sync with the coordinator data.

    ``wanted_ids`` returns the logical ids that should currently have an
    entity; ``entity_factory`` builds the entity for one id.
    """
    if coordinator.dynamic_subscriptions.get(platform_name) is not None:
        return

    pending_adds: set[int] = set()
    pending_removes: set[str] = set()

    @callback
    def _resync() -> None:
        known: dict[int, Entity] = {}
        for entity in platform.entities.values():
            if (
                isinstance(entity, MySwitchEntity)
                and entity.dynamic_platform == platform_name
            ):
                known[entity.dynamic_id] = entity
        wanted = wanted_ids()
        to_remove = [
            entity.entity_id
            for dynamic_id, entity in known.items()
            if dynamic_id not in wanted
            and entity._platform_state == EntityPlatformState.ADDED
            and entity.entity_id not in pending_removes
        ]
        to_add = [
            dynamic_id
            for dynamic_id in wanted
            if dynamic_id not in known and dynamic_id not in pending_adds
        ]
        if not to_remove and not to_add:
            return
        pending_removes.update(to_remove)
        pending_adds.update(to_add)

        async def _apply() -> None:
            try:
                for entity_id in to_remove:
                    try:
                        await platform.async_remove_entity(entity_id)
                    except KeyError:
                        # Already gone (entry unloaded while pending).
                        pass
                if to_add:
                    await platform.async_add_entities(
                        [
                            entity_factory(coordinator, dynamic_id)
                            for dynamic_id in to_add
                        ]
                    )
            finally:
                pending_removes.difference_update(to_remove)
                pending_adds.difference_update(to_add)

        coordinator.hass.async_create_task(_apply())

    coordinator.dynamic_subscriptions[platform_name] = coordinator.async_add_listener(
        _resync
    )
    _resync()
    _LOGGER.debug(
        "Dynamic %s entities registered for %s",
        platform_name,
        coordinator.data.serial,
    )
