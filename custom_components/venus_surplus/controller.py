"""The runtime around the decision engine: samples the inputs every tick,
decides, writes the commands to the Modbus entities (or only reports them
in dry run), restores the RS485 control mode and the last command when the
firmware drops them, enforces the discharge cap and reloads the Modbus
integration after a long connection loss."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Callable, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import engine
from .quality import FOLLOW_TICKS, QualityTracker
from .silence import SilenceWatch
from .issues import IssueReporter
from .const import (
    CAP_GUARD_SECOND,
    CHARGING_STATES,
    CONF_AC_CHARGE_LIMIT,
    CONF_CHARGE_POWER,
    CONF_CONNECTION,
    CONF_DISCHARGE_LIMIT,
    CONF_FEED_IN_CUSTOM,
    CONF_FEED_IN_LIMIT,
    CONF_DISCHARGE_POWER,
    CONF_FORCE_MODE,
    CONF_FORECAST_FACTOR,
    CONF_FORECAST_REMAINING,
    CONF_FORECAST_TODAY,
    CONF_MODBUS_ENTRY,
    CONF_PRIMARY_MISSING_ALONE,
    CONF_PRIMARY_POWER,
    CONF_PRIMARY_POWER_INVERT,
    CONF_PRIMARY_RESERVE,
    CONF_PRIMARY_SOC,
    CONF_RS485,
    CONF_SURPLUS,
    CONF_SURPLUS_INVERT,
    CONF_TICK_SECONDS,
    CONF_TOTAL_CHARGE_LIMIT,
    CONF_VENUS_AC,
    CONF_VENUS_AC_INVERT,
    CONF_VENUS_CAPACITY,
    CONF_VENUS_PV,
    CONF_VENUS_SOC,
    CONF_VENUS_STATE,
    DEFAULT_AC_CHARGE_LIMIT,
    DEFAULT_BASE_LOAD_KW,
    DEFAULT_CHARGE_RESERVE,
    DEFAULT_EXPORT_GUARD,
    DEFAULT_CHARGE_START_W,
    DEFAULT_REST_START_W,
    DEFAULT_REACTION,
    DEFAULT_PRIMARY_FIRST_SOC,
    DEFAULT_DISCHARGE_CAP,
    DEFAULT_DISCHARGE_MIN,
    DISCHARGE_MIN_AUTO,
    NIGHT_LOAD_MIN_HOURS,
    NIGHT_LOAD_NIGHTS,
    DEFAULT_DISCHARGE_LIMIT,
    DEFAULT_FEED_IN_CUSTOM,
    DEFAULT_FIRST_FORECAST_KWH,
    DEFAULT_FORECAST_FACTOR,
    DEFAULT_PRIMARY_KWH,
    DEFAULT_TARGET_SOC,
    DEFAULT_TICK_SECONDS,
    DEFAULT_TOTAL_CHARGE_LIMIT,
    MAX_AC_POWER,
    DEFAULT_VENUS_KWH,
    DISCHARGING_STATES,
    DOMAIN,
    EVENT_COMMAND,
    LOGBOOK_NAME,
    MODE_CHARGE,
    MODE_DISCHARGE,
    REACTION_BASE_LOAD,
    REACTION_DISCHARGE_UP_W,
    REACTION_MINUTES,
    feed_in_limit_w,
    MODE_STANDBY,
    SELF_HEAL_AFTER,
    SELF_HEAL_MINUTES,
    SELF_HEAL_SECOND,
    STORAGE_VERSION,
    WATCHDOG_MINUTES,
    WATCHDOG_SECOND,
)

_LOGGER = logging.getLogger(__name__)


# After this many ticks without complete readings (5 minutes at the default
# tick) the missing inputs are named under Settings > Repairs.
NO_DATA_ISSUE_TICKS = 10
# Base load: "what the house needed all through the window" is not the single
# lowest reading. The meter and the Venus are read a moment apart, so a step
# of the Venus can show a demand of nearly nothing for one tick, and that one
# reading would hold the discharge back until it has left the window. The
# lowest tenth of the readings (at least one) is left out; with fewer than
# five readings the window is too young for that.
STEADY_IGNORE_SHARE = 0.1
STEADY_IGNORE_MIN_SAMPLES = 5
# The readings are kept this long whatever the reaction: the steady part of
# the demand and its peak over that time tell a load that switches on and
# off from one that stays (engine.Params.detect_switching).
STEADY_WINDOW = timedelta(minutes=5)
# After a discharge command the Venus needs some seconds to follow, and its
# reading and the meter arrive a moment apart: no early cut in that time.
EARLY_CUT_SETTLE = timedelta(seconds=10)


# Readings of the first battery missing for this long: with the option set,
# the controller carries on with the Venus alone.
PRIMARY_ABSENT_AFTER = timedelta(minutes=5)
PV_SEEN_MIN_W = 5  # an MPPT input counts as connected once it delivers this much
MODBUS_DOMAIN = "marstek_modbus"  # the integration whose entities this controller reads and writes
# A standing command the Venus has not answered for this many ticks (10
# minutes at the default tick) is named under Settings > Repairs.
NOT_RESPONDING_ISSUE_TICKS = 20
assert NOT_RESPONDING_ISSUE_TICKS >= FOLLOW_TICKS
# A service call that takes longer is given up. The commands wait for each
# other, so one that never returns must not keep Manual stop waiting.
CALL_TIMEOUT_S = 30


def _least_demand(ex: list[float]) -> float:
    """The surplus at the least the house needed among these readings, the
    lowest readings of the demand left out (see STEADY_IGNORE_SHARE)."""
    ordered = sorted(ex, reverse=True)
    skip = min(len(ordered) - 1, max(1, round(len(ordered) * STEADY_IGNORE_SHARE))) if len(ordered) >= STEADY_IGNORE_MIN_SAMPLES else 0
    return ordered[skip]


def signal_update(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_update"


def _stored_command(data: dict[str, Any]) -> str | None:
    """The controller's own command that stood when the state was stored. An
    earlier version did not store it: outside a dry run it is the remembered
    one."""
    if "command" in data:
        stored: str | None = data["command"]
        return stored
    if (data.get("settings") or {}).get("dry_run", True):
        return None
    return engine.state_from_dict(data.get("state")).expected_mode()


@dataclass
class Settings:
    """The adjustable values held by the number / switch entities."""

    discharge_cap_w: int = DEFAULT_DISCHARGE_CAP
    discharge_min_w: int = DEFAULT_DISCHARGE_MIN  # smallest discharge command, 0 = automatic
    charge_reserve_w: int = DEFAULT_CHARGE_RESERVE
    export_guard_w: int = DEFAULT_EXPORT_GUARD  # kept below the demand while the Venus is the only source
    charge_start_w: int = DEFAULT_CHARGE_START_W  # headroom from which charging starts
    rest_start_w: int = DEFAULT_REST_START_W  # surplus the remaining-forecast rule asks for
    reaction: str = DEFAULT_REACTION  # base_load / calm / normal / fast: how long the surplus is averaged
    primary_first_soc: int = DEFAULT_PRIMARY_FIRST_SOC  # first battery SoC from which the Venus charges without the parallel rule
    first_forecast_kwh: float = DEFAULT_FIRST_FORECAST_KWH
    primary_capacity_kwh: float = DEFAULT_PRIMARY_KWH
    venus_capacity_kwh: float = DEFAULT_VENUS_KWH
    house_base_load_kw: float = DEFAULT_BASE_LOAD_KW
    target_soc: int = DEFAULT_TARGET_SOC  # for the manual discharge to a target
    discharge_target_active: bool = False
    manual_override: bool = False
    charge_only: bool = False  # never discharge; charging goes on
    detect_switching_loads: bool = True  # steady part of the demand only while a load switches on and off
    dry_run: bool = True  # new entries start in dry run


@dataclass
class Status:
    """What the entities show."""

    target_mode: str = "unknown"  # charge | discharge | stop | no_data | paused
    reason: str = "unknown"
    text: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    last_command: str | None = None
    last_command_power: int = 0
    last_command_time: datetime | None = None
    decided_at: datetime | None = None
    surplus_mean: float | None = None
    surplus_ex_venus_mean: float | None = None
    watchdog_restores: int = 0
    cap_enforced: int = 0
    self_heals: int = 0
    dry_run_commands: int = 0


class VenusController:
    """One controller per config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.settings = Settings()
        self.status = Status()
        self.state = engine.State()
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.issues = IssueReporter(hass, entry.entry_id)
        self._samples: deque[tuple[datetime, float, float]] = deque()
        self._unsub: list[Callable[[], None]] = []
        self._last_master_run: datetime | None = None
        self._connection_lost_since: datetime | None = None
        # MPPT inputs that have delivered at least once: the card keeps
        # showing them at night instead of dropping them at 0 W.
        self._pv_seen: set[str] = set()
        self._primary_missing_since: datetime | None = None
        # What the house draws at night, learned from the surplus sensor while
        # the sun is down: the samples of the running night and the medians
        # of the last nights.
        self._night_samples: list[float] = []
        self._night_medians: list[float] = []
        self.quality = QualityTracker()
        self._watchdog_queued = False
        # Tick, buttons, settings, watchdog and cap guard write one after the
        # other: a command is two writes, and another one in between them
        # would leave the Venus in a mode nobody decided. Held only by the
        # outer methods; what they call (`_tick_locked`, `_write`, ...) runs
        # with the lock already taken.
        self._lock = asyncio.Lock()
        self._tick_waiting = False
        self._stopped = False
        # The command of this controller that the Venus was last given:
        # charge | discharge | standby, or None when it has none (dry run, or
        # the manual override switch handed the Venus over).
        self._command: str | None = None
        self._standby_seen = True  # the force mode has shown the standby that was sent last
        self._surplus_silent = False
        self._discharge_written: datetime | None = None  # when the discharge power was last written
        self._early_cut_queued = False
        self.silence = SilenceWatch()  # when the surplus sensor has been silent for too long, see silence.py

    # ------------------------------------------------------------------ config
    def _cfg(self, key: str, default: Any = None) -> Any:
        return self.entry.options.get(key, self.entry.data.get(key, default))

    @property
    def has_primary(self) -> bool:
        return bool(self._cfg(CONF_PRIMARY_POWER))

    @property
    def tick_seconds(self) -> int:
        return int(self._cfg(CONF_TICK_SECONDS, DEFAULT_TICK_SECONDS))

    @property
    def feed_in_limit_w(self) -> int:
        """Feed-in limit at the plug in W, 0 = none."""
        return feed_in_limit_w(self._cfg(CONF_FEED_IN_LIMIT), self._cfg(CONF_FEED_IN_CUSTOM, DEFAULT_FEED_IN_CUSTOM))

    @property
    def discharge_limit_w(self) -> int:
        """The device's discharge limit, lowered to the feed-in limit if one is set."""
        limit = min(MAX_AC_POWER, int(self._cfg(CONF_DISCHARGE_LIMIT, DEFAULT_DISCHARGE_LIMIT)), self._entity_max(CONF_DISCHARGE_POWER))
        feed_in = self.feed_in_limit_w
        return min(limit, feed_in) if feed_in > 0 else limit

    def _entity_max(self, key: str) -> int:
        """The largest value the number entity behind a command takes. A
        command above it is refused by Home Assistant and never reaches the
        Venus, so the limits stop there. Without a usable maximum: no cap."""
        st = self.hass.states.get(self._cfg(key) or "")
        try:
            value = float(cast(Any, st.attributes.get("max"))) if st is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        return int(value) if value >= 200 else MAX_AC_POWER

    @property
    def learned_night_load_w(self) -> int | None:
        """What the house typically draws at night, in W: the median of the
        last nights' medians. None until one night has been measured."""
        return round(median(self._night_medians)) if self._night_medians else None

    @property
    def discharge_min_w(self) -> int:
        """The smallest discharge command: set by hand, or 100 W."""
        chosen = int(self.settings.discharge_min_w)
        return chosen if chosen > 0 else DISCHARGE_MIN_AUTO

    def _learn_night_load(self, inputs: engine.Inputs) -> None:
        """One sample per tick while the sun is down; the night is closed
        when it rises. At night the surplus sensor shows nothing but the
        house: minus the surplus, with the Venus' own flow taken out (behind
        a grid meter the first battery's flow is already out of the value)."""
        sun = self.hass.states.get("sun.sun")
        if sun is None:
            return
        if sun.state == "below_horizon":
            if inputs.surplus_instant is None or inputs.venus_ac is None:
                return
            house = -(inputs.surplus_instant - inputs.venus_ac)
            if len(self._night_samples) < 5000:
                self._night_samples.append(max(0.0, house))
            return
        if not self._night_samples:
            return
        samples, self._night_samples = self._night_samples, []
        if len(samples) * self.tick_seconds / 3600 < NIGHT_LOAD_MIN_HOURS:
            return
        self._night_medians = (self._night_medians + [float(median(samples))])[-NIGHT_LOAD_NIGHTS:]
        self.hass.async_create_task(self._save())

    def params(self) -> engine.Params:
        return engine.Params(
            ac_charge_limit_w=min(MAX_AC_POWER, int(self._cfg(CONF_AC_CHARGE_LIMIT, DEFAULT_AC_CHARGE_LIMIT)), self._entity_max(CONF_CHARGE_POWER)),
            total_charge_limit_w=int(self._cfg(CONF_TOTAL_CHARGE_LIMIT, DEFAULT_TOTAL_CHARGE_LIMIT)),
            discharge_limit_w=self.discharge_limit_w,
            discharge_cap_w=int(self.settings.discharge_cap_w),
            discharge_min_w=self.discharge_min_w,
            discharge_up_step_w=REACTION_DISCHARGE_UP_W.get(self.settings.reaction, REACTION_DISCHARGE_UP_W[DEFAULT_REACTION]),
            base_load_only=self.settings.reaction == REACTION_BASE_LOAD,
            charge_only=bool(self.settings.charge_only),
            detect_switching=bool(self.settings.detect_switching_loads),
            feed_in_limit_w=self.feed_in_limit_w,
            first_forecast_kwh=float(self.settings.first_forecast_kwh),
            primary_capacity_kwh=float(self.settings.primary_capacity_kwh),
            venus_capacity_fallback_kwh=float(self.settings.venus_capacity_kwh),
            house_base_load_kw=float(self.settings.house_base_load_kw),
            charge_reserve_w=float(self.settings.charge_reserve_w),
            sole_export_guard_w=float(self.settings.export_guard_w),
            charge_start_headroom_w=float(self.settings.charge_start_w),
            rest_start_surplus_w=float(self.settings.rest_start_w),
            soc_min_charge_start=float(self.settings.primary_first_soc),
            soc_min_charge_hold=max(0.0, float(self.settings.primary_first_soc) - 5),
            has_primary=self.has_primary,
            has_venus_pv=bool(self._cfg(CONF_VENUS_PV)),
            has_primary_reserve=bool(self._cfg(CONF_PRIMARY_RESERVE)),
            tick_seconds=self.tick_seconds,
        )

    def card_sources(self) -> dict[str, Any]:
        """The Venus entities the bundled card reads, live and for its chart.
        They belong to other integrations, so the card cannot find them by
        itself; the names do not change between ticks."""
        return {
            "soc_entity": self._cfg(CONF_VENUS_SOC),
            "ac_power_entity": self._cfg(CONF_VENUS_AC),
            "ac_power_inverted": bool(self._cfg(CONF_VENUS_AC_INVERT)),
            "pv_entities": list(self._cfg(CONF_VENUS_PV) or []),
            "pv_seen": [e for e in self._cfg(CONF_VENUS_PV) or [] if e in self._pv_seen],
            "capacity_entity": self._cfg(CONF_VENUS_CAPACITY),
            "capacity_fallback_kwh": float(self.settings.venus_capacity_kwh),
            "primary_power_entity": self._cfg(CONF_PRIMARY_POWER),
            "primary_power_inverted": bool(self._cfg(CONF_PRIMARY_POWER_INVERT)),
            "primary_soc_entity": self._cfg(CONF_PRIMARY_SOC),
        }

    # ------------------------------------------------------------------ lifecycle
    async def async_start(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self.state = engine.state_from_dict(data.get("state"))
            st = data.get("settings") or {}
            for k, v in st.items():
                if hasattr(self.settings, k):
                    setattr(self.settings, k, v)
            self._command = _stored_command(data)
            self.status.watchdog_restores = int(data.get("watchdog_restores", 0))
            self._pv_seen = {e for e in data.get("pv_seen") or [] if isinstance(e, str)}
            self._night_medians = [float(v) for v in data.get("night_load") or [] if isinstance(v, (int, float))][-NIGHT_LOAD_NIGHTS:]
            self.silence = SilenceWatch(data.get("surplus_gaps"))
        # a lowered limit (device or feed-in) also lowers a cap set above it
        if int(self.settings.discharge_cap_w) > self.discharge_limit_w:
            self.settings.discharge_cap_w = self.discharge_limit_w
        self._unsub.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=self.tick_seconds)))
        self._unsub.append(async_track_time_change(self.hass, self._watchdog_tick, minute=list(WATCHDOG_MINUTES), second=WATCHDOG_SECOND))
        self._unsub.append(async_track_time_change(self.hass, self._cap_guard_tick, second=CAP_GUARD_SECOND))
        if self._cfg(CONF_CONNECTION) and self._cfg(CONF_MODBUS_ENTRY):
            self._unsub.append(async_track_time_change(self.hass, self._self_heal_tick, minute=list(SELF_HEAL_MINUTES), second=SELF_HEAL_SECOND))
        self._unsub.append(async_track_state_change_event(self.hass, [self._cfg(CONF_RS485)], self._rs485_changed))
        if self._cfg(CONF_CONNECTION):
            self._unsub.append(async_track_state_change_event(self.hass, [self._cfg(CONF_CONNECTION)], self._connection_changed))
        self._unsub.append(async_track_state_change_event(self.hass, [self._cfg(CONF_DISCHARGE_POWER)], self._discharge_register_changed))
        self._unsub.append(async_track_state_change_event(self.hass, [self._cfg(CONF_FORCE_MODE)], self._force_mode_changed))
        self._unsub.append(async_track_state_change_event(self.hass, [self._cfg(CONF_SURPLUS)], self._surplus_changed))
        # The control mode is already off (switched off in the app, or the Venus
        # restarted while this integration was not running): no change will be
        # reported, so the watchdog is asked to look now.
        rs = self.hass.states.get(self._cfg(CONF_RS485))
        if rs is not None and rs.state == "off":
            self._watchdog_soon()
        self.hass.async_create_task(self._tick(dt_util.utcnow()))

    async def async_stop(self, final: bool = False) -> None:
        """Unload. With `final` nobody takes over (the entry was disabled):
        the Venus is put into standby if it runs on a command of this
        controller. On a reload the command stands, the next start carries on
        with it."""
        for u in self._unsub:
            u()
        self._unsub.clear()
        async with self._lock:  # a command being written is finished first
            if final:
                await self._end_own_command("the integration was disabled")
            self._stopped = True  # what still waits for the lock must not write any more
            await self._save()

    async def async_remove(self) -> None:
        """The entry was deleted (and unloaded before): end the command it
        left standing, then delete what was stored."""
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._command = data.get("command")
            await self._end_own_command("the integration was removed")
        await self._store.async_remove()

    async def _end_own_command(self, why: str) -> None:
        """Put the Venus into standby if a charge or discharge command of
        this controller stands, because nobody will end it later. A Venus the
        controller never wrote to, or that was handed over, is left alone."""
        command = self._command
        if command in (MODE_CHARGE, MODE_DISCHARGE):
            self.state.last_charge_power = self.state.last_charge_target = self.state.last_discharge_power = 0
            self.settings.discharge_target_active = False
            await self._write(MODE_STANDBY, 0)
            await self._log(f"-> STANDBY | {why}, ending the running {command} command")
            self.status.last_command, self.status.last_command_power, self.status.last_command_time = MODE_STANDBY, 0, dt_util.utcnow()
        self._command = None

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "state": engine.state_to_dict(self.state),
                "settings": {
                    "discharge_cap_w": self.settings.discharge_cap_w,
                    "discharge_min_w": self.settings.discharge_min_w,
                    "charge_reserve_w": self.settings.charge_reserve_w,
                    "export_guard_w": self.settings.export_guard_w,
                    "charge_start_w": self.settings.charge_start_w,
                    "rest_start_w": self.settings.rest_start_w,
                    "reaction": self.settings.reaction,
                    "primary_first_soc": self.settings.primary_first_soc,
                    "first_forecast_kwh": self.settings.first_forecast_kwh,
                    "primary_capacity_kwh": self.settings.primary_capacity_kwh,
                    "venus_capacity_kwh": self.settings.venus_capacity_kwh,
                    "house_base_load_kw": self.settings.house_base_load_kw,
                    "target_soc": self.settings.target_soc,
                    "discharge_target_active": self.settings.discharge_target_active,
                    "manual_override": self.settings.manual_override,
                    "charge_only": self.settings.charge_only,
                    "detect_switching_loads": self.settings.detect_switching_loads,
                    "dry_run": self.settings.dry_run,
                },
                "command": self._command,
                "watchdog_restores": self.status.watchdog_restores,
                "pv_seen": sorted(self._pv_seen),
                "night_load": [round(v) for v in self._night_medians],
                "surplus_gaps": self.silence.to_dict(),
            }
        )

    async def async_set_setting(self, key: str, value: Any) -> None:
        async with self._lock:
            if self._stopped:
                return
            before = getattr(self.settings, key)
            setattr(self.settings, key, value)
            if key == "manual_override" and not value:
                self.settings.discharge_target_active = False  # handing back cancels the run to the target
            elif key == "manual_override" and not before:
                # The switch hands the Venus over: no command stands any more
                # that the watchdog could restore against what is set by hand.
                # The buttons switch the override on with a command of their own.
                self.state.last_charge_power = self.state.last_charge_target = self.state.last_discharge_power = 0
                self._command = None
            elif key == "dry_run" and value and not before:
                await self._end_own_command("dry run was switched on")
            await self._save()
            self._notify()
            if key in ("manual_override", "charge_only", "discharge_cap_w"):
                await self._tick_locked()

    def _notify(self) -> None:
        async_dispatcher_send(self.hass, signal_update(self.entry.entry_id))

    # ------------------------------------------------------------------ readings
    def missing_inputs(self) -> list[str]:
        """The configured entities the engine needs that have no usable
        state right now (missing, unknown or unavailable)."""
        keys = [CONF_SURPLUS, CONF_VENUS_SOC, CONF_VENUS_AC, CONF_VENUS_STATE]
        if self.has_primary:
            keys += [CONF_PRIMARY_POWER, CONF_PRIMARY_SOC]
        missing = []
        for key in keys:
            ent = self._cfg(key)
            if not ent:
                missing.append(key)
                continue
            st = self.hass.states.get(ent)
            if st is None or st.state in ("unknown", "unavailable", "", "none"):
                missing.append(ent)
            elif key == CONF_SURPLUS and self._surplus_silent:
                missing.append(ent)
        if not self.venus_connected:
            missing.append(self._cfg(CONF_CONNECTION))
        return missing

    def cell_temperatures(self) -> tuple[float | None, float | None]:
        """Lowest and highest cell temperature of the Venus, if the Modbus
        integration has them. Its sensors are found by themselves through
        the Modbus config entry; they are disabled by default there, and a
        disabled one simply has no value."""
        entry_id = self._cfg(CONF_MODBUS_ENTRY)
        if not entry_id:
            return None, None
        registry = er.async_get(self.hass)
        values: list[float | None] = []
        for key in ("min_cell_temperature", "max_cell_temperature"):
            entity_id = registry.async_get_entity_id("sensor", MODBUS_DOMAIN, f"{entry_id}_{key}")
            state = self.hass.states.get(entity_id) if entity_id else None
            try:
                values.append(float(state.state) if state is not None else None)
            except (TypeError, ValueError):
                values.append(None)
        return values[0], values[1]

    def quality_state(self) -> str:
        """The control quality, with the reason for a limited charge."""
        cell_min, cell_max = self.cell_temperatures()
        return self.quality.state(paused=self.settings.manual_override, soc=self._num(CONF_VENUS_SOC), cell_min=cell_min, cell_max=cell_max)

    @property
    def venus_connected(self) -> bool:
        """False while the Modbus connection sensor says the Venus is gone.
        The Modbus integration keeps the last values of its sensors while the
        connection is down, so they look like readings and are none. Without
        a connection sensor, or while it has no state itself, the sensors
        are taken as they are."""
        st = self.hass.states.get(self._cfg(CONF_CONNECTION) or "")
        return st is None or st.state != "off"

    def _watch_surplus(self, now: datetime) -> bool:
        """Feed the silence watch with the last report of the surplus
        sensor; True while the sensor counts as silent."""
        ent = self._cfg(CONF_SURPLUS)
        st = self.hass.states.get(ent or "")
        reported = None
        if st is not None and st.state not in ("unknown", "unavailable", "", "none"):
            reported = getattr(st, "last_reported", None) or st.last_updated
        before = (self.silence.entity, self.silence.day, self.silence.ready, round(self.silence.limit_s))
        silent = self.silence.update(ent, reported, now, dt_util.as_local(now).date().isoformat(), self.tick_seconds)
        if before != (self.silence.entity, self.silence.day, self.silence.ready, round(self.silence.limit_s)):
            self.hass.async_create_task(self._save())
        return silent

    def surplus_silent_minutes(self, now: datetime) -> int:
        """Minutes since the surplus sensor last reported, 0 if it has no
        state at all (that is a missing input, not a silent one)."""
        st = self.hass.states.get(self._cfg(CONF_SURPLUS) or "")
        if st is None or st.state in ("unknown", "unavailable", "", "none"):
            return 0
        seen = getattr(st, "last_reported", None) or st.last_updated
        return max(0, int((now - seen).total_seconds() // 60))

    def primary_absent(self, now: datetime) -> bool:
        """The first battery's readings have been missing for a while and
        the user chose to carry on without it then. Switched off for good,
        its sensors go unavailable; without this the controller would stand
        by for as long as it stays off."""
        if not self.has_primary:
            return False
        if self._num(CONF_PRIMARY_POWER) is not None and self._num(CONF_PRIMARY_SOC) is not None:
            self._primary_missing_since = None
            return False
        if self._primary_missing_since is None:
            self._primary_missing_since = now
        return bool(self._cfg(CONF_PRIMARY_MISSING_ALONE)) and now - self._primary_missing_since >= PRIMARY_ABSENT_AFTER

    def _num(self, key: str, invert_key: str | None = None) -> float | None:
        ent = self._cfg(key)
        if not ent:
            return None
        st = self.hass.states.get(ent)
        if st is None or st.state in ("unknown", "unavailable", "", "none"):
            return None
        try:
            v = float(st.state)
        except (TypeError, ValueError):
            return None
        if invert_key and self._cfg(invert_key):
            v = -v
        return v

    def _venus_pv(self) -> float:
        total = 0.0
        for ent in self._cfg(CONF_VENUS_PV) or []:
            st = self.hass.states.get(ent)
            try:
                value = float(st.state) if st else 0.0
            except (TypeError, ValueError):
                continue
            total += value
            if value >= PV_SEEN_MIN_W and ent not in self._pv_seen:
                self._pv_seen.add(ent)
                self.hass.async_create_task(self._save())
        return total

    def _venus_state(self) -> str | None:
        st = self.hass.states.get(self._cfg(CONF_VENUS_STATE))
        return st.state.lower().strip() if st else None

    def _sun_hours_left(self) -> float:
        sun = self.hass.states.get("sun.sun")
        if sun is None or sun.state != "above_horizon":
            return 0.0
        ns = sun.attributes.get("next_setting")
        try:
            t = dt_util.parse_datetime(ns) if isinstance(ns, str) else None
        except (TypeError, ValueError):
            t = None
        if t is None:
            return 0.0
        return max(0.0, (t - dt_util.utcnow()).total_seconds() / 3600)

    def _surplus_now(self) -> float | None:
        surplus = self._num(CONF_SURPLUS, CONF_SURPLUS_INVERT)
        if surplus is not None and self._cfg(CONF_SURPLUS_INVERT):
            # A grid meter shows what is left after the first battery: while
            # that one covers the house the meter stands at zero, and while it
            # absorbs the sun there is no export. Its own flow is taken out, as
            # the Venus' is in the sample, so that the value says what the house
            # needs beyond the sun, whichever battery is working on it.
            primary = self._num(CONF_PRIMARY_POWER, CONF_PRIMARY_POWER_INVERT)
            if primary is not None:
                surplus -= primary
        return surplus

    def _sample(self, now: datetime) -> tuple[float | None, float | None, float | None, float | None]:
        """Take the sample of this tick and return (mean, mean without Venus,
        instant, the least the house needed in the window as a surplus
        without Venus). For the last one the lowest readings of the demand
        are left out, see STEADY_IGNORE_SHARE."""
        surplus = self._surplus_now()
        self._surplus_silent = self._watch_surplus(now)
        if self._surplus_silent:
            surplus = None  # a frozen value is no reading
            self._samples.clear()
        ms = self._num(CONF_VENUS_AC, CONF_VENUS_AC_INVERT)
        if surplus is not None:
            ms_c = ms if ms is not None and abs(ms) > 40 else 0.0
            self._samples.append((now, surplus, surplus - ms_c))
        reaction = timedelta(minutes=REACTION_MINUTES.get(self.settings.reaction, REACTION_MINUTES[DEFAULT_REACTION]))
        while self._samples and self._samples[0][0] < now - max(reaction, STEADY_WINDOW):
            self._samples.popleft()
        window = [s for s in self._samples if s[0] >= now - reaction]
        if not window:
            return None, None, surplus, None
        mean = sum(s[1] for s in window) / len(window)
        mean_ex = sum(s[2] for s in window) / len(window)
        return round(mean), round(mean_ex), surplus, _least_demand([s[2] for s in window])

    def _steady_window(self, now: datetime) -> tuple[float | None, float | None]:
        """The surplus without the Venus at the least and at the most the
        house needed in the last five minutes, from the samples taken."""
        values = [s[2] for s in self._samples if s[0] >= now - STEADY_WINDOW]
        if not values:
            return None, None
        return _least_demand(values), min(values)

    def inputs(self, now: datetime) -> engine.Inputs:
        mean, mean_ex, instant, max_ex = self._sample(now)
        steady_ex, peak_ex = self._steady_window(now)
        self.status.surplus_mean = mean
        self.status.surplus_ex_venus_mean = mean_ex
        factor = float(self._cfg(CONF_FORECAST_FACTOR, DEFAULT_FORECAST_FACTOR))
        connected = self.venus_connected  # values kept over a lost connection are no readings
        return engine.Inputs(
            surplus_mean=mean,
            surplus_instant=instant,
            surplus_ex_venus_mean=mean_ex,
            surplus_ex_venus_max=max_ex,
            surplus_ex_venus_steady=steady_ex,
            surplus_ex_venus_peak=peak_ex,
            venus_soc=self._num(CONF_VENUS_SOC) if connected else None,
            venus_ac=self._num(CONF_VENUS_AC, CONF_VENUS_AC_INVERT) if connected else None,
            venus_pv=self._venus_pv() if connected else 0.0,
            venus_state=self._venus_state() if connected else None,
            venus_capacity_kwh=self._num(CONF_VENUS_CAPACITY),
            primary_power=self._num(CONF_PRIMARY_POWER, CONF_PRIMARY_POWER_INVERT),
            primary_soc=self._num(CONF_PRIMARY_SOC),
            primary_reserve_soc=self._num(CONF_PRIMARY_RESERVE),
            forecast_today_kwh=self._num(CONF_FORECAST_TODAY) or 0.0,
            forecast_remaining_kwh=(self._num(CONF_FORECAST_REMAINING) or 0.0) * factor,
            sun_hours_left=self._sun_hours_left(),
        )

    # ------------------------------------------------------------------ master tick
    async def _tick(self, now: datetime) -> None:
        if self._tick_waiting:
            return  # one is waiting for a slow write already; two at once would count twice
        self._tick_waiting = True
        try:
            await self._lock.acquire()
        finally:
            self._tick_waiting = False
        try:
            if not self._stopped:
                await self._tick_locked()
        finally:
            self._lock.release()

    async def _tick_locked(self) -> None:
        now = dt_util.utcnow()
        self._last_master_run = now
        inputs = self.inputs(now)
        self._learn_night_load(inputs)
        self.quality.tick(now, self.state.expected_mode(), max(self.state.last_charge_power, self.state.last_discharge_power), inputs.venus_ac, check_follow=not self.settings.dry_run)
        if self.quality.zero_ticks >= NOT_RESPONDING_ISSUE_TICKS:
            self.issues.raise_now("venus_not_responding", {"minutes": str(round(self.quality.zero_ticks * self.tick_seconds / 60))})
        else:
            self.issues.clear("venus_not_responding")
        if self._surplus_silent:
            self.issues.raise_now("surplus_silent", {"entity": str(self._cfg(CONF_SURPLUS)), "minutes": str(self.surplus_silent_minutes(now))})
        else:
            self.issues.clear("surplus_silent")
        if self.settings.manual_override:
            if self.settings.discharge_target_active:
                await self._target_tick(inputs.venus_soc, now)
                return
            self.status.target_mode = "paused"
            _LOGGER.debug("%s: tick | paused, manual override is on | venus soc=%s ac=%s state=%s", self.entry.title, inputs.venus_soc, inputs.venus_ac, inputs.venus_state)
            if self.status.reason != "target_soc_reached":  # keep saying why the Venus stands by
                self.status.reason = "manual_override"
                self.status.text = "Automation paused: manual override is on."
            self.status.decided_at = now
            self._notify()
            return
        params = self.params()
        absent = self.primary_absent(now)
        if absent:
            # as if no first battery were configured: the Venus is the only storage
            params = replace(params, has_primary=False, has_primary_reserve=False)
            inputs = replace(inputs, primary_power=None, primary_soc=None, primary_reserve_soc=None)
            self.issues.raise_now("primary_missing", {"entities": ", ".join(e for e in (self._cfg(CONF_PRIMARY_POWER), self._cfg(CONF_PRIMARY_SOC)) if e)})
        else:
            self.issues.clear("primary_missing")
        decision = engine.decide(inputs, params, self.state)
        if absent:
            decision.values["first_battery_readings_missing"] = True
        if self._surplus_silent:
            decision.values["surplus_silent"] = True
            decision.text = f"No decision: the surplus sensor has not reported for {self.surplus_silent_minutes(now)} minutes."
        if _LOGGER.isEnabledFor(logging.DEBUG):
            self._debug_tick(inputs, decision)
        if decision.target_mode == "no_data":
            if decision.state.bad_data_count >= NO_DATA_ISSUE_TICKS:
                self.issues.raise_now("inputs_missing", {"entities": ", ".join(self.missing_inputs()) or "?"})
        else:
            self.issues.clear("inputs_missing")
        changed_state = decision.state != self.state
        command_before = self._command
        self.state = decision.state
        self.status.target_mode = decision.target_mode
        self.status.reason = decision.reason
        self.status.text = decision.text
        self.status.values = decision.values
        self.status.decided_at = now
        if decision.command:
            await self._execute(decision.command, decision.power, decision.reason, decision.values)
        if changed_state or self._command != command_before:
            await self._save()
        self._notify()

    def _debug_tick(self, inputs: engine.Inputs, decision: engine.Decision) -> None:
        """One line per tick for the debug log: what was read, what was
        decided and why. Only numbers and flags, no entity names."""
        v = decision.values
        _LOGGER.debug(
            "%s: tick | target=%s reason=%s command=%s power=%s dry_run=%s | surplus mean=%s ex_venus=%s instant=%s corrected=%s"
            " | headroom=%s house_need=%s | venus soc=%s ac=%s pv=%s state=%s | first battery soc=%s power=%s"
            " | charge_cmd=%s discharge_target=%s min_discharge=%s night_load=%s | venus_first=%s parallel=%s block_charge=%s block_discharge=%s cross_trip=%s bad_data=%s",
            self.entry.title, decision.target_mode, decision.reason, decision.command, decision.power, self.settings.dry_run,
            inputs.surplus_mean, inputs.surplus_ex_venus_mean, inputs.surplus_instant, v.get("surplus_corr_w"),
            v.get("headroom_w"), v.get("house_need_w"), inputs.venus_soc, inputs.venus_ac, inputs.venus_pv, inputs.venus_state,
            inputs.primary_soc, inputs.primary_power, v.get("charge_command_w"), v.get("discharge_target_w"), self.discharge_min_w, self.learned_night_load_w,
            v.get("venus_first"), v.get("parallel_allowed"), v.get("block_charge"), v.get("block_discharge"), v.get("cross_trip"),
            decision.state.bad_data_count,
        )

    async def _target_tick(self, soc: float | None, now: datetime) -> None:
        """Manual discharge to the target SoC: wait, then stand by. The
        override stays on, otherwise the master would discharge on."""
        target = int(self.settings.target_soc)
        self.status.target_mode = "paused"
        self.status.decided_at = now
        if soc is None or soc > target:
            shown = "unknown" if soc is None else f"{soc:.1f} %"
            self.status.reason = "manual_discharge_target"
            self.status.text = f"Manual: discharging until the Venus is at {target} % (now {shown})."
            self._notify()
            return
        self.settings.discharge_target_active = False
        self.state.last_charge_power = self.state.last_charge_target = self.state.last_discharge_power = 0
        if self.settings.dry_run:
            await self._save()
            await self._log(f"-> DRY RUN TARGET SOC REACHED | soc={soc:.1f}% <= {target}% | would stand by")
        else:
            await self._write(MODE_STANDBY, 0)
            await self._save()
            await self._log(f"-> TARGET SOC REACHED: STANDBY | soc={soc:.1f}% <= {target}% | manual_override stays on")
        self.hass.bus.async_fire(EVENT_COMMAND, {"entry_id": self.entry.entry_id, "command": MODE_STANDBY, "power": 0, "reason": "target_soc_reached", "dry_run": self.settings.dry_run})
        self.status.reason = "target_soc_reached"
        self.status.text = f"Target SoC {target} % reached ({soc:.1f} %): standby. Manual override stays on; press Back to auto to hand back."
        self.status.last_command, self.status.last_command_power, self.status.last_command_time = MODE_STANDBY, 0, dt_util.utcnow()
        self._notify()

    async def _execute(self, command: str, power: int, reason: str, values: dict[str, Any]) -> None:
        """Write a command to the Venus: the state (helpers) is already
        updated by the engine; now the registers, power first, then mode."""
        self.status.last_command = command
        self.status.last_command_power = power
        self.status.last_command_time = dt_util.utcnow()
        self.quality.command(self.status.last_command_time, command)
        summary = " | ".join(f"{k}={v}" for k, v in values.items() if k in ("surplus_corr_w", "headroom_w", "house_need_w", "primary_discharge_w", "primary_charge_w", "parallel_allowed", "venus_first"))
        if self.settings.dry_run:
            self.status.dry_run_commands += 1
            await self._log(f"-> DRY RUN {command.upper()} {power}W | reason={reason} | {summary}")
            self.hass.bus.async_fire(EVENT_COMMAND, {"entry_id": self.entry.entry_id, "command": command, "power": power, "reason": reason, "dry_run": True})
            return
        await self._write(command, power)
        await self._log(f"-> {command.upper()} {power}W | reason={reason} | {summary}")
        self.hass.bus.async_fire(EVENT_COMMAND, {"entry_id": self.entry.entry_id, "command": command, "power": power, "reason": reason, "dry_run": False})

    async def _write(self, command: str, power: int) -> None:
        self._command = command
        self._standby_seen = False
        if command == MODE_CHARGE:
            await self._call("number", "set_value", {"entity_id": self._cfg(CONF_CHARGE_POWER), "value": power})
            await self._call("select", "select_option", {"entity_id": self._cfg(CONF_FORCE_MODE), "option": MODE_CHARGE})
        elif command == MODE_DISCHARGE:
            self._discharge_written = dt_util.utcnow()
            await self._call("number", "set_value", {"entity_id": self._cfg(CONF_DISCHARGE_POWER), "value": power})
            await self._call("select", "select_option", {"entity_id": self._cfg(CONF_FORCE_MODE), "option": MODE_DISCHARGE})
        else:
            await self._call("select", "select_option", {"entity_id": self._cfg(CONF_FORCE_MODE), "option": MODE_STANDBY})
            sel = self.hass.states.get(self._cfg(CONF_FORCE_MODE))
            self._standby_seen = self._standby_seen or (sel is not None and sel.state == MODE_STANDBY)

    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        try:
            async with asyncio.timeout(CALL_TIMEOUT_S):
                await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:  # noqa: BLE001 - a failed Modbus write must not stop the controller
            _LOGGER.warning("%s.%s on %s failed: %s", domain, service, data.get("entity_id"), str(err) or type(err).__name__)

    async def _log(self, message: str) -> None:
        _LOGGER.info("%s: %s", self.entry.title, message)
        await self._call("logbook", "log", {"name": LOGBOOK_NAME, "message": message})

    # ------------------------------------------------------------------ manual
    async def async_manual(self, action: str) -> None:
        """Buttons: charge / discharge / stop switch the override on and
        write the command; auto stops the Venus and hands back to the master.
        Every button ends a running discharge to the target SoC, except the
        one that starts it."""
        async with self._lock:
            if not self._stopped:
                await self._manual_locked(action)

    async def _manual_locked(self, action: str) -> None:
        p = self.params()
        to_target = action == "discharge_target"
        self.settings.discharge_target_active = to_target
        if action == "auto":
            self.state.last_charge_power = self.state.last_charge_target = self.state.last_discharge_power = 0
            await self._save()
            if not self.settings.dry_run:
                await self._write(MODE_STANDBY, 0)
            self.settings.manual_override = False
            await self._save()
            await self._log("-> AUTO MODE | manual_override=off")
            self._notify()
            await self._tick_locked()
            return
        self.settings.manual_override = True
        if action == "charge":
            power = p.ac_charge_limit_w
            self.state.last_charge_power, self.state.last_charge_target, self.state.last_discharge_power = power, power, 0
            cmd = MODE_CHARGE
        elif action in ("discharge", "discharge_target"):
            power = max(p.discharge_min_w, min(p.discharge_limit_w, int(p.discharge_cap_w // 100) * 100))
            if not to_target:
                power = min(600, power)
            self.state.last_discharge_power, self.state.last_charge_power, self.state.last_charge_target = power, 0, 0
            cmd = MODE_DISCHARGE
        else:
            power = 0
            self.state.last_charge_power = self.state.last_charge_target = self.state.last_discharge_power = 0
            cmd = MODE_STANDBY
        await self._save()
        target = int(self.settings.target_soc)
        note = f" | until soc <= {target}%" if to_target else ""
        if self.settings.dry_run:
            await self._log(f"-> DRY RUN MANUAL {cmd.upper()} {power}W | manual_override=on{note}")
        else:
            await self._write(cmd, power)
            await self._save()
            await self._log(f"-> MANUAL {cmd.upper()} {power}W | manual_override=on{note}")
        self.status.target_mode = "paused"
        if to_target:
            self.status.reason = "manual_discharge_target"
            self.status.text = f"Manual: discharge {power} W until the Venus is at {target} %. Override switched on."
        else:
            self.status.reason = f"manual_{cmd}"
            self.status.text = f"Manual: {cmd} {power} W. Override switched on."
        self.status.last_command, self.status.last_command_power, self.status.last_command_time = cmd, power, dt_util.utcnow()
        self._notify()

    async def async_discharge_to_target(self) -> None:
        """Button: discharge at the discharge cap until the Venus is at the
        target SoC, then stand by (see `_target_tick`)."""
        soc = self._num(CONF_VENUS_SOC)
        target = int(self.settings.target_soc)
        if soc is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="soc_unknown")
        if soc <= target:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="target_reached", translation_placeholders={"soc": f"{soc:.0f}", "target": str(target)})
        await self.async_manual("discharge_target")

    # ------------------------------------------------------------------ watchdog
    @callback
    def _rs485_changed(self, event: Event[EventStateChangedData]) -> None:
        """The control mode went off: dropped by the firmware while it was
        on, or found off when the Venus came back after a restart or a lost
        connection (the switch was unavailable or unknown before). Either way
        the watchdog looks at once instead of at its next five-minute run."""
        new = event.data.get("new_state")
        old = event.data.get("old_state")
        if new is not None and new.state == "off" and (old is None or old.state != "off"):
            self._watchdog_soon()

    @callback
    def _connection_changed(self, event: Event[EventStateChangedData]) -> None:
        """The Modbus connection is back: a Venus that restarted has lost
        its command, so the watchdog compares registers and command now."""
        new = event.data.get("new_state")
        old = event.data.get("old_state")
        if new is not None and new.state == "on" and old is not None and old.state != "on":
            self._watchdog_soon()

    @callback
    def _force_mode_changed(self, event: Event[EventStateChangedData]) -> None:
        """The standby has arrived. A force mode that changes after that was
        changed by somebody else, not lost on the way."""
        new = event.data.get("new_state")
        if new is not None and new.state == MODE_STANDBY:
            self._standby_seen = True

    @callback
    def _watchdog_soon(self) -> None:
        """Run the watchdog in 15 seconds, once: a Venus that comes back
        reports its connection and its control mode within moments of each
        other, and one restore is enough."""
        if self._watchdog_queued:
            return
        self._watchdog_queued = True

        async def _run() -> None:
            try:
                await self._watchdog(force=True, delay=15)
            finally:
                self._watchdog_queued = False

        self.hass.async_create_task(_run())

    async def _watchdog_tick(self, now: datetime) -> None:
        await self._watchdog(force=False)

    def _reg(self, key: str) -> float | None:
        return self._num(key)

    async def _watchdog(self, force: bool, delay: int = 0) -> None:
        if delay:
            await asyncio.sleep(delay)
        async with self._lock:
            if not self._stopped:
                await self._watchdog_locked(force)

    async def _watchdog_locked(self, force: bool) -> None:
        rs = self.hass.states.get(self._cfg(CONF_RS485))
        if rs is None or rs.state not in ("on", "off"):
            return  # Modbus connection down: a write would not arrive anyway
        if not force and self._last_master_run and (dt_util.utcnow() - self._last_master_run).total_seconds() < 10:
            return  # the master just wrote; helpers and registers may still differ
        expected = self.state.expected_mode()
        if self.settings.manual_override and self._command is None and expected == MODE_STANDBY:
            return  # the switch handed the Venus over: whatever it does was set by hand
        cap = max(self.discharge_min_w, min(self.params().discharge_limit_w, int(self.settings.discharge_cap_w // 100) * 100))
        last_charge = self.state.last_charge_power
        last_discharge = min(self.state.last_discharge_power, cap)
        rs485_lost = rs.state == "off"
        ch = self._reg(CONF_CHARGE_POWER)
        dc = self._reg(CONF_DISCHARGE_POWER)
        charge_mismatch = last_charge > 0 and ch is not None and int(ch) != last_charge
        discharge_mismatch = last_discharge > 0 and dc is not None and int(dc) != last_discharge
        sel = self.hass.states.get(self._cfg(CONF_FORCE_MODE))
        select_mismatch = expected in (MODE_CHARGE, MODE_DISCHARGE) and (sel is None or sel.state != expected)
        if self._command == MODE_STANDBY and expected == MODE_STANDBY and not self._standby_seen:
            # the standby was lost on the way: the Venus still runs on the old command
            select_mismatch = sel is not None and sel.state in (MODE_CHARGE, MODE_DISCHARGE)
        status_mismatch = False
        if expected in (MODE_CHARGE, MODE_DISCHARGE) and self.settings.manual_override:
            st = self.hass.states.get(self._cfg(CONF_VENUS_STATE))
            if st is not None and sel is not None and st.state not in ("unknown", "unavailable", "") and (dt_util.utcnow() - st.last_changed).total_seconds() > 60 and (dt_util.utcnow() - sel.last_changed).total_seconds() > 60:
                mode_now = engine.current_mode(st.state)
                status_mismatch = mode_now != ("charge" if expected == MODE_CHARGE else "discharge")
        if not (rs485_lost or charge_mismatch or discharge_mismatch or select_mismatch or status_mismatch):
            return
        if self.settings.dry_run:
            await self._log(f"-> DRY RUN WATCHDOG | rs485_lost={rs485_lost} charge_mismatch={charge_mismatch} discharge_mismatch={discharge_mismatch} mode_mismatch={select_mismatch or status_mismatch} | would restore {expected}")
            return
        if rs485_lost:
            await self._call("switch", "turn_on", {"entity_id": self._cfg(CONF_RS485)})
            await asyncio.sleep(5)
        if expected == MODE_CHARGE:
            await self._write(MODE_CHARGE, last_charge)
        elif expected == MODE_DISCHARGE:
            await self._write(MODE_DISCHARGE, last_discharge)
        else:
            await self._write(MODE_STANDBY, 0)
        self.status.watchdog_restores += 1
        await self._save()
        await self._log(f"-> RS485 WATCHDOG RESTORE | rs485_lost={rs485_lost} | charge_mismatch={charge_mismatch} | discharge_mismatch={discharge_mismatch} | mode_mismatch={select_mismatch or status_mismatch} | restored={expected} {last_charge if expected == MODE_CHARGE else last_discharge}W | count={self.status.watchdog_restores}")
        self._notify()

    # ------------------------------------------------------------------ cap guard
    # ------------------------------------------------------------------ early cut
    def _early_cut_power(self) -> int | None:
        """The power to go down to now, or None: only while the Venus runs on
        a discharge command of this controller that has had time to arrive."""
        if self._stopped or self._command != MODE_DISCHARGE or self.settings.manual_override or self.settings.dry_run or self._surplus_silent:
            return None
        if self._discharge_written is not None and dt_util.utcnow() - self._discharge_written < EARLY_CUT_SETTLE:
            return None
        if not self.venus_connected:
            return None
        return engine.early_cut(self._surplus_now(), self._num(CONF_VENUS_AC, CONF_VENUS_AC_INVERT), self.state.last_discharge_power, self.params())

    @callback
    def _surplus_changed(self, event: Event[EventStateChangedData]) -> None:
        """The meter has a new value. A Venus that delivers clearly more than
        the house needs is taken back now, not at the next tick."""
        if self._early_cut_queued or self._early_cut_power() is None:
            return
        self._early_cut_queued = True
        self.hass.async_create_task(self._early_cut())

    async def _early_cut(self) -> None:
        try:
            async with self._lock:
                power = self._early_cut_power()  # the tick may have decided in the meantime
                if power is None:
                    return
                before = self.state.last_discharge_power
                self.state = engine.note_swing(self.state)
                self.state.last_discharge_power = power
                self._discharge_written = dt_util.utcnow()
                self.status.last_command, self.status.last_command_power, self.status.last_command_time = MODE_DISCHARGE, power, self._discharge_written
                await self._call("number", "set_value", {"entity_id": self._cfg(CONF_DISCHARGE_POWER), "value": power})
                await self._log(f"-> DISCHARGE {power}W | reason=early_cut | was {before}W, the house needs less")
                self.hass.bus.async_fire(EVENT_COMMAND, {"entry_id": self.entry.entry_id, "command": MODE_DISCHARGE, "power": power, "reason": "early_cut", "dry_run": False})
                await self._save()
                self._notify()
        finally:
            self._early_cut_queued = False

    @callback
    def _discharge_register_changed(self, event: Event[EventStateChangedData]) -> None:
        self.hass.async_create_task(self._cap_guard())

    async def _cap_guard_tick(self, now: datetime) -> None:
        await self._cap_guard()

    async def _cap_guard(self) -> None:
        async with self._lock:
            if not self._stopped:
                await self._cap_guard_locked()

    async def _cap_guard_locked(self) -> None:
        cap = max(self.discharge_min_w, min(self.params().discharge_limit_w, int(self.settings.discharge_cap_w // 100) * 100))
        reg = self._reg(CONF_DISCHARGE_POWER)
        helper = self.state.last_discharge_power
        if reg is None or (reg <= cap and helper <= cap):
            return
        if helper > cap:
            self.state.last_discharge_power = cap
            await self._save()
        if reg > cap:
            if self.settings.dry_run:
                await self._log(f"-> DRY RUN DISCHARGE CAP | register={reg:.0f}W > cap {cap}W")
                return
            await self._call("number", "set_value", {"entity_id": self._cfg(CONF_DISCHARGE_POWER), "value": cap})
        self.status.cap_enforced += 1
        await self._log(f"-> DISCHARGE CAP enforced | register={reg:.0f}W | helper={helper}W -> {cap}W")
        self._notify()

    # ------------------------------------------------------------------ self-heal
    async def _self_heal_tick(self, now: datetime) -> None:
        ent = self._cfg(CONF_CONNECTION)
        st = self.hass.states.get(ent)
        if st is not None and st.state == "on":
            self._connection_lost_since = None
            return
        since = st.last_changed if st is not None else None
        if since is None or (dt_util.utcnow() - since) < SELF_HEAL_AFTER:
            return
        if self.settings.dry_run:
            await self._log("-> DRY RUN MODBUS SELF-HEAL | would reload the Modbus integration")
            return
        self.status.self_heals += 1
        await self._log(f"-> MODBUS SELF-HEAL: reloading the Modbus integration | connection={st.state if st else 'missing'}")
        try:
            await self.hass.config_entries.async_reload(self._cfg(CONF_MODBUS_ENTRY))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Reload of the Modbus config entry failed: %s", err)
        self._notify()
