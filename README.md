# orrery

orrery runs a complete mission loop on one workstation: Basilisk physics
simulating the spacecraft, flight software built on NASA core Flight Software
(cFS) running in real closed loop, OpenC3 COSMOS as the ground station, and
scryer as the scene generator behind what the cameras see.

A scenario file defines the mission. Each spacecraft it declares runs as its
own flight-software container with its own ground services, and the shared
simulation advances only when every vehicle has acknowledged the control tick
— one world, every vehicle on the same clock. Ports, ground-station targets,
command and telemetry definitions, and the acceptance checks that prove them
are all generated from the same definition, so the simulator, the flight
software, and the ground station can never disagree about what was built.

## Getting started

Requirements: Linux or macOS with **Docker** and **[uv](https://docs.astral.sh/uv/)**.
No cFS source, no COSMOS checkout, no Python setup, no Rust toolchain for the
cameras and no Vulkan driver to install — the build fetches and pins those itself.
Writing your own mission? Start at
[docs/your_first_mission.md](docs/your_first_mission.md) — no prior knowledge
of cFS or Basilisk assumed.

```bash
git clone https://github.com/stephen-ritter/orrery && cd orrery

scripts/fleet.sh up sim/scenarios/twin_ops.toml # everything, then 2 vehicles, one world
scripts/fleet.sh status                         # who is up, the world's latest line, the last receipt
scripts/fleet.sh run sim/scenarios/twin_ops.toml # up, fly the duration, land the evidence, stop
scripts/fleet.sh down                           # stop politely (the world prints its digest at its own end)
```

One command, cold. `compose.yml` carries the whole bootstrap as two init services
the fleet waits on, so nothing flight-side boots before the flight binary this
tree built has been compiled and stamped, and nothing Python-side boots before
the Basilisk engine and the EDS binding exist:

1. **`mission`** builds `orrery-cfs:dev`, fetches the cFS core pinned by
   `cfs_mission/cfs.lock`, builds the mission, and stamps the binary with a
   content hash of the sources it was built from. Incremental on a warm tree.
2. **`sync`** builds the Basilisk engine image, resolves `uv.lock` into the
   engine volume, and builds the EdsLib binding inside that same interpreter.

A finished flight leaves a record. `run` waits for the world, lands its log and
camera frames under `state/flights/<stem>-<utc>/`, and only then takes the fleet
down — the frame store lives inside the world container, so a teardown that came
first would delete the run's only evidence. `fleet.sh wait` does that half alone,
after an `up` from another shell, and `status` names a plant's newest receipt:
verdict, exit code, frames, and where the log is.

A scenario carrying `[[camera]]` brings up one more service: **`render`** — scryer,
built into `orrery-render:dev` at the commit `scryer.lock` pins. Not an init service:
a world without a camera needs no generator, so `scripts/renderer.sh` stages it with
the world and `scripts/fleet.sh down` clears it. Rendering is headless and the image
carries Mesa's software rasterizer, so a machine with no GPU still draws;
`RENDERER=scryer-host` runs a checkout's own build against this machine's GPU, and
`RENDER_GPU=dri` or `nvidia` hands the container the card. Which device drew a
flight's frames is in that flight's renderer record.

`scripts/fleet.sh` is the documented door (bare `docker compose up` works once
`ORRERY_UID`/`ORRERY_GID` are exported, but skips the checks `fleet.sh` performs
— see [The fleet](#the-fleet)):

```bash
export ORRERY_UID="$(id -u)" ORRERY_GID="$(id -g)"
```

Those two are required, not defaulted. Compose resolves them into every container's
`user:`, and the init services build into this checkout: a build with no ids runs as
root and leaves a tree its owner cannot rebuild. `scripts/mission_build.sh` is the
standalone build for when you have edited flight software and want the receipt on its
own.

Want ground control too (optional; the fleet runs without it):

```bash
scripts/cosmos_stack.sh    # fetches COSMOS to the cosmos.lock pin, starts it,
                           # installs the orrery plugin — then http://localhost:2900
```

Adding a vehicle means editing two places — the scenario block and a service
pair in `compose.yml`; `docs/adding_a_spacecraft.md` walks through it.

## Capabilities

Every capability below is proven by the acceptance ladder:
`bash scripts/verify.sh` runs the offline checks, the build, and THE MISSION:
one satellite, ten features, one report (about five minutes).

**Vehicle fleet from one scenario.** Each `[[spacecraft]]` block gets its own
container, lockstep gate, port block, and COSMOS targets — all derived from the
block, never declared twice. A perpetual run (`DURATION=inf`) stops on request
at a tick boundary and prints its trajectory digest.

**Closed-loop flight software.** Attitude control with a supervisor that
detects faults, refuses invalid commands, and recovers on a live bus. Burn
requests are validated before execution — malformed asks and overlapping burns
are rejected before anything reaches the simulation. Stored sequences (`sc`,
pristine upstream) hold complete command images with whole-second execution
tags and run them aboard on the simulation clock, with no further ground
contact: the ground composes the table against the EDS dictionary, the craft
refuses a malformed one before it can fly, and a tag already in the past is
skipped rather than executed.

**Fuel-limited thrust authority.** Thrusters allocate force per control tick,
and a tick the hardware cannot fully deliver is counted and visible in truth.
A declared fuel tank drains natively as the thrusters fire, and the simulation
prices every tick before applying it — reducing asks the remaining stock
cannot cover and withholding ticks entirely once the tank is empty, to exactly
zero. The spacecraft itself carries no fuel sensor and makes no fuel claim;
fuel is reported only on the simulation's truth stream.

**Orbital transfers.** Hohmann transfers are flown ground-side as a sequence
of the same burn commands an operator sends: an initial burn raises the
apoapsis, the second burn fires at the apoapsis detected from the truth
stream, and the result is verified from the orbit itself — eccentricity
collapsing, radius holding steady on a confirmation coast. The deliberate
absence of a dedicated transfer command is the design: flight software
executes primitives, and the ground composes them into maneuvers.

**Separate craft and world telemetry.** The spacecraft's telemetry reports
what it commanded; the truth stream reports what the simulation applied. The
two are distinct packets on distinct wires by construction, divergence between
them is expected under fuel exhaustion or hardware saturation, and the sim is
the only place both are visible.

**Camera operations across the airgap.** scryer, orrery's own scene generator
(headless Vulkan in its own container, built at the commit `scryer.lock` pins and
staged by `scripts/renderer.sh` beside the world), generates each camera's view of
the scene; limb and horizon estimators turn those pixels into planet vectors, so
what the bus carries is knowledge, never image bytes. Pointing commands land on
both the vehicle's view and the station's views; recorded image files cross to the
ground byte-identical; the ground selects a file by name from the onboard
store's manifest and receives it, recovering from link interruptions without
restarting the transfer — with the trajectory digests unchanged throughout.

**Onboard knowledge beside simulated truth.** A modelled receiver and a
modelled star tracker publish independent estimates (`NavState`,
`AttitudeState`) alongside the truth stream; the acceptance checks require
them to differ from truth at sensor scale and to agree within the uncertainties
the scenario declares — so onboard knowledge is exercised as knowledge, not
as a copy of the truth.

**Boot-time configuration handshake.** Each control tick, the vehicle compares
its scenario's declared configuration, the firmware's build-time registry, and
the data actually streaming on the bus, and reports any disagreement. A schema
mismatch halts the mission rather than decoding bytes under the wrong layout.

**Determinism, graded live.** Version pins are the cross-session contract;
frame-stamped commands mean no command travels on its own arrival;
and the benches compare worlds *within one session* — two anchored flights
must be bit-identical, a contact world must match its plain twin, a scheduled
world must repeat itself and must differ from the plain one, and camera
traffic must leave the cadence untouched. What every flight prints as its
"trajectory" digest is really an attitude-cadence fingerprint — `(tick,
|omega|)`, hashed — which is exactly what those pairings grade; `sim/lockstep.py`
is the one definition. Paired benches are where digests meet: no history file
stands between the physics and its verdict, so each run carries its own anchor.
The launch still refuses to boot firmware its own build did not stamp.

## Data paths and ports

**Truth never flows through cFS.** Sim truth reaches the ground over its own
per-vehicle path — world → truth relay (`sim/truth_gateway.py`) → COSMOS
target `TRUTH_<vehicle>`. The satellite's own knowledge — noisy sensors →
`bsk_link` → cFS bus → flight software → telemetry → `gs_tcp` → COSMOS — is
`SAT_<vehicle>`. Anyone reading the station can tell which side of the sensor
model they are looking at, and the telemetry socket is outbound-only: inbound
bytes are counted and refused over EVS, so a station wired to telemetry
physically cannot inject. `docs/data_provenance.md` is the full account.

**And the wire is not always on.** A vehicle that references a
`[[ground_station]]` also inherits its horizon *and its noise floor*: the
world fits the horizon per site and, where a `[[spacecraft.link]]` tie
declares one, measures the downlink with Basilisk's own `LinkBudget` — CNR,
margin, Rx power, FSPL ride the verdict row beside the why-dark code.
`gs_tcp` reads that row and enforces it — the beacon carries nothing and
uplink frames are refused when the world says the link is unusable, whether
that means below the horizon or below the declared margin, onboard-silent,
exactly like a radio out of range — while the verdict rows keep telling the
truth to anyone who can still hear them. The door decides on the world's
verdict, never on arithmetic of its own: the threshold itself rides no wire.
The craft's FSW never learns it is dark. The bench bypass is a plant
file, never a command (during a blackout the uplink IS the refused thing):
`scripts/fleet.sh link-gate <vehicle|all> <enforce|force-link>`, re-read ~1 Hz,
torn down by `fleet.sh down`, and shown on the station as `GATE_STATE_TLM` on the
truth target (`screens/link_gate.txt`). A vehicle that references no station is
never armed and keeps the always-on wire, byte-for-byte what it always was.
The horizon cycle (dark, AOS, LOS, bypass, release, and the margin's teeth — a
pass the horizon opens while the door stays shut) is NOT covered by a live check:
the mission commands the craft through the door and never asks the door to grade
a horizon. The behavior is enforced by the code path and its offline pins only.
Stated here rather than implied, because prose that claims coverage nobody runs
is worse than a named gap.

One box, one wire plan; port numbers are vehicle slot 0 (`chief`), each block
derived from its scenario position.

| Port | Side | What |
| --- | --- | --- |
| `5050` | TCP (cFS → ground) | `gs_tcp` **telemetry**: CCSDS telemetry out only; inbound bytes are counted and refused via EVS; dark while a referenced station says out-of-contact |
| `5051` | TCP (ground → cFS) | `gs_tcp` **command**: CCSDS commands in, never answered; refused while out of contact (loud on the mission console, silent onboard) |
| `5580` | ZMQ PUB (sim → cFS) | Basilisk sensor frames (EDS-encoded, onboard view: biased + noisy) |
| `5581` | ZMQ PULL (cFS → sim) | effector commands into the plant (`bsk_link`): wheel torques, burn quotas, and whatever the actuator registry gains next |
| `5590` | ZMQ PUB (sim → ground) | truth state → truth relay → `TRUTH_<vehicle>`, never through cFS |
| `5591` | ZMQ PUB (sim) | echo of the torque the effector actually applied, frame-matched (lockstep ground proof) |
| `5150` | TCP (ground) | truth relay server: COSMOS's truth interface connects in; telemetry-only, inbound refused; carries the state frame, the access verdict, and the gateway's own gate state - and goes dark on the same verdict |
| `5556` | TCP (sim ↔ renderer) | vizInterface scene socket: the renderer (scryer) binds it and the world connects out, sending scene state and receiving rendered camera views |
| `2900` | HTTP | COSMOS CE web + JSON-RPC API |

```mermaid
flowchart LR
  WORLD["world — one Basilisk process,<br/>all vehicles, one clock"]
  VEH["vehicle — cFS flight software<br/>+ bsk_link decoder"]
  REND["scryer<br/>scene generator, its own container"]
  GW["truth relay"]
  subgraph GS["COSMOS ground station"]
    SAT["SAT_&lt;vehicle&gt;<br/>what the vehicle knows"]
    TRT["TRUTH_&lt;vehicle&gt;<br/>sim truth"]
  end
  WORLD -- "sensors :5580 — biased + noisy" --> VEH
  WORLD -- "scene state :5556" --> REND
  WORLD -- "truth :5590 — navigator state" --> GW -- ":5150 — COSMOS connects in" --> TRT
  VEH -- "telemetry :5050" --> SAT
  SAT -. "commands :5051" .-> VEH
  VEH -- "commands :5581 — effectors into the plant" --> WORLD
  REND -- "rendered camera views" --> WORLD
```

Every world tick checks on an ack from every vehicle (lockstep), so the diagram
is a loop the whole fleet turns together, not a pipeline. The tick's rate is the
scenario's `[simulation.dt] fsw` — the same number that sets the Basilisk
fswTask rate, read from the scenario file.

## The mission

One live check. `bash scripts/mission.sh` raises one satellite on the widest
plant (`sim/scenarios/camera_downlink.toml`), flies it through the project's
capabilities in a single timeline, and grades every claim from what the craft
and the station actually said — then writes one report with one verdict and one
wall time: **10 features, about 4.5 minutes, one plant, one evidence bundle**
(`state/mission/bundle.json`).

| Feature | What the verdict is made of |
| --- | --- |
| `boot identity` | the craft's own boot markers, sensor frames on the wire, camera housekeeping read |
| `attitude control` | zero torque rows before authority, sixteen after; the loop's gains implied by 24 frames of data |
| `command door` | counted accepts, both refusal modes, a resync, and a command obeyed after it |
| `commanded imaging` | shutter pulses and frames recorded, both counters moved |
| `store inventory` | the published manifest's file count reconciled against the craft's own counters |
| `file downlink` | one frame pulled to the ground: size, `txn_stat=0`, and a hash taken from the craft **before** the request |
| `scheduled actions` | an ATS image uploaded, loaded, validated, activated and started, its counter advanced, and a gain it applied that the ground never commanded |
| `comms recovery` | the link re-dialled, the next request clean, the craft never restarted |
| `scope` | what the plant declared against what the console names and the wire carries |
| `reboot recovery` | back on a NEW boot stamp, counted commands, camera answering again |

Chapter order is part of the claim: attitude runs **before** the command door,
because the door's `FCS_ENABLE` is what makes torque rows exist at all. The
world runs unpaced (`ORRERY_PACE_ARG=`) — every criterion here is in sim
seconds, so pacing only buys wall time. The mission always tears orrery down
first: a claim about a fresh plant is not the same claim about an inherited one.

Every check lives in a chapter rather than in a script of its own: one gate per
claim, run by the runner that owns the world it grades. A check no chapter
carries is named as uncovered in the docs rather than implied.

## The fleet

The scenario file defines the fleet: block index is the port slot (block 0 uses
the legacy range), the block name is the COSMOS target (`SAT_<NAME>`,
`TRUTH_<NAME>`), and one Basilisk world steps only when every container has
acked.

```bash
scripts/fleet.sh up sim/scenarios/twin_ops.toml    # 2 vehicles, one shared world
DURATION=inf scripts/fleet.sh up sim/scenarios/twin_ops.toml  # runs until stopped
scripts/fleet.sh status sim/scenarios/twin_ops.toml
scripts/fleet.sh down
```

`fleet.sh up` performs checks a bare `compose up` skips: ports derived from the
scenario, a boot-proof wait (each vehicle's own startup line naming its own
telemetry and command ports, not a fixed sleep), a provenance check of the binary that
flew, a pre-launch teardown of stale containers and evidence — and a stop
delivered at a tick boundary so a perpetual run still prints its digest.

The yard keeps its working files in `state/`: pid files, the sim and truth logs,
the generated compose overlays, the renderer's record of what ran, and the
mission's evidence bundle. The directory is gitignored, reaches the world and
render containers as `/state`, and `fleet.sh down` sweeps the files that belonged
to one flight — logs, pid files, contact-gate flags. `STATE_DIR=<path>` moves it
for a run.

**A fresh craft boots with an empty recorder's stage.** `/cf/img` and the store's
inventory live in the host build tree and survive every `down`, so bytes from an
earlier flight would be adopted by the next one: a census of files this craft can
never have captured, and a queue spending receipts it never earned. The rule is one
script — `scripts/store_stage.sh` — spoken by two doors: `fleet.sh up`, before any
craft boots, and the craft's own `container-start`, immediately before the core
starts. The second door exists because benches that launch their own container
never pass through `up`; that gap was found when a boot check woke on frames a
previous camera flight had recorded and failed its empty-store precondition
while the claim it exists to grade (the camera stayed asleep) passed. To test inheritance deliberately, name it — `FRESH_STORE=0 fleet.sh up
<scenario>` keeps the seeded stage and records that intent in `cf/KEEP_STORE`
under the scenario's own name, so no other flight can borrow the exemption;
`fleet.sh down` ends it. (`scripts/store_stage.sh status` shows what a boot would
find.)

## Component registry

The scenario file is the **vehicle manifest**: a `[[spacecraft.sensors]]` block
picks a component, and the component registry (`registry/parts.toml`) defines
what that component means in flight software and on the ground — its airgap
topic, EDS container, MsgId, its EVS events, and the acceptance check it must
pass. Adding a registered component is therefore a manifest edit: the topicids
header, the frame table, the telemetry table, the COSMOS defs, and the
truth-vs-flight check all arrive by generation, with zero C edits (one superset
firmware; presence is runtime data). `docs/adding_a_sensor.md` is the procedure
and the honest account of what remains hand-authored and why.

## Layout

| Path | What |
| --- | --- |
| `sim/` | the Basilisk plants and the shared lockstep loop: `forge_scenario.py` builds plants from `scenarios/*.toml` (`twin_ops.toml` the fleet, `chief.toml` the operations plant, `burn.toml` / `fuel.toml` / `hohmann.toml` the authority benches), `lockstep.py` the barrier/clock/link gate, `truth_gateway.py` the per-vehicle truth server |
| `cfs_mission/` | cFS mission layer — our apps (`fcs`, `bsk_link`, `gs_tcp`, …), the mission-defs, and the config seams that let pristine upstream apps (`sc`, `cf`, `sch_lab`) fly unpatched; grafted onto the core at configure time, which is fetched to `cfs_mission/cfs.lock`'s pin, never vendored |
| `registry/` | `parts.toml` — the component registry: a part's byte contract, wire identity, the app its mount wakes, and the acceptance check it lands with |
| `docs/` | `adding_a_scenario.md`, `adding_a_sensor.md`, `adding_a_spacecraft.md` — the three ways to extend; `data_provenance.md` — the truth/knowledge boundary; `ICD.xlsx` — the human-facing wire document (generated: commands, telemetry, enumerations, bit positions) |
| `edslink/` + `codegen/` | the mission EDS compiled to a runtime schema, and the generators that derive COSMOS defs, the ICD workbook, bus tables, and every identity surface a registered part claims from it |
| `cosmos_plugin/` | the OpenC3 plugin: `SAT_<vehicle>` and `TRUTH_<vehicle>` targets, screens, and interfaces |
| `scripts/` | `fleet.sh` (the standard entry point), `cosmos_stack.sh`, `mission.sh` (the one live flight), `verify.sh` (the acceptance ladder) |
| `tests/` | the offline half of the ladder: units, wire pins, codegen idempotence, pinned trajectory baselines |
| `docker/` | the three image recipes, built by the init services or `scripts/image.sh`: the cFS build plane, the Basilisk engine, and the scene generator at `scryer.lock`'s pin |
