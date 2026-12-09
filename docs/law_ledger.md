# Law ledger

Generated from `scripts/verify.sh` - regenerate with `bash scripts/law_ledger.sh`.

Stamped 2026-12-09T05:57Z. A seat may be folded or retired ONLY when its claim moves to a
named home (a phase, a preflight, or another seat) - the retirement row must say
where. A claim with no seat and no preflight fails the build (the ratchet).

## offline - 4 gate(s)

| gate | claim | driver |
| --- | --- | --- |
| `pytest` | mirrors, registry, coverage, policy, fit handshake | `` |
| `ruff` | no lint debt | `` |
| `format` | generated and hand-written surfaces are formatted | `` |
| `types` | no untyped drift in the harness | `` |

## build - 3 gate(s)

| gate | claim | driver |
| --- | --- | --- |
| `cfs-pin` | the core on disk IS the pinned core: right commit, pristine, complete | `scripts/fetch_cfs.sh` |
| `edslink` | EDS database + binding: each container's REAL size, checked against struct.pack | `` |
| `mission-build` | cFS builds, every registry row resolves against the linked schema | `scripts/mission_build.sh` |

## live - 21 gate(s)

| gate | claim | driver |
| --- | --- | --- |
| `grand-tour` | THE FAST SCENARIO: one plant, every law that does not need its own - the count law at the door, the operator's truth-wire read, the station's count book on both birds; each law declares its plant fres | `scripts/tour_session.sh` |
| `cosmos-pin` | the ground station on disk IS the pinned station: checkout and image tag agree | `scripts/get_cosmos.sh` |
| `truth-wire` | the operator's truth-wire reader works on the first try: framed rows, planted separation **[folded -> `scripts/phase_truth.sh`]** | `scripts/phase_truth.sh` |
| `append-ats` | a stored ladder is EXTENDED while it runs: the empty append is refused by name, the merged rows interleave BY TIME (NextAtsTime reads the appended 150 s before the original 180 s), AtpFreeBytes falls  | `scripts/fly_append.sh` |
| `append-refusals` | the three append refusals speak in GUARD order (target, source, fit), the fit refusal's three numbers match the ground's bytes converted to the craft's words, and a refused append leaves the ATS untou | `scripts/fly_append_refusals.sh` |
| `append-rollover` | the ATP hands over mid-mission: appending to the IDLE ATS leaves the running one alone, SWITCH is queued (EID 31) for under a second and caught by a pulled housekeeping packet, and the handover is a K | `scripts/fly_append_rollover.sh` |
| `append-jump` | JUMP_ATS re-plans a RUNNING ladder: forward past a row and it resumes at the landing tag with the voice naming what it cost, past the end and the ATP DIES (its pending row never fires), with nothing r | `scripts/fly_append_jump.sh` |
| `switch-drain` | a rollover asked for against a DRAINING ladder is queued (EID 31, flag set on a pulled packet) then CANCELLED IN SILENCE - EID 34 never speaks, the command counter still counts the switch as accepted, | `scripts/fly_switch_drain.sh` |
| `command-count` | ENFORCEMENT in flight: stamped lands with the count quoted back, the REPLAY and the GAP both die at the door (EID 19 nam **[folded -> `scripts/phase_door.sh`]** | `scripts/phase_door.sh` |
| `count-screen` | the operator's half of the count law, flown FROM the station: the LOADED gem decodes all twelve rows on both birds (a sa **[folded -> `scripts/phase_screen.sh`]** | `scripts/phase_screen.sh` |
| `cam-command` | a commanded eye lands on both views while the digests refuse to move | `scripts/check_cam_command.sh` |
| `cam-record` | image files cross the airgap byte-identical while physics refuses to move | `scripts/check_cam_record.sh` |
| `cam-downlink` | the ground names a file from the manifest and receives it byte-identical; the link heals without a bounce | `scripts/check_cam_downlink.sh` |
| `cam-snap` | the shutter pulse buys exactly one NEW frame: next-frame law, a pulse-only outlet, and nothing handed over free | `scripts/check_cam_snap.sh` |
| `cam-store` | a full store says no and spends only real receipts: inherited proven files recycle oldest-first, unproven ones stand | `scripts/check_cam_store.sh` |
| `cam-ack` | a class-2 receipt closes a frame's life: CF's EOT evicts on the spot, and no receipt means no eviction | `scripts/check_cam_ack.sh` |
| `viz-record` | the world's own the previous renderer recording is a real file: frames rise in sim time, a craft moved, the manifest names the decoders it ages with | `scripts/check_viz_record.sh` |
| `ground-access` | one verdict on two wires + an independent elevation recompute + the anchored digest that must not move (a CONTENT seat: it flies force-linked, and says so) | `scripts/check_ground_access.sh` |
| `contact-door` | the wire obeys the horizon: dark before AOS, silent after LOS, uplink refused in the dark, the shell's bypass heals the link mid-dark and the release re-cuts it | `scripts/check_contact.sh` |
| `contact-fade` | the wire obeys the margin: a pass the horizon opens and the door never does, uplink refused by margin not horizon, the bypass heals it anyway, and the console never once says IN CONTACT | `scripts/check_fade.sh` |
| `contact-exhibit` | three horizons one ear: the union horizon never blinks, and the door opens and shuts INSIDE it on the best-ear handoffs - IN CONTACT earned only by the site that can hear, darknesses named, the reason | `scripts/check_exhibit.sh` |

## census - 27 gate(s)

| gate | claim | driver |
| --- | --- | --- |
| `pair-digest` | witness + anchored pair digests: the sim timeline, not the host clock | `scripts/check_pair_digest.sh` |
| `fingerprint-scope` | what the digest actually watches: a metre of orbit slips through, 1e-4 rad/s cannot | `scripts/check_fingerprint_scope.sh` |
| `power` | the budget speaks and the flight never hears it: digest unmoved, beacon closes the books | `scripts/check_power.sh` |
| `ops-replay` | the scheduled flight repeats itself AND disagrees with the reactive one | `scripts/check_ops_replay.sh` |
| `fleet-fly` | one world, N containers, both digests, no stale anchor | `scripts/fly_fleet.sh` |
| `modes` | the supervisor trips, refuses, and recovers on a live bus | `scripts/check_modes.sh` |
| `burn` | the quota door, the per-tick stream, both ledgers on a live bus | `scripts/check_burn.sh` |
| `fuel` | the tank sells and the world withholds: EXACT-zero dry, starved ticks, an unbroken claim | `scripts/check_fuel.sh` |
| `hohmann` | a ground-computed transfer flies as ONE stored ATS: predicted apoapsis, circularized orbit, a stranded thin-tank ask | `scripts/check_hohmann.sh` |
| `clock` | the mission clock is the sensor feed's: wake-time skew under half a tick at BOTH paces | `scripts/check_clock.sh` |
| `subsecond` | a tag carrying a fraction of a second fires on the frame whose timecode reads it: three-frame effect spacing at fsw 0.1, graded in frames AND the sensor frames' own SimTimeS | `scripts/check_subsecond.sh` |
| `months-tag` | a 30-day tag FIRES on its own frame and the 31-day rung stays stored: the clock-origin knob labels MET while physics integrates from zero, NextAtsTime reads the u64 tag whole | `scripts/fly_months_tag.sh` |
| `sc-boot` | the revived sequencer boots, stores nothing, refuses the phantom, answers ground | `scripts/check_sc.sh` |
| `fit-handshake` | the four boot verdicts: matched, silent, denied, abort | `scripts/check_fit_handshake.sh` |
| `fit-report` | the standing fit report: presence bytes the rows cannot see, ages that read the world's silence | `scripts/check_fit_report.sh` |
| `two-eyes` | one bird, two eyes, one law per eye: each keeps its own cadence and store, ids tallied on the raw port | `scripts/check_two_eyes.sh` |
| `formation-eye` | the sister vehicle through the whole loop: pixels have no mass, and the blob's crawl fits the orbit law | `scripts/check_formation_eye.sh` |
| `cf-put` | a composed ATS image flies INTO the craft and loads as a table; a name the craft cannot keep never leaves the ground | `scripts/check_cf_put.sh` |
| `startup-table` | the scenario is the core's wake list: silence undeclared, CAM_HK declared, heard on the raw port | `scripts/check_startup_config.sh` |
| `ground-scope` | the station offers each vehicle exactly what its scenario wakes - and takes it back cleanly | `scripts/check_ground_scope.sh` |
| `scenario-image` | the manifest decides which organs exist at all: cut plane boots clean, whole plane answers, union restored | `scripts/check_scenario_image.sh` |
| `factory-planes` | the factory face flown: per-bird planes mounted, the eye compiled only where declared, stamps mounts boots and wire agreeing bird by bird | `scripts/check_factory_planes.sh` |
| `first-bird` | the stranger's clean-clone proof: a git clone, a doc-extracted one-file mission, a cold plane through the shipped door, defs and a carries screen derived for a name the yard never knew | `scripts/check_first_bird.sh` |
| `part-landing` | the registry law flown, not asserted: one TOML line lands a registered part, and its acceptance exhibits arrive on their own | `scripts/check_part_landing.sh` |
| `truth-exhibits` | exhibits at device scale, truth uncommandable, refusal logged | `scripts/check_truth_exhibits.sh` |
| `beacon-wrap` | beacon table vs generated defs, both ways, 0 UNKNOWN | `scripts/check_beacon_tables.sh` |
| `rendezvous` | a chief climbs 80 km on two tagged legs and holds its boresight on the deputy: the plan was arithmetic before it was a table, the stare is truth-witnessed, and the flight records itself for the owner' | `scripts/check_rendezvous.sh` |

Total: 55 gates. The daily path flies offline + build + 21 live gates; 27 are held for the census beat (verify.sh --census), owed when firmware or the station moves. This page is what must map onto the scenarios, claim for claim.
