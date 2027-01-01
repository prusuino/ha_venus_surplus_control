"""The entities of an entry: their ids and unique ids stay what they are,
only the watchdog counter and the learned night load start disabled (and
only on a new installation), and every icon comes from icons.json."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.venus_surplus.const import DOMAIN

from .test_repairs import DATA

COMPONENT = Path(__file__).parent.parent / "custom_components" / DOMAIN

# unique id (after the entry id) -> entity id, for an entry called "Venus"
ENTITY_IDS = {
    "target_mode": "sensor.venus_target_mode",
    "reason": "sensor.venus_reason",
    "last_decision": "sensor.venus_last_decision",
    "surplus_mean": "sensor.venus_surplus_mean",
    "surplus_without_venus_mean": "sensor.venus_surplus_without_venus_mean",
    "charge_headroom": "sensor.venus_charge_headroom",
    "house_demand": "sensor.venus_house_demand",
    "charge_command": "sensor.venus_charge_command",
    "discharge_command": "sensor.venus_discharge_command",
    "night_load": "sensor.venus_learned_night_load",
    "control_quality": "sensor.venus_control_quality",
    "watchdog_restores": "sensor.venus_watchdog_restores",
    "dry_run_commands": "sensor.venus_dry_run_commands",
    "venus_first": "binary_sensor.venus_venus_first",
    "parallel_charging_allowed": "binary_sensor.venus_parallel_charging_allowed",
    "cross_charging_blocked": "binary_sensor.venus_cross_charging_block",
    "charging": "binary_sensor.venus_charging",
    "discharging": "binary_sensor.venus_discharging",
    "discharging_to_target": "binary_sensor.venus_discharging_to_target_soc",
    "manual_override": "switch.venus_manual_override",
    "charge_only": "switch.venus_charge_only",
    "detect_switching_loads": "switch.venus_detect_switching_loads",
    "dry_run": "switch.venus_dry_run",
    "discharge_cap_w": "number.venus_maximum_discharge_power",
    "target_soc": "number.venus_manual_discharge_target_soc",
    "discharge_min_w": "number.venus_minimum_discharge_power",
    "charge_start_w": "number.venus_charge_from_surplus_of",
    "rest_start_w": "number.venus_parallel_charging_on_forecast_from_surplus_of",
    "charge_reserve_w": "number.venus_charging_buffer",
    "export_guard_w": "number.venus_export_guard_venus_alone",
    "primary_first_soc": "number.venus_venus_charges_from_first_battery_soc",
    "first_forecast_kwh": "number.venus_charge_in_parallel_from_daily_forecast",
    "primary_capacity_kwh": "number.venus_first_battery_capacity",
    "venus_capacity_kwh": "number.venus_venus_capacity_fallback",
    "house_base_load_kw": "number.venus_house_base_load",
    "reaction": "select.venus_reaction",
    "manual_charge": "button.venus_manual_charge",
    "manual_discharge": "button.venus_manual_discharge",
    "discharge_to_target": "button.venus_manual_discharge_to_target_soc",
    "manual_stop": "button.venus_manual_stop",
    "back_to_auto": "button.venus_back_to_auto",
}

# Secondary diagnostics: disabled on a new installation, nothing else is.
DISABLED_BY_DEFAULT = {"watchdog_restores", "night_load"}

# The dependency `sun` polls its entity; that timer outlives the test.
sun_timer = pytest.mark.parametrize("expected_lingering_timers", [True])


def _entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=DATA)
    entry.add_to_hass(hass)
    return entry


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, er.RegistryEntry]:
    """Set the entry up; its registry entries by the key behind the entry id."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    prefix = f"{entry.entry_id}_"
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert all(e.unique_id.startswith(prefix) for e in entities)
    return {e.unique_id[len(prefix):]: e for e in entities}


@sun_timer
async def test_entity_ids_and_unique_ids_are_unchanged(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    entities = await _setup(hass, _entry(hass))
    assert {key: e.entity_id for key, e in entities.items()} == ENTITY_IDS
    assert all(e.translation_key == key and e.has_entity_name for key, e in entities.items())
    # the name is the device name followed by the translated entity name
    assert hass.states.get("sensor.venus_target_mode").name == "Venus Target mode"
    assert hass.states.get("sensor.venus_control_quality").name == "Venus Control quality"


@sun_timer
async def test_only_the_secondary_diagnostics_start_disabled(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    entities = await _setup(hass, _entry(hass))
    assert {key for key, e in entities.items() if e.disabled_by is not None} == DISABLED_BY_DEFAULT
    for key, entity in entities.items():
        if key in DISABLED_BY_DEFAULT:
            assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            assert hass.states.get(entity.entity_id) is None
        else:
            assert hass.states.get(entity.entity_id) is not None, key
    # what is needed to operate and to watch the control is there
    for entity_id in ("sensor.venus_target_mode", "sensor.venus_reason", "sensor.venus_last_decision", "sensor.venus_control_quality", "sensor.venus_dry_run_commands", "switch.venus_dry_run", "switch.venus_manual_override", "button.venus_back_to_auto"):
        assert hass.states.get(entity_id) is not None


@sun_timer
async def test_an_existing_installation_keeps_its_enabled_sensors(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    """The default only counts when an entity is registered for the first time."""
    entry = _entry(hass)
    registry = er.async_get(hass)
    for key in DISABLED_BY_DEFAULT:
        registry.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry, suggested_object_id=ENTITY_IDS[key].split(".", 1)[1])
    entities = await _setup(hass, entry)
    assert {key: e.entity_id for key, e in entities.items()} == ENTITY_IDS
    for key in DISABLED_BY_DEFAULT:
        assert entities[key].disabled_by is None
        assert hass.states.get(ENTITY_IDS[key]) is not None
    assert hass.states.get("sensor.venus_watchdog_restores").state == "0"


@sun_timer
async def test_icons_come_from_the_icon_file(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    entities = await _setup(hass, _entry(hass))
    icons = json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))["entity"]
    assert {key for platform in icons.values() for key in platform} <= set(ENTITY_IDS)
    for key, entity in entities.items():
        state = hass.states.get(entity.entity_id)
        if state is None:
            continue
        assert "icon" not in state.attributes, key
        # an entity without an icon of its own has a device class that brings one
        assert key in icons[entity.domain] or state.attributes.get("device_class") == "power", key
    assert icons["sensor"]["watchdog_restores"]["default"] == "mdi:counter"
    assert icons["sensor"]["night_load"]["default"] == "mdi:home-clock-outline"
