# Your first mission

This page takes you from an empty file to a flying mission. You do not need
to know cFS or Basilisk; you need a text editor and one TOML file.

## What a scenario is

A scenario is one TOML file in `sim/scenarios/`. It says:

- **how long** the mission runs,
- **what environment** the spacecraft fly in (central body, Sun, magnetic field),
- **which spacecraft** exist and where each starts in orbit,
- **what hardware each one carries**: sensors and effectors.

Everything else is derived from that file: the COSMOS command and telemetry
definitions, the apps each flight computer boots, and which apps are compiled
into each spacecraft's flight software.

```mermaid
flowchart LR
  EDIT["write or copy<br/>a scenario"] --> PLAN["control plan"]
  PLAN --> RUN["control run"]
  RUN --> WATCH["watch: console,<br/>COSMOS"]
  RUN --> REC["flight record"]
  REC --> GRADE["grade and debrief"]
  GRADE -. "edit and fly again" .-> EDIT
```

## What you need

Docker and [uv](https://docs.astral.sh/uv/). The image build fetches and
builds the pinned cFS, Basilisk and renderer, and the ephemeris kernels
`lunar_pair.toml` uses (a few minutes, once):

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery
scripts/compose.sh build
scripts/compose.sh up -d          # the services; the console is at http://localhost:8470
uv run python -m control login    # sign in as instructor, password instructor
```

The console asks for the same sign-in. Each role has a user named for it
([sign-in and roles](auth.md)).

## Run an example first

Open the console, pick `pair_ops` under Examples and press Fly, or from a
terminal:

```bash
uv run python -m control up pair_ops --until-stopped   # build, boot both spacecraft, fly
uv run python -m control status                        # services, flight slots, every active run
uv run python -m control down                          # stop; the world logs its trajectory digest
```

To watch from a ground station, run `scripts/cosmos_stack.sh`. COSMOS starts
at http://localhost:2900 with targets `SAT_CHIEF` and `SAT_DEPUTY`. For another
scenario, download its COSMOS plugin from the Fly dialog and install it in COSMOS
before you fly.

## Copy the nearest example

| Start from | What it is |
| --- | --- |
| `chief.toml` | one spacecraft: wheels and sensors, no camera |
| `pair_ops.toml` | two spacecraft in one simulation, with different hardware |
| `camera_ops.toml` | a spacecraft with a camera |
| `camera_downlink.toml` | one spacecraft whose images are downlinked; the end-to-end mission scenario |
| `lunar_pair.toml` | two spacecraft on a bound relative orbit, with ephemeris-placed Moon and Sun |

```bash
cp sim/scenarios/chief.toml sim/scenarios/my_mission.toml
```

## Or write one from scratch

A new spacecraft needs only a scenario file with a name orrery has not used:

```toml
[simulation]
name = "my first spacecraft"
duration = 120.0

[simulation.dt]
dynamics = 0.1
fsw = 1.0

[world]
central_body = "earth"

[environment.magnetic_field]
type = "centered_dipole"

[[spacecraft]]
name = "wren"                      # a new name; nothing else needs editing

[spacecraft.hub]
mass = 150.0

[spacecraft.hub.inertia]
ixx = 320.0
iyy = 280.0
izz = 240.0

[spacecraft.orbit]
type = "rv"

[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]       # m
velocity = [0.0, 7546.1, 0.0]      # m/s: circular orbit at 7000 km radius

# --- three reaction wheels: attitude control needs authority on every axis ---

[[spacecraft.effectors]]
type = "reactionWheels"
inertia = 0.05

[[spacecraft.effectors.wheels]]
direction_B = [1.0, 0.0, 0.0]
max_speed = 1200.0
max_torque = 0.2

[[spacecraft.effectors.wheels]]
direction_B = [0.0, 1.0, 0.0]
max_speed = 1200.0
max_torque = 0.2

[[spacecraft.effectors.wheels]]
direction_B = [0.0, 0.0, 1.0]
max_speed = 1200.0
max_torque = 0.2

# --- sensors -----------------------------------------------------------------

[[spacecraft.sensors]]
type = "imuSensor"
name = "imu"

[[spacecraft.sensors]]
type = "starTracker"
name = "st"

[[spacecraft.sensors]]
type = "magnetometer"
name = "mag"
```

Save it as `sim/scenarios/my_first_spacecraft.toml` and launch:

```bash
uv run python -m control up sim/scenarios/my_first_spacecraft.toml --until-stopped
```

The launch output shows each step:

- `wren: slot 0, downlink :5050 uplink :5051, apps …`: where it flies and what it runs.
- `wren: building firmware …`: firmware is built for this spacecraft, or
  `firmware … is in the store` when an identical build exists.
- `startup table: scenario table (wren)`: the flight software booted the app
  list derived from its hardware.
- `gs_tcp downlink :5400 uplink :5401`: the flight software's radio is up; the
  link service carries it to the ground ports.

Use `python -m control status` while it flies and `python -m control down` when done.
To fly it from COSMOS, download its plugin from the Fly dialog: it carries `SAT_WREN`
and `TRUTH_WREN` with wren's screens, limits and procedures.

## The file, block by block

```toml
[simulation]
duration = 120.0        # seconds of simulated time

[world]                 # central body and Sun
[environment]           # magnetic field

[[spacecraft]]
name = "chief"          # the spacecraft's identity; see below

[spacecraft.hub]        # mass (kg) and inertia (kg·m²)
mass = 300.0

[spacecraft.orbit]      # initial position and velocity
type = "rv"
[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]    # metres
velocity = [0.0, 7546.1, 0.0]   # metres per second, not km/s

[[spacecraft.sensors]]  # a sensor
type = "starTracker"    #   must be a type in registry/parts.toml
name = "st"             #   this instance's name

[[spacecraft.effectors]]  # an actuator
type = "reactionWheels"
inertia = 0.2
```

The other blocks in the examples (`[spacecraft.attitude.initial]`, noise
terms, wheel tables) are initial conditions and hardware detail.

**`name` drives everything downstream.** `name = "chief"` creates the COSMOS
targets `SAT_CHIEF` and `TRUTH_CHIEF` and the startup table
`cfe_es_startup.chief.scr`. Names must be unique within a file. **Block order**
assigns ports: the first block gets the default ports, the next block the next
set, so reorder blocks only on purpose.

## Common edits

1. **Change the duration**: `duration`.
2. **Rename a spacecraft**: change its `name`. A new name needs nothing else;
   `up` generates its services and builds its firmware. See
   [adding a spacecraft](adding_a_spacecraft.md).
3. **Remove a device**: delete its `[[spacecraft.sensors]]` or
   `[[spacecraft.effectors]]` block. Its telemetry, the app that serves it and
   that app's code all disappear from that spacecraft.
4. **Add a device**: copy a block of the type you want. The `type` must be a
   `bskforge_type` in `registry/parts.toml`. Each type has a per-spacecraft
   limit; exceeding it is an error that names the part and the limit.
5. **Add a spacecraft**: copy a whole `[[spacecraft]]` block and give it a new
   name. Spacecraft may carry different hardware; each reports only what it has.

## Fly it

```bash
uv run python -m control run sim/scenarios/my_mission.toml
```

A run derives each spacecraft's startup table and app list, refuses a device
that needs an app the spacecraft cannot run, has the firmware service build
what it does not already hold, boots, and waits until every spacecraft reports
booting its own startup table.

When the world ends it prints a trajectory digest, a hash of the simulated
attitude history. An unchanged scenario gives the same digest every run.

`run` flies the full duration and stops; every run, however it ends, leaves a
flight record with the world log, the report and the camera frames
(`python -m control flights`, or Runs in the console).

## Fly a lesson

A lesson is a scenario with `[[events]]` (faults and commands on a schedule) and
`[[objectives]]` (what the trainee must achieve). Fly one and read its grade:

```bash
uv run python -m control run lesson_wheel_failure
uv run python -m control grade
```

While a run flies, `python -m control inject`, `pause`, `pace` and `contact`
act as the instructor; the console's run page has the same controls. The
[README](../README.md#training) lists the lessons and commands, and
[adding a scenario](adding_a_scenario.md#lessons-events-and-objectives) shows how
to write one.

## Errors

| Message | Meaning |
| --- | --- |
| `control does not answer` | the services are not up; run `scripts/compose.sh up -d` |
| unknown device `type` | the type is not in `registry/parts.toml`; check the `bskforge_type` spelling |
| too many mounts of one type | the registry limits that part per spacecraft |
| a missing-dependency error at `up` | a device needs an app the spacecraft cannot run; the message names both |
| `run … is still flying` | another run is active; `python -m control down` stops it |
| `the world is flying a run control did not start` | `python -m control reset` returns every service to idle |
| `event N: the mission EDS has no command packet …` | an `[[events]]` uplink names a packet, function code or field that does not exist |
| `no flight slot for …` | the scenario has more spacecraft than the flight computers offer slots |
| the trajectory digest changed | the physics changed; see [data provenance](data_provenance.md) |

## Next

- [Adding a scenario](adding_a_scenario.md): ports, startup tables, app lists
  and acceptance checks.
- [Adding a spacecraft](adding_a_spacecraft.md): a new spacecraft name, end to end.
- [Adding a sensor](adding_a_sensor.md): a new device type.
- [What the scenario decides](what_the_scenario_rules.md): which facts come
  from the scenario and which from other files.
- [Data provenance](data_provenance.md): truth versus onboard knowledge, and
  what the digests mean.
- [Architecture](architecture.md): the services, a run, the flight software and
  the ground link.
