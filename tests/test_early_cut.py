"""Between two decisions: a load switches off and the Venus would export
until the next tick. The moment the meter shows it, the discharge power is
taken back to what the house still needs. Only a Venus that has arrived at
its command is judged, and only downwards."""
from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.venus_surplus.controller import EARLY_CUT_SETTLE
from custom_components.venus_surplus.engine import Params, State, early_cut, note_swing

from .test_reserve_and_target import _live, _setup, _writes

P = Params(discharge_min_w=200, discharge_limit_w=2500)
sun_timer = pytest.mark.parametrize("expected_lingering_timers", [True])


# ---- the rule -----------------------------------------------------------------

def test_a_load_that_switched_off_takes_the_power_back_to_the_demand():
    # the Venus delivers 2000 W, the house needs 500 W: 1500 W go to the grid
    assert early_cut(1500.0, 2000.0, 2000, P) == 450  # 500 W less the export guard of 50 W


def test_never_below_the_minimum_command():
    # the house needs nothing at all: the minimum stands until the next tick decides to stop
    assert early_cut(2000.0, 2000.0, 2000, P) == 200


def test_a_little_too_much_is_left_to_the_next_tick():
    # 200 W too much: below the 300 W that count
    assert early_cut(200.0, 1000.0, 1000, P) is None


def test_a_venus_on_its_way_to_a_new_command_is_not_judged():
    # told 2000 W, delivers 600 W so far: the meter and its reading do not belong together yet
    assert early_cut(400.0, 600.0, 2000, P) is None
    # told 500 W after a cut, still delivers 2000 W
    assert early_cut(1500.0, 2000.0, 500, P) is None


def test_nothing_without_a_command_or_without_readings():
    assert early_cut(1500.0, 2000.0, 0, P) is None
    assert early_cut(None, 2000.0, 2000, P) is None
    assert early_cut(1500.0, None, 2000, P) is None


def test_a_house_that_needs_what_the_venus_delivers_changes_nothing():
    # 2000 W delivered, 100 W still imported: the house needs 2100 W
    assert early_cut(-100.0, 2000.0, 2000, P) is None


def test_an_early_cut_counts_as_a_swing_once():
    s = note_swing(State())
    assert s.swing_count == 1 and s.swing_over
    assert note_swing(s).swing_count == 1  # the same one, seen again before a tick


# ---- the controller -----------------------------------------------------------

async def _discharging(hass: HomeAssistant, power: int = 2000):
    """A live controller whose Venus has been delivering `power` for a while."""
    entry = await _setup(hass)
    controller = entry.runtime_data
    calls = _live(controller)
    controller.state.last_discharge_power = power
    controller._command = "discharge"
    controller._discharge_written = dt_util.utcnow() - EARLY_CUT_SETTLE - timedelta(seconds=1)
    hass.states.async_set("sensor.venus_ac_power", str(power))
    hass.states.async_set("sensor.venus_state", "discharging")
    hass.states.async_set("sensor.pv_surplus", "-100")
    await hass.async_block_till_done()
    calls.reset_mock()
    return controller, calls


@sun_timer
async def test_the_meter_showing_export_lowers_the_power_at_once(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    controller, calls = await _discharging(hass)
    events = []
    hass.bus.async_listen("venus_surplus_command", events.append)
    hass.states.async_set("sensor.pv_surplus", "1500")
    await hass.async_block_till_done()
    assert _writes(calls) == [("number", "set_value", 450)]
    assert controller.state.last_discharge_power == 450 and controller.state.swing_count == 1
    assert controller.status.last_command_power == 450
    assert [(e.data["power"], e.data["reason"]) for e in events] == [(450, "early_cut")]

    # the Venus has not followed yet and the meter reports again: no second write
    calls.reset_mock()
    hass.states.async_set("sensor.pv_surplus", "1480")
    await hass.async_block_till_done()
    assert _writes(calls) == []


@sun_timer
async def test_not_right_after_a_command(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    controller, calls = await _discharging(hass)
    controller._discharge_written = dt_util.utcnow()
    hass.states.async_set("sensor.pv_surplus", "1500")
    await hass.async_block_till_done()
    assert _writes(calls) == [] and controller.state.last_discharge_power == 2000


@sun_timer
@pytest.mark.parametrize("how", ["manual", "dry_run", "charging", "stopped"])
async def test_not_while_somebody_else_is_in_charge(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool, how: str) -> None:
    controller, calls = await _discharging(hass)
    if how == "manual":
        controller.settings.manual_override = True
    elif how == "dry_run":
        controller.settings.dry_run = True
    elif how == "charging":
        controller._command = "charge"
    else:
        controller._stopped = True
    hass.states.async_set("sensor.pv_surplus", "1500")
    await hass.async_block_till_done()
    assert _writes(calls) == [] and controller.state.last_discharge_power == 2000


@sun_timer
async def test_a_rising_demand_waits_for_the_tick(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    controller, calls = await _discharging(hass)
    hass.states.async_set("sensor.pv_surplus", "-1500")  # the house imports 1500 W on top
    await hass.async_block_till_done()
    assert _writes(calls) == [] and controller.state.last_discharge_power == 2000
