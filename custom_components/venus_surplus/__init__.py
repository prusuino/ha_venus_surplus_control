"""Marstek Venus Surplus Control: runs a Marstek Venus from PV surplus over the
entities of the Marstek Venus Modbus integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .controller import VenusController
from .frontend import async_serve_card
from .issues import async_clear_entry_issues

type VenusSurplusConfigEntry = ConfigEntry[VenusController]

PLATFORMS = ["sensor", "binary_sensor", "switch", "number", "select", "button"]


async def async_setup_entry(hass: HomeAssistant, entry: VenusSurplusConfigEntry) -> bool:
    controller = VenusController(hass, entry)
    entry.runtime_data = controller
    await controller.async_start()
    await async_serve_card(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: VenusSurplusConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    controller: VenusController | None = getattr(entry, "runtime_data", None)
    if controller is not None:
        # Disabled: nobody takes over, so a running command is ended. On a
        # reload the next start carries on with it; a removal ends it in
        # async_remove_entry, because it looks like a reload here.
        await controller.async_stop(final=entry.disabled_by is not None)
    if ok:
        async_clear_entry_issues(hass, entry.entry_id)
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The stored controller state and settings belong to the entry: remove
    them with it, so that nothing is left in .storage. A command of the
    controller that still runs ends with a standby."""
    await VenusController(hass, entry).async_remove()
