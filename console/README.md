# orrery console

The instructor station for orrery. It edits scenario files as blocks or as raw
TOML, checks them against bskforge's schema and orrery's launch rules as you
type, predicts which flight-software builds a launch needs, flies the fleet,
drives the run as instructor, shows every camera's frames, and grades and
debriefs each flight.

The server is FastAPI (`console/`); the app is Vue 3 (`console/web/`). The
console owns scenario files: editing, validation and the firmware outlook. It
hands runs, flight records and system state to the control service, which flies
scenarios on orrery's services ([docs/architecture.md](../docs/architecture.md)).

## Running it

`docker compose up -d` runs it as the `console` service at
<http://localhost:8470>, with the web app built into the image. To run this
checkout's console against the services instead:

```sh
(cd console/web && npm ci && npm run build)    # once, and after changing the web app
docker compose stop console
ORRERY_CONTROL_URL=http://localhost:8400 uv run --group console python -m console
```

For work on the web app, run the server as above and the Vite dev server
beside it; it proxies `/api` to the console:

```sh
cd console/web && npm run dev                  # http://127.0.0.1:5173
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `ORRERY_CONSOLE_PORT` | `8470` | port to serve on (`--port` overrides) |
| `ORRERY_CONSOLE_HOST` | `127.0.0.1` | address to bind (`--host` overrides) |
| `ORRERY_CONTROL_URL` | `http://localhost:8400` | the control service, which flies runs |
| `ORRERY_FIRMWARE_URL` | `http://localhost:8480` | the firmware service, asked for the firmware outlook |
| `ORRERY_CONSOLE_DATA` | `state/console` | the console's own files |
| `ORRERY_CONSOLE_LIBRARY` | `$ORRERY_CONSOLE_DATA/scenarios` | where "My scenarios" are saved |
| `ORRERY_CONSOLE_EXAMPLES_WRITABLE` | unset | `1` lets the console save over `sim/scenarios/` |

With `ORRERY_OIDC_ISSUER` set, the console signs people in through that issuer and
shows each user the actions their roles allow ([sign-in and roles](../docs/auth.md)).
Without it the console is open: keep it on loopback.

## Version

The console shows orrery's version at the foot of its side rail, and
`GET /api/version` returns it as `{"version": "..."}`. Both come from the
`VERSION` file at the repository root. A fork or feature branch names its own
version by changing that file, or by mounting one over `/opt/orrery/VERSION` in
the `console` container; the mounted file needs no rebuild.

`main` carries the next version with `-dev`. A release tag's commit carries the
version it is tagged with.

## Editing

The TOML text is the only state. The block view sends path edits (`set`,
`remove`, `append`, `move`) to `/api/edit`, which applies them with tomlkit so
comments, key order and number formats are kept, and returns the new text. Both
views re-read that text, so they cannot disagree. Undo and redo work on text.

Every change is checked in three stages, and each problem carries the document
path and line it belongs to:

1. TOML syntax (`tomllib`).
2. The bskforge schema (`ScenarioConfig`), with a suggestion for a misspelt key.
3. orrery's launch rules: fleet composition, the parts registry's mount rules,
   onboard store rows and camera parents, the same checks a launch runs.

Shipped examples (`sim/scenarios/`) open read-only; "Duplicate to edit" copies
one into My scenarios. Saving sends the ETag the text was read with, so a file
changed on disk by something else is never overwritten without asking.

## Flight software

A spacecraft's firmware depends on its scenario in three ways:

- the app list (`mission_applist_<vehicle>.cmake`): parts and sections wake
  apps, so adding a camera adds `cam` and a `[pdu.<vehicle>]` adds `eps`;
- the onboard store header (`orrery_store.h`): every vehicle's `[[store]]`
  rows, plus the scenario file name when there are rows;
- the table header (`orrery_tables.h`): the vehicle's default cFE tables;
- the app-list choice marker in `build-<vehicle>/`.

The firmware service stamps each build with a hash of those inputs, every
tracked `cfs_mission/` source and the cFS pin, and keeps finished builds by
stamp. The console derives each spacecraft's inputs from the scenario text and
asks the service (`POST /stamps`) for the stamp, whether it is stored, and what
it last built for that spacecraft. The editor's Flight software panel and the
Fly dialog show the result per spacecraft: built, rebuilds (with the apps added
or removed), first build, or blocked. A launch whose builds are all stored
compiles nothing.

## Runs

```mermaid
flowchart LR
  EDIT["Editor<br/>validate, firmware outlook"] -- "Fly" --> RUN["Run page<br/>instructor controls"]
  RUN -- "run ends" --> FLIGHT["Flight record<br/>grade, debrief"]
  FLIGHT --> VIS["Visualize"]
  RUN --> VIS
```

One run flies at a time. A run is sent to control as the saved scenario text,
after validation; control snapshots it, builds what firmware it needs, boots
the renderer, the world and one core per spacecraft, and writes a flight record
when the run ends, whether it finished, failed or was stopped. Stop asks the
world to finish at its next tick, so the record is still written. Every frame
of every camera is streamed to the run page as it arrives, and flight records,
including those from terminal runs (`python -m control`), are browsable from
the Runs page. The System page shows each service and flight slot, and resets
the services when cores are left running outside a run.

The run page is the instructor's:

| Panel | Does |
| --- | --- |
| Time controls | pause, resume, and the pace (simulated seconds per wall second, or unpaced) |
| Instructor | inject and clear faults on the scenario's components, add notes |
| Link modes | each spacecraft's link mode, the one-way delay in force and its override |
| Event timeline | commands and scenario events as they apply, and those still to fire |
| Grade | the scenario's objectives, met or not, once the run ends |

Each control calls the same `control` API as `python -m control`, and applies at
the run's next tick.

## Debrief

A flight record's Debrief button opens its timeline beside the Visualize globe:
instructor actions, mode changes, safe-mode entries, LC actionpoints, table
loads, command rejects, link changes, objectives and limit crossings. Plots show
wheel speed, momentum with unload spans shaded, battery, fuel and each module
telemetry set. Filter by spacecraft, category and severity; selecting an entry
or clicking a plot moves the globe and plots to that moment, and playback
follows the current entry.

## Visualize

Every run and every flight record with a track opens Visualize, played back
from the recorded track or followed live while the run flies, including runs
with no end. It has three views, switched in the top bar or with keys 1 to 3:

- **Globe**: the Earth, each spacecraft, its trail and ground-station access,
  in the Earth-fixed, inertial or RIC frame of the selected spacecraft, over a
  dark, muted or natural Earth. Click a spacecraft to select it, double-click
  to follow it. The axes legend names each arrow drawn at the selected
  spacecraft and switches it on or off: its body X, Y and Z, its radial,
  in-track and cross-track directions, and the directions to the Sun, the
  Moon and along each of its cameras' boresights. The natural Earth is lit
  from the simulation's Sun at the sim time shown. A collapsible panel draws
  the I–R, I–C and R–C planes small; each opens in RIC 2D.
- **RIC 3D**: the formation around the selected spacecraft with no Earth, its
  radial, in-track and cross-track axes and an in-track/cross-track grid.
- **RIC 2D**: one plane full screen, picked from a list: I–R (in-track and
  radial), I–C (in-track and cross-track) or R–C (cross-track and radial).

During a live run the top bar shows the run's state and pace; instructors
click it to pause, resume or pace the run, as on the run page. The bottom bar,
Playback, moves only what the page shows: pausing, replaying or scrubbing leaves the run
flying, and Back to live returns to the newest recorded step.

Visualize shows the recorded track and nothing else. Positions, attitude,
arrows and readouts come from the recorded rows around the time shown, filled
in between two rows only within one dynamics step. Trails and plots are drawn
from recorded steps chosen so every step lies within half a pixel of the line,
and fetch more of them as you zoom. Playback waits while rows load rather than
guess, and the timeline states the resolution: every dynamics step, or the
sample period of a track in the version 1 format, sampled every five seconds.

The RIC views place every other spacecraft relative to the selected one; a
checklist picks which of them appear. Hovering a point or a trail shows its
radial, in-track and cross-track offsets and range at that time; the planes
zoom with the scroll wheel and pan by dragging. The globe draws with CesiumJS,
RIC 3D with three.js and the planes with ECharts. All three, the star field and
the Natural Earth imagery ship with the console; no view makes a request to
Cesium ion or any other outside server.

## Tests

```sh
uv run --group console pytest tests/test_console_*.py tests/test_control_*.py
(cd console/web && npm run typecheck && npm test)
```

Without the `console` group installed, the API and edit tests skip.
`console/web/src/schema/__fixtures__/scenario-schema.json` is the schema the web
tests read; a test fails when it no longer matches bskforge, and its message
gives the command that regenerates it.
