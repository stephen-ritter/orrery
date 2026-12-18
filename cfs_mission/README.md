# cfs_mission: the cFS mission

The NASA cFS core is fetched, not committed: `cfs.lock` pins it (tag `v7.0.1`)
and `scripts/fetch_cfs.sh` fetches it into `cfs_mission/cFS/` (gitignored).
The core stays unmodified; the mission lives in `mission/` and is added at
configure time:

- `-DMISSION_DEFS=<here>/mission/orrery_defs` (mission defs outside the cFS tree)
- `CFS_APP_PATH=<here>/mission/apps` (extra app search path; entries are the
  **parents** of app directories)

```bash
scripts/fetch_cfs.sh            # fetch the pinned core (idempotent)
scripts/fetch_cfs.sh --verify   # check the checkout against the pin
```

The firmware service (`services/firmware.py`) builds each spacecraft's
firmware for a run. To build in this checkout, use `scripts/mission_build.sh`,
which runs `./build.sh [prep|build|install|all|run]` inside the firmware image
with the repo at `/work`, as your host user. `ORRERY_VEHICLE=<name>` builds into
`mission/build-<name>/`; otherwise `mission/build/` holds the all-apps build.
The executable is `exe/cpu1/core-cpu1`, started by `./container-start`; app
modules and tables install to `exe/cpu1/cf/`.

## Apps

Which apps a spacecraft runs comes from its scenario (`registry/apps.toml`,
`codegen/emit_applist`). orrery's apps:

| App | Does |
| --- | --- |
| `tick_sch` | sends the periodic requests in `registry/schedule.toml` on the simulation tick |
| `bsk_link` | the Basilisk link: ZeroMQ plus the EdsLib database; moves `BSK_LINK` frames on and off the software bus, sets the simulation clock, runs the equipment check |
| `fcs` | flight control: rate damping, pointing modes, momentum management, burns behind a propulsion arm, SAFE; tables `FCS.Gains`, `FCS.Limits`, `FCS.Momentum` |
| `gs_tcp` | ground commands and telemetry over TCP on the radio ports, the ground command count check, the `GS_TCP.Filter` table |
| `cf_tcp` | CFDP PDUs between CF and the link service over TCP |
| `obc_hk` | spacecraft housekeeping from the bus |
| `eps`, `thermal` | the PDU, load shedding and heater thermostats |
| `cam`, `payload` | camera commanding and the imaging payload |

NASA's apps, from the pinned cFS checkout unless noted:

| App | Does |
| --- | --- |
| `sc` | stored commands: ATS and RTS. A patched copy lives in `mission/apps/sc/`; the ground builds every table (`sim/ats_compose.py`) |
| `lc` | limit checker: watchpoints and actionpoints that start RTSs |
| `cf` | CFDP file transfer |
| `ds`, `fm`, `hk` | data storage, file manager, combined housekeeping packets |
| `hs` | health and safety: app monitoring with restart or processor reset, the watchdog, CPU utilisation; tables generated from `registry/apps.toml` |
| `mm`, `md`, `cs` | memory peek, poke, load and dump; dwell packets; background checksums of the cFE core and the tables `[memory.<vehicle>]` names. Only on a vehicle with that section |

## Mission definitions

| Path | Contents |
| --- | --- |
| `mission/orrery_defs/eds/` | the EDS message definitions: topic ids and one package per orrery app, the source for flight decoding, the simulator's database and ground definitions |
| `mission/orrery_defs/tables/` | default tables for NASA apps: CF config, DS, HK copy, HS, LC, SC RTSs and CS's table of tables |
| `mission/orrery_defs/clock/` | the simulation clock cFE TIME latches in place of the host clock, and the watchdog HS services |
| `mission/orrery_defs/inc/` | shared headers: message and topic ids, frames, ports, the simulation clock; builds add the generated store and table headers |
| `mission/orrery_defs/targets.cmake` | the CPUs and the app list, read from the generated fragment |
