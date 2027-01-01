# Architecture

orrery deploys as a fixed set of long-running services. Flying a scenario
starts processes inside them; it never creates, builds or removes a container.
The same set runs under Docker Compose (`compose.yml`) or as Kubernetes
workloads applied once, and nothing in orrery needs the Docker or Kubernetes
API. This page is the reference; the [README](../README.md) is the overview.

```mermaid
flowchart TB
  CONSOLE["console"] --> CONTROL
  CLI["python -m control"] --> CONTROL
  CONTROL["control<br/>plan, firmware, boot, fly, record"]
  CONTROL -- HTTP --> FIRMWARE["firmware<br/>builder + store"]
  CONTROL -- HTTP --> FSW["fsw-0..N<br/>cFS cores, K slots each"]
  CONTROL -- HTTP --> LINK["link<br/>space link per spacecraft"]
  CONTROL -- HTTP --> WORLD["world<br/>Basilisk + truth gateways"]
  CONTROL -- HTTP --> RENDER["render<br/>scryer"]
  COSMOS["COSMOS"] -- "ground ports" --> LINK -- "radio ports" --> FSW
  WORLD -- "access, light time,<br/>every tick" --> LINK
  WORLD <-- "sensor frames,<br/>effector commands" --> FSW
```

## Services

| Service | Image | Role |
| --- | --- | --- |
| `control` | `orrery-app` | Owns runs: plans a scenario, requests firmware, places spacecraft on flight slots, starts and watches every process, applies instructor commands, stops the run, keeps and grades its record. |
| `console` | `orrery-app` | Web UI and scenario editing; calls `control` for everything that flies ([console](../console/README.md)). |
| `firmware` | `orrery-firmware` | Builds a spacecraft's flight software from generated inputs and serves it by provenance stamp. |
| `fsw-<i>` | `orrery-fsw` | A flight computer: up to `ORRERY_FSW_SLOTS` cFS cores, each in its own workspace. |
| `world` | `orrery-app` | The Basilisk world of each run, and one truth gateway per spacecraft. |
| `link` | `orrery-app` | One link emulator per spacecraft (`sim/link_emulator.py`): the space link between COSMOS and the spacecraft's `gs_tcp` and `cf_tcp`. |
| `render` | `orrery-render` | One scryer per run with cameras, each on its own scene port; keeps the spacecraft model store. |

Every service except `console` and `control` runs an agent (`services/`): a
small stdlib HTTP server that starts, supervises and stops that service's
processes and reports their state and logs. Agents hold no run history;
`control` does.

`control` and `console` admit API requests by OIDC bearer token and role when
`ORRERY_OIDC_ISSUER` is set ([sign-in and roles](auth.md)); the console passes the
caller's token on to `control`. The agents and the world's and link's ports are
reached only on the deployment's network and take no token.

All images build from `docker/` with `docker compose build`. Every image
carries the EdsLib library compiled from the mission EDS, so an EDS change
needs the full `docker compose build`, not only the firmware image. Every image
carries orrery's code and bskforge at its pinned tag; `compose.dev.yml` mounts
this checkout and `../bskforge` over them, and `compose.gpu.yml` (through
`/dev/dri`) or `compose.nvidia.yml` (through the NVIDIA Container Toolkit) gives
`render` the host GPU. Wolfi's Mesa carries the lavapipe and radeon Vulkan
drivers, so `compose.gpu.yml` serves AMD GPUs; Intel GPUs fall back to lavapipe.

Every image builds from Chainguard's Wolfi base (`cgr.dev/chainguard/wolfi-base`),
pinned by digest. `orrery-app`, `orrery-fsw` and `orrery-render` are `FROM scratch`
with only the Wolfi packages they run: none has a package manager, and only
`orrery-fsw` has a shell (bash and busybox, for `container-start`).
`orrery-firmware` is the full build toolchain. `docker exec <container> python`
works in every image. For a shell beside any service, run a Wolfi container as
`orrery` in its namespaces; the service's filesystem is at `/proc/1/root`:

    docker run --rm -it --user 10001:10001 --pid container:orrery-world-1 \
        --network container:orrery-world-1 --volumes-from orrery-world-1 \
        cgr.dev/chainguard/wolfi-base sh

## Flight slots

A slot hosts one spacecraft. `fsw-<i>` owns slots `i*K … i*K+K-1`, where `K` is
its `ORRERY_FSW_SLOTS`; the default deployment offers 24 slots, 12 on each of
`fsw-0` and `fsw-1`. A run flies in a block of consecutive slots: spacecraft *n*
flies in slot `base + n` and uses the ports `sim/fleet.py` assigns to that slot.
The world takes `base` as `--port-base`, or as `--instance` for a lone spacecraft. The Fly dialog reserves the block
(`POST /api/reservations`) before the run starts, so the COSMOS plugin it offers
carries the run's ports; a launch without a reservation takes a free block too. A
scenario gets the block it had last when that block is free, so a COSMOS set up for
it keeps its ports. A reservation lapses 30 minutes after it was made or last renewed
(the open Fly dialog renews it), and a run holds its block until it ends.
`GET /api/ports` lists every slot with its ports and what holds it.

cFS cores share a container safely: OSAL names message queues by process id,
the PSP keys shared memory off files in the core's working directory, and each
core's ports are its own. A scenario with more spacecraft than slots is refused
before anything starts.

Runs fly side by side, each in its own block. The `world`, `link` and `render`
agents keep each run under `/runs/<run id>` with its own workspace, and `control`
removes it once the run's record is collected; `POST /reset` stops them all. The
renderer gives each run a scene port from `ORRERY_SCENE_PORT` (5556) up,
`ORRERY_RENDER_SCENES` of them, and the world dials that port. The CLI's verbs on
the active run need `--run ID` (or `ORRERY_RUN`) when more than one is active.

## A run

```mermaid
sequenceDiagram
  participant C as control
  participant F as firmware
  participant R as render
  participant L as link
  participant W as world
  participant S as fsw slots
  C->>C: plan: slots, ports, apps, tables, plugin
  C->>F: build or reuse each spacecraft's firmware
  C->>R: start (cameras only)
  C->>L: start one emulator per spacecraft
  C->>W: start the world
  C->>S: start each core on its build
  S-->>C: booted its own startup table
  loop every tick
    W->>S: sensor frames
    S-->>W: acks and effector commands
  end
  W-->>C: end of duration, or stop
  C->>C: collect the flight record, grade it
```

1. **Plan.** `control` validates the scenario, refuses it if it needs more
   slots than exist or if an `[[events]]` uplink names a command, function code
   or field the mission EDS lacks, and derives each spacecraft's app list,
   store sizes, firmware tables, startup table and ports. The Fly dialog builds
   the firmware first and offers the scenario's COSMOS plugin
   ([COSMOS follows the scenario](#cosmos-follows-the-scenario)).
2. **Firmware.** `control` requests each spacecraft's build from `firmware`.
3. **Boot.** `control` starts `render` (cameras only), the link emulators, the
   world and every core, and waits until each core reports its scenario
   startup table.
4. **Fly.** The world steps only when every core has acknowledged the tick.
   `control` watches every process; one that exits early fails the run.
5. **Finish.** The world ends at its duration, or at its next tick after a
   stop. `control` stops the rest, collects the [flight record](#flight-records),
   grades it and returns every agent to idle.

### Time

cFE TIME latches the simulation time of the newest sensor frame in place of the
host clock (`cfs_mission/mission/orrery_defs/clock/`), so onboard time does not
move between frames or while a run is paused. `tick_sch` sends the periodic
requests in `registry/schedule.toml` when a frame's sim time reaches each slot.
Housekeeping, FCS's sensor-stall watchdog, LC persistence and SC sequences all
follow simulation time. CF's wakeup and socket polling run on the host clock
([clocks](what_the_scenario_rules.md#clocks-for-scheduled-commands)).

`python -m control pause`, `resume` and `pace <rate|unpaced>` (and
`POST /api/runs/<id>/pause`, `/resume`, `/pace`) reach the world through its
run-control socket (`sim/run_control.py`) and apply at the next tick boundary.
A paused world withholds the next tick; the hold counts toward neither the ack
timeout nor the pace. Pace never changes what a tick computes, so the
trajectory digest is the same at any pace.

### Instructor commands and scenario events

`python -m control inject <vehicle> <component> <fault> [value]`, `clear`,
`note`, `contact`, `delay` and `resync` (and `POST /api/runs/<id>/inject`) reach
the same socket and apply at the next tick. Components take the scenario's names;
`GET /api/runs/<id>/components` lists them with their faults, and an unknown
target is refused naming the valid ones.

| Component kind | Faults |
| --- | --- |
| wheel | `fail`, `friction`, `torque_limit` |
| thruster | `stuck_on`, `stuck_off` |
| torquer | `fail`, `stuck` |
| imu | `bias`, `noise`, `dropout` |
| star tracker, sun sensor, magnetometer, GNSS, relative navigation | `bias`, `noise`, `dropout`, `stuck` |
| navigation (a craft with `[spacecraft.fsw.estimator.errors]`) | `bias`, `noise`, `drift` |
| joint (on the spacecraft that docks) | `jam` |
| battery, solar array | `degrade` |
| PDU switch | `stuck`, `stuck_on` |
| payload instrument | `stuck_off` |
| payload storage | `partition_fail` |
| fsw | `app_kill`, `processor_reset`, `power_on_reset`, `memory_upset` |

Wheel, sun sensor, magnetometer and battery faults use Basilisk's own fault
states; sensor bias, noise and dropout apply where orrery packs the sensor
frame; a stuck thruster overrides the burn the flight software commands.
`fsw app_kill` has `bsk_link` delete the app through cFE ES; `fsw memory_upset`
has it flip one bit of a table's active buffer; `fsw processor_reset` and `fsw
power_on_reset` make `control` restart the slot with that cFE reset type.

A scenario's `[[events]]` (`sim/scenario_events.py`) schedule the same commands
at a simulated time or on a condition, plus `uplink` (a command packet with its
payload fields by EDS name) and `pointing` (a mode by name with its `params`).
They apply at the start of the boundary, before live commands. Every applied
command is written to the world log and to `events.jsonl` with its tick and
`source` (`scenario` or `instructor`); `GET /api/runs/<id>/timeline` returns
them with the events not yet fired. bskforge never sees `[[events]]` or
`[[objectives]]`: a scenario lists them in `external_sections`, and orrery
removes them before validating the rest.

An instructor may also set a command for later: `{"kind": "later", "at": T, "action": {...}}`
fires `action` at `T` simulated seconds from the start of the run, and `in_s` counts from the
tick it is taken. The world checks the action when it is set, refuses a time that has passed,
and answers with an id; `{"kind": "cancel", "id": ...}` drops it before it fires. It applies
after the boundary's scenario events, and is logged with source `instructor` and its id under
`queued`, or with its reason when refused. `GET /api/runs/<id>/timeline` lists these under
`queued`, and `GET /api/runs/<id>/commands` lists the ground commands each spacecraft takes,
read from the mission EDS for the apps it runs.

A plan flown on the run ([forward prediction](forward-prediction.md#flying-a-plan-on-the-run))
adds `burn` commands to the same timeline with `schedule`, after the boundary's events;
`withdraw` drops those not yet due. They are logged with source `plan`, and a refused one
is logged with its reason.

### Spacecraft models

`[spacecraft.viz] model_key` names the model a spacecraft's cameras see it as.
A hinge or body stage with its own `viz` table (`model`, `offset`,
`rotation_deg`, `scale`, `color`) is drawn as a part of its spacecraft, at the
pose the simulation gives it; a part without one is not drawn. Its `model` is
a name from the same store.
The render service keeps a model store (`services/models.py`) in its volume:

- **Uploads** come from the console's Models page or the block form, as one
  `.obj` with the `.mtl` files and textures it names, or one glTF 2.0 model
  (`.glb`, or `.gltf` with its `.bin` and images), side by side. The store
  refuses a set scryer cannot draw (a path in `mtllib` or `map_Kd`, a file the
  set lacks, bad faces, more than 64 MiB) and warns of a size that suggests
  millimetres. It keeps each set by content hash, with a name pointing at it.
- **glTF is converted to OBJ on upload** (`services/gltf.py`), and the glTF
  stays in the set beside the result. Node transforms are applied, and glTF's
  +Y up becomes body +Z. Base colour, metal, roughness, normal and emissive
  maps go into the MTL. Compressed meshes (Draco, meshopt) are refused;
  occlusion maps, animations and skins are left out with a warning.
- **Examples** are the `.obj` files in `docker/render-assets/`, built into the
  render image and listed read-only; scryer's own `bsksat`, `6usat`, `3usat`
  and the `cube`, `cylinder` and `sphere` primitives need no file.
- **A run pins its models.** `control` sends the scenario's model keys and part
  models when it starts the renderer. A key the store lacks refuses the run. A run naming an
  upload gets its own assets directory holding copies of those sets, with a
  `MANIFEST` written for them, so replacing an upload mid-run changes nothing.
  The flight record's `renderer.json` names scryer's build and each model's
  library and hash.

Coordinates are metres in body axes. scryer mirrors every OBJ through `y = 0`
when it loads it, and the console's preview draws it the same way.

scryer draws each material with its `Kd` colour or `map_Kd` image. A material
declaring `Pr` or `Pm` (roughness, metalness) or their maps is shaded with
glTF's metal-roughness model under the sun. A `norm` map, or a colour
`map_Bump`, bends the surface normal. `Ke` and `map_Ke` glow, even in eclipse.
A material with none of these is lit by its diffuse colour alone.

`GET /api/models` lists the store; `GET /api/models/<name>` and
`/api/models/<name>/files/<file>` serve one model and its files;
`PUT /api/models/<name>` with `{"files": {name: base64}}` stores a set, and
`DELETE` removes it. Changing the store needs the author role.

### MuJoCo models

A `[[mujoco]]` block flies a multi-body MuJoCo model. Its `model` names a model
from the MuJoCo model library as `"<name>.xml"`; a path is refused when the run
is planned and marked in the editor. The world service keeps the library
(`services/mjcf.py`) in its volume, because the world loads the files and its
image carries Basilisk's MuJoCo:

- **Uploads** come from the Models page or the scenario form, as one MJCF file
  holding the whole model. The library refuses an `<include>`, any element
  naming another file (a mesh, texture or height field), a DOCTYPE, and files
  over 4 MiB. It then loads the model with Basilisk's MuJoCo in a child process
  (`sim/mjcf_layout.py`) and refuses one MuJoCo rejects, with MuJoCo's message.
  A file that crashes MuJoCo is refused the same way.
- **The layout** MuJoCo gives the model at its starting pose is kept with it:
  every body, and every geom's place, shape, size and colour in the model's
  frame. The console's preview draws that layout. Boxes, spheres, cylinders,
  capsules and ellipsoids are drawn in camera images; capsules lose their
  rounded ends there. Other geoms, and geoms on the world body, fly but are not
  drawn, and the library warns of them.
- **Examples** are the `.xml` files in `sim/mujoco_examples/`, listed read-only.
- **A run pins its models.** `control` sends the scenes' model names when it
  starts the world. A name the library lacks refuses the run. The world copies
  each model beside the scenario as `<name>.xml`, where bskforge's relative
  path finds it, so the same scenario runs under bskforge alone with the file
  beside it. The flight record's `mujoco.json` names each model's library and
  hash.

`GET /api/mujoco` lists the library; `GET /api/mujoco/<name>`,
`/api/mujoco/<name>/layout` and `/api/mujoco/<name>/model.xml` serve one model,
its layout and its file; `PUT /api/mujoco/<name>` with `{"xml": text}` stores a
model, and `DELETE` removes it. Changing the library needs the author role.

### Flight records

A record, `flights/<scenario>-<time>/` in `control`'s volume, holds:

| File | Contents |
| --- | --- |
| `report.json` | run status, trajectory digest, run options, Basilisk and bskforge versions, and grade; for a repeat, how it compares with its original |
| `events.jsonl` | every instructor and scenario command, with its tick |
| `samples.jsonl` | each spacecraft's truth, FCS and pointing mode, pointing error, momentum, module telemetry, every tick (`sim/samples.py`) |
| `onboard/<vehicle>.log`, `link/<vehicle>.log` | flight software and link logs |
| `link/<vehicle>.commands.jsonl` | every command the ground station sent, whoever wrote it: its count, the sim time and link order it was sent under, the tick it landed on, and the packet in hex |
| `firmware.json`, `renderer.json` | each spacecraft's firmware stamp; scryer's build and the spacecraft models the run pinned |
| `mujoco.json` | the library and hash of each MuJoCo model the run flew, when it flew any |
| `downlink/<vehicle>/` | files the ground station received over CFDP |
| track, world log, frames | the flight track, the world's log, camera frames |

`GET /api/flights/<name>/archive` returns the whole record as one zip, and
`GET /api/runs/<id>/archive` a finished run's files (scenario snapshot, rendered
frames, track, logs) under `run/` with its record beside it; the Flight and Run
pages offer both to instructors as Download. Symlinks are left out, so an archive holds only the
record's own files. `POST /api/flights` takes either zip back, on this orrery or
another (Upload a record, on the Runs page). It adds the one record folder in the
zip once its paths, size and `report.json` pass, and refuses a name it already
holds; the `run/` files are not kept. An uploaded record's stored grade is as sent:
`GET /api/flights/<name>/grade?fresh=true` grades it from its own data.

`python -m control repeat <flight>` (`POST /api/flights/<name>/repeat`) flies a
record again. The repeat (`control/repeat.py`) flies the record's scenario for the
same simulated time, with the operators' faults, link changes and ground commands
added as events at their recorded times; a scenario's own events fire by
themselves. It runs unpaced unless `--pace` is given, and leaves pauses and pace
changes out. When it ends, control compares the two truth tracks bit for bit and
the tick each command landed on, and writes the result under `repeat` in
`report.json`, naming any spacecraft whose firmware differs and any change of Basilisk
or bskforge version; the command exits 1 unless they match. CFDP uploads are not
recorded, so a repeat leaves them out, and a flight computer reset takes wall
time, so ticks after one may differ. The command names both when they apply.

`control` grades the record against the scenario's `[[objectives]]`
(`sim/objectives.py`, `sim/grading.py`); the grade reads only the record, so
the same record always gets the same grade. `sim/debrief.py` builds the
debrief timeline from the same record and `registry/limits.toml`.

The world records the flight track (`sim/track.py`) from Basilisk message
recorders on the dynamics task, one row per dynamics step: each spacecraft's
inertial state and attitude, the Earth's orientation, the Sun and, when the
ephemeris has it, the Moon. Visualize asks `control` for exact rows around the
time it shows, and for trails reduced to the steps a line needs to stay within
half a pixel. Its Cameras panel plays each camera on the same clock: the renderer
names every frame `<n>-t<seconds>-cam<id>.png` with the sim time it shows, and the
panel shows each camera's last frame at or before the time shown. Agents return
logs, reports and frames over HTTP, so no two services share a volume.

## Flight software

The `firmware` service owns the cFS source, the pinned cFS core and every build
tree. A request names a spacecraft and carries its generated inputs: app list,
store sizes and table defaults from the scenario. The service computes the
provenance stamp (`scripts/firmware.sh`) over those inputs, the cFS source and pin,
and the compiler's target and version, builds only when its store has no
build with that stamp, and answers with the stamp. A build is named by its
inputs, not by the spacecraft, so spacecraft with the same app list and table
defaults share one build; the flight slot gives each its name at boot.
`ORRERY_FIRMWARE_WORKERS` builds (default 2) run at once, each against its own
copy of the mission sources.

The store holds installed flight software only (`exe/`), never a tree that has
flown. A slot downloads `GET /firmware/<stamp>.tar.gz` into a fresh workspace,
adds the spacecraft's startup table and starts the core, so every flight starts
with an empty onboard store.

### Tuning FCS with tables

FCS reads its configuration from three cFE tables:

| Table | Holds |
| --- | --- |
| `FCS.Gains` | `Kp` |
| `FCS.Limits` | `WheelLimit`, `SensorStallBeats`, `OnboardMaxAge`, `BurnMaxForceN`, `BurnMaxDurationS`, the slew bounds `SlewDoneDeg`, `SlewDoneRateDps`, `SlewTimeoutS`, `SlewRearmDeg`, and `PropArmTimeoutS` ([critical commands](#critical-commands)) |
| `FCS.Momentum` | detumble and unload gains and thresholds ([momentum](#momentum-management)) |

Each build carries default images computed from the scenario
(`python -m sim.fsw_tables defaults --scenario S --vehicle V` prints them), and
they are inputs to the provenance stamp. To change a value in flight:

1. Write the fields in TOML, e.g. `[FCS.Limits]` with `WheelLimit = 400.0`, then
   `python -m sim.fsw_tables build retune.toml --out out/`. The build refuses
   any value the flight validator would refuse.
2. Upload: `python -m sim.cf_put --put out/fcs_limits.tbl /cf/fcs_limits_new.tbl`.
3. In COSMOS send `CFE_TBL_LOAD` with that path, then `CFE_TBL_VALIDATE`
   (`ACTIVE_TABLE_FLAG` 0, `TABLE_NAME` `FCS.Limits`). A refusal names the field
   and value; clear it with `CFE_TBL_ABORT_LOAD`.
4. `CFE_TBL_ACTIVATE`. FCS reports `FCS.Limits in force from frame N`, and
   `FCS_HK_TLM` shows the new `LIMITS_CRC` and `LIMITS_UPDATES`.
5. To read back, send `CFE_TBL_DUMP` (`ACTIVE_TABLE_FLAG` 1) to a `/cf` path,
   downlink it with `FCS_CFDP_DOWN`, and run `python -m sim.fsw_tables show FILE`.

The `fcs_table_load` procedure does steps 1 to 4 from COSMOS.

FCS, EPS, THERMAL, PAYLOAD and GS_TCP keep their tables in the critical data
store (CDS), and so does LC: a processor reset, or HS restarting the app, keeps
the image last activated, and the app reports `FCS.Gains recovered from the
critical data store`. A power-on reset clears the CDS and loads the defaults.
FCS also keeps its control mode there: after a processor reset it resumes
ENABLED, or SAFE (DETUMBLE resumes as SAFE). SC keeps nothing; its boot RTS
runs again. The world holds the pointing mode in force, so it survives either
reset.

### Pointing modes and authority

Two commands decide how the wheels move. `FCS_SET_CONTROL_MODE` decides who
drives them: the onboard controller (`ENABLE`) or FCS rate damping from the
ground (`DISABLE`). `FCS_SET_POINTING` decides which reference the onboard
controller follows: one of the scenario's `[[spacecraft.fsw.modes]]`, numbered
1..N in file order, with its runtime parameters in the `Params` slots
(`sim/pointing_modes.py`). A mode can change while the ground holds the wheels;
it takes effect when the controller gets them back.

FCS checks the mode id, the parameter count and each value against the
vehicle's catalogue, generated into `orrery_tables.h`. An accepted request is
staged, sent to the world on the next frame and applied at that tick boundary
(`pointing mode N (name) in force`). `BSK_LINK_GUIDANCE_STATE_TLM` reports the
active mode, attitude and rate error, and whether the controller is engaged.
While it is, FCS reports `slew complete` inside `SlewDoneDeg` and
`SlewDoneRateDps`, and `pointing not converging` after `SlewTimeoutS` outside
them; a completed slew re-arms only past `SlewDoneDeg + SlewRearmDeg`.

A vehicle carries up to six wheels (`BSK_LINK_MAX_WHEELS`) with any spin axes.
FCS rate damping commands a body torque, which the world spreads over the spin
axes with the minimum-norm allocation `u = -Gsᵀ(Gs Gsᵀ)⁻¹ T`.
`lesson_wheel_failure_pyramid` flies four canted wheels.

### Momentum management

A vehicle with an `mtb` effector carries up to six magnetorquer rods
(`BSK_LINK_MAX_TORQUERS`). Each tick the world writes the rods' command from
their owner: a Basilisk law the scenario declares
(`[spacecraft.fsw.momentum_management]`), or FCS's
`BSK_LINK_DIPOLE_COMMAND_TLM`. Each rod is then faulted and clamped to its
`max_dipole`; `BSK_LINK_TORQUER_STATE_TLM` reports the applied dipoles and the
owner. Control mode 3 (`MOMENTUM`) hands the rods to FCS. Thruster momentum
dumping is refused: the nozzles belong to FCS burns and station-keeping.

FCS runs two laws on the rods from the magnetometer reading:

- **DETUMBLE** (`DetumbleCmd`): B-dot, dipole = `-BdotGain · dB/dt`, scaled so
  no rod exceeds its rating. The wheels hold zero torque. Once the gyro rate
  stays under `DetumbleExitRateDps` for `DetumbleExitFrames` frames, FCS enters
  SAFE.
- **Unload** (`UnloadStartCmd`, `UnloadStopCmd`): dipole `m = B × τ / |B|²` with
  `τ = -UnloadGain · (h - UnloadTargetNms)`, while onboard control holds the
  attitude. It stops within `UnloadStopNms` of the target and refuses to start
  while `UnloadEnable` is 0 or in DETUMBLE.

`FCS.Momentum` holds the gains and thresholds. `FCS_HK_TLM` carries
`BODY_RATE_DPS`, `WHEEL_MOMENTUM_NMS`, `UNLOAD_STATE` and the last
`DIPOLE_CMD`; the `detumble` and `momentum_unload` procedures drive both laws.

### Fault protection

FCS keeps only the checks that must act on the frame that shows the fault: the
wheel trip at `WheelLimit` and the stall watchdog. Every other check is an LC
rule. A scenario's `[fault_protection.<vehicle>]` turns the rules in
`registry/fault_protection.toml` on for that vehicle and may override a rule's
`threshold`, `persistence` or `enabled`. Such a vehicle runs NASA LC; its
watchpoint and actionpoint tables and SC's six RTSs are generated into
`orrery_tables.h`.

```mermaid
flowchart LR
  FCS["FCS<br/>FCS_MON_TLM each frame"] --> LC["LC<br/>samples actionpoints"]
  LC -- "wheel overspeed,<br/>not converging,<br/>sensor stale" --> R3["RTS 3"]
  LC -- "command loss" --> R4["RTS 4"]
  LC -- "high rate" --> R5["RTS 5"]
  LC -- "momentum high" --> R6["RTS 6"]
  R3 --> SAFE["FCS SafeCmd<br/>SAFE, sun_safe if declared"]
  R4 --> SAFE
  R5 --> DET["FCS DetumbleCmd"]
  R6 --> UNL["FCS UnloadStartCmd"]
```

| Rule | Default | Starts |
| --- | --- | --- |
| wheel overspeed, pointing not converging, sensor stale | on | RTS 3: `SafeCmd` |
| command loss | off | RTS 4: `SafeCmd` |
| high body rate | off | RTS 5: `DetumbleCmd` |
| high wheel momentum | off | RTS 6: `UnloadStartCmd` |

RTS 1 (power-on) and RTS 2 (processor reset) enable RTS 3 to 6 and set LC
active. `momentum_high` watches half of one wheel's capacity and fires once per
unload. SAFE stops FCS torque; on a vehicle with a `sun_safe` mode it also hands
the wheels to the controller in `sun_safe`. The ground ends SAFE with
`FCS_SET_POINTING` or, without a safe mode, `EnableCmd`; a fired actionpoint is
PASSIVE until the ground re-arms it.

`python -m sim.fault_protection show --scenario S --vehicle V` lists a vehicle's
actionpoints; `build ... --set RULE.KEY=VALUE` writes LC table images
(`LC.LC_WDT`, `LC.LC_ADT`) for a ground load.

### Health and safety

Every spacecraft runs NASA HS. Each row of `registry/apps.toml` names a
`health` action, and `codegen/emit_tables.py` writes HS's tables from the apps
the spacecraft runs: `restart` sends ES `START_APP` with the row's boot fields
(a message action, which also brings back an app ES deleted), `processor_reset`
resets the processor (tick_sch, fcs, and gs_tcp, whose sockets outlive it),
`event` only reports. CF and cf_tcp run on the host clock and go unmonitored.
tick_sch wakes HS once a simulated second; an app that has not run for 10
cycles gets its action, once, until the ground re-enables app monitoring
(`HS_CMD` `EnableAppMonCmd`). HS reports CPU
utilisation and each app's execution count in `HS_HK_TLM`; its aliveness
output, CPU hogging check and event monitor are off.

Each HS cycle services the flight computer's watchdog. HS's watchdog calls
reach `orrery_watchdog.c`, and bsk_link reports the state ahead of every step
ack; the world times it in simulated seconds and, 10 s after the last service,
logs a processor reset with source `watchdog`, which control carries out. A
core that exits on a reset cFE asked for (HS, ES `RESTART`, an exception)
reboots on the same workspace, started by its flight computer.

`inject <vehicle> fsw app_kill --app <app>` deletes an app; `fsw
processor_reset` and `fsw power_on_reset` reset the core, keeping or clearing
the CDS. `lesson_health_safety` kills obc_hk, eps, HS itself and gs_tcp in turn.

### Memory management

A vehicle with `[memory.<vehicle>]` (`sim/memory.py`) runs NASA MM, MD and CS.
MM peeks, pokes, loads, fills and dumps memory for the ground; MD samples up to
four dwell tables of addresses into `MD_DWELL_TLM`, which the ground loads at run
time. CS checksums the cFE core's code and each table the section names
(`tables`, the FCS, tick_sch and gs_tcp tables by default; `core = false` drops the
core), finding each table by name every pass. tick_sch sends CS a background cycle
once a simulated second, and each cycle checksums 256 KiB. CS compares every
checksum with the first it computed: a change sends `Checksum Failure` (error
event) and counts in `CS_HK_TLM` `TABLES_CSERR_COUNTER` or `CFE_CORE_CSERR_COUNTER`,
at every pass until the memory matches again. Loading a table with new contents
is a miscompare too, until the ground sends `CS_RECOMPUTE_BASELINE_TABLE`, so the
apps run only where a scenario asks for them. CS's events can feed LC
watchpoints like any other telemetry.

pc-linux bounds what CS covers. The PSP has no kernel text segment, so the OS
code checksum is off; OSAL's loader reports no module addresses, so CS's app
table is empty; and the PSP maps EEPROM where it likes, so CS's EEPROM and
memory tables are empty and the ground fills them with addresses it reads from
the running core. The PSP's `ram_direct` module gives MM its RAM access
(`default_pspconfig.cmake`). MM checks addresses against the PSP's RAM range, which on
pc-linux is the whole address space, so it refuses none: the ground takes addresses
from telemetry such as the table registry (`CFE_TBL_SEND_REGISTRY`).

`inject <vehicle> fsw memory_upset --table FCS.Limits --offset 5 --bit 0` flips
one bit of the table's active buffer through bsk_link, as a single-event upset
in the memory that holds it. Table services and the owning app do not notice;
the app reads the changed value at once, and CS reports the table at its next
pass. A reload from the table's file (`CFE_TBL_CMD` `LoadCmd`, `ValidateCmd`,
`ActivateCmd`) restores the contents CS took at boot, and so does a processor
reset, which restores a critical table from the copy cFE wrote to the CDS at its
last activation. The upset models a bit flip in table memory, not
in code, registers or the EDAC that would correct it on hardware.
`lesson_memory_upset` flips a bit of FCS.Limits and grades the reload with a
`checksum` objective.

### Power and thermal

A scenario's `[pdu.<vehicle>]` puts the vehicle's loads on named switches of a
simulated power distribution unit (`sim/pdu.py`): the flight computer
(`housekeeping`), `wheels`, `torquers`, `camera`, `transponder`, `payload`,
`heater` and plain `load` switches, each carrying a
`[[spacecraft.power.loads.devices]]` draw. An open switch stops the draw and
the function: unpowered wheels spin down, torquers apply no dipole, the camera
takes no frames, the link goes dark (`NO TRANSPONDER`), and a heater stops
warming its node.

A `load` switch can carry one of the vehicle's `[[spacecraft.modules]]` in place of
a device: `module = "scanner"`, with the module in `[spacecraft.power.loads]
modules`. The module is a Basilisk power node, from a pack or from Basilisk. The
switch writes its `nodeStatusInMsg`; the module stops itself and its draw.

The world publishes `BSK_LINK_PDU_STATE_TLM` every frame and applies switch
commands at tick boundaries. When the battery is empty and the bus draws more
than the array gives, the undervoltage cutoff opens every non-essential switch;
it releases at `cutoff_release` charge.

Two apps run on such a vehicle:

- **`eps`** owns the PDU. It sends the ground's `EPS_SWITCH` commands (an
  essential switch needs `ARM` first; the flight computer's switch never
  opens), sheds loads in `EPS.Shed` priority order below each switch's
  threshold, closes them above its restore threshold, and reports the bus in
  `EPS_HK_TLM`. With shedding on, a switch the cutoff opened joins the shed set.
  With shedding off it waits for the ground unless `EPS.Shed` `CutoffRestore`
  (the scenario's `cutoff_restore`, default off) is set.
- **`thermal`** runs one thermostat per `THERMAL.Setpoints` heater and asks
  `eps` to switch it; `eps` refuses to close a heater it holds shed.

The `load_shed`, `power_up` and `heater_control` procedures drive both from
COSMOS.

### Recorder, payload and downlink

```mermaid
flowchart LR
  PKT["packets on the bus"] --> DS["DS<br/>records to /cf/rec/"]
  DS -- "closes at max_bytes<br/>or max_age_s" --> DOWN["/cf/down/"]
  PL["payload app<br/>collects while pointed"] --> PROD["/cf/products/"]
  DOWN --> CF["CF class 2"]
  PROD --> CF
  CF -- "in contact" --> LINK["link emulator"]
  LINK --> ENG["COSMOS CFDP engine"]
  LINK --> ARCH["flight record<br/>downlink/&lt;vehicle&gt;/"]
```

A scenario's `[recorder.<vehicle>]` runs NASA DS, FM and HK. Each file entry
becomes a DS destination that records its named packets (one in `every`) into
`/cf/rec/` and closes the file at `max_bytes` or `max_age_s` into `/cf/down/`.
FM lists, deletes and reports free space. HK builds `OBC_SUMMARY_TLM` from copy
tables generated from `registry/summary.toml`.

After a pass the `playback` procedure sends `DS_CMD` CLOSE_ALL and
`CF_PLAYBACK_DIR` for `/cf/down/` with class 2. The link service keeps each
delivered file in the flight record, and `python -m sim.playback` (or
`control recorded`) decodes them, so the debrief shows telemetry from out of
contact at its onboard time.

`[payload.<vehicle>]` flies an imager: the world gives the vehicle a bskforge
`[spacecraft.data]` section, a `simpleInstrument` named `payload` writing a
`partitionedStorageUnit` with one partition per target, and the payload switches
that instrument. It draws power through a PDU switch of kind `payload`, so the
vehicle declares no `[spacecraft.data]` of its own. The `payload` app collects on `PAYLOAD_COLLECT` only
while FCS holds the target's pointing mode with an attitude error within
`max_error_deg`, and stops on pointing lost, full storage, power lost,
`max_collect_s` or `PAYLOAD_CMD` STOP. Each collection becomes
`/cf/products/<target>_<n>.img`; once CF has delivered and deleted it, the app
frees its bits.

CF's class 2 timers (`orrery_defs/tables/cf_def_config.c`) retry ACK and NAK
every 5 s up to 12 times with a 120 s inactivity limit, plus twice the
scenario's longest round trip ([delay](#light-time-delay)). They count CF
wakeups at 10 Hz of host time, so a paused or slowed run shortens the outage
they ride out.

### Module telemetry

A `[[telemetry.<vehicle>]]` set names an output message of a module the
scenario adds by class; each set travels as one `BSK_LINK/ModuleTelemetry`
frame per tick (at most 32 values, 8 sets per spacecraft). The firmware does
not change with the sets; the scenario's COSMOS plugin names the values
([adding a scenario](adding_a_scenario.md#telemetry-from-a-module-added-by-class)).

### Module commands

A `[[commands.<vehicle>]]` set names an input message of the same modules and
parts. The ground sends `BSK_LINK_MODULE_COMMAND` with the set's id and values;
bsk_link checks its shape and forwards it as one `BSK_LINK/ModuleCommand` frame,
stamped with the newest sensor frame, and the world writes it to the input at the
next tick boundary. The firmware does not change with the sets; the scenario's
COSMOS plugin has one `MODULE_<SET>` command per set
([adding a scenario](adding_a_scenario.md#commands-to-a-module-input)).

## Ground link

Services find each other by name (`world`, `link`, `render`, `fsw-0`, …). The
world binds each spacecraft's simulation link, and a slot's core connects to
`tcp://world:<port>`.

The `link` service publishes every slot's ground ports to the host (downlink
`5050+2n`, uplink `5051+2n`, CFDP `5060` for slot 0 and `5300+n` for the rest),
where COSMOS's `SAT_<NAME>_INT` and `CFDP_<NAME>_INT` interfaces dial them. Each
emulator dials its spacecraft's `gs_tcp` (`5400+2n`, `5401+2n`) and `cf_tcp`
(`5500+n`) on the flight computer, which publishes no ports. It reads the
world's access row from the truth channel (`5590+20n`) once per tick and
publishes its own state (`5592+20n`), which the truth gateway relays as
`LINK_STATE_TLM`.

```mermaid
flowchart LR
  subgraph UP["uplink"]
    direction LR
    C1["COSMOS"] --> N1["number with the<br/>ground command count"] --> G1{"open?"} --> F1["in flight"] --> S1["gs_tcp / cf_tcp"]
  end
  subgraph DOWN["downlink"]
    direction LR
    S2["gs_tcp / cf_tcp"] --> G2{"open?"} --> T2["transmitter buffer"] --> F2["in flight"] --> C2["COSMOS"]
  end
```

### Contact and link modes

A frame is judged when it is complete, by the newest tick the emulator has
read; with the link closed it is dropped, never queued. `python -m control
contact <vehicle> <mode>` sets the mode (`enforce`, `force-link`, `outage`,
`uplink-loss`, `downlink-loss`) in the world, which sends each emulator a
`LINK_ORDER` ahead of every access row; the mode takes effect at the next tick.
While the run is paused the emulator stops reading the ground's sockets, so
commands sent meanwhile cross in order on resume. CFDP PDUs cross the same way,
so a transfer stalls in an outage and CF's retransmission finishes it.

### Ground command count

The emulator is the ground station: it puts the vehicle's ground command count
on every command it sends, whichever client wrote it, so COSMOS, procedures and
scenario uplinks share one count per vehicle. A command dropped out of contact
spends its count, so the spacecraft refuses the next one until the ground
resyncs: `GS_TCP_RESYNC` from any client, or `python -m control resync
<vehicle>`, which has the station send it at the next tick.

### Downlink rate

A station link's `rate_steps` caps the downlink at the rate of the highest step
whose margin over `min_cnr_db` holds. The emulator earns bits at that rate each
tick: telemetry beyond a 32 KiB transmitter buffer is dropped, CFDP PDUs wait,
and the queue is dropped at loss of signal. `gs_tcp`'s `GS_TCP.Filter` table
sends each telemetry packet one in N or not at all.

### Light-time delay

Every frame and PDU is in flight for the one-way delay: the light time over the
slant range to the best station, which the world puts in each access row
(`LightTimeS`), or the instructor's override. A frame is stamped to arrive at
its sim time plus the delay, never before the frame ahead of it, and released
on the first tick that reaches it; frames in flight arrive whatever the link
does meanwhile. A pause freezes frames in flight and the pace scales them.

A command lands only at the start of a tick, and at the earliest on the tick
after it is sent, even with no delay. On a tick that reaches an uplink arrival,
the world orders the landing and waits until the emulator reports it released
and `gs_tcp` has receipted it, so the command is on the bus before that tick's
sensor frame. A command that arrives too late for the world to hear of it
before a tick lands on the next one, and the record counts it as sent a tick
later. The same commands sent at the recorded times land on the same ticks,
whatever the pace. `gs_tcp` answers each read on its radio uplink with the frames it has
read, and `LinkState.UplinkUnconfirmed` counts frames handed to it and not yet
receipted. A scripted uplink or resync waits the same way, at most 2 s. The truth stream is never
delayed. `python -m control delay <vehicle> --fixed <s> | --scale <k>` overrides
the delay from the next tick (`--scale 0` turns it off; neither option restores
the light time), and the console's link panel shows the delay in force. CF's
and the COSMOS CFDP engine's timers grow by twice the longest round trip the
scenario's orbits allow (`sim/light_time.py`), which makes it a firmware input.

### Crosslinks

A `[crosslink.<name>]` section names a bskforge `[[comm_links]]` crosslink and
the transmitter telemetry it relays (`relay`, up to 16 packets per receiver),
with `max_range_km` (default 2000). Both ends start NASA's SBN with two
orrery modules, which SBN loads from its configuration table: `sbn_link`, a
protocol module that listens on `5540+n` (`ORRERY_XLINK_PORT`) and takes its frames from the link
service, and `sbn_f_xlink`, a filter that sends only the named packets. The
transmitter subscribes to a relayed packet only when the receiver asks for
its relay id, so no other topic crosses. The receiver republishes each packet
under its relay id (`0x0860` onward, in `gs_tcp`'s table), and its downlink
carries it to COSMOS as `RELAY_<TX>_<PACKET>` on the receiver's target. Each
core boots with its place in the scenario + 1 as processor id, which SBN uses
to tell peers apart: the ids are in the firmware, which any slot can fly.

```mermaid
flowchart LR
  D["deputy SB"] --> FS["sbn_f_xlink<br/>send rows"] --> L1["sbn_link"] --> R{"crosslink router<br/>up?"} --> F["in flight<br/>one-way light time"] --> L2["sbn_link"] --> FR["sbn_f_xlink<br/>relay id"] --> C["chief SB"] --> G["gs_tcp"]
  W["world, every tick:<br/>range, occlusion, mode"] -.-> R
```

The link service runs `sim.crosslink_router`, which dials both ends and
greets each with the processor id of the far end. Each tick the world puts an
`XLINK_GEOMETRY` row on the transmitter's truth channel ahead of the link
order: the range, the light time, whether the ends are within `max_range_km`,
whether the central body (its equatorial radius plus 100 km) blocks the line
between them, and the instructor's mode. A relayed packet read while the link
is up is in flight for the light time and released on the first tick that
reaches it; while the link is down it is dropped. SBN's protocol and
subscription messages wait for the link instead, since SBN sends them once per
connection. The router publishes `CrosslinkState` on `5593+20n` of the
transmitter, which its truth gateway relays as `CROSSLINK_STATE_TLM`, and logs
every relayed packet it delivers for the `relay` objective.

`python -m control crosslink <name> <mode>` sets `enforce`, `force-link` or
`outage` from the next tick, as the `crosslink` event action does. SBN polls
its sockets on the host clock, so a relayed packet reaches the receiver's bus
at a time the host decides; relayed telemetry feeds no control loop, so the
trajectory does not depend on it. SBN publishes no EDS, so its housekeeping is
not in COSMOS and it has no commands in `registry/commands.toml`.

## Ground tools

`control` passes slot requests through to the flight computers
(`/api/slots/<n>`, `/log`, `/sha256`, `/restart`), so ground-side checks such as
`scripts/mission.sh` read a spacecraft's log and onboard files, and power-cycle
its core, without access to any container. A restart keeps the slot's
workspace, so the onboard store and the CDS survive it.

### Limits and procedures

COSMOS limits are generated from `registry/limits.toml`: state colours for
enumerated items (FCS `MODE` `SAFE` is red) and bounds
`[red_low, yellow_low, yellow_high, red_high]` for the rest. A rule with a
`scale` follows the scenario: wheel speeds are fractions of the slowest wheel's
`max_speed`, and fuel is a fraction of the loaded `fuel_mass`. Error and refusal
counters go yellow at their first count. On a vehicle with fault protection, LC
housekeeping gains `AP<n>_<RULE>_STATE` and `_RESULT` items per rule; send
`LC_SEND_HK` to refresh them. To change a limit, edit the registry row (or the
scenario), then download and install the plugin again before you fly.

Each vehicle's Script Runner procedures are generated from
`codegen/procedures/`; `python -m sim.run_procedure SAT_CHIEF contact_pass`
runs one without the browser.

| Procedure | Does | Environment |
| --- | --- | --- |
| `contact_pass` | at AOS: resyncs the command count, proves a NOOP, lists out-of-limits items | |
| `safe_mode_entry`, `safe_mode_recovery` | sends `SafeCmd`; ends SAFE and re-arms cleared actionpoints | |
| `wheel_check` | each wheel's margin to its limits and the FCS trip point | |
| `fcs_table_load` | builds, uploads, loads, validates and activates an FCS table | `FCS_TABLE`, `FCS_TABLE_VALUES` |
| `set_pointing` | sends a mode by name | `POINTING_MODE`, `POINTING_PARAMS`, `POINTING_WAIT_S` |
| `detumble`, `momentum_unload` | enters DETUMBLE and waits for SAFE; runs an unload | `UNLOAD_STOP=1` stops one |
| `lc_control` | shows, enables or disables actionpoints, or resets LC counters | `LC_ACTION`, `LC_RULE` |
| `load_shed`, `power_up`, `heater_control` | power and heater operations | |
| `playback` | closes recorder files and plays them back over CFDP | |
| `collect`, `downlink_products` | payload collection and product downlink | |
| `memory_inspect` | reads a table with `MM_PEEK`, names bits that differ from the build default, optionally reloads it | `MEM_TABLE`, `MEM_REPAIR=1` |

### Critical commands

`registry/commands.toml` lists the commands an operator confirms in COSMOS and the
telemetry some of them need first. `codegen/eds2cosmos` writes `HAZARDOUS` on each
listed command, function code or parameter state, so Command Sender and Script
Runner ask before sending. A row with a `prerequisite` gets a `VALIDATOR` line in
the vehicle's defs (`codegen/emit_commands.py`): the target's interface runs
`lib/orrery_prerequisite.py` before sending and refuses the command, naming what
to do, until telemetry shows the needed state.

| Command | Confirmed | Sent when |
| --- | --- | --- |
| `FCS_BURN` | yes | `FCS_HK_TLM` `PROP_ARMED` reads `ARMED` |
| `FCS_CMD` `PropArmCmd`, `SafeCmd` | yes | |
| `EPS_SWITCH` `ACTION` `ARM` | yes | |
| `EPS_SWITCH` `ACTION` `OFF` on an essential switch | | `EPS_HK_TLM` `ARMED_SWITCH` names it |
| `CFE_ES_RESTART`, `CFE_ES_RESTART_APP`, `CFE_ES_STOP_APP` | yes | |
| `CFE_ES_DELETE_CDS`, `CFE_TBL_DELETE_CDS`, `CFE_TBL_ACTIVATE`, `LC_SET_LC_STATE` | yes | |
| `MM_POKE`, `MM_LOAD_MEM_WID`, `MM_LOAD_MEM_FROM_FILE`, `MM_FILL_MEM` | yes | |
| `CS_CMD` `DisableAllCSCmd`, `DisableCfeCoreCmd`, `RecomputeBaselineCfeCoreCmd`; `CS_RECOMPUTE_BASELINE_TABLE` | yes | |

Two inhibits are onboard as well, so a stored sequence or an `[[events]]` uplink
meets them too. `fcs` accepts `FCS_BURN` only after `FCS_CMD` `PropArmCmd`, and
`PropSafeCmd` drops the arm. `eps` opens an essential switch only after
`EPS_SWITCH` `ARM` for that switch. An arm lasts `FCS.Limits` `PropArmTimeoutS` or
`EPS.Shed` `ArmTimeoutS` of simulated time, covers one command, and does not survive
a reset. A refused burn burns nothing and counts in `BURN_COMMANDS_REFUSED`. An ATS
arms each burn at the burn's own tag; entries with equal tags run in order.

### COSMOS follows the scenario

COSMOS serves the targets of the scenario that flies, and orrery never talks to
it: COSMOS may run anywhere that reaches the ground and truth ports. The Fly dialog
downloads the scenario's setup (`codegen/cosmos_bundle.py`, `POST
/api/cosmos/plugin`): the plugin
(`codegen/emit_plugin.py`) with `SAT_<NAME>` and `TRUTH_<NAME>` per spacecraft, its
limits, procedures and screens; the `plugin.txt` for OpenC3's CFDP plugin, one
`CFDP_<NAME>` engine per spacecraft dialling the vehicle's CFDP ground port on
`link`; and a README listing every port. A trainee reads `SAT_SPARROW`, not
`SLOT_3`, and procedures, screens and table layouts differ per vehicle, so plugins
are generated rather than shared. The installer sets the plugin's `link_host`
variable to the address COSMOS reaches the link service at and `truth_host` to the
address it reaches the truth gateway at, and puts the link address in the CFDP
`plugin.txt`'s interfaces, since COSMOS reads variables only from a gem's own
`plugin.txt`.

`GET /api/runs/<id>/cosmos-plugin` gives the same zip for an active run, on the slots it
flies in; the run page's ground ports have the button. Each interface's ports are plugin
variables (`port_uplink_<name>`, `port_downlink_<name>`, `port_truth_<name>`) defaulting to
the run's slots, so an installed plugin serves the same scenario on other slots once they
are edited. The CFDP `plugin.txt`'s ports are edited by hand.

Target names are the installer's too. Each target's name is a plugin variable
(`sat_<name>`, `truth_<name>`, `cfdp_<name>`) defaulting to `SAT_<NAME>`,
`TRUTH_<NAME>` and `CFDP_<NAME>`, and an interface is its target's name plus `_INT`.
COSMOS parses the cmd/tlm definitions under the installed name; screens, procedures
and libraries name targets through ERB, which COSMOS fills at install. The CFDP
`plugin.txt` is pasted text, so its names are renamed by hand to match `cfdp_<name>`.
COSMOS refuses a target name another plugin holds and keeps one version per gem
name, so each run's gem is named for its scenario and slot block
(`openc3-cosmos-orrery-<scenario>-slot<base>`): two runs install side by side, and
reinstalling one run upgrades it.

The gem version ends in a digest of the generated files. CF numbers its
transactions from 1 at every boot, so each engine accepts a reused transaction id;
restarting the CFDP microservices between flights clears transactions an earlier
flight left open. `python -m sim.cosmos_ground prepare SCENARIO` installs a
scenario's setup in a COSMOS at `OPENC3_URL`, clears stale limits and cancels those
transactions; `scripts/cosmos_stack.sh` uses it for the COSMOS it starts. The CFDP
plugin gem is OpenC3's (`ORRERY_CFDP_GEM`, default
`cosmos_plugin/openc3-cosmos-cfdp-0.1.0.gem`); orrery does not carry it.

## Kubernetes

Each service maps to a Deployment and a Service; the flight computers map to a
StatefulSet, whose pod ordinal is the `fsw-<i>` index (`ORRERY_FSW_INDEX` falls
back to the hostname's ordinal). The ground ports are the `link` Service's. No
volume is shared between pods.
