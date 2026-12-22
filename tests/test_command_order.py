"""One command after the other, and whose command it is: a button pressed in
the middle of a tick has the last word, the manual override switch hands the
Venus over, and a command of the controller does not run on when nobody is
left to end it (dry run, entry disabled or removed)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.venus_surplus.const import DOMAIN
from custom_components.venus_surplus.controller import VenusController

from .test_repairs import DATA, _set_readings
from .test_watchdog import _controller, _writes

# The dependency `sun` polls its entity; that timer outlives the test.
sun_timer = pytest.mark.parametrize("expected_lingering_timers", [True])
CHARGE_1200 = [("number", "set_value", 1200), ("select", "select_option", "charge")]
STANDBY = [("select", "select_option", "standby")]


class FakeVenus:
    """The entities of the Modbus integration, with power writes that can be held up and writes that can be lost."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.log: list[str] = []
        self.go_on = asyncio.Event()
        self.go_on.set()
        self.lose = False
        hass.states.async_set("switch.venus_rs485", "on")
        hass.states.async_set("select.venus_force_mode", "standby")
        hass.states.async_set("number.venus_charge_power", "0")
        hass.states.async_set("number.venus_discharge_power", "0")
        for domain, service in (("number", "set_value"), ("select", "select_option"), ("switch", "turn_on"), ("logbook", "log")):
            hass.services.async_register(domain, service, self._handle)

    async def _handle(self, call: ServiceCall) -> None:
        if call.domain == "logbook":
            return
        if call.domain == "number":
            await self.go_on.wait()
        value = str(call.data.get("value", call.data.get("option", "on")))
        self.log.append(value)
        if not self.lose:
            self.hass.states.async_set(call.data["entity_id"], value)

    @property
    def mode(self) -> str:
        return self.hass.states.get("select.venus_force_mode").state


def _live(hass: HomeAssistant) -> VenusController:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=DATA)
    entry.add_to_hass(hass)
    controller = VenusController(hass, entry)
    controller.settings.dry_run = False
    return controller


async def _turns(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


async def test_manual_stop_in_the_middle_of_a_tick_has_the_last_word(hass: HomeAssistant, enable_custom_integrations) -> None:
    venus, controller = FakeVenus(hass), _live(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    venus.go_on.clear()
    tick = hass.async_create_task(controller._tick(dt_util.utcnow()))
    await _turns()
    assert controller.state.last_charge_power > 0 and venus.log == []  # the tick waits for its first write
    stop = hass.async_create_task(controller.async_manual("stop"))
    await _turns()
    assert not stop.done()  # its standby would get ahead of the "charge" the tick still has to write
    venus.go_on.set()
    await asyncio.wait_for(asyncio.gather(tick, stop), 5)
    assert venus.log[-2:] == ["charge", "standby"] and venus.mode == "standby"
    assert controller.settings.manual_override is True and controller.state.expected_mode() == "standby"
    await controller.async_stop()


async def test_everything_waits_for_a_slow_write_and_nothing_blocks(hass: HomeAssistant, enable_custom_integrations) -> None:
    venus, controller = FakeVenus(hass), _live(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    await controller.async_start()
    hass.states.async_set("number.venus_discharge_power", "2000")  # above the cap: the guard wants to write too
    venus.go_on.clear()
    now = dt_util.utcnow()
    jobs = [
        hass.async_create_task(job)
        for job in (
            controller._tick(now), controller._watchdog(force=True), controller._cap_guard(), controller.async_set_setting("charge_only", True),
            controller.async_manual("charge"), controller.async_manual("auto"), controller.async_manual("stop"), controller.async_stop(),
        )
    ]
    await _turns()
    assert not any(job.done() for job in jobs)
    venus.go_on.set()
    await asyncio.wait_for(asyncio.gather(*jobs), 5)
    await hass.async_block_till_done()
    assert venus.mode == "standby" and controller._lock.locked() is False


async def test_a_write_that_never_returns_is_given_up(hass: HomeAssistant, enable_custom_integrations, caplog) -> None:
    venus, controller = FakeVenus(hass), _live(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    venus.go_on.clear()
    with patch("custom_components.venus_surplus.controller.CALL_TIMEOUT_S", 0.01):
        await asyncio.wait_for(controller._tick(dt_util.utcnow()), 5)
    assert "number.set_value on number.venus_charge_power failed: TimeoutError" in caplog.text
    venus.go_on.set()
    await asyncio.wait_for(controller.async_manual("stop"), 5)
    assert venus.log == ["charge", "standby"]  # the power write given up does not arrive later
    await controller.async_stop()


async def test_ticks_do_not_pile_up_behind_a_slow_write(hass: HomeAssistant, enable_custom_integrations) -> None:
    controller = _controller(hass)
    controller._tick_locked = AsyncMock()
    await controller._lock.acquire()
    ticks = [hass.async_create_task(controller._tick(dt_util.utcnow())) for _ in range(3)]
    await _turns()
    assert [t.done() for t in ticks] == [False, True, True]
    controller._lock.release()
    await asyncio.gather(*ticks)
    controller._tick_locked.assert_awaited_once()
    await controller.async_stop()


async def test_a_lost_standby_is_sent_again_and_a_later_change_by_hand_is_not(hass: HomeAssistant, enable_custom_integrations) -> None:
    venus, controller = FakeVenus(hass), _live(hass)
    _set_readings(hass, "0", "40", "0", "standby")
    controller._tick = AsyncMock()
    await controller.async_start()
    await controller.async_manual("charge")
    assert venus.mode == "charge"
    venus.lose = True
    await controller.async_manual("stop")
    assert venus.mode == "charge"  # the write did not arrive
    venus.lose = False
    venus.log.clear()
    await controller._watchdog(force=True)
    await hass.async_block_till_done()
    assert venus.log == ["standby"] and controller.status.watchdog_restores == 1

    # the standby has been seen: a force mode that changes now was set by hand
    hass.states.async_set("select.venus_force_mode", "charge")
    await hass.async_block_till_done()
    await controller._watchdog(force=True)
    assert venus.log == ["standby"]

    # seen only by a later report of the select, not right after the write
    venus.lose = True
    await controller.async_manual("stop")
    hass.states.async_set("select.venus_force_mode", "standby")
    hass.states.async_set("select.venus_force_mode", "discharge")
    await hass.async_block_till_done()
    venus.log.clear()
    await controller._watchdog(force=True)
    assert venus.log == []
    await controller.async_stop()


async def test_the_override_switch_hands_the_venus_over(hass: HomeAssistant, enable_custom_integrations) -> None:
    venus, controller = FakeVenus(hass), _live(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    await controller._tick(dt_util.utcnow())
    assert venus.mode == "charge"
    await controller.async_set_setting("manual_override", True)
    hass.states.async_set("select.venus_force_mode", "standby")  # by hand
    venus.log.clear()
    await controller._watchdog(force=True)
    hass.states.async_set("switch.venus_rs485", "off")
    await controller._watchdog(force=True)
    assert venus.log == []

    # a button gives a command of its own, and switching on what is on already takes nothing away
    hass.states.async_set("switch.venus_rs485", "on")
    await controller.async_manual("charge")
    power = controller.state.last_charge_power
    await controller.async_set_setting("manual_override", True)
    assert controller.state.last_charge_power == power > 0
    hass.states.async_set("select.venus_force_mode", "standby")
    await controller._watchdog(force=True)
    assert venus.mode == "charge"
    await controller.async_stop()


async def test_dry_run_ends_a_running_command_of_the_controller_only(hass: HomeAssistant, enable_custom_integrations) -> None:
    controller = _controller(hass)
    # never written to the Venus: nothing to end
    controller.state.last_charge_power = 1200
    await controller.async_set_setting("dry_run", True)
    assert _writes(controller._call) == []

    await controller.async_set_setting("dry_run", False)
    await controller._write("charge", 1200)
    assert _writes(controller._call) == CHARGE_1200
    controller._call.reset_mock()
    await controller.async_set_setting("dry_run", True)
    assert _writes(controller._call) == STANDBY and controller.state.expected_mode() == "standby"
    await controller.async_set_setting("dry_run", True)  # once is enough
    assert _writes(controller._call) == STANDBY

    # handed over with the override switch: the Venus is the user's
    await controller.async_set_setting("dry_run", False)
    await controller._write("charge", 1200)
    await controller.async_set_setting("manual_override", True)
    controller._call.reset_mock()
    await controller.async_set_setting("dry_run", True)
    assert _writes(controller._call) == []
    await controller.async_stop()


async def _setup_charging(hass: HomeAssistant) -> tuple[FakeVenus, MockConfigEntry]:
    venus = FakeVenus(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # the platforms register the real services: put the fake ones back
    for domain, service in (("number", "set_value"), ("select", "select_option")):
        hass.services.async_register(domain, service, venus._handle)
    controller = entry.runtime_data
    controller.settings.dry_run = False
    await controller._tick(dt_util.utcnow())
    _set_readings(hass, "2000", "40", "-1200", "charging")
    await hass.async_block_till_done()
    assert venus.mode == "charge"
    venus.log.clear()
    return venus, entry


@sun_timer
async def test_a_reload_leaves_the_command_and_disabling_ends_it(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    venus, entry = await _setup_charging(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert "standby" not in venus.log and venus.mode == "charge"
    assert entry.runtime_data._command == "charge" and entry.runtime_data.state.last_charge_power > 0

    venus.log.clear()
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert venus.log == ["standby"]
    # removed later: ended already, and what runs now is not the controller's
    hass.states.async_set("select.venus_force_mode", "charge")
    await hass.config_entries.async_remove(entry.entry_id)
    assert venus.log == ["standby"]


@sun_timer
async def test_removing_the_entry_ends_a_running_command(hass: HomeAssistant, hass_storage, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    venus, entry = await _setup_charging(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert venus.log == ["standby"]
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


@sun_timer
async def test_removing_the_entry_leaves_a_venus_that_was_handed_over(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers: bool) -> None:
    venus, entry = await _setup_charging(hass)
    await entry.runtime_data.async_set_setting("manual_override", True)
    await hass.config_entries.async_remove(entry.entry_id)
    assert venus.log == [] and venus.mode == "charge"


async def test_nothing_is_written_after_the_unload(hass: HomeAssistant, enable_custom_integrations) -> None:
    controller = _controller(hass)
    _set_readings(hass, "2000", "40", "0", "standby")
    hass.states.async_set("switch.venus_rs485", "off")
    hass.states.async_set("number.venus_discharge_power", "2400")
    await controller.async_stop()
    controller._store = AsyncMock()  # the next start owns the stored state
    await controller._tick(dt_util.utcnow())
    await controller._watchdog(force=True)
    await controller._cap_guard()
    await controller.async_manual("charge")
    await controller.async_set_setting("dry_run", True)
    assert _writes(controller._call) == [] and controller._store.async_save.await_count == 0


async def test_the_state_of_an_earlier_version_tells_whose_command_it_is(hass: HomeAssistant, hass_storage, enable_custom_integrations) -> None:
    controller = _controller(hass)
    controller._tick = AsyncMock()
    key = f"{DOMAIN}.{controller.entry.entry_id}"
    for dry_run, expected in ((False, "charge"), (True, None)):
        hass_storage[key] = {"version": 1, "key": key, "data": {"state": {"last_charge_power": 1200}, "settings": {"dry_run": dry_run}}}
        controller._store = type(controller._store)(hass, 1, key)
        await controller.async_start()
        assert controller._command == expected
        for unsub in controller._unsub:
            unsub()
        controller._unsub.clear()
    await controller.async_stop()
    assert hass_storage[key]["data"]["command"] is None
