# Scenario plan: 68 scripts down to the ones that earn their place

Measured 2026-12-09. The numbers, before the plan:

| | today | target |
| --- | --- | --- |
| shell scripts in `scripts/` | 68 (70 with the two python helpers) | ~20 |
| `check_*.sh` seat drivers | 33, **6,820 lines** (was 36 / 7,021) | ~8 |
| distinct scenario plants | 22 | 22 (see why below) |
| the command an operator types daily | nothing short of a sweep | `verify.sh --quick` |
| what that daily command costs | ~3.3 h (a full sweep: 196 min of live gates) | **205 s** `--quick`; **50 min** the 21-gate daily path |

## The two scenarios, as commands

    bash scripts/verify.sh --quick     # one plant, every law that needs no plant of its
                                       # own. grand-tour = scripts/tour_session.sh.
    bash scripts/verify.sh --census    # every plant. the nightly / digest-move beat.

`grand-tour` is the first live gate in the ladder on purpose: its boot is the plant
the reuse-eligible gates ride (`scripts/yard_ensure.sh` proves same scenario, every
declared vehicle, receipted firmware), so the ops plant goes up once at the front
instead of once per seat. A law joins by adding one `LAWS` entry declaring
`fresh` or `reuse`; a law that declares nothing is refused.

## Why there are 22 plants, and why that is not the mess

The camera plants differ by three declared lines - `record_rate`, a `[[store]]`
block, `record_mode = "snap"`. That looks like duplication until you read the laws:
`cam-snap` proves *"the shutter pulse buys exactly one NEW frame ... nothing handed
over free"* on a plant where **no cadence exists**, and `scenario-image` and
`ground-scope` prove *"the manifest decides which organs exist at all"* and *"the
station offers each vehicle exactly what its scenario wakes"*. Those are
negative-presence laws: they are only true on a deliberately cut plane. Merging all
22 plants into one union plant would not consolidate coverage, it would delete it.

So the consolidation is of **scripts**, not of plants: one runner per plant family,
running that family's laws on one boot, instead of one script per law each booting
its own plant.

## Where every claim goes, and what its script dies of

| family | today's scripts | destination | what must be true to delete each one |
| --- | --- | --- | --- |
| door + truth + station screen | folded already | **QUICK** (`tour_session.sh`) | done - the wrappers are deleted |
| camera law (command, snap, store) | `check_cam_command.sh`, `check_cam_snap.sh`, `check_cam_store.sh` | **QUICK** where the law is plant-independent (command/ack identity), else PLANT `camera_record` | move the shell-side log assertions into `sim/cam_probe.py` (they belong there anyway: the probe holds the law), then one `LAWS` entry each |
| camera downlink + ack | `check_cam_downlink.sh` (552), `check_cam_ack.sh` (555) | PLANT `camera_downlink`, **one runner, two laws** | both drivers orchestrate their own boot; the shared runner owns the boot, each law keeps its legs in python. 1,100 lines of shell for one boot is the worst ratio on the bench |
| camera eyes (two-eyes, formation-eye) | `check_two_eyes.sh`, `check_formation_eye.sh` | PLANT `two_eyes` / `formation_eye` - **deep, kept** | nothing: these are the pixel-laws with real orchestration; they belong to the census beat, not the daily path |
| ATP (append, refusals, rollover, jump, switch-drain) | **done 2026-12-09**: `fly_append.sh` alone, rung on the command line (`--rung refusals`) | one rig, five laws | the four wrappers were a preflight the rig runs again plus `exec env RUNG=<name>`; the switch now rides the registry line, so `--list` says which rung each gate flies, and an unknown rung dies in 2 ms instead of after two probes |
| horizon (door, fade, exhibit) | `check_contact.sh`, `check_fade.sh`, `check_exhibit.sh` | PLANT `contact_*`, **one runner, three laws** | each boots its own plant today with the same five prelude blocks; hoist the prelude once |
| digests and fingerprints | `check_pair_digest.sh`, `check_fingerprint_scope.sh`, `check_ops_replay.sh` | **CENSUS tier**, keep drivers | they anchor against a swept yard, so they must stay early and alone in the census run |
| plant-physics single probes | **clock, modes, burn, fuel deleted 2026-12-09**: one `check_plant_probe.sh`, the plant and probe named on the gate line | PLANT `chief*`/own, **CENSUS tier** | the four were the same script with different nouns (modes-vs-burn diff: a scenario, a duration, a log name, a probe module, `stop` vs `rm -f`, three sentences). Flying them side by side found a silent precondition the twins shared: `check_modes.sh` against a standing yard goes red at 268 s, "stuck in stage 'sense'", because stopping craft containers leaves the yard's LANDED per-vehicle tables and this bench is `chief` too. The runner stands the yard down (`fleet.sh down` re-lands the union), and was measured green at 100 s against that same yard. Remaining in this row: `check_power.sh`, `check_sc.sh`, `check_fit_report.sh` — real orchestration, not a boot |
| cold-boot and build-shape flights | `check_first_bird.sh`, `check_factory_planes.sh`, `check_startup_config.sh`, `check_scenario_image.sh`, `check_fit_handshake.sh`, `check_ground_scope.sh` | **CENSUS tier**, keep drivers | these ARE the unknown-unknowns engine: negative-presence laws, per-bird planes, a clean clone. They fly on a digest move, not on a docs edit |
| big orchestrated flights | `fly_fleet.sh`, `check_cf_put.sh`, `check_hohmann.sh`, `check_subsecond.sh`, `fly_months_tag.sh`, `check_rendezvous.sh`, `check_part_landing.sh` | **CENSUS tier**, keep drivers | multi-leg by design; `part-landing` stays the registry-law witness it was built to be |
| station and camera plumbing | `cosmos_stack.sh`, `get_cosmos.sh`, `image.sh`, `renderer.sh`, `fleet.sh`, `mission_build.sh`, `firmware.sh`, `fetch_cfs.sh`, `the fetch script`, `store_stage.sh`, `regen_defs.sh`, `cfdp_seq_width.sh`, `the patience build script` | **infrastructure**, keep | not tests; the bench's own hands. `cfdp_seq_width.sh` is already a preflight, which is the shape more of these should be |
| rework machinery | `verify.sh`, `law_ledger.sh`, `fold_into_phase.sh`, `impacted_seats.sh`, `ladder_change.py`, `yard_ensure.sh`, `tour_session.sh`, `phase_*.sh` | keep | the ladder, the maps, and the four graded laws |

## The order that deletes the most with the least risk

1. **Census tier** (registry tier + runner filter + `NOT_IN_THE_SWEEP` naming): moves
   ~20 gates off the default path without touching a claim. Biggest wall-clock win,
   zero coverage risk, and it makes `--quick` honest as "the daily path".
2. **One runner per plant family**, starting with the two worst ratios: the camera
   downlink pair (1,100 shell lines for one boot) and the ATP quintet (four wrappers
   that are pure prelude). Each family that lands deletes its per-seat scripts.
3. **Pull shell-side assertions into the probes** as each family is touched. The law
   belongs in `sim/*.py`, where a unit test can see it; a grep in a shell file is a
   law nobody can test offline.
4. **Retire `--only`-style reflexes** - done 2026-12-09: `--only` takes a comma list
   (`--only clock,modes,burn,fuel` = four gates, one yard sweep), and `scripts/impacted_seats.sh` already answers
   "what do I owe to fly" (tonight's whole diff resolved to six gates), and the
   receipt in `state/last_full_sweep` is what greens inherit from.

What "done" looks like: `--quick` in minutes covering every law that does not need a
plant of its own, `--census` on a trigger beat covering every plant, ~20 scripts in
`scripts/`, and no shell file anywhere whose only job is to boot a yard.
