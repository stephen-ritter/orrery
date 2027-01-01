# orrery

orrery flies a mission before it flies. You assemble one or more spacecraft
from parts in a TOML scenario; orrery flies them with real flight software (NASA
cFS, or a mission's own through a [mission pack](docs/mission-packs.md)) in
closed loop against a Basilisk physics simulation, with scryer rendering what
the cameras see and OpenC3 COSMOS as the supported ground system. Whoever
conducts a run can inject faults, change the link, control time and look ahead,
and every flight leaves a record that is checked against its objectives and
replayed in a debrief.

The same flight serves three uses:

- **Mission analysis.** Rehearse an operations concept, a rendezvous and
  proximity operations (RPOD) approach or a contingency with the flight
  software that will fly it, and from any moment of a run predict what comes
  next, try maneuvers against it, and fly the chosen plan through the flight
  software.
- **Training.** Crews fly scripted scenarios against faults and are graded
  from the record.
- **Wargaming.** Crews named per spacecraft fly in one shared world while the
  conductor changes faults, links and time as they play.

Two sibling projects do part of the work:

- [bskforge](https://github.com/stephen-ritter/bskforge) turns a scenario's
  physics sections into a Basilisk simulation. orrery pins a release tag.
- [scryer](https://github.com/stephen-ritter/scryer) renders camera views.
  orrery pins a commit in `scryer.lock`.

Everything that has to agree across the stack is generated from the scenario
and the registries: ports, firmware tables, COSMOS targets, command and
telemetry definitions, limits, procedures and acceptance checks.

```mermaid
flowchart LR
  TOML["scenario.toml"] --> PLAN["control: plan"]
  REG["registry/*.toml"] --> PLAN
  PLAN --> FW["firmware: cFS build<br/>per spacecraft"]
  PLAN --> COSMOS["COSMOS plugin<br/>targets, limits, procedures"]
  PLAN --> WORLD["world: Basilisk<br/>via bskforge"]
  FW --> FLY(("fly"))
  COSMOS --> FLY
  WORLD --> FLY
  FLY --> REC["flight record"]
  REC --> GRADE["grade"]
  REC --> DEBRIEF["debrief"]
```

## Quick start

You need Linux or macOS with **Docker** and **[uv](https://docs.astral.sh/uv/)**.
The build fetches cFS, COSMOS, Basilisk and scryer at their pinned versions.
If you are new to scenarios, start with
[docs/your_first_mission.md](docs/your_first_mission.md).

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery
scripts/compose.sh build    # once, and after flight-software or EDS changes
scripts/compose.sh up -d    # the services and a development Keycloak
open http://localhost:8470  # the console; sign in as instructor, password instructor

uv run python -m control login                              # the same, from the terminal
uv run python -m control run lesson_wheel_failure_pyramid   # fly a lesson to the end
uv run python -m control grade                              # grade of the last flight
```

The images carry everything a run needs: Basilisk, bskforge at the tag
`pyproject.toml` pins, the cFS core at `cfs_mission/cfs.lock`'s pin, and the
console.

### Ground station (optional)

orrery does not install anything in COSMOS. The Fly dialog builds the flight
software, then downloads the scenario's COSMOS setup as a zip: a plugin with
`SAT_<vehicle>` and `TRUTH_<vehicle>` targets, limits and procedures, the
`plugin.txt` for OpenC3's CFDP plugin, and a README with the install steps and
every port COSMOS dials. Install it in your COSMOS, setting the plugin's `link_host`
variable to the address your COSMOS reaches the link service at and `truth_host` to
the address it reaches the truth gateway at, then fly. A flying run's page downloads the same zip. To use an installed plugin
with a run on other ports, edit its `port_uplink_<vehicle>`,
`port_downlink_<vehicle>` and `port_truth_<vehicle>` variables. Each target's name is a
plugin variable too (`sat_<vehicle>`, `truth_<vehicle>`, `cfdp_<vehicle>`),
defaulting to the names above. COSMOS refuses a target name another installed plugin
holds, so when two runs fly spacecraft of the same name, give the second run's
targets new names at install, such as `SAT_CHIEF_B`.
`python -m codegen.cosmos_bundle SCENARIO OUT.zip` writes the same zip.

COSMOS's CFDP route (file uplink and playback) needs OpenC3's
`openc3-cosmos-cfdp` 0.1.0 gem. It is under OpenC3's Evaluation and Educational
licence, so orrery neither commits it nor puts it in the zip. Without it, runs fly
with no CFDP from COSMOS, and lessons that grade a downlinked file fail.

For a local COSMOS, `scripts/cosmos_stack.sh` fetches COSMOS at `cosmos.lock`'s pin,
starts it on :2900 and installs `pair_ops`' setup (`python -m sim.cosmos_ground
prepare SCENARIO` installs another scenario's, CFDP gem in `cosmos_plugin/` or at
`ORRERY_CFDP_GEM`).

### Development

`scripts/compose.sh` runs `docker compose` with `compose.auth.yml` (see
[sign-in](#sign-in)). The services run the code built into their images. `ORRERY_DEV=1` adds
`compose.dev.yml`, which runs this checkout's Python and a bskforge checkout at
`../bskforge` without a rebuild.

```bash
ORRERY_DEV=1 scripts/compose.sh up -d
scripts/compose.sh build      # after flight-software or EDS changes
scripts/mission_build.sh      # compile the flight software with the firmware image's toolchain
```

The images are named `orrery-app:dev`, `orrery-fsw:dev`, `orrery-firmware:dev` and
`orrery-render:dev`. `ORRERY_REGISTRY` (e.g. `ghcr.io/example`, no trailing slash)
and `ORRERY_TAG` rename them, so `docker compose build` and `docker compose push`
target a registry. Settings can live in a `.env` file beside `compose.yml`;
`.env.example` lists them, and the environment overrides them.

### Sign-in

`scripts/compose.sh` starts a development Keycloak (`compose.auth.yml`) and turns sign-in
on. The console signs people in through it, `python -m control login` signs in from the
terminal, and automation sets `ORRERY_CLIENT_ID` and `ORRERY_CLIENT_SECRET`. It has one
user per role, each with its name as password:

| User | Role | Can |
|---|---|---|
| `observer` | observer | watch runs and read flight records |
| `trainee` | trainee | see the runs they are crew on: objectives, status, their result ([crews](docs/auth.md#crews)) |
| `author` | author | write, validate and plan scenarios |
| `instructor` | instructor (with observer and author) | fly runs, inject faults, grade |
| `admin` | admin (with instructor) | build firmware, reset flight computers |

`ORRERY_AUTH=0 scripts/compose.sh up -d` leaves every API open; keep the ports on a
trusted network then. Setting `ORRERY_OIDC_ISSUER` uses a site's own Keycloak and realm
instead ([sign-in and roles](docs/auth.md)).

## Services

`compose.yml` declares a fixed set of long-running services. Nothing in it
changes per scenario and no service starts containers; a run starts processes
inside them ([architecture](docs/architecture.md)).

```mermaid
flowchart TB
  subgraph users["Users"]
    BROWSER["browser"]
    CLI["python -m control"]
    OPS["COSMOS operator"]
  end
  CONSOLE["console :8470<br/>web app, scenario editing"]
  CONTROL["control :8400<br/>plans and runs flights"]
  FIRMWARE["firmware<br/>builds cFS by stamp"]
  WORLD["world<br/>Basilisk + truth gateways"]
  LINK["link<br/>space link per spacecraft"]
  RENDER["render<br/>scryer"]
  subgraph fsw["flight computers"]
    FSW0["fsw-0<br/>slots 0..11"]
    FSW1["fsw-1<br/>slots 12..23"]
  end
  COSMOS["COSMOS :2900"]

  BROWSER --> CONSOLE --> CONTROL
  CLI --> CONTROL
  CONTROL --> FIRMWARE
  CONTROL --> WORLD
  CONTROL --> LINK
  CONTROL --> fsw
  CONTROL -- "plugin install" --> COSMOS
  OPS --> COSMOS
  COSMOS <--> LINK <--> fsw
  WORLD <--> fsw
  WORLD <--> RENDER
  WORLD -- "truth" --> COSMOS
```

| Service | Does |
| --- | --- |
| `control` | Plans and runs each flight, applies instructor commands between ticks, keeps flight records, grades them; the API behind the console and `python -m control` |
| `console` | The web app: scenario editing and validation, the run page with instructor controls, flight records and the debrief |
| `firmware` | Builds each spacecraft's cFS firmware on request and keeps it by provenance stamp |
| `fsw-<i>` | A flight computer: one cFS core per flight slot it owns |
| `world` | The Basilisk world for every spacecraft, and the truth gateways |
| `link` | One space link per spacecraft between COSMOS and its flight computer |
| `render` | scryer, for scenarios with `[[camera]]`; Mesa's software rasterizer, a host GPU through `/dev/dri` with `compose.gpu.yml`, or an NVIDIA GPU with `compose.nvidia.yml` |

A run flies in consecutive free slots, and a slot fixes the ground ports COSMOS
dials. Runs fly side by side, as many as the free slots allow. The console's **Ports** page (`python -m control ports`) lists every slot
with the spacecraft, COSMOS target and ports holding it. `fsw-<i>` owns slots
`i*K … i*K+K-1`, where `K` is its `ORRERY_FSW_SLOTS`. Add flight computers or
slots in `compose.yml` to fly larger scenarios.

## A run

```mermaid
stateDiagram-v2
  direction LR
  [*] --> preparing
  preparing --> building: plan, generate tables and plugin
  building --> booting: firmware built or reused
  booting --> flying: link, world, cores up
  flying --> collecting: end time or stop
  collecting --> finishing
  finishing --> succeeded
  finishing --> failed
  flying --> stopped: control down
```

- **Plan.** Each spacecraft's slot, ports, app list, startup table and firmware
  tables come from the scenario and the registries. `control plan <scenario>`
  shows it and refuses a scenario with a problem, such as an `[[events]]`
  uplink that names a command the mission EDS lacks.
- **Firmware.** The firmware service builds what its store does not already
  hold, stamped by a hash of the flight-software source and the generated
  inputs.
- **Boot and fly.** The world steps only when every flight computer has
  acknowledged the tick, so the fleet advances together. The tick rate is the
  scenario's `[simulation.dt] fsw`. cFE time follows the simulation clock, so
  pausing or changing pace never upsets onboard scheduling.
- **Finish.** The world log, onboard event logs, link log, sampled state,
  instructor events and camera frames become a flight record, which is then
  graded.

The trajectory digest, a hash of `(tick, |omega|)` defined in
`sim/lockstep.py`, makes runs comparable: two runs of one scenario give the same
digest, whatever their pace or pauses.

## Conducting a run

### Run control

Run-control commands come from whoever conducts the run (the `instructor` role).
They apply at the run's next tick and are logged with their tick and source in
the record's `events.jsonl`. The console's run page has the same controls.

| Command (`python -m control …`) | Does |
| --- | --- |
| `pause`, `resume` | Hold the world before its next tick; resume at that tick |
| `pace <rate\|unpaced>` | Simulated seconds per wall second; never changes the trajectory |
| `inject <vehicle> <component> <fault> [value]` | Apply a fault; `components` lists what takes which |
| `send <vehicle> <packet> [FIELD=VALUE …] [--fc N]` | Send a ground command, such as `send chief FCS_CMD --fc 1` |
| `cancel <id>` | Drop a fault or command set for later; `timeline` lists the ids |
| `clear <vehicle> <component> [fault]` | Clear one fault, or every fault on the component |
| `contact <vehicle\|all> <mode>` | Link mode: `enforce`, `force-link`, `outage`, `uplink-loss`, `downlink-loss` |
| `crosslink <name> <mode>` | Crosslink mode: `enforce`, `force-link`, `outage` |
| `delay <vehicle> --fixed <s> \| --scale <k>` | Override the one-way link delay; neither option restores the light time |
| `resync <vehicle>` | The ground station resyncs the vehicle's command count |
| `note <text>` | Put a note on the timeline |
| `timeline` | The active run's commands and events |

`inject`, `clear` and `send` take `--in <s>` or `--at <s>` to apply later on the
simulation clock: seconds from now, or from the start of the run.

Faults apply to wheels, thrusters, torquers, the IMU, star tracker, sun
sensors, magnetometer, GNSS receiver, battery, solar array, PDU switches, the
payload instrument and storage, and the flight software, named as the scenario
names them ([fault list](docs/architecture.md#instructor-commands-and-scenario-events)).

A run can also look ahead and plan: Visualize on a flying run predicts the coming orbits
from the run's state now, listing passes, eclipses and closest approaches, and flies
planned maneuvers (impulses or burns on the vehicle's own thrusters) in a copy, set
beside the coast, without touching the run. A route of waypoints, an altitude or an orbit plane is
worked out into burns that keep the scenario's approach corridor and speed limits, and is flown
hold by hold on a go or no-go, with an abort ready. A copy can start from the vehicles' GNSS
fixes in place of the truth, and a chosen plan can be flown on the run as FCS burn
commands, with the run's offset from the plan shown as it flies
([forward prediction and planning](docs/forward-prediction.md)).

### Scripted events and objectives

A scenario can script its own flight: `[[events]]` schedules faults, link modes,
delays, uplinks and pointing commands at a time or on a condition, and
`[[objectives]]` says what the flight must achieve, whether that is a crew's task
or an approach's pass criteria. The scenarios that script both are named
`lesson_*` for their training use. In `sim/scenarios/`:

| Scenario | Exercises |
| --- | --- |
| `lesson_wheel_failure`, `lesson_wheel_failure_pyramid` | Wheel failure, fault protection to safe mode, recovery |
| `lesson_detumble` | Detumble after separation, then sun pointing |
| `momentum_unload`, `momentum_unload_drag` | Wheel momentum build-up and unloading with torquers, with gravity gradient and drag |
| `lesson_power`, `power_link_drill` | Power budget, load switching, command count recovery |
| `lesson_payload_ops` | Imaging, onboard recording, store-and-forward downlink over CFDP |
| `lesson_lunar_delay` | Commanding across the light-time delay at lunar distance |
| `lesson_health_safety` | HS restarting hung apps and resetting the processor when they stop responding |
| `lesson_propulsion` | Arming propulsion before a burn |
| `lesson_memory_upset` | A bit flip in a flight table: CS miscompares, MM inspection, table reload |
| `lesson_crosslink_relay` | A spacecraft out of ground contact whose telemetry is relayed over a crosslink; a crosslink outage |
| `fault_protection_overspeed`, `module_telemetry` | LC fault protection; telemetry from any Basilisk module |
| `articulated_bodies` | An array deployed by a hinge motor, an antenna gimbal and a boom, commanded to new targets from the ground, graded from their telemetry and seen moving by an inspection camera |
| `approach` | A chaser 3 km behind a station, with a keep-out zone, a corridor and speed limits, for planning a route and flying it through its holds |
| `drill_docking_sensor`, `drill_docking_latches` | The docking with its lidar failing on the final approach, or with latches that do not close; the crew holds the chaser off until it can be trusted |
| `drill_approach_sensor`, `drill_approach_thruster` | The approach with its lidar lost at 700 m, or a thruster dead from 1500 m; the crew stops it with a no-go, a withdrawal or an abort |
| `docking` | A chaser coasting to a station's port on thruster pulses and captured by the joint, then undocked and re-armed from the ground and captured again, graded from the joint's status and seen by a camera on each vehicle |

### Objectives, grade and debrief

```mermaid
flowchart LR
  RUN["flight record<br/>events, samples, onboard and link logs"] --> G["sim.grading"]
  OBJ["[[objectives]]"] --> G
  G --> REPORT["report.json<br/>grade"]
  RUN --> D["sim.debrief"]
  LIM["registry/limits.toml"] --> D
  D --> TL["timeline + plots"]
```

- **Objectives.** A quantity kept within a bound (`limit`), held under a
  threshold for long enough (`hold`), or back under it soon enough after a
  named event (`recover`), optionally counting only time in a pointing mode;
  safe-mode entries, rejected ground commands, brownouts and load sheds; files
  downlinked; switch duty; collection only while pointed; CS checksum failures
  ended soon enough after an event; packets relayed over a crosslink in a
  window. Quantities include any value from module telemetry. Each has a weight or `required = true`
  ([reference](docs/adding_a_scenario.md#lessons-events-and-objectives)).
- **Grade.** Computed from the record alone and stored in `report.json`.
  `control grade [flight]` prints it, and `control grade --regrade` gives the
  same grade again. The grade is separate from the run status, which says only
  how the run ended.
- **Debrief.** One timeline per flight: run-control commands, FCS mode changes,
  safe-mode entries, LC actionpoints, RTS starts, table loads, command rejects,
  link changes, objectives where they were decided, and limit crossings. Plots
  cover wheel speed, momentum with unload spans, battery, fuel and module
  telemetry. In the console it opens beside the globe; selecting an entry moves
  both to that moment.

## Flight software

Each spacecraft runs a cFS core built for it. Apps start only when the scenario
needs them (`registry/apps.toml`).

| App | Source | Does |
| --- | --- | --- |
| `tick_sch` | orrery | Periodic requests on the simulation tick (`registry/schedule.toml`) |
| `bsk_link` | orrery | Sensor frames in from the world, effector commands out, the equipment check |
| `fcs` | orrery | Attitude control, pointing modes, momentum management, safe mode, burns behind a propulsion arm |
| `gs_tcp` | orrery | Ground commands and telemetry over TCP, with the ground command count check |
| `cf_tcp` | orrery | CFDP transport over TCP |
| `eps`, `thermal` | orrery | Power distribution, load shedding, heaters |
| `cam`, `payload` | orrery | Camera and imaging payload |
| `obc_hk` | orrery | Spacecraft housekeeping from the bus |
| `sc` | NASA, patched | Stored commands: ATS and RTS |
| `lc` | NASA | Limit checker: watchpoints and actionpoints that start RTSs |
| `cf` | NASA | CFDP file transfer |
| `ds`, `fm`, `hk` | NASA | Data storage, file manager, housekeeping packets |
| `hs` | NASA | Health and safety: restarts a hung app or resets the processor, services the watchdog, reports CPU load |
| `mm`, `md`, `cs` | NASA | Memory peek, poke, load and dump; memory dwell packets; background checksums of the cFE core and tables (`[memory.<vehicle>]`) |
| `sbn` | NASA | Software bus network: relays named telemetry over a crosslink (`[crosslink.<name>]`), with orrery's `sbn_link` and `sbn_f_xlink` modules |

FCS gains, limits and momentum settings, the downlink filter and the shed
table are cFE tables with per-spacecraft defaults from the scenario. Operators
load, validate, activate and dump them from COSMOS. They live in the critical
data store, so a processor reset keeps the last loaded image and a power-on reset
restores the defaults. Only `gs_tcp`, `cf_tcp` and SBN's `sbn_link`
touch the network.

Critical commands (`registry/commands.toml`) need confirmation in COSMOS: burns,
the propulsion arm, safe mode, resets, app stops and restarts, fault-protection
changes, table activation, deleting stored data, memory writes and turning
off or rebaselining checksums. Two carry an onboard inhibit
as well. A burn needs `FCS_CMD PropArmCmd` first, and opening an essential power
switch needs `EPS_SWITCH ACTION ARM` first. Each arm lasts a table-set time in
simulated seconds and covers one command. COSMOS holds `FCS_BURN`, and the
opening of an essential switch, until telemetry shows the arm.

## Ground link

The space link lives on the ground. COSMOS connects to the `link` service, and
its emulator for each spacecraft passes whole CCSDS frames and CFDP PDUs to and
from that spacecraft's `gs_tcp` and `cf_tcp`.

```mermaid
flowchart LR
  subgraph UP["uplink"]
    direction LR
    C1["COSMOS"] --> G1{"link open?<br/>else dropped"} --> F1["in flight<br/>one-way light time"] --> S1["gs_tcp / cf_tcp"]
  end
  subgraph DOWN["downlink"]
    direction LR
    S2["gs_tcp / cf_tcp"] --> G2{"link open?<br/>else dropped"} --> T2["transmitter buffer<br/>rate by margin"] --> F2["in flight<br/>one-way light time"] --> C2["COSMOS"]
  end
  W["world, every tick:<br/>access, margin, light time"] -.-> G1
  W -.-> G2
```

- **Contact.** A spacecraft that references a `[[ground_station]]` is in
  contact while the station's horizon allows and, with a `[[spacecraft.link]]`,
  while Basilisk's `LinkBudget` margin allows. A spacecraft with no station is
  always in contact. The flight software sees only its transponder: carrier
  lock, a noisy CNR estimate and receiver state.
- **Rate.** The downlink rate steps with link margin. Frames wait in a
  transmitter buffer, and telemetry that finds it full is dropped.
- **Delay.** Every frame is in flight for the one-way light time to the station,
  in simulated time, so pausing holds frames in flight. `control delay`
  overrides it. CFDP timers grow with the scenario's longest round trip.
- **Crosslinks.** A `[crosslink.<name>]` section relays named telemetry from
  one spacecraft to another over SBN. The link service carries it, up while the
  ends are in range and the central body does not block them, for the light
  time between them
  ([details](docs/architecture.md#crosslinks)).
- **Command count.** The link numbers every uplink frame with the vehicle's
  ground command count, and `gs_tcp` rejects a frame out of sequence until the
  ground resyncs.

## Data paths

Truth never passes through cFS. Simulation truth goes from the world through
the truth gateway to COSMOS target `TRUTH_<vehicle>`, and is never gated by the
link. What the spacecraft knows goes from noisy sensors through `bsk_link`,
the software bus and `gs_tcp` to the link, then to `SAT_<vehicle>`
([data provenance](docs/data_provenance.md)).

```mermaid
flowchart LR
  WORLD["world: one Basilisk process,<br/>all spacecraft, one clock"]
  VEH["spacecraft: cFS + bsk_link"]
  REND["scryer"]
  GW["truth gateway"]
  LINK["link emulator"]
  subgraph GS["COSMOS"]
    SAT["SAT_&lt;vehicle&gt;<br/>what the spacecraft knows"]
    TRT["TRUTH_&lt;vehicle&gt;<br/>simulation truth"]
  end
  WORLD -- "sensors :5580" --> VEH
  VEH -- "effector commands :5581" --> WORLD
  WORLD -- "scene :5556" --> REND -- "camera views" --> WORLD
  WORLD -- "truth :5590" --> GW -- ":5150" --> TRT
  VEH -- "telemetry :5400" --> LINK -- ":5050" --> SAT
  SAT -. "commands :5051" .-> LINK -. ":5401" .-> VEH
```

Ports for the spacecraft in slot 0. Slot *N* adds `2N` to the ground ports and
`20N` to the link ports (`sim/fleet.py`). The ground and truth ports are
published on the host; the rest stay on the services' network.

| Port | Protocol, direction | What |
| --- | --- | --- |
| `5050` | TCP, link → ground | Telemetry; inbound bytes discarded |
| `5051` | TCP, ground → link | Commands |
| `5060` | TCP, ground ↔ link | CFDP PDUs (slot *N*: `5300+N`) |
| `5400` / `5401` | TCP, link ↔ cFS | `gs_tcp` downlink and uplink, reached only by the link |
| `5500` | TCP, link ↔ cFS | `cf_tcp` (slot *N*: `5500+N`), reached only by the link |
| `5580` | ZMQ PUB, world → cFS | Sensor frames, EDS-encoded, biased and noisy |
| `5581` | ZMQ PULL, cFS → world | Effector commands: wheel torques, burns, torquers |
| `5590` | ZMQ PUB, world → gateway | Truth state |
| `5591` | ZMQ PUB, world | Echo of the applied torque, frame-matched |
| `5592` | ZMQ PUB, link → gateway | Link state |
| `5150` | TCP, gateway → ground | Truth, contact and link state; inbound refused |
| `5556`+ | TCP, world ↔ scryer | Scene state and rendered camera views, one port per rendering run (`ORRERY_RENDER_SCENES`, default 4) |
| `8400` / `8470` | HTTP | control API / console |
| `2900` | HTTP | COSMOS |

## Scenarios

bskforge builds the physics from a scenario. orrery owns the sections the
scenario lists in `external_sections`:

| Section | Adds |
| --- | --- |
| `[[events]]` | Faults, link modes, delays, uplinks and pointing commands at a time or on a condition |
| `[[objectives]]` | What the trainee must achieve; the flight is graded against them |
| `[pdu.<vehicle>]` | Power switches for the vehicle's loads ([architecture](docs/architecture.md#power-and-thermal)) |
| `[recorder.<vehicle>]`, `[payload.<vehicle>]` | Onboard recording and an imager ([architecture](docs/architecture.md#recorder-payload-and-downlink)) |
| `[[telemetry.<vehicle>]]` | Any Basilisk module's output as COSMOS telemetry ([adding a scenario](docs/adding_a_scenario.md#telemetry-from-a-module-added-by-class)) |
| `[ground_model]` | The errors of what the ground knows, for predictions and plans ([forward prediction](docs/forward-prediction.md#what-the-ground-knows)) |
| `[[keep_out]]`, `[[approach]]` | Keep-out spheres, and the corridor and speed limits of an approach ([forward prediction](docs/forward-prediction.md#approach-rules)) |
| `[fault_protection.<vehicle>]` | LC fault-protection rules ([architecture](docs/architecture.md#fault-protection)) |

Pointing modes are bskforge's `[[spacecraft.fsw.modes]]`
([architecture](docs/architecture.md#pointing-modes-and-authority)).

The scenario lists each spacecraft's hardware, and `registry/parts.toml`
defines what each part means in flight software and on the ground: link topic,
EDS container, MsgId, events and acceptance check. Adding a registered part is
a scenario edit; adding a new part type is covered in
[docs/adding_a_sensor.md](docs/adding_a_sensor.md).

## Checks

| Command | Covers | Time |
| --- | --- | --- |
| `scripts/verify.sh --tier offline` | Tests, lint, format, types | about 10 s |
| `scripts/verify.sh --tier build` | cFS pin, EDS database, firmware builds | minutes |
| `scripts/smoke.sh` | Live: chief, pair_ops and a graded lesson, unpaced | about 2 min |
| `scripts/mission.sh` | Live: one spacecraft through every feature on `camera_downlink.toml`, report in `state/mission/bundle.json` | about 5 min |
| `scripts/verify.sh` | All of the above | |

GitHub Actions (`.github/workflows/offline.yml`) runs the offline tier and the
console's web checks. The live tiers need the Docker services.

## Layout

| Path | Contents |
| --- | --- |
| `sim/` | The world and lockstep loop, scenario building (`forge_scenario/`), truth gateway, link emulator, faults, events, grading and debrief |
| `sim/scenarios/` | Example scenarios and lessons |
| `cfs_mission/` | orrery's cFS apps, mission definitions and config for NASA apps; the cFS core is fetched to `cfs.lock`'s pin |
| `registry/` | Parts, apps, limits, fault protection, schedule and housekeeping summary |
| `codegen/` | Generators for COSMOS definitions and plugins, the ICD workbook, cFE tables, limits, procedures and startup tables |
| `edslink/` | The mission EDS compiled to an EdsLib database and Python binding |
| `cosmos_plugin/` | The reference COSMOS plugin; runs install one generated for their scenario |
| `control/` | The control service and its terminal client |
| `auth/` | Sign-in: token checks, route roles, CLI tokens, Keycloak realm setup and its clients file |
| `console/` | The web console: FastAPI backend, Vue app in `console/web` |
| `services/` | Agents inside the firmware, flight-computer, world, link and render services |
| `scripts/` | Stack, build and check scripts |
| `docs/` | [Architecture](docs/architecture.md), [your first mission](docs/your_first_mission.md), [adding a scenario](docs/adding_a_scenario.md), [adding a sensor](docs/adding_a_sensor.md), [adding a spacecraft](docs/adding_a_spacecraft.md), [what the scenario decides](docs/what_the_scenario_rules.md), [data provenance](docs/data_provenance.md), [sign-in and roles](docs/auth.md), and the generated `ICD.xlsx` |
| `tests/` | Offline tests |
| `docker/` | Image recipes |
