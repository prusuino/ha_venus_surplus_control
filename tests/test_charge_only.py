"""Switch *Charge only*: the Venus never discharges while it is on. Charging
is decided as always, and the reason names the switch where it is what holds
the Venus back."""
from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from custom_components.venus_surplus.engine import Inputs, Params, State, decide
from custom_components.venus_surplus.sensor import REASONS

from .test_base_load import _night
from .test_reserve_and_target import _setup

AUTO = Params(has_primary=False, discharge_min_w=100)
ONLY = Params(has_primary=False, discharge_min_w=100, charge_only=True)


def test_without_the_switch_the_venus_discharges():
    d = decide(_night(300, None), AUTO, State())
    assert d.command == "discharge" and d.values["charge_only"] is False


def test_the_switch_keeps_the_venus_from_starting():
    d = decide(_night(300, None), ONLY, State())
    assert d.target_mode == "stop" and d.reason == "charge_only" and d.command is None
    assert d.values["charge_only"] is True


def test_a_running_discharge_is_stopped_at_once():
    running = State(last_discharge_power=290)
    d = decide(_night(300, None, venus_ac=290.0, state="discharging"), ONLY, running)
    assert d.target_mode == "stop" and d.reason == "charge_only" and d.command == "standby"
    assert d.state.last_discharge_power == 0


def test_a_large_load_gets_no_quick_start_either():
    d = decide(_night(2500, None), ONLY, State())
    assert d.target_mode == "stop" and d.reason == "charge_only" and d.command is None


def test_without_demand_the_reason_is_not_the_switch():
    d = decide(_night(0, None), ONLY, State())
    assert d.target_mode == "stop" and d.reason == "no_condition"


def test_a_low_venus_keeps_its_own_reason():
    d = decide(_night(300, None, venus_soc=13.5), ONLY, State())
    assert d.target_mode == "stop" and d.reason == "venus_soc_protect"


def test_charging_is_not_touched():
    inp = dict(
        surplus_mean=1500.0, surplus_instant=1500.0, surplus_ex_venus_mean=1500.0, surplus_ex_venus_max=1900.0,
        venus_soc=60.0, venus_ac=0.0, venus_pv=0.0, venus_state="standby", venus_capacity_kwh=5.12,
        primary_power=None, primary_soc=None, forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=3.0,
    )
    with_switch = decide(Inputs(**inp), ONLY, State())
    without = decide(Inputs(**inp), AUTO, State())
    assert with_switch.command == "charge" and with_switch.reason == without.reason
    assert (with_switch.command, with_switch.power) == (without.command, without.power)


def test_the_reason_is_one_of_the_sensor_states():
    assert "charge_only" in REASONS


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_the_switch_is_off_at_first_reaches_the_engine_and_is_saved(
    hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool
) -> None:
    entry = await _setup(hass)
    controller = entry.runtime_data
    assert hass.states.get("switch.venus_charge_only").state == "off"
    assert controller.params().charge_only is False

    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.venus_charge_only"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("switch.venus_charge_only").state == "on"
    assert controller.settings.charge_only is True and controller.params().charge_only is True
    assert controller.settings.manual_override is False  # the controller keeps running

    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.venus_charge_only"}, blocking=True)
    assert controller.params().charge_only is False
