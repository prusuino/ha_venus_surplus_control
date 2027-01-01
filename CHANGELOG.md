# Changelog

## 1.9.0 — 2027-01-01

- **New: the discharge power is taken back at once when a load switches off.** Until now the Venus went on delivering until the next decision, up to half a minute at the default interval, and that power went to the grid. The controller now watches the surplus sensor between the decisions: the moment the Venus delivers at least 300 W more than the house needs, the discharge power goes down to the demand (never below the minimum command; whether to stop is still decided at the next tick). Only a Venus that has arrived at its command is judged, and not within 10 seconds of a command, so that a reading on its way does not cause a cut. Going up stays with the decisions, as before. In the logbook and in the event `venus_surplus_command` the reason reads `early_cut`. Such a cut counts for *Detect switching loads* as well.

## 1.8.0 — 2027-01-01

- **New: a load that switches on and off no longer makes the Venus export.** An oven or a hob that holds its temperature draws 2 kW for a few seconds, twice a minute. The Venus followed each burst, but its power arrived when the element was off again and went to the grid; on *Fast* with a short decision interval that added up to kilowatt-hours in an evening. The controller now recognises this (the Venus delivers at least 300 W more than the house needs, twice within 5 minutes) and discharges only for the steady part of the demand until the house has been steady for 5 minutes. The *Last decision* says so, with the new attributes `switching_load` and `switching_load_swings`. Nothing changes for loads that stay on, for charging, or on the reaction *Base load*.
- **New switch *Detect switching loads*** (under Configuration, on by default) to switch this off if the Venus should follow every jump of the demand. Reported by VIMVa ([#9](https://github.com/prusuino/ha_venus_surplus_control/issues/9)).

## 1.7.3 — 2026-12-27

- **Quality scale: Platinum.** The whole code is typed and checked by mypy in strict mode on every push (the last open rule, `strict-typing`). Nothing changes in what the integration does: control logic, entities, ids and settings are as before.

## 1.7.2 — 2026-12-22

- **Fixed: *Manual stop* pressed while the controller was just sending a command could leave the Venus charging or discharging with nobody in control.** Commands are now sent strictly one after the other, and a standby that does not arrive is sent again.
- **Fixed: with *Manual override* switched on, the watchdog put the previous charge or discharge command back after a few minutes.** The switch now really hands the Venus over; commands from the manual buttons are still restored.
- **Fixed: switching on *Dry run*, or disabling or removing the integration, left the last command running.** The Venus is now put into standby if it runs on a command of the controller. A reload or a restart of Home Assistant does not interrupt it.
- A command that gets no answer is given up after 30 seconds instead of holding up everything after it.

## 1.7.1 — 2026-12-15

- **README rewritten.** Short highlights at the top, the features as chapters of their own before the installation, then automations and troubleshooting. All links are full links, so they also work where the README is shown outside GitHub.
- Nothing changes in how the integration works.

## 1.7.0 — 2026-12-12

- **New switch *Charge only*.** While it is on, the Venus never discharges: a running discharge stops at the next decision and no load starts one. Charging is decided exactly as before. Off by default, and it stays on until you switch it off, so it suits an automation or a few hours by hand, for example while a machine with a restless consumption is running. The reaction *Base load* does a similar thing by itself. Idea from @VIMVa (#4).
- **Fixed: on *Base load* the Venus stopped for 5 minutes again and again although the house kept drawing the same power.** One single low reading was enough: the meter and the Venus are read a moment apart, so a step of the Venus can show a house that needs nearly nothing for one tick, and that reading held the discharge back until it had left the 5-minute window. The lowest tenth of the readings in the window (at least one) is now left out; a demand that really stays low for longer still counts. Reported by @VIMVa (#4).
- **New reason *Charge only (switch)*** (state `charge_only`), shown whenever the Venus would discharge without the switch, and a new attribute `charge_only` on the *Last decision* sensor.

## 1.6.0 — 2026-12-12

- **New choice *Base load* for *Reaction*.** The Venus discharges only for the steady part of the demand: what the house has needed all through the last 5 minutes. A load that switches on and off is not followed and gets no quick start, one that stays on is taken up after 5 minutes. Coming down is immediate as before, and charging works as on *Calm*. Meant for the dark weeks, in which following every jump of the meter gains nothing and only makes the batteries switch back and forth. *Calm*, *Normal* and *Fast* are unchanged, and nothing changes unless you select the new choice. Idea from a discussion with @VIMVa (#4).
- **Two new attributes on the *Last decision* sensor:** `steady_need_w` (the demand the discharge is decided on) and `base_load_only`.

## 1.5.0 — 2026-12-04

- **The Venus' own lower limit is learned and named.** A Venus stops discharging at a level of its own, which depends on the model and its settings (often around 14–15 %). Until now the integration found that level anew after every charge: at 15 % it asked for a discharge, nothing came out, and after four ticks the command was taken back. The level is now remembered. A discharge starts only two points above it (never below the fixed 15 %), so a Venus that has charged to just above its limit is left alone. Every discharge measures the level again: it follows down when the Venus still delivers below it and is set anew where the Venus stops, so a changed setting on the device is picked up without any input. The fixed values (stop at 12 %, resume at 15 %) stay as they are for a Venus whose limit lies below them.
- **New reason *Venus at its own lower limit*.** It is shown when the Venus itself is what keeps it from discharging. *Venus SoC too low* now only stands for the integration's own values. Before, both cases read *Venus SoC too low*, which looked like a fault of the control when the SoC was above 15 % (#7, thanks @VIMVa). The state behind it is `venus_at_floor`; an automation that tests the reason for `venus_soc_protect` may want to test for both.
- **Two new attributes on the *Status text* sensor:** `venus_floor_soc` (the learned limit, empty until one has been found) and `discharge_resume_soc` (the SoC from which a discharge starts again).

## 1.4.0 — 2026-12-01

- **Quality scale: Gold.** The integration now meets the Gold rules of the Home Assistant integration quality scale (before: Silver). The last open rules were the icons, which now all come from `icons.json` instead of the code (the same icons as before), and entities that few people need being disabled by default. Nothing changes in how the controller decides or in what it sends to the Venus.
- **Two diagnostic sensors start disabled on a new installation:** *Watchdog restores* (every restore is also a logbook line, and the total is in the diagnostics download) and *Learned night load* (for information only, no decision depends on it). Enable them on the device page if you want them. **Existing installations keep them enabled**; entity ids, unique ids, names, values and history are unchanged. Everything you need to operate and to watch the control is enabled as before, *Dry-run commands* and *Control quality* included.

## 1.3.3 — 2026-11-30

- **The card updates itself.** The card file is now served so that the browser asks Home Assistant on every page load whether it has changed, and gets a short "not modified" until an update of the integration brings a new one. Before, the browser decided by itself how long to keep the file and could show an old card for hours or days after an update. The resource URL needs no `?v=…`; existing resource entries keep working.

## 1.3.2 — 2026-11-27

- **A Venus at its own floor no longer raises "Venus is not responding".** The discharge may start again from 15 %, but a Venus can stand by at exactly that level (a Venus A did). The discharge command was then written on every tick, nothing came out, and after ten minutes the repair issue appeared. Now a discharge command that brings nothing for four ticks at a low SoC (25 % or less) is taken back, the reason reads "Venus SoC too low", and the discharge comes again once the SoC has risen by two points. A Venus that stays silent at a higher SoC is still reported.

## 1.3.1 — 2026-11-25

- **Standby is not repeated to a Venus that is already idle.** While readings were incomplete, the controller sent standby on every tick, several thousand times a day in a longer outage. It now sends it once, and again only while the Venus still charges or discharges or its state is unknown.

## 1.3.0 — 2026-11-21

- **The Venus takes over from a charging first battery step by step.** When the Venus was allowed to charge while the first battery was still charging itself – with *Venus charges from first battery SoC* set low, for example – it asked for the whole surplus at once. That surplus was what the first battery was taking, and a battery that follows the meter needs a few seconds to give way: for a moment it discharged into the Venus, the charge stopped, the surplus was back and it started again, several times in a row. The Venus now starts with what the first battery leaves, at least 200 W, and adds 200 W per tick while the first battery is still charging. A first battery that takes nothing, or is at its charge limit, changes nothing: the Venus gets its power in one step as before. The decision attributes show it as `charge_soft_start`. Thanks to @VIMVa for the screenshots (#4).
- **The reason *Surplus, first battery full* is now *Surplus, first battery at the set SoC*.** The reason appears once the first battery has reached *Venus charges from first battery SoC*. With that setting at its default of 85 % "full" was close enough; with a low value the sensor said "full" about a battery at 5 %. Only the text changes, in all six languages; the state behind it (`charge_ok`) is the same, so automations keep working.
- **Quality scale: Silver.** The tests now cover more than 95 % of the code (watchdog, discharge cap guard, Modbus self-heal, diagnostics), and the test workflow fails below that; every platform declares its parallel updates. Nothing changes in how the controller decides.

## 1.2.1 — 2026-11-19

- The Home Assistant Marketplace lists the integration under *Energy → Solar & batteries*. Nothing changes in how the integration works.

## 1.2.0 — 2026-11-19

- **The export guard of a Venus that is the only source is a setting.** New number *Export guard (Venus alone)*, 0–50 W, default 10 W: how far the Venus stays below the house demand when no first battery covers the rest. Until now the guard was 3 % of the demand (5 to 15 W), which with the 10 W steps came to the same at night loads; a house that draws 900 W now gets 890 W instead of 880 W. Set it to 0 for the least import, higher if nothing may be exported. Suggested by @VIMVa (#4).

## 1.1.0 — 2026-11-19

Faster on large loads, calm on small ones as before. Thanks to @VIMVa for the observations (#4).

- **A large load starts the discharge within two ticks.** The discharge waited for the surplus mean to fall below 100 W, and next to a first battery that delivers nothing (full, empty reserve, not allowed to cover peaks) for another six ticks. With a washing machine heating up that was one to two minutes of import. Now: when the house needs 400 W or more and that much comes from the grid for two ticks in a row, the Venus starts at once, whatever the mean still says. While the house needs that much, the mean does not stop it either. Smaller loads take the calm way as before, so a ping-pong of a few hundred watts is still smoothed out.
- **A charging Venus no longer charges from the grid when a load switches on.** The charge command follows the mean; when a load switched on, the Venus kept charging on the old mean for up to a minute. A first battery that covered the load already lowered the command (0.9.10). Now grid import does the same: more than 100 W of import while charging takes that import plus 50 W off the command in the same tick (and stops the charge at once when nothing is left); the command comes back by up to 100 W per tick. A charge does not start on the mean alone either while the grid delivers at that moment.
- **The waits before a discharge are times, not ticks.** *First battery has been delivering 150 W* and *first battery delivers nothing although the house imports* waited six ticks: 90 seconds with a tick of 15 s, three minutes with the default of 30 s. Both are now 90 seconds on every tick length (never less than two ticks).
- **Less import when the Venus is the only source.** At night with an empty first battery the Venus stayed 10–30 W below the demand and left out rises of less than 20 W, which added up to 30–40 W of steady import. The export guard is now 3 % of the demand (5 to 15 W) and rises from 10 W are followed. Expect about half the import, and a few watts of export for a tick when a load switches off.
- The attributes of the status sensor show `grid_import_w` and `fast_start`.

## 1.0.1 — 2026-11-16

- **The integration is now called *Marstek Venus Surplus Control*.** "Venus" alone is also the name of other products in the Home Assistant world; the full name says which battery this is for. Only the displayed name changes: the domain `venus_surplus`, the entities, the card and the repository stay as they are, so nothing has to be set up again.

## 1.0.0 — 2026-11-16

The first stable release. The controller runs on two systems of different build, one with a large inverter-coupled battery and a Venus A with its own panels, one with a grid meter and two plug-in batteries as the first battery; the 0.9 releases were shaped by what those two showed.

- **The reason names a low Venus SoC at the bottom end as well.** A discharge stops at 12 % and starts again from 15 %. In between, and when the Venus went to standby by itself at its own floor (14 % on a Venus A), the reason read *No condition met* although the house drew power and only the empty Venus kept it from discharging. It now reads *Venus SoC too low* when the SoC is the only thing in the way. The decisions are unchanged.
- **README:** the highlight on parallel charging names all three ways to "Venus first", including the threshold on today's forecast that you set.

## 0.9.12 — 2026-11-16

- **Removing an entry removes its stored state.** The file under `.storage` with the controller state and the values set on the device page stayed behind when an entry was deleted. It is now removed with the entry.
- **Changing the Force Mode entity under Configure moves the entry's key with it.** One entry per Venus is checked by that entity; after a change the check still looked at the old one. Picking an entity that another entry already runs is refused.
- **One reload instead of two** when Configure removes an optional entity that was set up in the first place: data and options are now written in one step.
- **SECURITY.md** describes what the integration reads, changes and stores.

## 0.9.11 — 2026-11-16

- **The projection for "Venus first" now checks the forecast.** The projection extends the surplus of this moment to sunset: if the first battery would be full long before then, the Venus may charge in parallel. In autumn and winter the surplus does not last that long. Seen on a real system at noon in November: 2.7 kW of surplus, 8.4 kWh missing in the first battery, 5.6 kWh of forecast left for the day. The projection said "full in three hours", the Venus charged in parallel until sunset and took 1 kW away from a first battery that could not be filled anyway. With a forecast set up, the projection now only starts when the remaining forecast, less what the house needs until sunset, covers what the first battery misses with 10 % margin, and it lets go again when the forecast falls below that. Without a forecast it works as before.

## 0.9.10 — 2026-11-16

- **Charging no longer stops for a tick when the surplus falls.** The charge command follows the averaged surplus. When clouds took the surplus down, the Venus kept charging on the old average for a moment, the first battery started to discharge into it, the guard against that stopped the Venus, and a tick later it started again at the old power: on, off, on. The command is now lowered by what the first battery discharges plus 50 W and comes back in steps once it no longer does. Seen on a real system: 1000 W commanded, the first battery discharged 221 W, the Venus now carries on at 600 W instead of stopping. The guards are unchanged for the rest: more than 350 W, or more than 200 W over two ticks, still stops the charge, and starting is as strict as before.
- **Reason corrected.** *Surplus, first battery charges first* (new in 0.9.8) also showed while the first battery was discharging. It now only shows when the first battery is not discharging.

## 0.9.9 — 2026-11-16

- **A first battery at its charge limit leaves the rest to the Venus.** A first battery can only take so much: its rated power, or less with cold or nearly full cells. Surplus above that was exported on an ordinary day, because the Venus waited for the first battery to reach its level. The controller now recognises the limit by itself, without a setting: the first battery charges at a steady power for six ticks while at least 400 W more surplus stands than it takes. The Venus then charges with that rest only (reason *Surplus, first battery at its charge limit*). As soon as the first battery takes clearly more or less than before, it is not at a limit any more and goes first again. Worked out and covered by tests, not yet seen on a real system with a small first battery.

## 0.9.8 — 2026-11-16

- **New reason *Surplus, first battery charges first*.** While there was surplus and the Venus waited for the first battery to fill, the reason read *No condition met*, or *Venus SoC too low* when the Venus was empty as well. The second one applies to discharging and pointed the wrong way. Both cases now say that the first battery has its turn. The decisions themselves are unchanged. Thanks to @VIMVa for the report (#5).

## 0.9.7 — 2026-11-15

- **The discharge power climbs much faster.** A running discharge followed a rising demand by 50, 100 or 200 W per tick; from 300 to 1200 W took four and a half minutes on *Normal*, and for that long the first battery carried the load the Venus was meant to take off it. The steps are now 100 W on *Calm*, 300 W on *Normal*, and *Fast* goes straight to the demand. Coming down is immediate as before, so the Venus delivers too much for one tick at most.
- **Handing back from manual starts at the demand.** After *Back to auto* while the Venus was still discharging, the controller began at the minimum and climbed from there. It now starts at the power the house needs, as it does from standby.
- **A Venus A delivers 1200 W, not 1000 W.** The setup text named 1000 W as what a Venus A can deliver. The manufacturer gives 1200 W, and a real Venus A delivered 1185 W at a 1200 W command (and 1382 W at 1500 W). The text and the README are corrected; the default of 1000 W stays, raise *Maximum discharge command* if you want the full power.

## 0.9.6 — 2026-11-15

- **New setting *Parallel charging on forecast from surplus of*.** The rule that lets the Venus charge in parallel when the remaining forecast covers both batteries and the house asked for a fixed 2500 W of surplus. That is now a number on the device page (500–5000 W, default 2500 W as before), so that a smaller PV system can use the rule as well.

## 0.9.5 — 2026-11-15

- **A grid meter as surplus sensor now shows the controller the whole picture.** A meter shows what is left after the first battery: while that one covers the house the meter stands at zero, so the controller saw no demand and the Venus waited until the first battery was empty – the rule of 0.9.4 could not help there. With a first battery set up, the controller now takes its flow out of the meter value, as it already does for the Venus. The Venus joins in while the first battery delivers, and the charge rules see the full surplus and wait for the first battery by the settings made for that (*Venus charges from first battery SoC*, parallel charging) instead of by what happens to be left at the meter. Setups with a surplus sensor of PV minus consumption are not affected. Reported by @VIMVa (#4).
- **A full Venus really gets the standby command.** At 100 % a Venus A stops by itself and reports standby. The controller then saw nothing to stop and sent nothing: the charge mode and the power stayed in the registers of the Venus, which could start again by itself, and *Control quality* went to *Venus does not respond* with a repair notice after ten minutes. The standby command is now sent whenever a command is still standing. Found on a real Venus A charged to 100 %.

## 0.9.4 — 2026-11-15

- **The Venus helps with a small load too.** It started discharging only once the first battery delivered 500 W or more. A house with a base load of 200–300 W never got there: the first battery carried the night alone and ran empty, while the Venus stood by fully charged and took over only afterwards, alone and without the first battery to cover what it leaves. Now the Venus also starts when the first battery has been delivering 150 W or more for six ticks. It takes most of the load, the first battery lasts longer and keeps regulating the meter. At 500 W and more it starts at once, as before. Suggested by the report of @VIMVa (#4).

## 0.9.3 — 2026-11-15

- **A Venus that is the only source follows the house demand closely.** The discharge power stayed a step below the demand: 50 W steps, a reserve and an export guard. Next to a first battery that is right, because the first battery follows the meter and covers the rest. With the first battery empty or at rest, or without one, nobody covers the rest: a house drawing 210 W got 150 W and imported 60 W, all night. In that case the Venus now moves in 10 W steps with an export guard of 5 % (10–30 W) and no reserve: 190 W for a house drawing 210 W, 870 W for one drawing 900 W. Next to a first battery that delivers, nothing changes. Tested on a real Venus A, which takes commands between the 50 W steps. Reported by @VIMVa (#4).

## 0.9.2 — 2026-11-15

- **A control mode that is already off at the start is restored at once.** The watchdog acted the moment the RS485 control mode went off, but not when it was off before the integration started (switched off in the app, or the Venus restarted in the meantime): the commands then went nowhere until the next five-minute run. The start now looks at the control mode and restores it within seconds.
- README: a Venus A takes about 1000 W from the grid whatever the charge command says, also in the manual mode of the Marstek app. The measured values and the right setting for *Maximum AC charge command* are described.

## 0.9.1 — 2026-11-15

- **The discharge power climbs faster.** When the house suddenly needed more, the power went up by 50 W per tick: from 400 to 1000 W took six minutes, longer than a kettle runs. How far it may rise per tick now follows *Reaction*: 50 W on *Calm* (as before), 100 W on *Normal*, 200 W on *Fast*. The power still sits on 50 W steps, and coming down is immediate as before. Measured on a real Venus A.

## 0.9.0 — 2026-11-15

- **A silent surplus sensor is no longer believed.** A sensor that kept its last value without reporting (a meter or an integration that hangs) was read as if the value were current: frozen at a large surplus the Venus would have charged on from the grid, frozen at a large demand it would have exported. A surplus sensor that is silent for far longer than it has ever been now counts as missing: no commands, standby after two ticks, and a repair notice that names the sensor and ends with its next report. The limit is learned per sensor from the gaps between its reports (three times the longest gap of the last seven days, at least 10 minutes), so that a sensor that only reports when its value changes is not taken for a dead one. Nothing is judged in the first 24 hours.
- **Values kept over a lost Modbus connection are no longer believed.** While the connection to the Venus is down (a restart of the Venus, for example), the Modbus integration keeps showing the last value of every sensor. The controller went on deciding with them: it saw a Venus charging at the power of minutes ago. With a connection sensor set up, a lost connection now counts as missing readings: no decision, standby after two ticks, and a fresh decision once the connection is back. Found on a real Venus A.
- **The watchdog acts as soon as the Venus is back.** After a restart of the Venus the RS485 control mode is off and the command is gone. The watchdog restored both at its next five-minute run, which left the Venus standing by for up to five minutes. It now also runs 15 seconds after the Modbus connection returns and when the control mode switch comes back in the off position.
- **New diagnostic sensor *Control quality*.** *Stable*, *Changing mode often*, *Venus does less than commanded*, *Venus does not respond*, *Collecting data* or *Paused*, with the mode changes of the last 30 minutes and the share of the command the Venus follows as attributes. While charging it names the reason for a Venus that takes less than commanded, where it is known: *Cells cold* (below 20 °C), *Cells warm* (from 40 °C) or *Nearly full* (from 90 %); in each the battery management of the Venus cuts the charge current. The cell temperatures are read from the Marstek Venus Modbus integration without any setup (enable its two cell temperature sensors). It changes no decision; it answers the first questions of a bug report. Also in the diagnostics download.
- **Repair notice when the Venus ignores its command.** A charge or discharge command that has stood for 10 minutes without any answer is named under Settings → Repairs. Not in dry run.
- **The limits stop at what the number entities take.** A charge or discharge limit above the maximum of the number entity behind it led to commands Home Assistant refused; they never reached the Venus, and only a warning in the log said so. The limits now stop at that maximum.

## 0.8.10 — 2026-11-14

- **The AC limits stop at 3600 W.** *Maximum AC charge command* and *Maximum discharge command* accepted up to 5000 W in the setup form, more than any Venus takes or delivers over AC. Both now end at 3600 W, the rating of the largest model; an entry that holds a higher value is treated as 3600 W. The defaults stay at 1200 W and 1000 W.

## 0.8.9 — 2026-11-14

- **Fixed: a full Venus was still told to charge.** At 100 % the controller kept the charge command and showed *Surplus, first battery full* with a setpoint, although the Venus took nothing. A Venus that stands at 100 % and takes nothing for four ticks now goes to standby with the new reason *Venus is full*; charging comes back once it is below 98 %. A Venus that still takes power at a displayed 100 % keeps its command until it stops. Reported by @VIMVa (#3).

## 0.8.8 — 2026-11-13

- **Fixed: a house with a small night load was served badly.** With a demand of 180–250 W the Venus either did not start discharging at all, or, since 0.8.5, delivered only 100 W and left more than half of the house to the grid: the fixed reserve of 120 W and the 100 W steps were made for larger loads. Discharging now moves in 50 W steps, the reserve is 20 % of the demand (40 to 120 W), the export guard 10 % (30 to 60 W), and the minimum is 100 W for every house. A house drawing 220 W now gets 150 W from the Venus. Above 600 W of demand the reserve and the guard are as before; only the steps are finer. Reported by @VIMVa (#2).
- **Fixed: a paused first battery kept the Venus from discharging.** The Venus waited for the first battery to deliver or to be empty. One that is paused or in standby does neither, so the Venus stood by all night with a charged battery. If the first battery delivers nothing although the house has been importing for six ticks, the Venus now takes over (new reason *House demand, first battery delivers nothing*). Reported by @VIMVa (#2).
- **The learned night load no longer sets the minimum discharge power.** The rule from 0.8.5 (100 W below 300 W of night load, 200 W otherwise) made a small house worse off, not better, and did nothing in the first night. The sensor *Learned night load* stays as a diagnostic value.
- A feed-in limit is now kept in 50 W steps as well (a Venus delivering 150 W of own PV on top of a 600 W command is set to 450 W instead of 400 W).

## 0.8.7 — 2026-11-13

- **Dutch and Spanish.** The setup forms, the entity names, the reasons, the repair notices and the card are now also available in Dutch and Spanish, next to English, German, French and Italian.

## 0.8.6 — 2026-11-13

- **French and Italian.** The setup forms, the entity names, the reasons and the repair notices are now translated into French and Italian, next to English and German. The card already was.

## 0.8.5 — 2026-11-13

- **Calmer discharging with a small base load.** Discharging starts at about 300 W of house demand and used to stop again below 260 W. In a house whose base load sits around that, every fridge cycle switched the Venus on and off. A discharge running at the minimum of 200 W now keeps going until the house needs less than 160 W; in that band up to 40 W are exported. Starting, the steps above 200 W and the export guard for them are unchanged.
- **The controller learns your night load.** While the sun is down the surplus sensor shows nothing but the house; the controller takes what the house typically draws from the last seven nights (new diagnostic sensor *Learned night load*). A house below 300 W gets a minimum discharge power of 100 W instead of 200 W, so that the Venus serves it at night instead of standing by with a charged battery. Above 300 W, and until the first full night, nothing changes.
- **Minimum discharge power can be set by hand.** New number under *Configuration* on the device page: 0 = automatic as above (default), or 100–500 W.

## 0.8.4 — 2026-11-13

- **A debug log worth downloading.** With *Enable debug logging* on the integration's page switched on, the controller writes one line per tick: what it read, what it decided and why. Switch it off again and Home Assistant offers the log as a download. Numbers and flags only, no entity names; nothing is written while debug logging is off.

## 0.8.3 — 2026-11-13

- **The setup finds your Venus.** The entities of the Marstek Venus Modbus integration (Force Mode, the two power numbers, RS485 switch, SoC, AC power, inverter state, MPPT inputs, capacity, connection sensor and the Modbus entry) are filled in when you add the integration, whatever they are called in your language. They are suggestions: change or remove any of them before you save. With more than one Venus, the first one without a controller is suggested. Existing entries are not touched.

## 0.8.2 — 2026-11-13

- **A first battery that is switched off no longer stops the Venus.** New option under Configure, *Carry on without the first battery when its readings are missing* (off by default): after 5 minutes without power or SoC readings of the first battery, the controller runs the Venus alone and says so in a repair notice; when the readings return, the first battery counts again. Without the option nothing changes: the controller waits in standby.

## 0.8.1 — 2026-11-13

- **Card: MPPT inputs stay once they have delivered.** An input that has delivered power once keeps its bar on the card and reads 0 W in the night, instead of disappearing until the next morning. Inputs with nothing connected stay hidden. The controller remembers which inputs have delivered, across restarts.

## 0.8.0 — 2026-11-13

- **A dashboard card.** The integration ships the card *Venus Surplus* (`custom:venus-surplus-card`): state of charge as a gauge, charge and discharge power, energy in the battery, what the controller is doing and why with the commanded power, and a chart of the last hours. A first battery stands next to the Venus with its own SoC and power, and the Venus' own PV appears by itself, one bar per MPPT input, as soon as an input delivers. It is pointed at the *Target mode* sensor, whose attributes now name the Venus entities of the setup. Registering the card as a dashboard resource is a one-time step, see the README.
- **README: running the Venus without a first battery.** A new section under Setup says which fields to leave empty, how the Venus then charges and discharges, and which settings have no effect.

## 0.7.0 — 2026-11-13

- **Three more values are adjustable.** *Charge from surplus of* (headroom from which charging starts, default 400 W as before), *Reaction* (calm, normal or fast: the surplus is averaged over 5, 3 or 1 minute; normal is the 3 minutes used so far) and *Venus charges from first battery SoC* (default 85 % as before; 0 = the Venus never waits for the first battery). Without a change the behaviour stays the same. Asked for by @VIMVa (#2).
- **A tidier device page.** The values you set once are now under *Configuration*; *Controls* keeps the buttons, the two switches, *Maximum discharge power* and *Manual discharge target SoC*.
- **Names that say what happens.** *Discharge cap* is *Maximum discharge power*, *Charge reserve* is *Charging buffer*, *Venus first from forecast* is *Charge in parallel from daily forecast*, *Target SoC* is *Manual discharge target SoC* and its button *Manual discharge to target SoC* (the pair is for discharging by hand, the automatic control does not use it), the surplus sensors are *Surplus (mean)*. *House base load* is entered in W instead of kW (the stored value carries over). Existing entries keep their entity IDs.
- **More help.** More fields under Configure explain themselves. The README has two new sections: "Which setting does what" as a quick table, and "Settings in detail", which describes every setting on the device page and under Configure: what it does, why it is there, an example and when to change it.

## 0.6.1 — 2026-11-13

- **Fixed: an empty Venus did not charge.** At 12 % or below the SoC protection stopped everything, charging included, and the reason read "Venus SoC too low". A Venus with its own PV got out of this by itself in the morning; one without stayed empty. The protection now only blocks discharging. Reported by @VIMVa (#2).
- **A first battery that takes nothing leaves the surplus to the Venus.** If the first battery neither charges nor discharges for six ticks (three minutes at the default interval) although there is at least 400 W of headroom, for example because it is in standby or limited, the Venus charges from that surplus whatever the first battery's SoC. As soon as the first battery charges or discharges again, the usual rules apply. New reason `charge_primary_idle`.

## 0.6.0 — 2026-11-13

- **Feed-in limit at the plug.** New setting under Configure: *None*, *600 W* (common limit in Switzerland), *800 W* (Germany, Austria) or your own value. The discharge command, the discharge cap and the manual buttons stay below it; a discharge cap set higher is lowered at the next start. The command is what the Venus delivers at the plug; its own PV goes into the battery, not on top. As a safeguard, AC measured above the command while discharging is taken off the command, but never below 200 W and never into standby; `feed_in_exceeded` in the diagnostics shows when the AC delivery is still above the limit. Charging is not limited. Without a choice nothing changes.

## 0.5.0 — 2026-11-12

- **The first battery's "empty" can follow its reserve.** New optional input *First battery: reserve* under Configure (a sensor, a number or a number helper). With it, the Venus takes over from the first battery at the reserve plus 3 points instead of the fixed 12 % (never below 12 %), so it keeps working when you raise the reserve on your inverter, for example in winter. While the reading is unavailable the last value is kept. Without the input nothing changes.
- **Discharge to a target SoC.** The new button `button.<name>_discharge_to_target_soc` discharges the Venus at the discharge cap until it is at `number.<name>_target_soc` (12–100 %, default 50), then puts it into standby and leaves the manual override on. `binary_sensor.<name>_discharging_to_target_soc` shows the run; the event `venus_surplus_command` fires with the reason `target_soc_reached` at the end.
- Setups without a first battery work as before: the reserve input is not needed there, and the target discharge is only a button.

## 0.4.0 — 2026-11-12

- **Fixed: the charge power stayed low after a load peak.** On a Venus without MPPT sensors the charge power could go down but never up again while charging: after a washing machine or kettle had pushed it down, it stayed there until charging stopped and started anew. It now follows the surplus up again. With MPPT sensors a zero reading holds the power back for four ticks only; a reading that stays low is believed. Reported by @VIMVa (#1).
- **Charge reserve is adjustable.** The new number `number.<name>_charge_reserve` (0–500 W, default 200 W as before) sets how much surplus the Venus leaves alone while charging. Lower it to use more of a small surplus.
- **Steps up sooner.** The charge power goes one 100 W step up once the headroom is 150 W above the current target (250 W before), so less surplus stays unused after a dip.

## 0.3.0 — 2026-11-09

- **Version on the service card.** The integration's version now appears on its service card under Settings → Devices & services, where the entities are listed.
- **Repair notice.** Readings that stay incomplete for about five minutes raise a notice under Settings → Repairs naming the missing or unavailable entities; it withdraws itself. No change to entities or configuration.

## 0.2.0 — 2026-11-09

- **Quality scale Bronze.** The integration keeps its controller in the config entry's runtime data, the README gained removal instructions and a quality-scale section, and the manifest declares the **bronze** tier. A test suite (decision engine: readiness, charge, parallel wait, discharge, SoC protection, cross-trip, persisted state; config flow with both steps, one entry per Venus and the options flow) runs on every push. No change to entities or configuration.

## 0.1.0 — 2026-11-08

First release. The controller logic of the YAML package ha-marstek-venus-surplus as an integration with a setup dialog:

- master decision every 30 s (charge from surplus, discharge against house demand, standby; cross-charging protection next to an inverter-coupled battery; "Venus first" on good solar days; hysteresis and confirmation counters)
- RS485 watchdog, discharge cap guard, Modbus self-heal
- dry run (default for new entries), manual override, manual buttons
- sensors, binary sensors, numbers, switches, buttons; diagnostics download; event `venus_surplus_command`
- English and German
