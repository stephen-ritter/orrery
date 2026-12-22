# demo-sat

A whole mission pack: stock cFS with `ci_lab`, `to_lab` and `sch_lab`, a
driver app (`fsw/apps/demo_io`) on simulated hardware, a three-wheel rate
damper (`fsw/apps/demo_acs`), orrery's link app, time module and device host, a
C++ Basilisk extension (`world/`) and a COSMOS target (`ground/cosmos/DEMO_SAT`).
See [mission packs](../../../docs/mission-packs.md).

Each step `demo_io` reads a rate gyro at `/dev/i2c-1` address 0x68, the wheel
speeds its three wheel controllers report on `can0`, and the attitude lines of
a star tracker on `/dev/ttyS1`, then hands `demo_acs` its sensor packet; it
sends `demo_acs`'s torques to the wheel controllers, whose models
(`fsw/devices/demo_devices.c`) close the step
([pack devices](../../../docs/pack-devices.md)).

From the repository root:

```sh
examples/packs/demo-sat/world/build.sh    # the extension wheel, in the firmware image
examples/packs/demo-sat/build.sh          # the flight image, then pin and zip
python -m control packs install examples/packs/demo-sat/build/demo-sat.zip
python -m control run examples/packs/demo-sat/scenario.toml
```

Both builds need only Docker and the `orrery-firmware` image, which carries the
pinned cFS core; a local `cfs_mission/cFS` checkout or `CFS=<path>` builds
against that instead. Without the repository's `.venv`, `build.sh` pins and
zips in the `orrery-app` image. Each step's output streams to the terminal and
stays in `build/*.log` and `world/dist/build.log`. Without a local Python,
install `build/demo-sat.zip` from the console's Packs page and fly
`scenario.toml` from the editor.

`scenario.toml` tumbles a three-wheel spacecraft that flies the pack with
`[pack] chief = "demo-sat@1.4.0"`. The damper runs from boot, against the
extension's residual torque placed with

```toml
[[spacecraft.modules]]
module = "demo_ext.residualTorque.ResidualTorque"
name = "residual"
settings = { torque_B = [0.0, 0.0, 0.05] }
```

and brings the body rate to about a fifth of its start in two minutes. The
run's COSMOS bundle carries the pack's target under the vehicle's name,
`SAT_CHIEF`: `ACS_SENSOR` holds the gyro rates and wheel speeds `demo_io` read
from its devices, `ACS_WHEELS` the torques `demo_acs` commanded, and `ATTITUDE`
the star tracker's quaternion.
