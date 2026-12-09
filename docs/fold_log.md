# Fold log

Every live seat that has been retired into a phase, with the live proof that
paid for it. The gate rule: a seat may only be retired when its CLAIM has a
named home (see `docs/law_ledger.md`) and the home has flown GREEN on the wire,
through the registry, on a clean tree. `tests/test_fold_log.py` fails the build
if a `[FOLDED ...]` line in `scripts/verify.sh` has no entry here, or an entry
here names a seat the ladder no longer folds.

**Retirement deletes the wrapper.** There is no `scripts/attic/`: I parked the
first three there "until a census", which is this repository's own law broken -
`tests/test_check_sweep_membership.py` carries it from the `check_trio` precedent
of 2026-12-05, *"an abandoned bench should be deleted, not silently un-counted"*,
and its exception list is empty on purpose. An attic is that law's loophole: a
file parked where the membership test cannot see it, kept as a talisman of an
equivalence this page is the actual proof of. Git holds the bytes (`git log
--diff-filter=D -- scripts/check_*.sh`), and each entry below names the claim,
the home and the run that paid for it. `tests/test_fold_log.py` now fails the
build if an attic reappears or a registry line still points into one.

## command-count

- **Claim**: enforcement in flight - a stamped frame lands with the count quoted
  back, the replay and the gap both die at the door (EID 19 naming gcc/vcc/msgid,
  FCS unmoved), ONE resync heals the window, a bare frame is refused.
- **Home**: `scripts/phase_door.sh` (orchestrates `sim.command_count`).
- **Live proof**: 2026-12-09, `bash scripts/verify.sh --only command-count` on a
  clean tree - `PASS`, log shows `COMMAND COUNT OK` then
  `DOOR PHASE OK: window obeyed, refusals named by value, resync re-baselines`.
- **Residual**: none on the law. The phase carries a measured constraint - one
  pass per fresh ground session, because the probe numbers its own gcc sequence.
  A second run on a spent interface refuses with correct numbers (`gcc=4 vcc=10
  expected 11`): the door is right and the phase is reading its own session. The
  cure (a `GS_TCP_RESYNC` preamble per phase block) belongs to the grand tour's
  session API, which will own it. Read a re-run's red for that line before
  blaming the craft.

## count-screen

- **Claim**: the operator's half of the count law, flown FROM the station - the
  LOADED gem decodes all twelve rows on both birds, the cure that ANSWERS
  answers, a second ground's desync dies out of window naming its frame, the
  station's reply is no verdict.
- **Home**: `scripts/phase_screen.sh` (orchestrates `sim.gcc_screen_seat`).
- **Live proof**: 2026-12-09, `/tmp/opencode/checks/20261209-040336Z` - `PASS`
  with `SCREEN PHASE OK` in the gate log and the migrated guard speaking:
  `[station] orrery 0.1.38 loaded: the gem this tree built, not a cached one`.
- **Migrated with the claim**: the gem-version refusal, VERBATIM from the folded
  driver - the screens live INSIDE the gem, so a station quietly serving an old
  load would grade a screen that is not installed, green forever.
- **How this one was got away once, and what caught it**: commit `06ecee0` was
  reported as the fold. It was not. A live gate refuses a dirty tree, so the
  fold chain's revert ran `git checkout -- scripts/verify.sh` and restored the
  registry from HEAD; the next commit carried the tests pinned to the phase
  while the seat was still registered, and the `PASS` flown that hour was the
  OLD seat. `tests/test_gcc_screen_seat.py`, which pins the gate's exact command
  string, went red on the next tier run and exposed it. Re-landed in `4971fa7`
  and flown again. The lesson is in the sequence, not in the code: **tier green
  on the folded line, commit, THEN fly the gate on the clean tree** - and never
  accept a live PASS for a fold whose registry line you have not just read.

## truth-wire

- **Claim**: the operator's truth-wire reader works on the first try - framed
  rows, planted separation, over the yard's real network (the rung that retired
  the 10-byte handshake: a slow peer is dropped, never desynchronized).
- **Home**: `scripts/phase_truth.sh` (orchestrates `sim.truth_client`).
- **Live proof**: 2026-12-09, `/tmp/opencode/checks/20261209-040617Z` - `PASS`,
  gate log ends `TRUTH PHASE OK: one command, first try, 100.000 m median
  against the 100 m plant`.
- **Why this folds and `clock` did not**: the seat grades the SAME plant the
  standing yard is (twin_ops, 100 m along the V-bar, 0.0073 m/s drift by orbital
  design), so the half-metre envelope is the seat's own - an envelope on frame
  matching, not a tolerance on physics.
- **Not carried**: the seat booted its yard with `ORRERY_LINK_GATE=force-link`
  so that silence could not be a horizon story. Measured on the standing yard
  without it: five framed rows, median 100.000 m. The phase's failure text now
  names both suspect classes (dark = horizon, wrong = frames) instead of
  assuming either.

## The session (one plant, several laws)

`scripts/tour_session.sh` owns plant state so the laws stop paying for it:
each law declares its **freshness** (`door: fresh`, `truth: reuse`,
`screen: reuse`), the fresh law runs first and gets `fleet.sh up`, every reuse
law afterwards proves the plant with `yard_ensure` and pays nothing for it. An
undeclared law is refused. Measured twice, same shape:

| run | door | truth | screen | total |
| --- | --- | --- | --- | --- |
| 1 | PASS 39 s | PASS 6 s | PASS 24 s | **135 s** |
| 2 | PASS 38 s | PASS 6 s | PASS 23 s | **134 s** |

The same three claims as separately-booted gates cost 159 s + 144 s earlier the
same hour. The three folded gates now ask the session for their plant
(`bash scripts/tour_session.sh --only door|screen|truth`), so a sweep pays
**one boot for the family** while `docs/law_ledger.md` still carries each claim
as its own line. Proven inside the ladder with `--only count` (the fragment
matches `command-count` and `count-screen`): both PASS in one run, 199 s for the
pair against 303 s apart, and the second gate's log says
`yard reused ... by the plant's own clock`.

**The lie this fixed, recorded because it was mine**: the reuse line used to
print the receipt's age. A law that boots freshly did not refresh the receipt,
so the next law reported `booted 502 s ago` about a plant raised seconds
earlier. The facts checked (scenario, vehicles, digest) - the sentence was
wrong. Now a fresh boot refreshes the receipt (`yard_ensure.sh --receipt`,
tested offline) and the age is read from the world container's own
`State.StartedAt`. A verdict that misdescribes its own evidence is a defect even
when it decides correctly; that is the same rule that made the door phase name
its bench instead of blaming the craft.

## The boot bill (measured), and what reuse paid

**The fact**: `fleet.sh up` on a yard already flying the right scenario
RECREATES the containers - **66 s** (measured twice: 66 s, 70 s), and the ladder
sweeps the yard exactly ONCE before the first live gate (`SWEPT` is a one-time
flag in `scripts/verify.sh`). So every graded law re-made a plant nobody had
broken: ~48 minutes of a full sweep in boots alone, across 44 seats.

**The mechanism**: `scripts/yard_ensure.sh` reuses a yard on three proofs, each
read from the running containers or the tree, never from a remembered file - the
yard flies THIS scenario (read off the containers' own `ORRERY_SCENARIO`; the
world container declares none in this deployment, so the plant containers answer,
exactly as `fleet.sh:running_stem()` falls back to), every DECLARED vehicle is
running (the list comes from `sim.fleet.scenario_vehicles`, the authority
`fleet.sh` builds the fleet from), and the firmware digest matches the receipt
written at boot. No receipt, no reuse. A switch or a half-dead plant re-boots.

**What it paid**: reuse decided in **0 s** where a boot costs 70 s, and the
gates that only READ a plant now declare it in their own command -
`count-screen` and `truth-wire` call `yard_ensure`, and `command-count` keeps
`fleet.sh up` with `FRESH PLANT REQUIRED` written on its claim, because the
count law numbers its own ground session. Freshness is a declared property of a
gate, visible on `docs/law_ledger.md`, not an accident of which script a driver
happened to call.

**Tested where it cannot be tested live**: `tests/test_yard_ensure.py` hands the
predicate a shimmed `$RUNTIME` and grades all six decisions offline (reuse with
its proof named, no receipt, moved digest, wrong scenario, one bird down, world
down). A reuse predicate that only gets exercised on a sweep night is a way to
grade a plant that is not the one the bench thinks it has.

**Resolver gap closed by the same change**: a folded gate names two scripts
(`yard_ensure` then a `phase_*`), and `scripts/impacted_seats.sh` read only the
first, so a change to a phase itself answered ALL instead of naming the seat.
Safe-side, but a gap is a gap: every script a gate names is now a reason to fly it.

## What the next session owes, with tonight's number

**The rate measurement (2026-12-09, standing twin_ops yard, no load).** Read off
the truth wire: 90 rows spanning `t=267.00 s` to `t=296.00 s` in 30.38 s of wall.

- Raw: **0.95 sim-s per wall-s**.
- Excluding the CLI's ~6 s connect-and-first-frame cost: **~1.19 sim-s per wall-s**.

So the plant today runs at real time, and a phase that needs ten minutes of
sim needs ten minutes of wall. The 3.3-hour sweep is therefore NOT paying for
slow compute: it pays for **one boot per seat** and **wall-clock waits inside
observers**. Two consequences, in priority order:

1. The folds that matter most are the ones that share a boot, and those are the
   plant-independent laws (the three landed here prove the loop). 44 seats left,
   and the ledger says which claims still need homes.
2. Real pacing above 1x is a CRAFT/world question, not a bench flag - the plant
   is open-loop and the world-to-cFS frame handshake is the limiter. Nobody has
   measured the handshake's ceiling yet; that probe (frames-per-second against a
   duty-cycle sweep, open loop, before any promise of "10x") is the first
   measurement of the next session, and it decides whether the grand tour buys
   its speed from pacing or from phase design.

**Not to be re-tried blind**: `clock`, `beacon-wrap`'s counted leg, `sc-boot`,
`truth-exhibits` - each refused below, in full. The cheap next folds are
`twin_ops`-native probe seats whose legs all live in the probe; everything else
waits for the grand tour's own bench.

**The receipt law, unchanged**: `state/last_full_sweep` still records the last
true census (`d1da6a9`, 51/54). Three folded gates flying individually is not a
census; when the folds accumulate, one census re-baselines the receipt and the
impact resolver inherits from it.


## Attempts that were rejected by measurement (no seat died)

- **`clock`** - `sim.clock_probe` grades wake-vs-frame clock agreement, which is
  plant PACING. On twin_ops it read 1.02 s of skew its own `chief.toml` bench
  never sees. A phase that grades a different scenario grades the yard, not the
  law. Seed deleted, never committed. Unlock: the grand tour's own bench.
- **`beacon-wrap`'s counted-command leg** - its magnetometer expectations are
  `chief` physics; forcing them onto twin_ops made the phase say something false
  about its own failure (`|B| off dipole scale`). The leg stays with the seat.
- **`sc-boot`** - the claim IS a cold boot (boot story, phantom refused, nothing
  stored). A standing yard cannot make a sequencer cold again. Stays a seat.
- **`truth-exhibits`** - two of its three legs (truth-port refusal at the wire,
  COSMOS log hygiene since client start) are written in the driver, not in the
  probe. Splitting legs across a phase and a retired wrapper is a claim without
  a home. Fold it whole or not at all: move both legs into the phase first,
  prove all three, then retire.

## Consolidation: four seats that were one script (2026-12-09)

Different from every fold above. Those moved a CLAIM onto a borrowed plant; this
one moved nothing. `check_clock.sh`, `check_modes.sh`, `check_burn.sh`,
`check_fuel.sh` each still grade their own `chief.toml`/`burn.toml`/`fuel.toml`
bench - the plant physics rejection above still stands, and `clock` still will
not ride another scenario. What was deleted was the BOOT: diffing modes against
burn produced a scenario, a duration, a log name, a probe module, `stop` versus
`rm -f` on strays, and three human sentences. The laws live in
`sim/{clock,modes,burn,fuel}_probe.py`, where an offline test can read them, so
`scripts/check_plant_probe.sh` now owns the plant and each claim is a LINE in the
ladder naming its scenario, its probe, its legs.

Two things only flying them side by side could teach:

- **my first `clock` line ran the two paces backwards.** The twins loop
  `for pace_flag in "--pace" ""` - paced leg FIRST. I derived the leg label from
  whether a flag string was empty and appended the pace leg after the default,
  so the authority legs ran on the wrong pace: the probe read **+0.52 s** of skew
  where the craft's real number is **+0.047 s**. The honest options were to move
  the window or fix my line. I fixed the line: `--pace " --pace" --pace ""`, and
  the legs now name themselves from `--leg-name` instead of from a guess. Green at
  84 s against the twin's 83 s.
- **the modes seat silently required an already-quiet sky.** Measured with the
  standing yard deliberately raised first: `check_modes.sh` goes red at **268 s**
  with `stuck in stage 'sense'` and eight `GS_TCP/16` events, and my runner did
  the same until the default changed - so the fragility was the seat's, not the
  runner's. Cause: stopping `orrery-cfs:dev` containers leaves the per-vehicle
  tables the yard LANDED, and this bench names its vehicle `chief` too, so the
  yard's chief keeps writing the story its own scenario told (the same
  shared-table trap `check_cam_downlink.sh` documents). `fleet.sh down` removes
  the yard AND re-lands the union, so that is the runner's default. Result on the
  state a ladder actually leaves behind: **268 s red becomes 100 s green**.
  `--quiet-yard none` survives only for measuring this, never for a gate.

Proven through the runner before anything was deleted - modes 100 s, burn 31 s,
fuel 65 s, clock 84 s - then re-flown through the ladder on the clean tree, and
pinned offline by `tests/test_plant_probe.py`, which also runs EVERY ladder line
that names the runner: a claim that lives on a gate line needs its nouns checked
somewhere, because nothing else reads that line until a plant boots.

