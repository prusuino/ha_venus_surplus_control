"""Switches: manual override (pauses the master), charge only (the Venus
never discharges) and dry run (decide and log, but write nothing to the
Venus)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .controller import VenusController
from .entity import VenusEntity

# One command at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    c: VenusController = entry.runtime_data
    async_add_entities([SettingSwitch(c, "manual_override"), SettingSwitch(c, "charge_only"), SettingSwitch(c, "dry_run")])


class SettingSwitch(VenusEntity, SwitchEntity):
    @property
    def is_on(self) -> bool:
        return bool(getattr(self.controller.settings, self._key))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.controller.async_set_setting(self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.controller.async_set_setting(self._key, False)
