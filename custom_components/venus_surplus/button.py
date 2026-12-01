"""Buttons: manual charge / discharge / discharge to the target SoC / stop
(switch the override on) and back to auto."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .controller import VenusController
from .entity import VenusEntity

# One command at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    c: VenusController = entry.runtime_data
    async_add_entities(
        [
            ManualButton(c, "manual_charge", "charge"),
            ManualButton(c, "manual_discharge", "discharge"),
            TargetButton(c),
            ManualButton(c, "manual_stop", "stop"),
            ManualButton(c, "back_to_auto", "auto"),
        ]
    )


class ManualButton(VenusEntity, ButtonEntity):
    def __init__(self, c: VenusController, key: str, action: str) -> None:
        super().__init__(c, key)
        self._action = action

    async def async_press(self) -> None:
        await self.controller.async_manual(self._action)


class TargetButton(VenusEntity, ButtonEntity):
    """Discharge until the Venus is at `number.<name>_target_soc`."""

    def __init__(self, c: VenusController) -> None:
        super().__init__(c, "discharge_to_target")

    async def async_press(self) -> None:
        await self.controller.async_discharge_to_target()
