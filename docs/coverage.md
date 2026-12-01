# What we support — and what we refuse

**The question this file answers:** *does this project support a given Basilisk
asset?* Before the ledger existed, answering it meant grepping the bskforge
schema, four scenario files, `registry/parts.toml`, and the FSW app list — and
whatever you concluded was folklore by the next commit. Now it is one file with a
refusal attached: `registry/coverage.toml`, rendered here.

Two laws make the file worth reading:

- **Completeness is checked against upstream, not against a copy of upstream.**
  The check imports bskforge's live schema unions, so a part added there fails
  *this* project until we say what we do with it. That is the catalog-before-
  factory rule, turned on ourselves.
- **A gap must have a price and an owner.** Every unlanded part names the first
  missing hop (`registry-row`, `provider`, `fsw-command`, …) and carries a
  reason. `refused` is a real classification: drag and solar pressure are
  refused *on evidence* — they decay every pinned trajectory, and the digest
  ledger is the project's argument.

For how a part becomes `landed`, see
[adding_a_sensor.md](adding_a_sensor.md) — why the circuit is generated at all,
the procedure in order, the fields a row can hold, and the routing table for
hardware that is *not* a registry part. The page is generated from the ledger;
`uv run python -m sim.coverage --write` refreshes it after an edit there.

<!-- BEGIN GENERATED (registry/coverage.toml via sim/coverage.py) -->

**9 of 14 part types are supported on the bus** (8 landed, 1 as the barrier tick); **6 of 13 scenario sections are used**. Everything upstream builds; every gap below is ours. The counts are computed from `registry/coverage.toml`, and a hand-edit inside this region fails the coverage check.

## Sensors

| type | status | on the wire | first missing hop | owner |
| --- | --- | --- | --- | --- |
| `imuSensor` | barrier | BSK_LINK/SensorFrame (the tick itself) | — | — |
| `coarseSunSensor` | landed | BSK_LINK/OnboardState -> BSK_LINK_ONBOARD_STATE_TLM | — | — |
| `magnetometer` | landed | BSK_LINK/OnboardState -> BSK_LINK_ONBOARD_STATE_TLM | — | — |
| `starTracker` | landed | BSK_LINK/OnboardState + BSK_LINK/AttitudeState -> 0x08D0 | — | — |
| `gpsReceiver` | landed | BSK_LINK/NavState -> BSK_LINK_NAV_STATE_TLM | — | — |
| `camera` | landed | BSK_LINK/OpNavState -> 0x08D1 | — | — |

## Effectors

An effector's *telemetry* is knowledge and rides a row; its *actuation* is
a command path and never earns a MsgId (docs/adding_a_sensor.md, "Start
here: which kind of thing are you adding?").

| type | status | command path | first missing hop | owner |
| --- | --- | --- | --- | --- |
| `reactionWheels` | landed | COSMOS -> fcs law -> BSK_LINK/TorqueCommand -> the plant | — | — |
| `mtb` | command-path | missing: no FSW dipole law and no command frame to the plant | `fsw-command` | the control-authority round |
| `thrusters` | command-path | COSMOS/ground -> FCS_BURN quota -> fcs doors (nonsense and overlap refused) -> one BurnCommand per tick -> BSK_LINK/BURN egress -> thruster_alloc -> the world's fuel door (tank priced per tick: throttle, starve) -> force world-side; claims ride FCS_HK, applied AND fuel ride TRUTH (bench only) | `provider` | the control-authority round |
| `fuel_tank` | landed | none by design: the tank drains through the burn door; nothing commands a tank | — | — |

## Disturbance models

Not commanded, not sensed: these change the world the plant lives in,
which is exactly why they move every pinned trajectory.

| type | status | how it enters the world | first missing hop | owner |
| --- | --- | --- | --- | --- |
| `drag` | refused | disturbance model, not a command | `decision` | the per-configuration digest round |
| `solarRadiationPressure` | refused | disturbance model, not a command | `decision` | the per-configuration digest round |
| `gravityGradient` | refused | disturbance model, not a command | `decision` | the per-configuration digest round |

## Power

The electrical family spends and stores; the read-only law says it
watches the mission and never steers it.

| type | status | on the wire | first missing hop | owner |
| --- | --- | --- | --- | --- |
| `power` | landed | BSK_LINK/PowerState -> BSK_LINK_POWER_STATE_TLM | — | — |

## Scenario sections

| section | status | why |
| --- | --- | --- |
| `simulation` | used | Schedule, stop time, seed: the world's clock is a scenario decision, never a code constant. |
| `world` | used | Gravity and ephemeris: the trajectory every baseline pins is a world file's output. |
| `environment` | used | centered_dipole is the magnetic field the magnetometer reads - which is why that sensor's numbers mean something. |
| `spacecraft` | used | The vehicle manifest itself: every [[spacecraft]] block is a mission container, a truth target, and a slot in one world. The RF promises to sites ([[spacecraft.link]] ties: the declared CNR floor and the craft-end antenna) ride here too - the site owns its place and its end, the craft owns the tie. |
| `ground_station` | used | Flown in three registers. Declared: sim/scenarios/chief_contact.toml references a site and scripts/check_ground_access.sh grades the access verdict on both wires. Enforced: sim/scenarios/contact_door.toml flies a whole pass inside one run (AOS ~20 s, LOS ~67 s) and scripts/check_contact.sh proves the door - dark before AOS, silent after LOS, uplink refused in the dark, the probe re-adding the whole link budget from the declared hardware beside it - and the bench bypass (fleet.sh link-gate writes a flag file the bridges re-read at ~1 Hz). And dB: the tie's declared floor gives the door a second darkness, proven by scripts/check_fade.sh (a pass the horizon opens and the margin never does) and scripts/check_exhibit.sh (three sites, one ear that works - the wire opens and shuts INSIDE a horizon that never blinks). |
| `comm_links` | unused-with-reason | No inter-satellite link is modelled; the twins are graded as one world through truth, not through each other. Constellation work is where a cross-link becomes a first-class wire. |
| `formations` | unused-with-reason | Relative-motion holding would move the anchored twin digests, and the project would lose the strongest artifact it has - a pair of trajectories that reproduce bit-for-bit. Revisit when relative motion is the mission, and re-found the pair deliberately when it does. |
| `logging` | unused-with-reason | The harness records its own ledgers (trajectory digests, wire audits, truth gateways); bskforge's recorders would be a second, less audited copy of the same story. |
| `visualization` | unused-with-reason | The operator's window is COSMOS, and it is graded: a viz path that no check reads is decoration, and decoration in this repo tends to become a claim. |
| `camera` | unused-with-reason | the circuit landed (row, wire, firmware table, the renderer pin-pinned renderer), but this area measures YARD usage: it flips to `used` when camera_ops.toml has flown the pair check - the LOS exhibit on the live fleet and the anchored digest printing unchanged with and without the trailing camera sections. Declared before flown: the ledger is a map, not a wish. |
| `store` | used | The recorder a store outlet writes into, sized before flight: `capacity_bytes` bounds the volume and `capacity_files` bounds the index's reach, because frame size follows the scene and a byte-only law cannot say when its own listing outgrows an honest count. The flying scenario's rows are compiled into the plane (codegen/emit_store), and bsk_link obeys them under the queue law: a capture is admitted when the recorder has headroom; a frame whose receipt landed is recycled the moment the receipt lands, pressure or not; a full recorder with nothing proven refuses new captures and says so on the event bus. The receipt is the vehicle's own witness, never the ground's word: CF was handed an acknowledged (class 2) transfer, and CF's end-of-transaction report closed that exact path clean. The store remembers itself: /cf/img/.catalog carries path, size, creation, and the proven bit, rewritten atomically on every mutation and read back at boot with one-directional nets - a standing file no line vouches for joins UNPROVEN, a line whose file is gone is dropped with an event. The inventory is the store's own publication: bsk_link walks the directory and rewrites /cf/manifest.txt at the boot census and at every mutation it performs, draft-and-swap like the catalog, because the app that admits, lands, and recycles files is the only author who can never be behind its own story. No command opens or refreshes the ledger anymore - CAM_CMD FC 1 is retired (a stray one is counted and refused), and the ground simply fetches the file, always current. The store also answers to the present tense: CAM_CMD FC 2 SNAP pulses the shutter - the sim door opens a closed eye, delivers the NEXT capture (never an old file) to the store outside the record cadence, and restores the ground's steady shutter; the ask and the delivery are separate witnesses (CAM_HK.SnapshotCmds vs CamState.Snapshots), and an unanswered pulse is dropped uncounted rather than counted falsely. The outlet's door is itself a scenario fact: `record_rate` files every Nth capture, `record_mode = "snap"` files ONLY pulse deliveries - an eye streams for the estimator forever while the store stays silent until the ground asks - and the schema refuses both doors on one outlet. What remains: the working index is still door-lawed to the manifest's sort budget (512 entries), and a receipt carried across a restart is spent by the next capture - boot records deliveries, it does not perform them. |
| `custom` | banned | Hardware is declared by naming a type, never wired in by hand. Fleets are read through bskforge's audited profile, which sim/fleet_policy.py asks for, so this is refused at load rather than by omission. The reason is mechanical: hardware no schema type names cannot have a registry row, so the fit manifest never declares it, this ledger has no union to classify it under, no defs carry it, and no exhibit could judge its numbers - its readings would be a wire nothing grades. The route for hardware upstream cannot model yet is the one gpsReceiver took: grow the type upstream, with its own tests, and land a row here afterwards. This ledger is what makes that route survivable: it names every gap a hand-wired device would have papered over, and who owns each one. |
| `monte_carlo` | unused-with-reason | Dispersion studies need per-configuration digests (a distribution is meaningless against one pinned trajectory), so this is the per-configuration digest round's customer rather than a gap today. |

## The reasons, in full

- **`imuSensor`** — barrier. Rate knowledge is the lockstep tick, not an observability part: it is the frame every control law is frame-exact against. Giving it a registry row would put the barrier on the same footing as a payload instrument (sim/lockstep.py keeps SENSOR/ACK/CMD hardcoded on purpose).
- **`coarseSunSensor`** — landed. Four sun sensors, cosines in TOML order, inside the housekeeping bundle row.
- **`magnetometer`** — landed. Measured field body-frame, in the bundle row. Its actuator counterpart (mtb) is still command-path, so we sense the field without yet pushing on it.
- **`starTracker`** — landed. the device's own quaternion (scalar-first, C2EP), compared to truth's MRP as the representation-free angle gap at tick-exact epochs. Also the registry's own fan-out specimen - one TOML line, two frames.
- **`gpsReceiver`** — landed. a modelled receiver whose declared sigmas ARE the acceptance bounds, read out of the manifest that built the plant. The first part where the fleet's physics and the check's rubric share one source.
- **`camera`** — landed. the previous renderer paints the frame, the Basilisk camera module receives it, and the limb/horizon estimators turn pixels into a planet vector - the OPNAV frame carries that KNOWLEDGE (LOS + verdict flags), never the image. The exhibit grades the LOS against truth rotated into body, bounded by the declared FOV; the renderer itself is pinned by the renderer pin and mounts as a compose profile. When the world carries a second vehicle the same capture PAINTS it: scripts/check_formation_eye.sh flies a 100 m hover and fits the blob's crawl to the orbit law. Measured scale law - the default model renders TRUE-size (~2 m, legible 50-500 m, sub-pixel by ~1 km); named model_key meshes are authored for the planet view and render kilometers across up close, so they are forbidden in formation plants.
- **`reactionWheels`** — landed. The closed loop the project is built on: FSW computes, the world applies, the digest records. Every other effector wants this same shape.
- **`mtb`** — command-path · owner: **the control-authority round**. The magnetometer already streams the field, so sensing is done; what is missing is the torque rod and the law that commands it. Momentum management is attitude *supervision*, which is the safe-mode study - declaring the effector before the law exists would give the fleet a coil nobody drives.
- **`thrusters`** — command-path · owner: **the control-authority round**. The quota law flies since 2026-11-27: the ground commands {force, duration, axis}, the craft doors it and egresses one BurnCommand per tick (a silent craft stops thrusting by construction), the world allocates on-times group-wise against device caps and counts saturated ticks - claim 54.0 N s against applied 42.0 is the bench's published exhibit, not a discrepancy. Since the fuel rung (2026-11-28) the plant can declare a tank (bskforge fuel_tank): the world prices every tick's ask against the tank's native books, throttles what it cannot cover, and starves whole ticks at EXACT zero - while the craft, fuel-blind by design (no sensor, no fuel claim), keeps claiming what it was given. The fuel bench's published exhibit: claim 327 N s against applied 49.1, tank EXACTLY 0.0 kg, 55 starved ticks. The Hohmann rung (2026-11-28) made fuel the MISSION budget: the transfer is composed ground-side from plain FCS_BURN legs (no HOHMANN command exists, on purpose - primitives fly, procedures compose), leg 2 fires at the apoapsis MEASURED on the truth stream (radial-velocity flip; nothing predicted), and the verdict is the orbit itself - e 3.0e-3 to 1.44e-4, r held to 64 m over a 240 s confirmation coast. The over-priced third ask (12.24 kg against 1.93 surviving) bought ~38 ticks, throttled 2, starved 201: claim 15,500 N s against applied 5,395, tank to the exact-zero clamp - and the survivors' partial burn re-elliptized the orbit (e 3.3e-3 after), physics refusing to hide the shortfall. What keeps this row command-path is knowledge, not force: the world's applied ledger rides TRUTH, which is the bench's stream and never the bus. The path to landed is the one the camera walked - a forge-sampled BurnState (fuel rows included) forwarded by bsk_link, the provider hop.
- **`fuel_tank`** — landed. FUEL-BUS (2026-11-29): the world samples its own FuelTank outmsg onto the bus every tick - the same read truth() reports, no re-derivation - so the operator watches the tank from downlink bytes alone. The craft stays fuel-blind by owner decision: subscribers = [], no app reads the ledger, and the firmware's knowledge boundary is exactly where the fuel rung left it. Books-not-open rides the wire: an unwritten outmsg means NaN, never a zero pretending to be stock. The thrusters row above stays command-path for what the craft CLAIMS; this row is what the world KNOWS - a different part, and the pair is the exhibit.
- **`drag`** — refused · owner: **the per-configuration digest round**. Not refused on principle - refused on evidence. Drag decays every pinned trajectory, and the project's whole argument is a digest ledger that means something; until per-configuration baselines exist, adding atmospheric decay would trade the audit for realism. Revisit when digests are keyed to sha256(TOML + registry + app list).
- **`solarRadiationPressure`** — refused · owner: **the per-configuration digest round**. Same ruling as drag, same reason: a real orbit-secularizing disturbance lands with per-configuration baselines, not before them.
- **`gravityGradient`** — refused · owner: **the per-configuration digest round**. Gravity-gradient torque on an extended body would change the attitude trajectory the ledger pins - and unlike drag it is a TORQUE, so it lands in the control loop rather than beside it.
- **`power`** — landed. POWER rung (2026-12-01): the yard's first CRAFT-LEVEL hardware block. The plant samples its own electrical books onto the bus every tick - battery level and net, panel watts, each load side - every field the module's own report, so the frame's loads plus the array close on the battery net with no second arithmetic anywhere. The read-only law is pinned at both ends: the bskforge test flies frame-for-frame identical state with and without the power section, and the yard's bench prints the anchored digest unchanged. The craft stays watt-blind (subscribers = []): a dead battery is a loud fact, not a rudder. Shadow law: a declared array always gets an eclipse - the world builds the shared penumbra module even for scenarios that never declared one, because a panel that never darkens is a generator in disguise.

## What the statuses mean

| status | meaning |
| --- | --- |
| `landed` | a landed row in `registry/parts.toml`, and the circuit flies |
| `barrier` | crosses as the sim's own tick; deliberately never a row |
| `catalog-unlanded` | bskforge builds it, we have no row and no wire yet |
| `command-path` | it actuates, so it lands through `fcs`/`sc`, not a MsgId |
| `refused` | a decision with a reason, not a gap |
| `banned` (sections) | refused at load, by profile rather than by omission |

## Reading this file

- **Completeness is enforced.** A new sensor, effector or disturbance type
  upstream, or a new scenario section, fails our build until it appears here.
  The ledger is checked against bskforge's live schema unions, never a copy.
- **`landed` is bidirectional.** A row that lands without a classification, and
  a classification whose row has gone, both fail the offline checks.
- **`banned` has teeth.** Every fleet here is read through bskforge's audited
  profile (`sim/fleet_policy.py` asks for it), so a file that wires hardware in
  by hand is refused at load, before validation; the policy tests prove the
  refusal fires, that no unaudited door exists, and that our fleets pass.
- **Every gap costs something specific.** Each unlanded part names its first
  missing hop from a fixed vocabulary and carries a reason; "eventually" is
  not a classification, and the offline checks say so.
- **Upstream is not the constraint.** bskforge ships a builder for every one of
  the 14 types listed here, so not one gap above is "Basilisk cannot".
  That is why this ledger lives beside the parts registry: the parts exist,
  and what remains is what this project has decided not to wire yet.
<!-- END GENERATED -->
