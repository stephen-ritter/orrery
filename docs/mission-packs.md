# Mission packs

A mission pack is how a vehicle that orrery does not ship flies in orrery: its
own cFS flight image, the Basilisk modules for hardware Basilisk lacks, its 3D
models and its ground definitions. A pack is a versioned zip owned by whoever
owns the vehicle. orrery reads it with generic loaders, so adding a vehicle
never changes orrery's code.

A pack holds flight software, Basilisk modules, or both. One with modules alone
is an [add-on](#add-on-packs): any spacecraft can carry them, whatever flight
software it flies.

[The link contract](link-contract.md) is the wire between the world and a
flight image, [the pack mapping](pack-mapping.md) is how a pack's own messages
meet it, [pack devices](pack-devices.md) is how its driver apps meet simulated
hardware, and [`packkit`](../packkit/README.md) holds the cFS pieces a mission
adds to its build. [`examples/packs/demo-sat`](../examples/packs/demo-sat) is a
whole pack: stock cFS, a driver app on an I2C gyro, CAN wheel controllers and a
serial star tracker, a rate-damping app, a C++ Basilisk extension and a COSMOS
target.

## Who a pack is for

A vehicle manufacturer with cFS flight software of its own: its own cFS
release, apps, message IDs and tables, usually without EDS. Its flight software
and component models are its property and may be export controlled, so a pack
carries binaries pinned by hash; orrery never requires source.

orrery's own cFS build, the generic bus with `fcs`, stays the built-in vehicle
for training and for teams without flight software of their own.

## What a pack carries

```
my-sat/
  pack.toml            identity, versions, and every file below by sha256
  mapping.toml         the world's frames <-> the pack's software bus messages
  flight/fsw.tar.gz    the flight image: exe/cpu1/core-cpu1 and exe/cpu1/cf/
  world/*.whl          Basilisk extension wheels
  models/              OBJ or glTF spacecraft models
  ground/cosmos/NAME/  the pack's COSMOS target: cmd_tlm/, screens/, ...
```

From a directory, a pack holds only the files `pack.toml` names, `ground/` and
top-level README, LICENSE and NOTICE files; build trees beside them are left
out. `python -m packs` checks, pins and zips one:

```sh
python -m packs check my-sat/          # refuse or admit, as orrery's install does
python -m packs pin my-sat/            # rewrite every sha256 in pack.toml
python -m packs zip my-sat/ -o my-sat.zip
```

### `pack.toml`

```toml
name = "my-sat"                 # lowercase, digits and '-'
version = "1.2.0"               # a new build is a new version
contract = 1                    # the link contract the image speaks
description = "..."

[flight]
cfs = "7.0.1"
image = { file = "flight/fsw.tar.gz", sha256 = "..." }
mapping = "mapping.toml"        # the default

[world]                         # optional: Basilisk extensions
basilisk = "2.13.0"             # the release the wheels were built against
python = "cp314"
wheels = [{ file = "world/my_ext-1.0-cp314-cp314-linux_x86_64.whl", sha256 = "..." }]

[[world.effectors]]             # classes the world attaches to the hub
module = "my_ext.plate.Plate"
kind = "dynamic"                # or "state"

[ground]                        # optional: the pack's UDP ground apps
tlm_port = 2234                 # each port is a base: the app adds its processor id less one
cmd_port = 1234
enable_output = { mid = 0x1880, code = 6 }   # sent with 127.0.0.1 until telemetry flows

[[models]]                      # optional
name = "my_sat"
files = [{ file = "models/my_sat.glb", sha256 = "..." }]
```

orrery refuses a pack, naming the reason, when its contract is not the one the
world speaks, a pinned digest does not match, the flight image holds anything
outside `exe/` or a link leaving it, the mapping does not compile, a wheel is
built for another Basilisk release or cannot be imported by the world's Python,
or `ground/cosmos` holds anything but one target folder.

## The flight side

The image runs as built. `packkit` pieces go into the mission's own build:

- **`orrery_link`**, a cFS app that speaks the link contract. Each step it
  builds the pack's own messages from the world's frames, wakes the pack's apps,
  and returns their actuator commands. The compiled mapping drives it; orrery
  writes it into the image as `cf/orrery_link.map` at install.
- **`orrery_time`**, which makes cFE TIME read the world's simulation time, so
  onboard time moves only when a step runs.
- **`orrery_devices`**, the device host, when the pack's driver apps run on
  simulated hardware.

A flight computer boots the image's own `cfe_es_startup.scr` through orrery's
`container-start`, with the world's endpoints in `ORRERY_ZMQ_SENSOR_ENDPOINT`
and `ORRERY_ZMQ_CMD_ENDPOINT`, the spacecraft's name in `ORRERY_VEHICLE` and
processor id slot + 1. Control waits for the link app's
`orrery_link: contract 1 ready` line before the world flies.

**The step barrier.** The world holds each step until the flight image
acknowledges it. The pack names the message that ends its step, usually its
control law's actuator command, and the link app acknowledges when that message
follows the step's frames. A step that never produces it stops the run at the
world's timeout.

**Devices.** A pack's driver apps open their hardware's Linux devices as on
the vehicle. The mapping places each device, serial, I2C or CAN, with a model
library the pack builds into its image, and names the world values the model
reads and the actuator slots it commands. The flight computer preloads orrery's
device host, which answers the drivers' calls from the models
([pack devices](pack-devices.md)).

**Actuators.** The link contract's `ACTUATORS` frame carries a torque per
wheel, an on-time per thruster and a dipole per torque rod. The world applies
each to its Basilisk effector, clipped to the device's limits and the tank. A
frame whose counts differ from the spacecraft's is refused, and the world log
says which count disagreed. A pack spacecraft's run is judged by its link: it
passes when every step was acknowledged cleanly, its image commanded, and
nothing was refused (`PACK RUN OK`).

## Ground

A pack with `[ground]` flies with its own ground apps, such as cFS's `ci_lab`
and `to_lab`. Its flight computer runs a radio bridge beside the core
(`services/pack_radio.py`) that serves the radio ports orrery's link service
dials and carries packets to and from the pack's UDP ports, so the space link
emulation, delays and contact windows apply to a pack spacecraft like any
other. The bridge stays up across core resets.

A pack's COSMOS target under `ground/cosmos/<NAME>/` replaces orrery's
definitions for that spacecraft in the scenario's generated COSMOS plugin,
renamed to the spacecraft's target name; the truth target stays orrery's. A pack
without `[ground]` flies with no ground link.

## The world side

A pack's Basilisk modules are extensions: wheels built with `bsk-sdk` against
the Basilisk release orrery runs, holding C, C++ or Rust modules. Installing one
never rebuilds Basilisk, and no Python runs in the step. Each run puts its
packs' wheels on the world's import path; they are never installed into the
image. Build them where the world's Python and C library match, as
`examples/packs/demo-sat/world/build.sh` does in the firmware image.

A scenario places a module with bskforge's `[[spacecraft.modules]]`. A module
whose class the pack lists in `[[world.effectors]]` is attached to that
spacecraft's hub before the simulation starts, as a dynamic or state effector;
the world log names each attachment.

### Add-on packs

A pack may leave out `[flight]`, and with it `contract`, `[ground]`, the mapping
and a COSMOS target. A scenario loads the modules of such a pack for the whole
run and leaves every spacecraft's flight software as it is:

```toml
[addons]
packs = ["bsk-modules@0.1.0"]
```

A pack with flight software can be listed too: the run loads its modules and
flies nothing else of it. A run is refused when two of its packs hold a Python
package of the same name.

### Modules that look at the scene

A sensor such as a lidar measures what the renderer draws. A pack lists such
classes in `[world]`:

```toml
scene = ["bsk_modules.lidar.Lidar"]
```

Before the run starts the world gives each placed one `endpoint`, the renderer's
ZeroMQ address, and `carrier`, its spacecraft's name, and calls
`addVehicle(name, stateOutMsg)` for every spacecraft, moving part and MuJoCo
body the renderer draws. The scenario needs a `[[camera]]`, since the renderer
runs only for one. [Forward predictions](forward-prediction.md) fly without
these modules and without any module that reads one.

### Telemetry and faults of a pack's modules

A pack describes what its modules report and which faults they take. Only the world
loads the classes, so control, the console and the COSMOS plugin go by these tables:

```toml
[[world.modules]]
module = "bsk_modules.tracker.LidarTracker"
outputs = { relOutMsg = { r_DC_H = 3, v_DC_H = 3 }, statusOutMsg = { deviceStatus = 1 } }

[[world.modules]]
module = "bsk_modules.lidar.Lidar"
faults = [
  { fault = "dropout", sets = "lost", help = "sees nothing" },
  { fault = "noise", sets = "rangeNoiseStd", unit = "m", help = "range noise of this size" },
]
```

`outputs` names each output message's numeric fields and how many values each
holds. A `[[telemetry.<vehicle>]]` set then carries them like any module's. The
world compares a set with the live message before the run starts and refuses one
that differs.

While a fault is active the world holds the module attribute `sets` names: true,
or the fault's value when it has a `unit`. Clearing it restores what the scenario
set. The module is a component of its spacecraft under its `name`, for the
instructor and for `[[events]]`.

Rust modules in Basilisk are scheduled modules only; a Rust model evaluated
inside the integrator needs a C++ effector that calls it.

## Installing and flying

An admin installs a pack from the console's Packs page or the command line:

```sh
python -m control packs install my-sat.zip
python -m control packs                       # list
python -m control packs remove my-sat@1.2.0
```

Control checks the pack whole, then gives each service its part: the flight
image to the firmware store under its sha256, the wheels to the world and the
models to the model store. Before a run flies a pack, any service that lacks its
part is given it. One `name@version` holds one set of contents; a
rebuilt pack is a new version.

A scenario flies a pack per spacecraft:

```toml
[pack]
chief = "my-sat@1.2.0"
```

That spacecraft skips orrery's firmware build; the others in the scenario build
and fly as usual.

## Trust

Pack code is native code inside the world and the flight computer. Only an
admin installs a pack, and every part is pinned by hash.

## Running in a pack's CI

A pack lives in its owner's repository. `python -m packs check` runs there, and
a scenario flies headless through `python -m control up`, so a manufacturer's
CI can fly its scenarios on every flight software change.

## Limits

- Crosslinks ride orrery's SBN apps; a scenario cannot crosslink a pack
  spacecraft.
- Devices route serial, I2C and CAN; SPI and GPIO drivers have no route.
- F´ flight software has no link app.
