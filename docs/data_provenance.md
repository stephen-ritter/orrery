# Data provenance: truth versus onboard knowledge

This page states the rules the acceptance checks enforce. If it disagrees with
a test, the test is right and this page needs fixing.

## The two sources

| | Onboard knowledge | Truth |
| --- | --- | --- |
| Producer | Basilisk *sensors* (biased, noisy) decoded by cFS `bsk_link` | Basilisk *navigator state*, straight from the simulation |
| Path | simulation → ZMQ link (`:5580+20N`) → cFS bus → `gs_tcp` (`:5400+2N`) → link emulator → TCP (`:5050+2N`) | simulation → ZMQ truth (`:5590+20N`) → truth gateway → TCP (`:5150+2N`) |
| COSMOS targets | `SAT_*` | `TRUTH_*` |
| Packets | CCSDS, cFS-stamped, defined by EDS and TopicId | EDS `BSK_LINK/TruthState` under a 4-byte ground header |
| Commandable | yes (uplink `:5051+2N`) | **no: no command definitions exist** |

```mermaid
flowchart LR
  SIM["Basilisk simulation"]
  SIM -- "sensor messages<br/>bias + noise applied" --> BL["bsk_link → cFS bus<br/>(flight software decodes)"]
  BL --> TLM["gs_tcp telemetry :5400+2N<br/>outbound only"]
  TLM --> LINK["link emulator<br/>passes frames in contact"]
  LINK -- ":5050+2N" --> SAT["SAT_* target<br/>= knowledge"]
  GND["ground commands"] -- "uplink :5051+2N<br/>the only inbound path" --> LINK
  LINK -- ":5401+2N" --> BL
  SIM -- "navigator state,<br/>unmodified" --> GW["truth gateway<br/>:5590+20N → :5150+2N"]
  GW --> TRT["TRUTH_* target<br/>= truth"]
```

Nothing flows from the truth side to the flight side: `TRUTH_*` targets have no
commands and the telemetry socket refuses inbound bytes. An acceptance check
writes to the truth port and expects the refusal to be logged.

## What the flight link carries

| Kind | Packet(s) | Source | Checked by |
| --- | --- | --- | --- |
| Rate knowledge | `BSK_LINK_SENSOR_FRAME_TLM` | Basilisk IMU message: bias plus seeded random walk | frame-exact lockstep, freshness, counters |
| Actuator and environment bundle | `BSK_LINK_ONBOARD_STATE_TLM`, `OBC_HK_TLM` | the simulation's device messages each tick, mirrored by `obc_hk` | the FCS supervisor; counts against producers |
| **Sensor readings** | `BSK_LINK_NAV_STATE_TLM` (0x08CF), `BSK_LINK_ATTITUDE_STATE_TLM` (0x08D0) | modelled instruments (`gpsReceiver`, `starTracker`), seeded, with the sigmas the scenario declares | must differ from truth at device scale and agree within bounds |
| **Fuel tank state** | `BSK_LINK_FUEL_STATE_TLM` (0x08D8) | the simulation's `FuelTank` output message each tick, the same value truth reports. No app subscribes: the spacecraft has no fuel sensor | identical to the TRUTH rows; starved and throttled tick counts included; no tank means no frame |
| **Transponder** | `BSK_LINK_TRANSPONDER_STATE_TLM` (0x08DA) | what the spacecraft's receiver observes of the uplink, from the world's access result for the referenced `[[ground_station]]`s: `CARRIER_LOCK`, `RECEIVER_STATE` (NO SIGNAL below the horizon, ACQUIRING above it but under the CNR floor, LOCKED in contact), `CNR_EST_DB` (the link budget's CNR, 0 with no signal, plus seeded noise of 0.5 dB) and `LOCK_COUNT`. No bskforge type and no onboard subscriber | no station means no frame; `outage` and `uplink-loss` read NO SIGNAL, `force-link` reads LOCKED, from the first tick after the link emulator's state names the mode |
| **Power** | `BSK_LINK_POWER_STATE_TLM` (0x08DC) | the Basilisk power modules' outputs each tick (battery `batPowerOutMsg`, panel and load `nodePowerOutMsg`) for a spacecraft with `[spacecraft.power]`; loads plus array sum to the battery net | Basilisk's sign convention (loads negative); before the first step the level is the declared capacity and initial charge; no power section means no frame; no subscriber, and digests are unchanged with or without the section |
| **Ground contact** (ground only) | `CONTACT_STATE_TLM` (truth stream id 2, `BSK_LINK/ContactState`) | one Basilisk `groundLocation` per referenced `[[ground_station]]`, sampled each tick and combined per spacecraft (visible if any station sees it). With a `[[spacecraft.link]]`, the best station's `LinkBudget` adds `CNR_DB`, `MARGIN_DB` (against the declared floor), `RX_POWER_DBW`, `FSPL_DB`, and `DARK_CODE` (LINK / BELOW HORIZON / BELOW MARGIN) | computed every tick in and out of contact; no station means no row; a station without a link sends zeros in the RF fields. `NaN` is never sent |
| **Module telemetry** | `BSK_LINK_MODULE_TELEMETRY_TLM` (`BSK_LINK/ModuleTelemetry`) | the output messages a scenario's `[[telemetry.<vehicle>]]` sets name, one frame per set per tick, up to 32 float64 values | simulation values without an error model, so no truth pair; the plan checks each named field against the module's message |
| **Link state** (ground only) | `LINK_STATE_TLM` (truth stream id 3, `BSK_LINK/LinkState`) | produced by the **link emulator**: the instructor mode, the access result it follows, whether the uplink and downlink are open, frames passed and dropped each way, the downlink rate meter, the one-way delay in force, frames in flight each way and the next uplink arrival | sent every tick, and about twice a second for a spacecraft without a station |
| **Crosslink state** (ground only) | `CROSSLINK_STATE_TLM` (truth stream id 4 of the transmitter, `BSK_LINK/CrosslinkState`) | produced by the **crosslink router** in the link service: the world's range, light time, range and occlusion checks and instructor mode, whether the link is up, relayed packets delivered and dropped, SBN control messages passed, messages in flight and ends connected | sent every tick for each crosslink the spacecraft transmits on |
| **Relayed telemetry** | `RELAY_<TX>_<PACKET>` on the receiver's `SAT_<NAME>` | the transmitter's flight software, republished by the receiver's SBN under a relay id and downlinked by the receiver | the transmitter's packet rate, while the crosslink and the receiver's downlink are up |

The access result **controls the space link**, on the ground: the link emulator
between COSMOS and `gs_tcp` passes whole frames only while the link is open and
drops them otherwise, at the granularity of a tick. The spacecraft is not told;
it sees only its transponder. Instructor modes (`force-link`, `outage`,
`uplink-loss`, `downlink-loss`) are set with `python -m control contact`, not a
command, because the uplink may be what is closed. The world subscribes to each
emulator's state (`:5592+20N`) and, at the start of every tick, gives the
transponder the mode of the newest state received. The truth stream is never
gated.

Each sensor reading is a row in `registry/parts.toml` (container, MsgId, event
id, check). Its acceptance bound is read from the scenario block that built the
device: a gap below `floor·σ` means the flight software is effectively reading
truth; a gap above `3·√3·σ` means the two streams disagree. A spacecraft without
the device sends nothing for it, and a device with no declared sigma stops the
check.

The **fuel row is a degenerate check**: one value seen on two streams. The
stored-ATS Hohmann check selects its source with `HOHMANN_SOURCE`: `truth`
(default) uses the truth stream; `bus` uses only operator-visible packets
(position and velocity from GNSS, the tank from `FUEL_STATE`, `BurnId` from the
spacecraft's `LAST_BURN_ID`). In `bus` mode the two fuel values must agree
exactly. Applied impulse has no bus row and is reported, not checked.

### The equipment manifest

`BSK_LINK/EquipmentManifest` crosses the sensor link each tick but never reaches the
bus. It carries the parts the scenario declares and the digest of the registry
the simulation loaded. `bsk_link` compares the scenario's declaration, the
firmware's build and what the bus streams, and reports on the event bus
(`EQUIPMENT MATCHED`, `SILENT`, `DENIED`, or `EQUIPMENT ABORT`, which stops the lockstep when
the digests differ). It has no TopicId, so no ground copy can exist
(`tests/test_equipment_handshake.py`).

`BSK_LINK/EquipmentState` (0x08D9) restates the result (result, four masks, both
digests, and a per-type hardware presence mask from `sim/parts.equipment_type_list`,
generated as `orrery_equipment_types.h`). It is published only when the result
changes and is excluded from telemetry, like the step ack, because a packet
published inside the sensor-frame wake moves the digests.

`obc_hk` mirrors it to the operator (`equipment_report.txt` on each SAT target):
result, masks, one `Installed*` byte per hardware type (`UNKNOWN` until a manifest
arrives), and per-source ages measured on the housekeeping wake. Presence matters
because one bundle row covers four instruments: removing the magnetometer
changes no row bit, but its presence byte shows it. One age climbing points to an
instrument; all source ages frozen while `OBC_HK` still flows means the
simulation stopped while the flight software is alive. FCS has its own
scheduler watchdog (`ENABLED->SAFE`, latched, cleared from the ground).

### Frame-stamped commands

Physics may depend on the frame, never on arrival time. A command applied on
arrival takes effect on whichever wake runs first, which code layout can change.
`FCS_SET_AUTHORITY` (the stamped form of ENABLE/DISABLE) and
`FCS_SET_CONTROL_MODE` carry `ApplyFrame`; FCS applies them on the first sensor frame at
or past that frame. An early command waits; a late one is applied and logged as
late. `ApplyFrame = 0`, or the unstamped length, keeps on-arrival behaviour.

## The rules

1. **Flight software never sees truth.** `TruthState` has no TopicId, so no MsgId
   and no cFS packet can exist. `tests/test_eds2cosmos.py` fails if a `TRUTH`
   packet appears in generated flight definitions.
2. **Truth enters COSMOS on its own interfaces, per spacecraft:** a
   `TRUTH_<vehicle>` target, its own gateway and TCP port, and explicit
   `MAP_TARGET`. Flight and truth never share a socket, interface or target.
3. **Truth is telemetry-only at three layers.** There are no command
   definitions; the gateway counts, refuses and logs inbound bytes; and truth
   has no actuators.
4. **Operators compare; they never control from truth.** Screens show truth and
   knowledge side by side so the gap (gyro bias plus noise, about 1e-5 to 1e-3
   rad/s) is visible. A control path that reads truth is a bug. The acceptance
   check requires truth and knowledge to differ and to agree within bounds.
5. **Simulation control is a separate channel.** Instructor commands (faults,
   link modes, delay, pause and pace) reach the world through `control` and the
   run-control socket (`sim/run_control.py`), are logged with their tick in
   `events.jsonl`, and never write to the truth port or the flight link.
6. **The spacecraft clock is the simulation clock.** cFE TIME latches the sim
   time of the newest frame in place of the host clock (`bsk_link` sets it
   before waking any app), so MET does not move between frames or while a run
   is paused. In FOLLOW, `bsk_link` corrects MET and STCF when they disagree
   with the frame, and a ground `TIME SET` is refused. `TIME SYNC FREEZE` hands
   MET to the ground; sets are then forward-only, each result is an EVS event,
   and MET still advances only with frames. `OBC_HK`'s `MISSION_CLOCK_S` shows
   which clock is in use.

## The automated check

`sim/truth_checks.py`, per spacecraft:

- truth and knowledge interfaces both stream, and `TRUTH_STATE_TLM` is fresh
  (`SIM_TIME_S` advances);
- `|ω_truth|` and `|ω_knowledge|` differ (> 1e-6) yet agree (< 3e-3) while
  coasting;
- every landed registry row with a `truth_pair` check runs: GNSS position and
  velocity per component against declared sigmas, and the star tracker as the
  angle between its quaternion and the truth MRP at the same tick;
- enabling FCS through the flight target makes `|ω|` fall in the truth stream;
- a command to the truth target fails because the definition does not exist;
- raw bytes written to the truth port are refused and logged;
- no interface logs an UNKNOWN packet.

Offline tests check every telemetry MsgId byte-for-byte against its generated
definition.

## Kinds of value

The interface says where a value came from. Each registry row is also one of
three kinds. The registry has no field for the kind (see the end of this page),
so reviewers enforce it.

- **measurement**: produced by the spacecraft's own hardware model (sensor,
  ADC, tracker, receiver), whatever interface carries it.
- **truth**: declared by the simulation with no instrument behind it. It never
  enters the flight software. Simulation state sent on the telemetry path (fuel,
  battery) is truth, and is allowed only where the row claims no measurement.
- **derived**: computed from other rows by a stated formula; it keeps its
  inputs' kinds visible through `inputs`. Accuracy does not make it a
  measurement.

The same part can differ by spacecraft: `mag_field` is a measurement with a
magnetometer and truth without one, so the kind belongs to the row.

Each row also names its **presence** condition (`sim_fuel`, `sim_css`), so a
spacecraft claims a row exactly when the module exists; a missing frame means
the module is absent, not zero.

## Fuel, charge and power

`fuel` (`FuelState`, 48 bytes: remaining, spent, starved, throttled) comes from
the tank's `fuelTankOutMsg`; `power` (`PowerState`, 56 bytes: level, net, array,
housekeeping, wheels) comes from the battery's `batPowerOutMsg`, with Basilisk's
sign convention so the four power fields sum to the battery net. No tank or
battery means no frame.

| Signal | Message | Fields |
| --- | --- | --- |
| propellant | `FuelTankMsgPayload` from `FuelTank.fuelTankOutMsg` | `fuelMass`, `fuelMassDot`, `maxFuelMass` |
| battery | `PowerStorageStatusMsgPayload` from `SimpleBattery.batPowerOutMsg` | `storageLevel`, `storageCapacity`, `currentNetPower` |
| per-load demand | `PowerNodeUsageMsgPayload` from array, sink and wheel nodes | `netPower` |
| bus voltage at the wheels | FSW `rwMotorVoltage` | `v_bus`, `v_hat` |
| wheel hardware | `RWConfigLogMsgPayload` | `Omega`, `u_current`, `u_max`, `frictionTorque` |

**None of these is a measurement.** `SimpleBattery`, `SimplePowerSink`,
`SimpleSolarPanel`, `ReactionWheelPower` and `FuelTank` have no error model (no
noise, bias, bounds or seed in Basilisk 2.12). These rows therefore carry no
`truth_pair` check; only `gnss`, `attitude` and `opnav` do. Comparing a
simulation value with itself would always pass.

A mission that wants a fuel or charge *reading* can:

1. **Report the simulation value as truth.** Cheap and accurate, with no
   possible comparison.
2. **Add an instrument.** A bskforge sensor that reads one of the messages above
   and outputs a seeded, noisy copy: `noise_sigma` as a fraction of span,
   `bias_fraction`, and a per-instrument `rng_seed` (Basilisk sensors share a
   default seed, so instruments are correlated unless seeded). The bus then
   carries a measurement and the check compares it with `fuelMass`.

Basilisk provides no such gauge, so no fuel or charge row may claim to be a
measurement.

Battery **faults** (a refused load, a brownout) change what the spacecraft
does; a faulty gauge changes only what the operator sees. They stay separate
rows.

### Temperature: an implemented instrument

`thermal` takes option 2. `sensorThermal` integrates a node temperature (sunlight
heats it, shadow cools it) and `tempMeasurement` reports it with seeded noise
(`noise_sigma_C`, `rng_seed`). Only the reading is on the bus: `ThermalState`
(32 bytes: `SimTimeS`, `Frame`, `GaugeId`, `Temp_C`) from `tempOutMsg`. The node
temperature is truth, and the truth stream carries no temperatures.

So the row has no `truth_pair`; `tests/test_thermal_check.py` checks the pair
in-process: a gauge declaring 1.5 °C errs at that scale, a gauge declaring no
noise equals its node, and the node temperature changes.
`sim/scenarios/thermal_probe.toml` flies a panel into a SPICE-computed shadow.
A `sensorThermal` subscribes to `sunEclipseInMsg`, so adding a panel adds the
eclipse model.

### Scale factors are not sigmas

`imuSensor.gyro_scale` multiplies the whole output:
`report = scale ⊙ (rate + bias + walk)`. Its error grows with rate and
integrates over time, unlike the stationary terms scenarios declare
(`coarseSunSensor.noise_sigma`, `imuSensor.gyro_bias` and `gyro_walk`,
`magnetometer.noise_sigma`, `starTracker.white_noise`);
`tests/test_gyro_scale_check.py` shows the effect. The registry bounds only
`attitude`, by `angle_sigma = white_noise`. No scenario declares `gyro_scale` or
`accel_scale`, and `tests/test_error_model_census.py` fails if one does. Bounding
a scale factor needs the factor, the rate and the time horizon, which the
registry does not store.

### Disturbance torques cannot be checked against truth

`[[spacecraft.disturbances]]` (`externalTorque`, `torquePulse`) pushes a
spacecraft with no actuator and no message (`tests/test_disturbance_dynamics.py`).
It moves truth and the gyro reading together, so the truth-versus-knowledge gap
stays zero. Checking it would need a predicted `torque × horizon² / 2I`, which
the ground does not keep. No scenario declares a disturbance, and
`tests/test_error_model_census.py` enforces that.

### Hinged panels report state, not a check

`[[spacecraft.hinge]]` adds a panel on a root spring; `BSK_LINK/HingeState`
carries its angle and rate. Nothing measures them, so like `fuel` and `power`
the row has no check. `tests/test_hinge_dynamics.py` checks the physics:

- period `2·pi·sqrt((I + m·d²)/k)`: `inertia_kg_m2` is about the panel's centre
  of mass, not the hinge;
- damping decays the envelope with time constant `2I/c`;
- the hub's counter-rotation matches momentum conservation,
  `I_panel · thetaDot / I_yy`, so panel motion is visible in rate data;
- with a spring, the joint comes to rest at `angle_ref_deg`;
- a `[spacecraft.hinge.motor]` drives the joint to its target angle.

### Downlink traffic flows only in contact

`[[downlinks]]` is a queued volume on a station link: requested rate, packet
size, retry limit and seeded losses. `tests/test_downlink_check.py` checks
that the rate never exceeds the request, that removed bits equal delivered plus
abandoned, and that with packet error rate 1 nothing is delivered.

The station's `min_elevation` drives the access state, and the drain's
`bitRateRequest` stays zero while the station cannot see the spacecraft.

- **`CnrDb` is a free-space ratio, not visibility.** `LinkBudget` ignores the
  planet, so `CnrDb` can be high while `Visible=0`. Use `Visible` and
  `BestElevationDeg` for access.
- **`droppedDataRate` changes unit with `remove_on`:** bytes lost under
  `"attempted"`, attempts spent under `"delivered"`. No orrery frame carries it.

Basilisk checks events only inside `ExecuteSimulation()`. orrery steps the
simulation with `bskforge.step_processes` (`sim/lockstep.py`), which adds that
check; stepping by hand without it leaves the drain closed.

`BSK_LINK/DownlinkState` (80 bytes, row `downlink`) carries the request, the
delivered rate, the queued bits and both cumulative counters, with
`RemovalPolicy` so a reader knows how they relate (`DELIVERED ONLY`: equal;
`ATTEMPTED`: removed ≥ delivered). `sim/scenarios/downlink_probe.toml` queues
2e6 bits for a 47.1 s pass; `tests/test_downlink_scenario.py` compares the frame
with the module on every step. Other scenarios declare no traffic and send no
frame.

### Effector ownership is simulation state

`FCS SET_CONTROL_MODE` selects a control mode and which source commands its effector
from the stamped frame on: the pointing mode's torque goes to the wheels, the
station-keeping mode's force to the thrusters. The switch happens in the
simulation: each effector input has one publisher, so it is re-pointed between
the control mode and the bus after a neutral command is written. The simulation
receives `BSK_LINK/ControlModeCommand` (32 bytes) from FCS on the stamped frame, once per
handover. `BSK_LINK/AuthorityState` (88 bytes, row `authority`) reports who
commands each effector and, per effector, requests, grants and refusals.

There is no truth pair; `tests/test_authority.py` checks that requests minus
granted equals refused and that the counts move by exactly the returned
results. A spacecraft without thrusters reports `NozzlesOwner = UNMOUNTED` (0);
an order for a missing effector or an unknown mode increments
`RefusedNoEffector`. A handover appears in the frame of the following tick.

### Pointing guidance is flight-software state

`BSK_LINK/GuidanceState` (88 bytes, row `guidance`) reports the active pointing
mode and the tracking error the onboard controller acts on, computed in the
simulation from navigation, not truth. FCS reads it to answer each
`BSK_LINK/PointingCommand` (`LastSeq`, `LastResult`) and to judge convergence;
`tests/test_pointing_modes.py` checks it against the mode the world applied.

## Known gaps

- **Value kinds are not in the registry.** `registry/parts.toml` records
  presence, output, provider and container, but no kind. A row with
  `kind = "truth_pair"` has a check; nothing says it is a measurement.
- **Simulation state on the telemetry path has no kind that fits.** `fuel` and
  `power` are truth sent as telemetry because no gauge exists.
- **Flight software does not detect stale inputs.** A frozen instrument and a
  silent one look the same to the estimator, and no row records the difference.
