# Adding a scenario

New to scenarios? Start with [your first mission](your_first_mission.md). This
page is the full reference.

A scenario file defines a mission: one simulation, its spacecraft, and the
hardware each carries. Because the flight software is built and booted from the
same file, it also decides which apps exist on each spacecraft. If this page
disagrees with the tooling, the tooling is right and this page needs fixing.

## 1. Start from the closest example

Copy the nearest file in `sim/scenarios/` and edit it:

| Scenario | Contents |
| --- | --- |
| `chief.toml` | one spacecraft with wheels and sensors, no camera |
| `pair_ops.toml` | two spacecraft in one simulation, with different hardware |
| `camera_ops.toml` | a `[[camera]]` block and the part that brings it |
| `camera_downlink.toml` | a camera plus an onboard store the ground can request files from; the scenario `scripts/mission.sh` flies |
| `lunar_pair.toml` | two spacecraft on a bound relative orbit, with SPICE-placed Earth, Moon and Sun |
| `lunar_speed.toml` | `lunar_pair` without imagery, for measuring simulation speed |
| `thermal_probe.toml` | one spacecraft, one panel and one thermometer passing into shadow; the smallest SPICE scenario |
| `downlink_probe.toml` | one spacecraft, one ground site and one queue (2e6 bits over a 47 s pass); the only scenario with `[[downlinks]]` |
| `lesson_*.toml`, `momentum_unload*.toml`, `power_link_drill.toml` | lessons with `[[events]]` and `[[objectives]]` ([README](../README.md#scripted-events-and-objectives)) |
| `module_telemetry.toml` | a Basilisk module added by class, with its outputs as telemetry |
| `articulated_bodies.toml` | a hinge motor deploying an array, a two-axis gimbal and a sprung boom, with their states as telemetry, ground commands to new targets, and an inspection camera drawing each part |
| `docking.toml` | a chaser flown to a station's port on thruster pulses by bskforge's dock approach, a `[[constraints]]` joint that captures it, the joint's status and switch on the ground, and a camera on each vehicle's port face |

Every scenario starts with `[simulation]` (duration and time steps), `[world]`
and `[environment]`, then one `[[spacecraft]]` block per spacecraft. No file
declares ports or ground identities.

New scenarios also need to:

- **Place bodies from the ephemeris.** Set `[world.spice] enabled = true`, an
  `epoch`, and `[[world.gravities]]` with the central body (`central = true`)
  and the Sun, plus the Moon where its pull matters, so shadows, insolation and
  third-body forces belong to a real date. A fixed `[world.sun]` is refused.
  The plan, the console and `tests/test_world_policy.py` enforce this
  (`sim/world_policy.py`).
- **Run in seconds.** Keep the duration to what the scenario needs to show
  (`thermal_probe` crosses a terminator in 180 s) so its tests stay cheap.

## 2. Names are the only identity you write

- The **block name** is the ground identity: `name = "chief"` gives COSMOS
  targets `SAT_CHIEF` and `TRUTH_CHIEF` and the startup table
  `cfe_es_startup.chief.scr`. Names must be unique.
- The **block position** sets ports: block 0 uses telemetry `5050`, uplink
  `5051` and sensor `5580`; block *N* uses `5050+2N` (skipping `5060`) and
  `5580+20N` (`sim/fleet.py`). Reordering blocks reassigns ports.
- The **file stem** names the run for `status` and `down`.

## 3. Mount hardware per spacecraft

A device is a `[[spacecraft.sensors]]` or `[[spacecraft.effectors]]` block whose
`type` is a row in `registry/parts.toml` and whose `name` names the instance:

```toml
[[spacecraft.sensors]]
type = "starTracker"     # a registered part
name = "st"              # this spacecraft's instance of it
```

Each spacecraft has its own hardware list. A part allows one mount per
spacecraft unless its registry row raises the limit (sun sensors allow four,
because the housekeeping packet has four slots); exceeding the limit is an
error at simulation build.

A spacecraft starts the baseline apps plus the payload apps its parts need (the
registry row names them; a `[[camera]]` block with `parent = "<vehicle>"` brings
the camera app). Apps it does not need are not compiled into its firmware
([what the scenario decides](what_the_scenario_rules.md)).

Give each GNSS receiver in a scenario its own `rng_seed`. Receivers with the same seed,
the default, have the same error at every moment, which makes relative navigation exact.

Removing a mount removes its app from that spacecraft's startup table, its
firmware and its COSMOS dictionary. Limits:

- Baseline apps (`tick_sch`, `bsk_link` and others) are on every spacecraft,
  and core packets are never removed from the dictionary.
- An app is removed only when the last part that needs it is removed: four sun
  sensors share one app.
- The physics frames between the simulation and the flight software stay
  defined; only the app and its traffic go.

Removing an app that another app `requires` is an error before anything is
compiled.

## 4. Sections orrery owns

bskforge builds the physics. These sections belong to orrery; a scenario lists
the ones it uses in `external_sections` so bskforge skips them:

| Section | Adds | Reference |
| --- | --- | --- |
| `[[events]]`, `[[objectives]]` | a lesson's schedule and grading | [below](#lessons-events-and-objectives) |
| `[pdu.<vehicle>]` | power switches, load shedding, heaters | [power and thermal](architecture.md#power-and-thermal) |
| `[recorder.<vehicle>]`, `[payload.<vehicle>]` | onboard recording and an imager | [recorder, payload and downlink](architecture.md#recorder-payload-and-downlink) |
| `[fault_protection.<vehicle>]` | LC rules that start RTSs | [fault protection](architecture.md#fault-protection) |
| `[memory.<vehicle>]` | MM, MD and CS, and the tables CS checksums | [memory management](architecture.md#memory-management) |
| `[[telemetry.<vehicle>]]` | a module's outputs as COSMOS telemetry | [below](#telemetry-from-a-module-added-by-class) |
| `[ground_model]` | the errors of what the ground knows, for predictions and plans | [forward prediction](forward-prediction.md#what-the-ground-knows) |
| `[[keep_out]]` | a sphere around a spacecraft that the others stay out of | [approach rules](forward-prediction.md#approach-rules) |
| `[[approach]]` | the corridor, speed limits and contact range of one spacecraft closing on another | [approach rules](forward-prediction.md#approach-rules) |
| `[crosslink.<name>]` | SBN on both ends of a `[[comm_links]]` crosslink, and the telemetry it relays | [crosslinks](architecture.md#crosslinks) |

### Lessons: events and objectives

An event fires at a simulated time (`at`) or when a condition on one
spacecraft's truth holds (`when`), and its `action` is any instructor command:

```toml
external_sections = ["events", "objectives"]

[[events]]
id = "fcs-enable"            # objectives can measure from it
at = 2.0
[events.action]
kind = "uplink"              # a command packet, fields by EDS name in [events.action.args]
vehicle = "chief"
packet = "FCS_CMD"
fc = 1

[[events]]
id = "wheel-fail"
at = 60.0
[events.action]
kind = "fault"
vehicle = "chief"
component = "rw1"
fault = "fail"

[[events]]
[events.when]
vehicle = "chief"
field = "rate_dps"           # wheel_speed_rads, battery_fraction, fuel_kg, or range_m with of = "station"
op = "<"
value = 0.5
[events.action]
kind = "note"
text = "body rate below 0.5 deg/s"
```

Action kinds: `fault`, `clear`, `link`, `crosslink`, `delay`, `resync`, `note`,
`uplink`, `frame`, `pointing`, `pause` and `pace`. The plan refuses an `uplink` that names a
packet, function code or field the mission EDS lacks. A `frame` sends one whole CCSDS
command packet, `data` in hex, as a flight record's command file holds it.

An objective says what the trainee must achieve; each has an `id`, a
`description`, a `weight` or `required = true`, and a window (`after_event`,
`until_s`):

```toml
[[objectives]]
id = "detumble"
description = "Damp the body rate under 0.5 deg/s within 40 s of enabling FCS"
kind = "recover"
quantity = "rate_dps"
below = 0.5
within_s = 40.0
after_event = "fcs-enable"
required = true
```

| Kind | Passes when |
| --- | --- |
| `limit` | a quantity stays within `at_most` or `at_least` for the window |
| `hold` | a quantity stays under `below` for `for_s` |
| `recover` | a quantity is back under `below` within `within_s` of an event |
| `safe_mode`, `commands`, `brownout` | safe-mode entries, rejected ground commands or undervoltage cutoffs stay within a count |
| `downlink` | enough files reach the ground |
| `load_shed`, `duty` | EPS sheds a counted number of times; a switch is closed for enough of the window |
| `pointed_collection` | the payload collects only while pointed at its target |
| `checksum` | CS reports no checksum failure later than `within_s` after an event |
| `relay` | `at_least` or `at_most` packets cross the `[crosslink.<link>]` link in the window |
| `approach_rules` | the flown track breaks none of the scenario's approach rules in the window |
| `called` | the crew aborts, calls a no-go or withdraws the plan within `within_s` of an event |

Quantities: `attitude_error_deg`, `pointing_error_deg`, `rate_dps`,
`battery_percent`, `wheel_speed_rads`, `fuel_used_kg`, `zone_temp_c`,
`storage_fill_percent`, `module_value` and `range_m` (the distance to the spacecraft `of`
names). `in_mode` counts only samples taken
in a named pointing mode. `python -m control grade` grades the last flight.

### Drills

The `drill_*` scenarios fail something partway through an approach or a docking and grade
what the crew does about it. They are made of the same parts: an event that injects a fault
at a time, or once a range is reached, and objectives on the outcome:

```toml
[[events]]
id = "lidar-lost"
[events.when]
vehicle = "chaser"
field = "range_m"
of = "station"
op = "<"
value = 700.0
[events.action]
kind = "fault"
vehicle = "chaser"
component = "lidar"
fault = "dropout"

[[objectives]]
id = "stopped"
description = "The crew stops the approach within 15 minutes of losing the lidar"
kind = "called"              # an abort, a no-go or a withdrawal; `calls` narrows it
vehicle = "chaser"
after_event = "lidar-lost"
within_s = 900.0
required = true

[[objectives]]
id = "rules"
description = "The chaser enters the zone only through the corridor, and never too fast"
kind = "approach_rules"      # every rule without `rules`; `excuse_s` forgives short breaches
vehicle = "chaser"
rules = ["keep_out", "speed"]  # a retreat leaves the corridor
```

A docking's faults are `dropout`, `noise`, `bias` and `stuck` on the chaser's `relativeNav`
sensor, `jam` on the joint, and `stuck_on` and `stuck_off` on its thrusters.

The chaser knows its own attitude and orbit exactly unless its `[spacecraft.fsw.estimator]` has
an `errors` table:

```toml
[spacecraft.fsw.estimator]
type = "simpleNav"

[spacecraft.fsw.estimator.errors]
attitude_offset_deg = [0.1, 0.1, -0.1]
attitude_jitter_deg = 0.02   # sigma per axis, new each step
```

Its wheels, pulses and sensors then use the navigation with those errors. The craft gains a
`navigation` component with the faults `bias`, `noise` and `drift`, all on its attitude and in
radians; an empty table adds the component alone. The joint captures on the true positions.

### Telemetry from a module added by class

A Basilisk module the scenario adds with `[[spacecraft.modules]]` or `[[modules]]`
reaches the ground when a `[[telemetry.<vehicle>]]` set names one of its output
messages (list `"telemetry"` in `external_sections`):

```toml
[[telemetry.chief]]
name = "nav_att"                 # COSMOS packet SAT_CHIEF MODULE_NAV_ATT
module = "nav"                   # the module's name in [[spacecraft.modules]]
message = "attOutMsg"
fields = ["omega_BN_B"]          # empty: every numeric field of the payload
units = { omega_BN_B = "rad/s" }
limits = { omega_BN_B = [-0.05, -0.02, 0.02, 0.05] }
```

Each set travels as one `BSK_LINK/ModuleTelemetry` frame per tick (at most 32
values, 8 sets per spacecraft). The firmware does not change with the sets;
the scenario's COSMOS plugin names the values, `samples.jsonl` keeps them under
`modules`, the debrief plots them, and objectives grade them with
`quantity = "module_value"` and `item = "nav_att.omega_BN_B"` (an array without
an index is its norm). `sim/scenarios/module_telemetry.toml` flies one.

A `relativeNav` sensor is named by its `name`: `relOutMsg` carries its estimate of the
spacecraft's place `r_DC_H` [m] and speed `v_DC_H` [m/s] in its target's Hill frame, and
`statusOutMsg` reads 1 while that is fit to steer on. `docking.toml` carries both.

A set of either vehicle of a `[[constraints]]` joint names the joint by its name:
`module = "dock"`, `message = "statusOutMsg"`, `fields = ["deviceStatus"]`, which
reads 1 while the joint holds. `loadOutMsg` carries the joint's load: `Fc_N`, the
force on the child in N (inertial), and `L1_B1` and `L2_B2`, the torques on the
parent and the child in N m (body frames). `peakLoadOutMsg` carries the greatest of
each since the joint last closed; the load at capture decays between frames, so
grade it there. An objective keeps the capture under 500 N with:

```toml
[[objectives]]
id = "soft_capture"
description = "The joint pulls the chaser with at most 500 N"
kind = "limit"
vehicle = "chaser"
quantity = "module_value"
item = "dock_peak_load.Fc_N"
at_most = 500.0
```

These are the loads of the joint's spring and damper: the peak follows the
constraint's `alpha` and `beta` and the gap left at capture. It is not a contact
force. `sim/scenarios/docking.toml` carries both sets.

### Commands to a module input

The ground sets an input message of such a module, or of a hinge or body part,
through a `[[commands.<vehicle>]]` set (list `"commands"` in `external_sections`):

```toml
[[commands.chief]]
name = "array_target"            # COSMOS command SAT_CHIEF MODULE_ARRAY_TARGET
module = "array_motor"           # a part as bskforge tags it, without the vehicle
message = "hingedBodyStateReferenceInMsg"   # chain stage n: "spinningBodyRefInMsgs[n]"
fields = ["theta"]               # numbers or 1-D arrays, in the order they are sent

[commands.chief.units]
theta = "rad"
```

Each set travels as `BSK_LINK_MODULE_COMMAND` with its 1-based `SetId`, which
bsk_link checks (set 1-8, 1-32 finite values) and forwards. The world applies it
at the tick boundary after the frame bsk_link stamped: the first command of a set
subscribes the input to a message of the world's own, and every command writes a
fresh payload, the set's fields from the command and every other field zero.
Until then the input keeps what the scenario connected, such as a motor profile.
The firmware does not change with the sets; the scenario's COSMOS plugin offers
one command per set. An `uplink` event sends one with
`packet = "BSK_LINK_MODULE_COMMAND"` and `SetId`, `ValueCount` and `Values` in its
args; the plan refuses a set the vehicle lacks or the wrong number of values.
`sim/scenarios/articulated_bodies.toml` commands its array, gimbal and boom.

A joint's `statusInMsg` takes `deviceStatus`: 0 releases the joint and disarms
capture, 1 arms capture. Each acts when the value changes, and a value that is
not a whole number is refused. `sim/scenarios/docking.toml` undocks and re-arms
its chaser this way.

## 5. Fly it

With the services up (`docker compose up -d`), fly from the console at
<http://localhost:8470>, or from a terminal:

```bash
uv run python -m control plan sim/scenarios/my_mission.toml   # slots, ports, apps, firmware
uv run python -m control run sim/scenarios/my_mission.toml    # build, boot, fly, record, stop
uv run python -m control up sim/scenarios/my_mission.toml --until-stopped
uv run python -m control down                                 # stop; the world prints its digests
```

`run --duration 300` flies 300 s instead of the file's duration. Every run ends
with a flight record (`python -m control flights`): the world log, the report
and the camera frames.

A run, in order:

1. plans each spacecraft: its flight slot and ports, its app list (failing if a
   part needs an app the spacecraft cannot run), its firmware tables and startup
   table, and the scenario's COSMOS plugin;
2. asks the firmware service for each spacecraft's build, which compiles only
   what its store does not already hold;
3. boots the renderer if there are cameras, the link emulators, the world, then
   each core on its own build, startup table and ports;
4. waits for each spacecraft to log that it booted its own startup table.

Builds are keyed by a stamp over the flight-software source and the
generated inputs: the app list, the startup-table choice, the store header
(the scenario's `[[store]]` rows and file name) and the table defaults the
scenario sets. A spacecraft name
used by several scenarios often needs different firmware in each; each
variant is built once and kept, so returning to a scenario compiles nothing.
`scripts/check_fleet_firmware.sh` checks that each slot flies its own build.

## 6. Acceptance

At least one record must come from outside the scenario file. Listen to the
raw telemetry with `sim/ground_probe.py`:

```python
from sim.ground_probe import GroundClient

client = GroundClient()  # 127.0.0.1:5050 / 5051
```

A scenario with `[[objectives]]` is accepted by its grade
(`python -m control grade`). Any scenario is accepted when its frames arrive on the raw telemetry stream
(housekeeping and every mounted part's frame), apps it did not declare stay
silent, the trajectory digests printed at `down` match their baselines, and
`scripts/firmware.sh check` passes. The `scope` stage of `scripts/mission.sh`
checks exactly this for `camera_downlink.toml`.

## 7. The files you configure

| File | Edit it when | One entry is |
| --- | --- | --- |
| `sim/scenarios/*.toml` | defining a mission | one simulation, its spacecraft and their hardware |
| `registry/parts.toml` | adding a device type | the part's Basilisk type, message ids, the app it needs, and its acceptance check ([adding a sensor](adding_a_sensor.md)) |
| `registry/apps.toml` | adding an onboard app | the app's boot entry, when it runs (baseline, or which scenario section or part needs it), the EDS packages it owns, and what it requires |
| `registry/limits.toml` | changing a COSMOS limit | one item's state colours or bounds, scaled by the scenario where physics sets them |
| `registry/fault_protection.toml` | adding an LC rule | a watchpoint, an actionpoint and the RTS it starts |
| `registry/schedule.toml` | changing onboard periodic requests | one message `tick_sch` sends at a rate |
| `registry/summary.toml` | changing `OBC_SUMMARY_TLM` | one field HK copies into the summary packet |

Other changes: a new spacecraft name needs only its scenario block
([adding a spacecraft](adding_a_spacecraft.md)); a new part's message formats
go in the EDS files in `cfs_mission/mission/orrery_defs/eds/`; a new app is C
source under `cfs_mission/mission/apps/`; `cfs_mission/cfs.lock` pins the cFS
core, which is never modified.

The registries never name a scenario and scenarios never name a registry; the
generators combine them.
