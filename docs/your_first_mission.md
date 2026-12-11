# Your first mission

You do not need to know cFS, Basilisk, or anything about how this project is
built inside. You need a text editor and one file. This page takes you from
empty file to flying mission.

## What a scenario is

A scenario is one TOML file in `sim/scenarios/`. It says four things:

- **how long** the mission runs,
- **what world** the spacecraft live in (the sun, the magnetic field),
- **which spacecraft** exist, and where each starts out in orbit,
- **what hardware is bolted to each one** — sensors it can see with,
  effectors it can push with.

That file is the mission's only source of truth. The ground station's command
and telemetry definitions, the list of programs each onboard computer boots,
and even which organics get *compiled into the flight binary* are all derived
from it. The simulator, the flight software, and the ground station can never
disagree, because they were all generated from the same sentences you wrote.

## What you need

Docker and [uv](https://docs.astral.sh/uv/). That's all — no cFS source, no
simulator install, no ground-station setup. The first run downloads the pinned
copies and builds them (a few minutes, once), and refuses to launch anything
until those builds succeed. The same first run fetches the ephemeris kernels that
`lunar_pair.toml` places its Moon and Sun with (about 114 MiB, into the engine
volume); `uv run python -m sim.kernels --check` says where they live and what is
missing.

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery
```

## See one fly before you write one

```bash
scripts/fleet.sh up sim/scenarios/twin_ops.toml   # build, launch, wait until both craft report healthy
scripts/fleet.sh status                           # who is up, the world's latest line, the last receipt
scripts/fleet.sh down                             # stop; the world's own log carries its physics fingerprint
```

Optional, to watch it from a ground control screen: `scripts/cosmos_stack.sh`
starts a real ground station at http://localhost:2900 — targets `SAT_CHIEF`
and `SAT_DEPUTY`, streaming live telemetry.

## Copy the nearest mission, then edit

Writing a mission from an empty file is possible and rarely worth it. The
example missions differ along exactly the axes a mission differs along:

| Start from | It is |
| --- | --- |
| `chief.toml` | one spacecraft: wheels, sensors, no camera |
| `twin_ops.toml` | two spacecraft in one world, mounted differently |
| `camera_ops.toml` | a spacecraft that declares a camera |
| `camera_downlink.toml` | one spacecraft whose images reach the ground: the mission plant |
| `lunar_pair.toml` | two spacecraft on one bound relative orbit, in a world the ephemerides place |

```bash
cp sim/scenarios/chief.toml sim/scenarios/my_mission.toml
```

## Or start from a clean sheet: your first bird

Copying is what you do once you know which mission is nearest. To know the
feeling of the whole circuit, write one vehicle from scratch — a file, a
name orrery has never launched, and nothing else to edit anywhere:

```toml my-first-bird
# my first bird: a file, a name of your own, and orrery builds everything
# else. This is the whole file orrery needs: `scripts/fleet.sh up` takes a file
# like this one and launches it, so what you read here is literally what boots.

[simulation]
name = "my first bird"
duration = 120.0

[simulation.dt]
dynamics = 0.1
fsw = 1.0

[world]
central_body = "earth"

[environment.magnetic_field]
type = "centered_dipole"

[[spacecraft]]
name = "wren"                      # a name orrery has never launched: nothing else to edit

[spacecraft.hub]
mass = 150.0

[spacecraft.hub.inertia]
ixx = 320.0
iyy = 280.0
izz = 240.0

[spacecraft.orbit]
type = "rv"

[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]
velocity = [0.0, 7546.1, 0.0]      # m/s (yes, metres): circular orbit at 7000 km

# --- point with three wheels: the rule wants authority on every axis ---------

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

# --- sense: the IMU is the FSW's inner balance; the camera earns the attitude row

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

Save it as `sim/scenarios/my_first_bird.toml`, and launch:

```bash
ORRERY_FACTORY=1 scripts/fleet.sh up sim/scenarios/my_first_bird.toml
```

Read the run as product, not noise: the launcher says `generated services:
wren` (compose learned your bird from the file), the mission init says
`building plane wren` (a stranger's bird flies its own firmware, never the
shared union — that is why `ORRERY_FACTORY=1` belongs on a new name), the
boot door says `startup table: scenario door (wren)` (it woke the wake list
your mounts imply, and the run refuses if it woke anything else), and the
ground opens `gs_tcp downlink :5050`. Then `fleet.sh status` while it
flies, `down` when done — which prints the trajectory fingerprint of the
physics your file actually ran. The ground face arrives too:
`scripts/regen_defs.sh sim/scenarios/my_first_bird.toml` writes the COSMOS
defs for SAT_WREN *and* its `carries` screen, cataloging the camera beside
the wheels without anyone typing either.

## The file, block by block

```toml
[simulation]
duration = 120.0        # seconds of simulated flight

[world]                 # the sun — leave as is for your first mission
[environment]           # Earth's magnetic field — leave as is

[[spacecraft]]
name = "chief"          # the ONLY identity you write; see below

[spacecraft.hub]        # the bus: mass and inertia, kg and kg·m²
mass = 300.0

[spacecraft.orbit]      # where it starts: position and velocity
type = "rv"
[spacecraft.orbit.rv]
position = [7.0e6, 0.0, 0.0]    # METERS — 7.0e6 m is 7000 km altitude-ish
velocity = [0.0, 7546.1, 0.0]   # METERS PER SECOND — a km/s value here
                                # sinks a spacecraft from orbit and the
                                # physics won't warn you, it will obey

[[spacecraft.sensors]]  # a device it can see with
type = "starTracker"    #   must be a registered type (see below)
name = "st"             #   this vehicle's name for this instance

[[spacecraft.effectors]]  # a device it can push with
type = "reactionWheels"
inertia = 0.2
```

Everything else in the example files (`[spacecraft.attitude.initial]`,
noise terms, wheel tables) is starting conditions and hardware detail: safe
to edit later, safe to leave alone now.

**`name` is everything downstream.** `name = "chief"` creates the ground
station target `SAT_CHIEF`, the telemetry stream `TRUTH_CHIEF`, and the
onboard wake-up list `cfe_es_startup.chief.scr`. Two spacecraft in one file
may never share a name, and the **block order** assigns ground ports (first
block gets the default port set, the next gets the next pair) — reorder
blocks on purpose, not by accident.

## The five edits people actually make

1. **Fly longer or shorter** — `duration`.
2. **Rename a vehicle** — change its `name` once. A *brand-new* name the
   orrery has never launched needs nothing else either: `up` generates its
   container services from the scenario itself, on the factory face
   (`ORRERY_FACTORY=1 scripts/fleet.sh up ...`) — a stranger's bird always
   flies its own build plane, never the shared all-parts union. The door
   refuses a new name without that word and names the cure;
   [adding a spacecraft](adding_a_spacecraft.md) walks the whole circuit.
3. **Take a device away** — delete its `[[spacecraft.sensors]]` or
   `[[spacecraft.effectors]]` block. This is a real edit, not a visual one:
   the device stops streaming to the ground, the onboard program that served
   it stops booting, and its code stops being compiled into that vehicle's
   flight binary at all. Absence is a first-class fact.
4. **Add a device** — copy a mount block of the type you want. The `type`
   value must exist in `registry/parts.toml` (grep it for the exact word,
   e.g. `grep bskforge_type registry/parts.toml`). Each vehicle has a
   allowed-count per type; mounting a sixth sun sensor gets refused at the
   door, naming the part and the count.
5. **Add a second spacecraft** — copy its whole `[[spacecraft]]` block (new
   names obey the note above). Give it a *different mount list* and you
   have a heterogeneous fleet: each craft boots and reports exactly what it
   carries, and the one that lacks a camera simply never mentions cameras.

## Fly it

```bash
scripts/fleet.sh up sim/scenarios/my_mission.toml
```

Read the output as it goes — the door is ordered, and each step refuses
before the next: it derives each vehicle's wake-up list from the file, cuts
the build list to what this fleet can actually wake (a mount that quietly
requires a service the fleet can't provide stops here, naming both),
compiles, stamps the binary with what it built from, launches, and waits for
**every craft to report that it woke on its own list** — a vehicle silently
booting the image's default list is a refused launch, not a lucky one.

Then `scripts/fleet.sh status` while it flies and `scripts/fleet.sh down`
when you are done. The world prints its trajectory fingerprint — a hash of
the physics it actually simulated — as it ends: at the stop boundary when
`down` takes a perpetual run, before `FLEET RUN OK` when a finite duration
runs out. Against an unchanged world it is the same run after run — that is
what makes a change to your file *prove* something.

`scripts/fleet.sh run` is the one-command form of the whole exchange: fly the
duration, land the world's log, its frame store and a receipt under
`state/flights/`, then stop the fleet. That order is the point — the frames
live inside the world container, so a teardown that came first would delete the
run's only evidence. `fleet.sh wait` is the same landing on its own, for a fleet
another shell raised.

## If the door refuses you

| It says | It means |
| --- | --- |
| `'x' is not a compose bird; ... ask for the factory face` | new vehicle name: relaunch with `ORRERY_FACTORY=1` — its services are generated from the scenario ([adding a spacecraft](adding_a_spacecraft.md)) |
| an unknown device `type` at world build | the word isn't in `registry/parts.toml` — check spelling against a `bskforge_type` row |
| too many mounts of one type | the registry caps that part per vehicle — merge blocks or use a different name/type |
| an entailment refusal at `up` | a part you mounted needs an onboard service this fleet can't serve — the sentence names both halves |
| ports already in use / craft already up | an orrery is already flying: `scripts/fleet.sh down` first |
| a trajectory fingerprint moved at `down` | the physics changed — for anchored missions this is deliberate business with a recorded reason, never a baseline edit: see [data provenance](data_provenance.md) |

## Where to go next

- [Adding a scenario](adding_a_scenario.md) — the complete rules this page
  summarizes: ports, wake lists, the build-list chain, the acceptance ritual.
- [Adding a spacecraft](adding_a_spacecraft.md) — a brand-new vehicle name,
  end to end.
- [Adding a part](adding_a_sensor.md) — a device type this fleet has never
  carried before.
- [What the scenario rules](what_the_scenario_rules.md) — exactly which
  facts the file decides, and which file decides the rest.
- [Your data's provenance](data_provenance.md) — what the printed hashes are
  and when they may legitimately move.
