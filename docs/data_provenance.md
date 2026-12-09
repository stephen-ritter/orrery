# Data provenance — the truth/knowledge boundary

This is the written rule the acceptance check exists to enforce. Where a
sentence here and a test disagree, the test wins and this file is a bug.

## The two sources

| | Onboard knowledge | Truth |
| --- | --- | --- |
| Producer | Basilisk *sensors* (biased IMU, noisy rates) decoded by cFS `bsk_link` | Basilisk *navigator state*, straight from the plant |
| Path | sim → ZMQ link (`:5580+20N`) → cFS bus → `gs_tcp` beacon (`:5050+2N`) | sim → ZMQ truth (`:5590+20N`) → truth gateway → TCP (`:5150+2N`) |
| COSMOS targets | `SAT_*` (flight) | `TRUTH_*` (ground) |
| Packets | CCSDS, cFS-stamped, EDS/TopicId-defined | bare EDS `BSK_LINK/TruthState` under a 4-byte ground header |
| Can be commanded | yes (uplink `:5051+2N`) | **no — no command defs exist** |

```mermaid
flowchart LR
  PLANT["Basilisk plant"]
  PLANT -- "sensor messages<br/>bias + noise applied" --> BL["bsk_link → cFS bus<br/>(flight software decodes)"]
  BL --> BEACON["gs_tcp beacon :5050+2N<br/>out-only socket"]
  BEACON --> SAT["SAT_* target<br/>= knowledge"]
  GND["ground commands"] -- "uplink :5051+2N<br/>the only inbound door" --> BL
  PLANT -- "navigator state,<br/>untouched" --> GW["truth gateway<br/>:5590+20N → :5150+2N"]
  GW --> TRT["TRUTH_* target<br/>= truth"]
```


No arrow leaves the truth side toward the flight side, and none can: the
`TRUTH_*` targets ship no commands, and the beacon refuses inbound bytes.
The check ladder proves it — an injection attempt on the truth wire is an
acceptance exhibit that asserts *refusal logged*.

## What rides the flight wire

| Kind | Packet(s) | Provenance | Audit |
| --- | --- | --- | --- |
| Rate knowledge (the barrier's witness) | `BSK_LINK_SENSOR_FRAME_TLM` | plant IMU message: bias + seeded random walk | frame-exact law, freshness, check counters |
| Actuator/environment report (a bundle) | `BSK_LINK_ONBOARD_STATE_TLM`, `OBC_HK_TLM` | the plant's own device messages sampled per tick, mirrored by `obc_hk` | supervisor trips on it; counts vs producers |
| **Sensor opinions** | `BSK_LINK_NAV_STATE_TLM` (0x08CF), `BSK_LINK_ATTITUDE_STATE_TLM` (0x08D0) | a *modelled instrument* in the world — the plant's `gpsReceiver` / `starTracker` device, seeded, with the sigmas the vehicle's own TOML declared | two-sided, registry-driven: differ at device scale, agree as one world |
| **Tank ledger** (the world's books, not an opinion) | `BSK_LINK_FUEL_STATE_TLM` (0x08D8) | the world samples its own `FuelTank` outmsg every tick — the same read `truth()` reports, never re-derived; the burn's price was paid upstream, natively. The craft stays fuel-blind by owner decision: no app subscribes, no firmware claim | bit-identical to the TRUTH rows by construction (a divergence is a sampling bug, not a story); starved/throttled counts ride the frame and a never-declared tank rides as silence |
| **Access verdict** (the horizon's opinion, on the bus) | `BSK_LINK_CONTACT_STATE_TLM` (0x08DA) | the world fits one Basilisk `groundLocation` per referenced `[[ground_station]]` and samples the per-pair `AccessMsg` every tick, unioned per vehicle (visible = OR; geometry from the best station). GROUND-LINK(c) grew an RF tail beside the verdict: the best station's own `LinkBudget` supplies `CNR_DB` (downlink, dB), `MARGIN_DB` (against the scenario's declared floor — the floor itself never rides), `RX_POWER_DBW`, `FSPL_DB`, and `DARK_CODE` says *why* the door is shut (LINK / BELOW HORIZON / BELOW MARGIN). Infrastructure, not hardware: the row names no bskforge type, no app subscribes, and the FIT row-claim speaks only about this vehicle's data bus | the verdict computes every tick in contact and out — truth never blanks; a vehicle referencing no station ships no frame at all (absence, not zeros); a station referenced **without a tie** keeps zeros down the RF tail — Basilisk's own sentinel for *no RF declared*, never a measurement of silence, and `NaN` never rides: the two wires compare these fields for equality, and `NaN` is not equal to itself |
| **Electrical budget** (the world's watts, on the bus) | `BSK_LINK_POWER_STATE_TLM` (0x08DC) | the world samples its own Basilisk power family every tick — the battery's `batPowerOutMsg` books (level, net), the panel's and each load node's `nodePowerOutMsg` — for a vehicle that declared `[spacecraft.power]`; every field is the module's own report, so the load fields plus the array close on the battery net with no second arithmetic | Basilisk's sign law rides unchanged (loads negative); before the plant's first step the level rides the DECLARED capacity and initial charge — books-not-open is read from the zero-capacity sentinel, never divided by it; a wattless scenario builds no battery and ships no frame at all (absence, not zeros); the craft never reads this frame (subscribers = []): power is read-only law, and the anchored digests print unchanged with the section on or off |
| **Gate state** (the door's own testimony, ground-side only) | `GATE_STATE_TLM` (truth stream id 3, `BSK_LINK/GateState`) | generated by the **truth gateway**, never by the world and never onboard: force-linked?, who spoke last (default / boot env / flag file), the latest verdict it saw, rows seen, frames it suppressed. The one packet on this stream the gateway authors rather than relays | it flows only while the wire is open, so during an enforced blackout it is **never received** — the indicator's silence is the reading, not a zero; under `force-link` it says `FORCE-LINK` while `LAST_VISIBLE` keeps saying `OUT OF CONTACT`, which is precisely the debugging picture the bypass exists to show |

The verdict also **decides whether either wire exists**: `gs_tcp` and the truth
gateway both enforce the row they carry — dark ⇒ beacon and truth frames stop,
uplink frames refused (EVS on the mission console; nothing onboard). That
enforcement is the only field of any packet either bridge reads, and the audit
is `gs_tcp`'s own refusal path, loud on the mission console; the bypass that holds the door open is a plant
file the shell writes, never a command on the gated path.

An opinion is a device output, not a quantity the harness happens to know. Each
one is a row in `registry/parts.toml` (its container, MsgId, EVS voice, exhibit),
and its acceptance bound is read from the manifest line that built the device:
under `floor·σ` the flight wire is reading an oracle (the cheat), over
`3·√3·σ` the two wires describe different universes. A vehicle that declares no
such device announces the channel off — nothing is zero-filled — and a vehicle
that fits one without declaring its sigma stops the check, because a bound of
nothing grades a tautology.

The **tank row is the degenerate exhibit**: one ledger seen on two wires, not two
opinions of one quantity. The stored-ATS acceptance makes the wire a declared
choice — `HOHMANN_VERDICTS=truth` (default) judges from the ground stream;
`HOHMANN_VERDICTS=bus` judges apoapsis, the radial fall near the tag, the
burn-tag pairing and the dry-end tank from **operator-visible packets alone**:
r/v from the quiet GNSS opinion, the tank from `FUEL_STATE` sampled, `BurnId`
from the craft's own `LAST_BURN_ID` claim row. A bus flight then publishes the
pair itself — a closing verdict demands the two fuel ledgers agree to the last
bit, because where the bus samples rather than opines, any delta is a sampling
bug, never a story. The applied-impulse ledger has no bus row by owner
decision: on the bus path it is *quoted* from the bench, never graded — exactly
the operator's honest position.

A **fourth kind** crosses the link and never reaches the bus:
`BSK_LINK/FitManifest`, the world's declared part fit plus the digest of the
registry it was started with. It rides the sensor socket once per tick and
is consumed inside `bsk_link`, which compares three views of one question — what
the TOML claims, what the binary was BUILT with, what the bus actually streams —
and reports the verdict on the event bus (`FIT MATCHED` / `SILENT` / `DENIED`, or
a `FIT ABORT` that refuses the barrier when the digests disagree). It has no
TopicId for the same reason truth has none: a telemetry identity would put a
*ground copy* of the verdict beside the flight one, and the next reader would
grade the wrong number. The absence is the tripwire, and a test pins it
(`tests/test_fit_handshake.py`).

The verdict's *successor* does reach the operator, but only through the craft's
own chain: `BSK_LINK/FitState` (0x08D9) restates the handshake's state — verdict,
the four masks, both digests, and a hardware-presence mask over the generated
type list (`sim/parts.fit_type_list`, baked to C as `orrery_fit_types.h`) — when
the fit KNOWLEDGE changes (boot handshake, session events) and not otherwise,
bus-internal and BEACON-EXCLUDED exactly like the step ack. That cadence was
pinned by a lesson told twice, and the second telling is the true one. A
version that re-announced inside every sensor-frame wake moved the anchored
chief digest on *every* flight, and a loop-bottom keepalive still moved it on
some — all attributed, honestly at the time, to the publish. A build that
published NOTHING moved the digest just as reliably, which cleared every
publish; a control flight of the pre-wave firmware on the same world engine
landed on the trusted digest again, which cleared the world; and a sample-wise
diff of the two chief rate series put the first divergence on exactly one
tick — the frame its anchored `SET_GAIN` was fired at. The mover was never the
report: the gain command used to be *arrival-timed*, so whether a retune
entered that frame's torque or the next frame's was decided by which pipe wake
ran first, a coin that binary layout biases. New code in an unrelated app
moved the layout, and the coin landed the other way. The cure is by
construction, and it is the same doctrine this document keeps repeating:
physics may depend on the FRAME, never on an arrival. `FCS_SET_GAIN` now
carries its frame stamp (`ApplyFrame`; 0 or the legacy unstamped length keeps
on-arrival semantics for stored ceremonies), fcs stages the law, and it enters
the loop on the wake that processes a sensor frame at or past the stamp — a
command that arrives early is merely early, and one that arrives late says so
on the event bus. The same stamp then went on the loop's other switch
(`FCS_SET_AUTHORITY`, the stamped sibling of the payloadless ENABLE/DISABLE):
authority's frame, too, had been decided by the wake order. The law predicts
its own cost — a stamped authority enters one frame earlier than the arrival
did, so the fleet digests re-anchor once more, with the prediction on record
before the first flight rather than reconstructed after it. The fit report's silence is still by construction — a
re-announcement of unchanged knowledge carries no information, and the age
semantics below make silence the normal reading, not a liveness gap. `obc_hk`, the
passive mirror, is the only ground of the operator's screen (`fit_report.txt` on
each SAT target): OBC_HK carries the verdict, the masks, one `Fitted*` byte per
hardware type — `UNKNOWN` until a manifest has actually been heard, because
absence is declared and never guessed from a zero — and staleness ages measured
on the HK wake against one shared frame watermark. Presence matters because a
bundle row claims ONE frame for four instruments: a deleted magnetometer moves
no row bit and no verdict, and its field-norm row goes on lying `0 T`; the
presence byte, declared by the world about its own hardware, is the honest row.
Ages read as a shape: one climbing is an instrument, all *source* ages frozen
while `OBC_HK` keeps flowing is the world silent with the craft alive (the fit
report's own age climbs uneventfully — its silence is health), and the armed
control law has its own witness on the same silence (fcs's scheduler-beat
watchdog, `ENABLED->SAFE`, latched, ground recovery). All three are the
watchdog's own reads; the seat that used to fly them live — honest boot,
unfitted boot, and a `docker pause` of the world — was retired with the fleet on
2026-12-09.

## The rules

1. **The flight software never sees truth.** `TruthState` deliberately has
   no TopicId, so no MsgId exists, so no cFS packet can exist. A tripwire
   test (`tests/test_eds2cosmos.py`) fails the build if any `TRUTH` packet
   appears in generated flight defs; the beacon wire audit would flag it as
   an UNKNOWN storm if a liar ever streamed one.
2. **Truth enters COSMOS on its own interfaces, per vehicle.** Born
   instance-aware: `TRUTH_<vehicle>` target, own gateway, own TCP port,
   `MAP_TARGET` explicit. Flight and truth never share a socket, an
   interface, or a target.
3. **The truth side is telemetry-only by construction, at three layers.**
   No command defs exist (a command fails at the def layer); the gateway
   counts and refuses any inbound byte and says so loudly (the `gs_tcp`
   beacon-refusal idiom, mirrored); there is nothing to command — truth has
   no actuators.
4. **Operators compare, never close loops on truth.** Screens put truth and
   knowledge side by side because the *gap* (gyro bias + noise, ~1e-5..1e-3
   rad/s on this vehicle) is the boundary made visible. Any control path that
   reads truth is a bug by definition — the acceptance check measures both
   halves: truth and knowledge MUST differ and MUST agree on the same world.
5. **Sim control (not built) is a third channel, never a truth-port write.**
   If and when ground may edit the world itself (fault injection, what-if
   runs), it gets its own port block, interface, and
   audit trail. A truth *downlink* is a window; a sim *uplink* is a hand.
6. **The craft clock is physics-fed; the ground borrows it only by named
   authority.** Every sensor frame re-slaves MET to its own timecode before
   the frame wakes anyone (`bsk_link`),
   so a decision made on a frame reads physics time. A ground `TIME SET` is
   therefore REFUSED while the frame holds authority (FOLLOW) — one authority
   at a time, so a set never quietly wins a tick against the next frame.
   `TIME SYNC FREEZE` hands the clock to the ground; sets then land
   forward-only (the clock never rewinds) and every verdict is an EVS event,
   graded against the craft's own last frame time. `OBC_HK`'s
   `MISSION_CLOCK_S` is the standing witness: the ground can always read
   which clock the craft is running on.

## The machine-checked form

`sim/truth_exhibits.py` per vehicle: truth and
knowledge interfaces both stream; `TRUTH_STATE_TLM` is fresh by advancing
`SIM_TIME_S`; `|ω_truth|` vs `|ω_knowledge|` differ (>1e-6) yet agree
(<3e-3) while coasting; **every landed registry row with a `truth_pair` exhibit
runs here** — GNSS as componentwise R/V against its declared sigmas, star
tracker as the representation-free angle gap between its quaternion and truth's
MRP at tick-exact epochs, both bounded by the manifest's own numbers
(`docs/adding_a_sensor.md`); enabling FCS **through the flight target** makes
`|ω|` fall **in the truth stream**; a `cmd` at the truth target fails with
"does not exist" at the def layer; raw bytes written to the truth port are
refused and logged; zero UNKNOWN-packet lines across all interfaces.
The def-side half of the same law is pinned offline (every MsgId on the beacon against its own definition): every MsgId on the beacon is
byte-exact against its generated definition.
