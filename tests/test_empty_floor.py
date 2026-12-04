"""A Venus at its own floor delivers nothing although a discharge command
stands: the command is taken back and comes again once it has charged. The
floor found that way is remembered, and the reason names it."""
from __future__ import annotations

from custom_components.venus_surplus.engine import Inputs, Params, State, decide, state_from_dict, state_to_dict


def _inputs(**over) -> Inputs:
    base = dict(
        surplus_mean=-900.0, surplus_instant=-900.0, surplus_ex_venus_mean=None, venus_soc=15.0, venus_ac=0.0, venus_pv=0.0,
        venus_state="standby", venus_capacity_kwh=8.32, primary_power=0.0, primary_soc=10.0,
        forecast_today_kwh=0.0, forecast_remaining_kwh=0.0, sun_hours_left=0.0,
    )
    base.update(over)
    return Inputs(**base)


def _run(state: State, ticks: int, **over):
    d = None
    for _ in range(ticks):
        d = decide(_inputs(**over), Params(), state)
        state = d.state
    return d


def test_unanswered_discharge_at_the_floor_is_taken_back():
    d = decide(_inputs(), Params(), State())
    assert d.target_mode == "discharge" and d.command == "discharge"  # 15 % is the resume value: it tries
    d = _run(d.state, 3)
    assert d.target_mode == "discharge"  # not yet: three ticks without an answer
    d = decide(_inputs(), Params(), d.state)
    assert d.target_mode == "stop" and d.reason == "venus_at_floor" and d.command == "standby"
    assert d.values["venus_empty"] is True and d.state.last_discharge_power == 0
    d = decide(_inputs(), Params(), d.state)
    assert d.target_mode == "stop" and d.reason == "venus_at_floor" and d.command is None  # once is enough


def test_the_latch_holds_until_the_venus_has_charged():
    d = _run(State(), 5)
    assert d.state.empty_latched and d.state.empty_soc == 15.0
    d = _run(d.state, 6, venus_soc=16.9)
    assert d.target_mode == "stop" and d.reason == "venus_at_floor"
    d = decide(_inputs(venus_soc=17.0), Params(), d.state)
    assert d.target_mode == "discharge" and d.command == "discharge" and d.state.empty_latched is False


def test_a_venus_that_delivers_is_not_latched():
    d = _run(State(), 12, venus_state="discharging", venus_ac=700.0)
    assert d.target_mode == "discharge" and d.state.empty_latched is False


def test_a_silent_venus_with_a_high_soc_is_not_called_empty():
    # that is a fault, not an empty battery: the quality sensor and the repair issue report it
    d = _run(State(), 12, venus_soc=60.0)
    assert d.target_mode == "discharge" and d.state.empty_latched is False


def test_an_empty_venus_still_charges():
    d = _run(State(), 5)
    assert d.state.empty_latched
    d = decide(_inputs(surplus_mean=1500.0, surplus_instant=1500.0, primary_soc=96.0), Params(), d.state)
    assert d.target_mode == "charge" and d.command == "charge"


def test_latch_survives_a_restart():
    d = _run(State(), 5)
    restored = state_from_dict(state_to_dict(d.state))
    assert restored.empty_latched is True and restored.empty_soc == 15.0
    assert state_from_dict({"last_charge_power": 0}).empty_latched is False


def test_the_floor_is_learned_and_kept_after_the_latch_is_gone():
    d = _run(State(), 5)
    assert d.state.venus_floor_soc == 15.0 and d.values["venus_floor_soc"] == 15.0 and d.values["discharge_resume_soc"] == 17.0
    d = _run(d.state, 2, venus_soc=40.0, venus_state="discharging", venus_ac=700.0)  # charged, discharging again
    assert d.state.empty_latched is False and d.state.venus_floor_soc == 15.0
    restored = state_from_dict(state_to_dict(d.state))
    assert restored.venus_floor_soc == 15.0


def test_a_venus_just_above_its_learned_floor_is_not_asked_in_vain():
    # the next day: it has charged from below the floor to 15.2 %, above the fixed 15 %
    s = State(venus_floor_soc=15.0)
    d = _run(s, 6, venus_soc=15.2)
    assert d.target_mode == "stop" and d.reason == "venus_at_floor" and d.command is None
    assert d.state.empty_latched is False and d.state.last_discharge_power == 0
    d = decide(_inputs(venus_soc=17.0), Params(), d.state)
    assert d.target_mode == "discharge" and d.command == "discharge"


def test_without_a_learned_floor_the_fixed_values_and_the_old_reason_hold():
    d = decide(_inputs(venus_soc=14.0), Params(), State())
    assert d.target_mode == "stop" and d.reason == "venus_soc_protect"
    assert d.values["venus_floor_soc"] is None and d.values["discharge_resume_soc"] == 15.0


def test_a_low_learned_floor_does_not_lower_the_fixed_resume_value():
    s = State(venus_floor_soc=12.4)
    d = decide(_inputs(venus_soc=14.8), Params(), s)
    assert d.target_mode == "stop" and d.reason == "venus_soc_protect" and d.values["discharge_resume_soc"] == 15.0
    d = decide(_inputs(venus_soc=14.0), Params(), s)
    assert d.reason == "venus_at_floor"  # within two points of the floor


def test_the_learned_floor_follows_down_when_the_venus_delivers_below_it():
    # the floor was moved on the device: a running discharge passes the old one
    s = State(venus_floor_soc=20.0, last_discharge_power=850)
    d = decide(_inputs(venus_soc=18.5, venus_state="discharging", venus_ac=850.0), Params(), s)
    assert d.target_mode == "discharge" and d.state.venus_floor_soc == 18.5
    d = decide(_inputs(venus_soc=21.0, venus_state="discharging", venus_ac=850.0), Params(), d.state)
    assert d.state.venus_floor_soc == 18.5  # only down, never up, while it delivers


def test_the_floor_is_set_anew_where_the_venus_stops():
    s = State(venus_floor_soc=15.0)
    d = _run(s, 5, venus_soc=18.0)
    assert d.state.empty_latched and d.state.venus_floor_soc == 18.0 and d.reason == "venus_at_floor"


def test_the_fixed_stop_still_wins_below_it():
    d = decide(_inputs(venus_soc=11.5), Params(), State(venus_floor_soc=15.0))
    assert d.target_mode == "stop" and d.reason == "venus_soc_protect"
