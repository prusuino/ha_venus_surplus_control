"""A load that switches on and off faster than the Venus can follow (an oven
holding its temperature): the command arrives when the load is off again and
what the Venus discharges is exported. After two such swings the Venus
discharges for the steady part of the demand only, and follows the demand
again once the house has been steady for five minutes."""
from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.venus_surplus.engine import Inputs, Params, State, decide, state_from_dict, state_to_dict

from .test_reserve_and_target import _setup

TICK = 15
WINDOW = 300 // TICK  # five minutes of readings
# reaction Fast, the Venus alone, as in the report: straight to the demand
FAST = Params(has_primary=False, discharge_limit_w=2500, discharge_cap_w=2500, discharge_min_w=200, discharge_up_step_w=10000, tick_seconds=TICK)


class House:
    """The house and a Venus that delivers what it was told at the tick before."""

    def __init__(self, params: Params) -> None:
        self.params = params
        self.state = State()
        self.venus = 0
        self.loads: list[float] = []
        self.exported = 0.0  # Wh
        self.decision = None

    def tick(self, load: float) -> None:
        self.loads = (self.loads + [load])[-WINDOW:]
        self.exported += max(0.0, self.venus - load) * TICK / 3600
        inputs = Inputs(
            surplus_mean=-sum(self.loads[-4:]) / len(self.loads[-4:]) + self.venus, surplus_instant=-load + self.venus,
            surplus_ex_venus_mean=-sum(self.loads[-4:]) / len(self.loads[-4:]),
            venus_soc=66.0, venus_ac=float(self.venus), venus_pv=0.0, venus_state="discharging" if self.venus else "standby",
            venus_capacity_kwh=5.12, primary_power=None, primary_soc=None, forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=0.0,
            surplus_ex_venus_max=-min(self.loads[-4:]), surplus_ex_venus_steady=-min(self.loads), surplus_ex_venus_peak=-max(self.loads),
        )
        self.decision = decide(inputs, self.params, self.state)
        self.state = self.decision.state
        if self.decision.command == "discharge":
            self.venus = self.decision.power
        elif self.decision.command == "standby":
            self.venus = 0

    def run(self, loads: list[float]) -> float:
        """Wh exported over these ticks."""
        before = self.exported
        for load in loads:
            self.tick(load)
        return self.exported - before


OVEN = [2700.0, 550.0] * 40  # twenty minutes: the element on for one tick, off for the next


def test_without_the_detection_the_venus_exports_with_every_cycle():
    house = House(Params(**{**FAST.__dict__, "detect_switching": False}))
    assert house.run(OVEN) > 250
    assert house.decision.values["switching_load"] is False


def test_after_two_swings_the_venus_keeps_to_the_steady_part():
    house = House(FAST)
    start = house.run(OVEN[:8])
    assert house.state.swing_latched and house.decision.values["switching_load"] is True
    # the two swings that showed it are the price; from here on nothing more is exported
    assert 0 < start < 40
    assert house.run(OVEN[8:]) == 0
    assert house.venus == 540  # 550 W of steady demand less the export guard
    assert "A load switches on and off: steady part only (550 W)." in house.decision.text
    assert house.decision.values["steady_need_w"] == 550 and house.decision.values["fast_start"] is False


def test_the_demand_is_followed_again_once_the_house_is_steady():
    house = House(FAST)
    house.run(OVEN[:20])
    assert house.state.swing_latched
    # the oven is off: after five minutes without a jump the latch goes
    house.run([550.0] * (WINDOW - 2))
    assert house.state.swing_latched
    house.run([550.0] * 2)
    assert not house.state.swing_latched and house.state.swing_count == 0
    # and a load that stays on is served at once again
    house.run([2700.0] * 3)
    assert house.venus == 2500 and house.exported < 40


def test_a_load_that_stays_on_is_taken_up_after_the_window():
    house = House(FAST)
    house.run(OVEN[:20])
    house.run([2700.0] * (WINDOW - 1))
    assert house.venus == 540 and house.state.swing_latched
    house.run([2700.0] * 3)
    assert not house.state.swing_latched and house.venus == 2500


def test_one_load_that_switches_off_is_no_switching_load():
    house = House(FAST)
    house.run([2700.0] * 4 + [550.0] * 4)
    assert house.state.swing_count == 1 and not house.state.swing_latched
    # a second one much later does not add up
    house.run([550.0] * WINDOW + [2700.0] * 4 + [550.0] * 4)
    assert house.state.swing_count == 1 and not house.state.swing_latched


def test_base_load_needs_no_detection_and_old_readings_do_not_switch_it_on():
    base = House(Params(**{**FAST.__dict__, "base_load_only": True, "discharge_up_step_w": 100}))
    # the very first reading is all the window knows; after that nothing is exported
    base.run(OVEN[:2])
    assert base.run(OVEN[2:]) == 0 and not base.state.swing_latched
    # without the readings of five minutes (an older controller) nothing is latched
    inputs = Inputs(
        surplus_mean=1400.0, surplus_instant=1400.0, surplus_ex_venus_mean=-600.0, venus_soc=66.0, venus_ac=2000.0, venus_pv=0.0, venus_state="discharging",
        venus_capacity_kwh=5.12, primary_power=None, primary_soc=None, forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=0.0,
    )
    d = decide(inputs, FAST, State(last_discharge_power=2000, swing_count=1, swing_age=1))
    assert d.state.swing_count == 2 and not d.state.swing_latched


def test_the_state_survives_a_restart():
    house = House(FAST)
    house.run(OVEN[:8])
    restored = state_from_dict(state_to_dict(house.state))
    assert restored.swing_latched and restored.swing_count == house.state.swing_count


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_the_switch_and_the_readings_of_five_minutes(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    entry = await _setup(hass)
    controller = entry.runtime_data
    assert hass.states.get("switch.venus_detect_switching_loads").state == "on"
    assert controller.params().detect_switching is True
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.venus_detect_switching_loads"}, blocking=True)
    assert controller.settings.detect_switching_loads is False and controller.params().detect_switching is False

    # reaction Normal averages over three minutes; the steady part and the peak look back five
    now = dt_util.utcnow()
    controller._samples.clear()
    for age, value in ((280, -2700.0), (240, -500.0), (100, -600.0), (40, -650.0)):
        controller._samples.append((now - timedelta(seconds=age), value, value))
    inputs = controller.inputs(now)
    assert inputs.surplus_ex_venus_peak is not None and inputs.surplus_ex_venus_peak <= -2700.0
    assert inputs.surplus_ex_venus_steady is not None and inputs.surplus_ex_venus_steady >= -500.0
    # the average does not see the reading of 280 s ago
    assert inputs.surplus_ex_venus_mean is not None and inputs.surplus_ex_venus_mean > -700
    assert len(controller._samples) >= 4
