"""Reaction *Base load*: the Venus discharges only for what the house needed
all through the averaging window. A load that switches on and off is left to
the first battery or the grid; charging and coming down are unchanged."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.venus_surplus.const import REACTION_DISCHARGE_UP_W, REACTION_MINUTES
from custom_components.venus_surplus.engine import Inputs, Params, State, decide

from .test_reserve_and_target import _setup


def _night(house_w: float, steady_w: float | None, venus_ac: float = 0.0, state: str = "standby", **over) -> Inputs:
    """The house draws `house_w` now and has drawn at least `steady_w` all through the window."""
    seen = -house_w + venus_ac  # the Venus counts as a house load in the surplus sensor
    base = dict(
        surplus_mean=seen, surplus_instant=seen, surplus_ex_venus_mean=-house_w,
        surplus_ex_venus_max=None if steady_w is None else -steady_w,
        venus_soc=60.0, venus_ac=venus_ac, venus_pv=0.0, venus_state=state, venus_capacity_kwh=5.12,
        primary_power=None, primary_soc=None, forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=0.0,
    )
    base.update(over)
    return Inputs(**base)


BASE = Params(has_primary=False, discharge_min_w=100, base_load_only=True)
NORMAL = Params(has_primary=False, discharge_min_w=100)


def test_a_steady_load_is_served_as_before():
    d = decide(_night(220, 220), BASE, State())
    assert d.command == "discharge" and d.power == 210
    assert d.values["steady_need_w"] == 220 and d.values["base_load_only"] is True


def test_a_load_that_just_switched_on_is_not_followed():
    # 250 W all through the window, a machine adds 1500 W now
    d = decide(_night(1750, 250), BASE, State())
    assert d.command == "discharge" and d.power == 240
    # the same moment without the mode: straight to the demand
    d = decide(_night(1750, 250), NORMAL, State())
    assert d.power == 1000


def test_no_start_while_the_house_needed_nothing_a_moment_ago():
    # the machine runs, but within the window the house also drew only 40 W
    state = State()
    for _ in range(4):
        d = decide(_night(1500, 40), BASE, state)
        state = d.state
        assert d.target_mode == "stop" and d.command is None
    assert d.values["fast_start"] is False and state.fast_count == 0


def test_the_quick_start_stays_for_the_other_reactions():
    state = State()
    for _ in range(2):
        d = decide(_night(1500, 40), NORMAL, state)
        state = d.state
    assert d.values["fast_start"] is True and d.target_mode == "discharge"


def test_a_running_discharge_does_not_climb_with_a_jump():
    state = State(last_discharge_power=240)
    for _ in range(3):
        d = decide(_night(1750, 250, venus_ac=240.0, state="discharging"), BASE, state)
        state = d.state
        assert d.target_mode == "discharge" and d.command is None
    assert state.last_discharge_power == 240


def test_a_load_that_stays_is_taken_up_once_the_window_has_seen_it():
    # the machine has run for the whole window: it is part of the steady demand now
    state = State(last_discharge_power=240)
    d = decide(_night(1750, 1750, venus_ac=240.0, state="discharging"), replace(BASE, discharge_up_step_w=100), state)
    assert d.command == "discharge" and d.power == 340  # climbs by the step of the reaction


def test_coming_down_is_immediate():
    # the window still says 600 W, the house needs 150 W at this moment
    state = State(last_discharge_power=590)
    d = decide(_night(150, 150, venus_ac=590.0, state="discharging"), BASE, state)
    assert d.command == "discharge" and d.power == 140


def test_without_a_window_value_the_demand_of_the_moment_counts():
    d = decide(_night(300, None), BASE, State())
    assert d.command == "discharge" and d.power == 290 and d.values["steady_need_w"] == 300


def test_charging_is_not_touched():
    inp = dict(
        surplus_mean=1500.0, surplus_instant=1500.0, surplus_ex_venus_mean=1500.0, surplus_ex_venus_max=1900.0,
        venus_soc=60.0, venus_ac=0.0, venus_pv=0.0, venus_state="standby", venus_capacity_kwh=5.12,
        primary_power=None, primary_soc=None, forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=3.0,
    )
    with_mode = decide(Inputs(**inp), BASE, State())
    without = decide(Inputs(**inp), NORMAL, State())
    assert with_mode.command == "charge" and (with_mode.command, with_mode.power) == (without.command, without.power)


def test_the_choice_is_listed_first_and_has_its_values():
    assert list(REACTION_MINUTES) == ["base_load", "calm", "normal", "fast"]
    assert set(REACTION_DISCHARGE_UP_W) == set(REACTION_MINUTES)
    assert REACTION_MINUTES["calm"] == 5.0 and REACTION_DISCHARGE_UP_W["calm"] == 100  # the three others as before


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_the_select_switches_the_mode_and_the_window_delivers_its_highest_value(
    hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool
) -> None:
    entry = await _setup(hass)
    controller = entry.runtime_data
    assert controller.params().base_load_only is False
    assert "base_load" in hass.states.get("select.venus_reaction").attributes["options"]
    await hass.services.async_call("select", "select_option", {"entity_id": "select.venus_reaction", "option": "base_load"}, blocking=True)
    assert controller.settings.reaction == "base_load" and controller.params().base_load_only is True

    now = dt_util.utcnow()
    controller._samples.clear()
    for age, value in ((240, -300.0), (120, -1800.0), (60, -250.0)):
        controller._samples.append((now - timedelta(seconds=age), value, value))
    _, _, _, highest = controller._sample(now)
    # the least the house needed: 250 W, or what this very tick adds if that is less
    assert highest is not None and highest >= -250.0
    assert controller.inputs(now).surplus_ex_venus_max == controller._sample(now)[3]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_a_single_low_reading_does_not_hold_the_window_down(
    hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool
) -> None:
    """The meter and the Venus are read a moment apart: one tick can show a
    house that needs nearly nothing. That reading must not count as "what the
    house needed all through the window" (the Venus stopped for 5 minutes on
    it, #4). A demand that really stays low still does."""
    entry = await _setup(hass)
    controller = entry.runtime_data
    await hass.services.async_call("select", "select_option", {"entity_id": "select.venus_reaction", "option": "base_load"}, blocking=True)
    now = dt_util.utcnow()

    def window(values: list[float]) -> float | None:
        controller._samples.clear()
        for n, value in enumerate(values):
            controller._samples.append((now - timedelta(seconds=15 * (len(values) - n)), value, value))
        before = len(controller._samples)
        result = controller._sample(now)[3]
        assert len(controller._samples) == before  # this tick has no surplus reading of its own in the test
        return result

    steady = [-330.0] * 19
    assert window(steady[:10] + [-40.0] + steady[10:]) == -330.0  # one reading in twenty
    assert window(steady[:9] + [-40.0, -40.0] + steady[10:]) == -330.0  # two in twenty: still a tenth
    assert window(steady[:8] + [-40.0] * 4 + steady[11:]) == -40.0  # a minute of it is the house
    assert window([-330.0] * 9 + [-40.0]) == -330.0  # default tick: ten readings, one left out
    assert window([-330.0, -40.0, -330.0]) == -40.0  # a young window is taken as it is
