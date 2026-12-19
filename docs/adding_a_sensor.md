# Adding a sensor

Adding a device type that is already registered is a scenario edit. This page
covers adding a device type the project has never carried.

Two files define a part. The scenario (`sim/scenarios/*.toml`) owns the
**hardware**: which devices a spacecraft carries and their parameters. The parts
registry (`registry/parts.toml`) owns what a part **means**: its link topic,
byte layout, bus identity, the app that consumes it, and its acceptance check.
Frame tables, headers, topic defines, COSMOS definitions, screens and the wire
audit are generated from those two files.

```mermaid
flowchart LR
  ROW["registry/parts.toml<br/>row"] --> GEN["codegen.emit_frames"]
  XML["bsk_link.xml<br/>container"] --> EDS["edslink/build.sh<br/>sizes, database"]
  XML --> E2C["eds2cosmos"]
  SCEN["scenario<br/>mounts the device"] --> SIM
  GEN --> SIM["world<br/>packs the frame"]
  EDS --> SIM
  GEN --> FW["firmware<br/>topic defines, digest"]
  SIM -- "frame each tick" --> FW
  E2C --> COSMOS["COSMOS definitions,<br/>screens"]
```

If this page disagrees with the tooling, the tooling is right and this page
needs fixing.

## Is this the right page?

| You are adding | This page? | Instead |
| --- | --- | --- |
| a sensor whose reading the flight software should see | **yes** | |
| an actuator (wheels, torque rods, thrusters) | no, that is a command path | the control mode in flight software and its command definitions; the device itself goes in the spacecraft's `[[spacecraft.effectors]]` block |
| a new flight-software app | no | C source under `cfs_mission/mission/apps/`, a row in `registry/apps.toml`, and its EDS package |
| simulation timing frames (rates, the lockstep handshake, the torque frame) | no | these frames are fixed in code |
| data only the ground may see, such as navigation truth | no | the truth gateway; its container has no topic, so no flight packet can carry it |
| a Basilisk module's output the ground should see | no | a `[[telemetry.<vehicle>]]` set ([adding a scenario](adding_a_scenario.md#telemetry-from-a-module-added-by-class)) |
| a Basilisk module's input the ground should set | no | a `[[commands.<vehicle>]]` set ([adding a scenario](adding_a_scenario.md#commands-to-a-module-input)) |

Rules:

- **Data flows one way.** What the simulation measures becomes a registry row.
  What the ground commands becomes a command definition. A device that does both
  is two entries.
- **A registered part is not a software change.** Adding or removing one costs a
  scenario edit and a restart; the boot handshake reports the new equipment.
- **Mount counts are fixed by the registry.** A part allows one mount per
  spacecraft unless its row raises the limit (four sun sensors, because the
  housekeeping container has four slots). Exceeding it is an error at
  simulation build. A row may set limits only for hardware it names, and rows
  naming the same type must agree.

## Five constraints

1. **The hardware must be a named type in bskforge's schema.** Hardware bskforge
   cannot model needs an upstream bskforge change first, because the parts
   registry, the equipment manifest and the truth check key on its type. A
   module that only changes the simulation can fly sooner as a
   `[[spacecraft.modules]]` entry; a `[[telemetry.<vehicle>]]` set sends its
   outputs to the ground, but flight software sees none of its data.
2. **Sizes are computed.** `container_bytes` must equal what the EDS database
   computes; `bash edslink/build.sh all` prints the real size and rejects a
   mismatch. Fix the XML, not the number.
3. **Identity is data; logic is code.** A row installs a part. Decoding, sanity
   checks and mode logic stay in C, so flight-software belief and simulation
   truth remain independently checkable.
4. **Acceptance bounds come from the scenario.** A row names the *field* in the
   device block that holds the sigma, and the check reads that value. A missing
   or zero sigma stops the check.
5. **A row is proven by a scenario that uses it.** A part no scenario declares
   has never been packed, ingested or reported installed, so add the row together
   with a scenario that mounts the hardware.

## Before you start

```bash
# 1. Does bskforge expose this hardware as a named type?
uv run python -c "
from typing import get_args
from bskforge.schema.sensors import SensorConfig
print(sorted(v.model_fields['type'].default for v in get_args(get_args(SensorConfig)[0])))"

# 2. Is it already registered?
grep -n 'bskforge_type.*altimeter' registry/parts.toml
```

Then answer: **how would you detect that the part is wrong?** That comparison
becomes the row's acceptance check. If you have no answer, register the part with
`implemented = false` and stop.

## Procedure

Each step's output feeds the next. The example part, `altimeter`, is invented.

### 1. Write the row with `implemented = false`

In `registry/parts.toml`:

```toml
[[part]]
name = "altimeter"
display = "radar altimeter (altitude)"
implemented = false                     # set true once the full path works
bskforge_type = "radarAltimeter"   # a type in bskforge's schema
bsk_output_msg = "altimeter"         # which device output message this row reads
zmq_topic = "ALTSTATE"             # link channel name
eds_container = "BSK_LINK/AltitudeState"
container_bytes = 32               # the size step 4 prints
topic_offset = 227                 # next free offset; collisions fail the loader
topic_name = "BSK_LINK_ALTITUDE_STATE_TLM_TOPICID"
mid_name = "BSK_LINK_ALTITUDE_STATE_TLM"
evs_info = "BSK_LINK_ALTSTATE_INF_EID"
evs_info_id = 46                   # next free event id in bsk_link_events.h
evs_label = "altimeter altitude"
consumer = "bsk_link"              # the generic consumer: no per-part C
subscribers = []                   # other apps that read it; checked against their source

[part.declared]
range_sigma = "range_noise"        # a field name in the device block, not a number

[part.check]
kind = "truth_pair"
compare = "vector3"                # one of vector3, rotation_mrp, los_angle
flight_packet = "BSK_LINK_ALTITUDE_STATE_TLM"
truth_packet = "TRUTH_STATE_TLM"
floor = 0.5                        # below floor x sigma the reading is suspiciously exact
ceiling = "3sqrt3"                 # above ceiling x sigma the reading is wrong
epoch = "strict"
```

A scalar reading has no supported comparison. Either add one to the check first,
or check it where both values exist: the thermal sensor is checked against the
simulation in `tests/test_thermal_check.py`, because no truth packet carries
temperatures.

`bskforge_type` (or `bskforge_types` for a bundle) lists the hardware whose
**readings are in the bytes**. A missing type causes a boot mismatch for a
healthy part.

### 2. Write the byte layout

In `cfs_mission/mission/orrery_defs/eds/bsk_link.xml`, add the payload container
and its telemetry wrapper:

- the cFS telemetry header is 16 bytes and the payload is `littleEndian`;
- add padding explicitly with `<PaddingEntry>`; entries pack sequentially;
- floats use `FloatingPoint` entries;
- byte arrays are `uint8` arrays; EDS arrays flatten to `_0 … _n`, so a ground
  `ARRAY` item needs integer elements;
- never write `--` inside an XML comment: the EDS tool crashes.

### 3. Add the event id

In `cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link_events.h`, add one
`#define` matching `evs_info` and `evs_info_id`. That is the only per-part
flight-software change; the consumer is generic.

### 4. Generate, then measure

```bash
uv run python -m codegen.emit_frames     # frame table, headers, topic defines, registry digest
bash edslink/build.sh all                # computes real container sizes and checks them
```

Put the size `edslink/build.sh` prints into `container_bytes`.

Every service image carries the EdsLib library built from the EDS, so before flying run
the full `docker compose build` (`scripts/compose.sh build`), not only the firmware image.

If you edit a row and skip `emit_frames`, the flight software aborts at boot
with `EQUIPMENT ABORT` (below): the firmware and the simulation were built from
different registries.

### 5. Produce the data in the simulation

In `sim/forge_scenario/frames.py`, add a property that reports whether the spacecraft
has the device and a provider that packs the device's own output message. A
row's `presence` names an entry in `STREAM_FACTS` and its `provider` names one in
`STREAM_PROVIDERS` (both in `sim/forge_scenario/streams.py`); the package refuses
to import if either is missing.

```python
@property
def has_sim_altimeter(self) -> bool:
    """Whether the spacecraft has the device that feeds ALTSTATE."""
    return self._altimeter_sub is not None


def altimeter_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
    """Pack one ``AltitudeState`` from this spacecraft's device message."""
    return encode_container(
        "BSK_LINK/AltitudeState",
        {
            "SimTimeS": float(sim_time_s),
            "Frame": int(frame),
            "AltitudeM": float(self._altimeter_sub().altitude),
        },
    )
```

```python
STREAM_FACTS = {..., "sim_altimeter": lambda b: b.has_sim_altimeter}
STREAM_PROVIDERS = {..., "altimeter_state": "altimeter_state_bytes"}
```

Call the subscriber (`self._altimeter_sub()`) to get the last payload.

Hardware declared as a spacecraft-level section (`[spacecraft.power]`,
`[spacecraft.thermal]`) has no `[[spacecraft.sensors]]` block, so add its type to
`ForgeBody.installed_types` (as power does) or it reports `NOT_INSTALLED`, and count its
`instances` limit by hand. Spacecraft-level lists (`[[spacecraft.hinge]]`) have
no `type` field; a non-empty list is the declaration.

`encode_container` only accepts containers of implemented rows and
checks the packed length against the row. Publish order is insertion order,
because the trajectory digest hashes the stream.

A part with several instances per spacecraft (one per `[[camera]]` block, for
example) returns a list of payloads, published in order on the same topic. Each
frame carries its instance id in the row's `instance_field`, and the boot
handshake compares declared ids with streamed ids.

A spacecraft without the device streams nothing and reports the part's bit
clear; nothing is zero-filled. The property checks that a message subscriber
exists, not a flag.

### 6. Extend the acceptance check if needed

`compare` must name a comparison the check can execute. An implemented row whose
`compare` is unsupported stops the run and names the row; add the comparison to
`sim/truth_checks.py` in the same change.

### 7. Build and regenerate ground definitions

```bash
bash scripts/mission_build.sh                              # firmware and its provenance stamp
bash scripts/regen_defs.sh                                 # COSMOS reference defs and default plugin
```

Download the scenario's COSMOS plugin again from the Fly dialog and install it; its
gem version follows the generated files.

### 8. Set `implemented = true` and verify

The registry is checked against bskforge's schema in both directions: a row
naming an unknown type fails, and so does an implemented row whose check cannot run.

```bash
bash scripts/verify.sh                  # offline, build and live checks
```

Or individually:

```bash
uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run ty check
ORRERY_SCENARIO=sim/scenarios/pair_ops.toml uv run python -m sim.truth_checks
uv run python -m control run pair_ops       # with the services up: docker compose up -d
```

A new sensor must not change the trajectory digest, a hash of `(tick, |omega|)`
(`sim/lockstep.py`). The paired checks compare runs within one session exactly:
plain and contact runs match, camera traffic leaves the digest unchanged, and a
scheduled run repeats itself and differs from the plain one. If a baseline moves
after a rebuild or a version bump, re-baseline and say what moved in the commit
message. An actuator is the exception: closing a loop is supposed to move the
digest.

## Row fields

| Field | Meaning | Checked by |
| --- | --- | --- |
| `name` / `display` / `evs_label` | names in logs, screens and boot reports | operators |
| `implemented` | `false` registers the part; `true` enrolls it in every audit | the registry audit |
| `bskforge_type` / `bskforge_types` | which devices' readings are in these bytes | bskforge's schema |
| `bsk_output_msg` | which output message of the device this row reads | the provider |
| `zmq_topic` | link channel name | the lockstep loop's topic set |
| `eds_container` / `container_bytes` | byte layout and its size | `edslink` computes it; the audit rejects a mismatch |
| `topic_offset` / `topic_name` / `mid_name` | bus identity on the generated files | mirror tests; collisions fail at load |
| `evs_info` / `evs_info_id` | the consumer's event id | the event-id audit |
| `consumer` / `subscribers` | which apps read the frame | checked against app source |
| `instances` | per-spacecraft mount limit for the named hardware | the loader and simulation build |
| `instance_field` | the container entry holding the instance id | the loader and the boot handshake |
| `[part.declared]` | names of device-block fields that hold acceptance bounds | read from the scenario at run time |
| `[part.check]` | the acceptance check: what is compared, with what, within what bounds | the check rejects what it cannot run |

## What an implemented part gets

A flight telemetry packet, COSMOS definitions for every spacecraft, a line on
each spacecraft's equipment screen (`screens/equipment.txt`, generated with
the scenario's plugin), a slot in the byte-level telemetry audit, an acceptance check
bounded by the device's own sigma, and a presence report at boot. None of it is
written per part.

## Boot equipment reports

Every tick the simulation sends a manifest: the parts the scenario declares,
the frames it streamed, and the digest of the registry it was built with. The
flight software compares this with its own build and the bus, and reports each
change. Masks are hex, one bit per row.

| Console line | Meaning | Check first |
| --- | --- | --- |
| `EQUIPMENT MATCHED: declared=… streamed=… registry=…` | all views agree | nothing; a spacecraft with no parts reports `declared=00000000` |
| `EQUIPMENT SILENT: manifest claims <part> … bus never streamed it` | the scenario declares the device but no frame arrived | does the property return true? is the device message ever written (look for `BSK_WARNING … not properly initialized` in the world log)? was the row disabled at boot by a size mismatch? |
| `EQUIPMENT DENIED: bus streams <part> … the manifest denies` | a frame arrived for an undeclared part | usually `bskforge_types` is missing a type; an injected fault also causes this and is printed in the world log |
| `EQUIPMENT SILENT: manifest claims <row> id <n> but no frame carried it` | a declared instance id never appeared | does the device exist and run? does every frame carry its id (`instance_field`, 1..32)? fix a row-level SILENT first |
| `EQUIPMENT DENIED: bus streams <row> id <n> that the manifest denies` | a frame carries an undeclared id | a duplicate mount or an injected id |
| `EQUIPMENT ABORT: firmware built from registry A, world runs B` | the flight software refuses to run with a different registry; the world then stalls | run `emit_frames`, `edslink/build.sh` and `mission_build.sh`, or you are booting old firmware. Offline tests fail first in this case |
| no `EQUIPMENT …` line | no manifest arrived | the world died before the first tick; read its log |
| `EQUIPMENT MATCHED` once, then nothing | correct | reports are printed on change only |

The first tick or two may decode before the first manifest arrives, and no
report is issued for the first few manifests.

Fault injection, always announced in the world log:

```bash
# A report appears only when the injection disagrees with the scenario. For
# EQUIPMENT SILENT, copy the scenario and delete the device's block first.
uv run python -m control run pair_ops --equipment-hide gnss         # streams, manifest denies
uv run python -m control run pair_ops --equipment-digest deadbeef   # wrong registry digest: EQUIPMENT ABORT
```

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `firmware: THE MISSION ON DISK WAS NOT BUILT FROM THIS TREE` | the firmware's provenance stamp does not match the sources | `bash scripts/mission_build.sh`; `ORRERY_ALLOW_STALE=1` runs the old firmware anyway and says so |
| CMake source-directory error | `cfs_mission/build.sh` was run on the host | use `bash scripts/mission_build.sh` |
| a packet decodes as garbage, or the size audit fails | `container_bytes` is wrong or padding is missing | run `bash edslink/build.sh all`, use its size, add `<PaddingEntry>` |
| the EDS tool crashes on your XML | `--` in an XML comment | remove it |
| a ground array shows nonsense | EDS arrays flatten to `_0 … _n`; ground `ARRAY` items need integer elements | use integer elements or separate entries |
| a quaternion comparison is off by a sign or conjugate | Basilisk's `qInrtl2Case` is scalar-first; truth attitude is an MRP | compare by rotation angle, not by component |
| COSMOS shows the old packet layout | the reference defs were not regenerated | run `bash scripts/regen_defs.sh` and fly again |
| the world stops with `LOCKSTEP STALL` | a container refused a tick, usually after `EQUIPMENT ABORT` | fix the mismatch |
| telemetry is missing a packet the flight software sends | the host message-queue limit truncates bus pipes | raise `fs.mqueue.msg_max` to at least 32 |

## What the registry does not hold

- **Message ids are per firmware; hardware is per scenario.** A MsgId is a
  compile-time constant, so a scenario cannot set it.
- **One device can feed several frames.** A star tracker fills both the
  housekeeping bundle and the attitude frame; a manifest cannot express that
  mapping without duplicating the wire schema.
- **Acceptance bounds are not simulation parameters.** Keeping them out of the
  scenario stops a scenario edit from loosening its own check; the row names
  the field that holds the sigma instead.
- **Device numbers.** Rows hold no sigmas, so they do not go stale when hardware
  improves.

## Related

- [data_provenance.md](data_provenance.md): how telemetry, truth and commands are
  kept apart.
