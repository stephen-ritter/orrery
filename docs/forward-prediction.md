# Forward prediction and maneuver planning

A forward prediction answers "what happens next" for a run in flight: the next
station passes and eclipses, and how close an approach comes, in time to act on it.
A plan answers "what happens if I do this": the same prediction with maneuvers in it,
set beside the coast. A plan that holds up can then be flown on the run itself, through
its flight software, and the run measured against it.

The world takes a snapshot of itself at a tick boundary, and a copy of the world
started from that snapshot flies ahead faster than real time. The live run, its
flight software and its truth stream are not touched, and a paused run stays paused.

## What the copy is

`sim/predict.py` builds the copy from the run's scenario with:

- each vehicle's position, velocity, attitude, body rate, wheel speeds and fuel taken
  from the snapshot: what the ground knows of them, or the truth (below);
- the epoch moved to the snapshot, so the SPICE ephemerides, the Sun, the Moon and the
  Earth's orientation are those of that moment;
- no cameras, renderer interface or flight-software link.

Without a plan nothing commands the copy, so it **coasts**: wheels keep their speed,
thrusters stay off and the scenario's `[[events]]` do not fire. Power, thermal state and
orrery's PDU loads start from the scenario's own values, so the copy predicts neither
battery charge nor temperatures, and mission pack effectors are not attached.

With nothing acting on either, a copy started from the truth reproduces the live world bit for bit:
`tests/test_predict.py` compares every row.

## What the ground knows

A plan is made from what the ground knows, not from the simulation's truth, so a
prediction starts from the **estimate** wherever the scenario gives one:

| Quantity | Source |
| --- | --- |
| position and velocity | the scenario's `[ground_model.state]`, else a `relativeNav` sensor's estimate added to that of its target, else the GNSS receiver's fix |
| attitude and body rate | the star tracker's and the gyro's readings |
| wheel speeds and fuel | the wheels' and the tank's telemetry |
| mass, thrust, specific impulse | the scenario's values with the errors `[ground_model]` states |

Readings carry each sensor's declared error model, before injected faults. A quantity
nothing reads or states starts from the truth, and the summary names every vehicle's
sources (`ground`). The copy does not know of injected faults. A joint that holds
starts closed.

`[ground_model]` ([`sim/ground_model.py`](../sim/ground_model.py)) states 1-sigma errors;
the live world never sees them, and a scenario without it gives the ground the design
values:

```toml
[ground_model]
seed = 7
mass = 0.02          # fractions
thrust = 0.03
isp = 0.02

[ground_model.state.station]
position_m = 10.0    # per axis
velocity_mps = 0.01

[ground_model.state.chaser]
relative_to = "station"
position_m = 0.05
velocity_mps = 0.001
```

A `relativeNav` sensor places its spacecraft beside another far better than two GNSS fixes
do: their errors are tens of metres and do not cancel, the sensor's is its filter's own, a
metre or less at a few kilometres. Its error is taken as the filter states it at the
snapshot. While the sensor sees nothing the filter carries its estimate, and the stated
error grows. At a hold the board shows it as **Relative navigation**, red once the estimate
is too old to steer on.

The ground does not know the errors a craft's own navigation makes
(`[spacecraft.fsw.estimator.errors]`), so a prediction flies without them.

A state `relative_to` another vehicle's adds its error to that vehicle's estimate, as
relative navigation does; absolute errors of metres would swamp a docking. The mass,
thrust and specific impulse are drawn once from the seed, so every prediction of a
scenario shares them; a stated state's error is drawn per snapshot. Draws are cut at 3
sigma.

`"start": "truth"` flies the simulation's own state and values, to analyse what would
happen. Plans take the start of the prediction whose snapshot they use.

## Plans

A plan is a list of maneuvers ([`sim/maneuvers.py`](../sim/maneuvers.py)), each a Δv for
one vehicle at a run time inside the window:

| Field | Meaning |
| --- | --- |
| `spacecraft` | the vehicle that maneuvers |
| `t` | run time of the maneuver [s] |
| `dv_mps` | the Δv [m/s] |
| `frame` | `ric`: radial, in-track, cross-track of the vehicle's own orbit at `t`; or `inertial` |
| `method` | how it is flown: `impulse`, `thrusters` or `point` |

- **`impulse`** adds the Δv to the velocity at once.
- **`thrusters`** fires the vehicle's thrusters at the attitude it has, allocated as the
  live world allocates a burn (`sim/thruster_alloc.py`), until the impulse ordered
  equals the Δv. A direction within 1° of one the thrusters can push along is flown along
  that one, since the attitude is known only as well as it is measured; any other is refused.
- **`point`** turns the vehicle the shortest way so its strongest thruster group points
  along the Δv, then fires that group.

A burn uses the scenario's thruster ratings and tank, so it takes time, uses fuel and
delivers what the thruster model gives: a pulse under a thruster's minimum on-time does not
fire, so the delivered Δv can differ slightly from the plan, and the summary reports both. During a burn an ideal
controller holds the attitude, with no body rate, and the direction is fixed inertially at
the burn's start. Burns fly one at a time; a maneuver due before the burn before it ends
fails the prediction. A burn ends early when the tank runs dry, at the window's end, or
after an hour.

A plan starts from an earlier prediction's snapshot (`from`), so every plan of one moment
is flown from the same state even while the run flies on. Its **base** is the coast
prediction that took that snapshot, and a plan of a plan has the same base.

## Routes

A route says where a spacecraft is to be, and the burns are worked out
([`sim/route.py`](../sim/route.py)). It has one spacecraft, a burn method, a run time for the
first burn (300 s after the snapshot by default) and up to 10 goals, flown in order:

| Goal | Fields | Meaning |
| --- | --- | --- |
| `waypoint` | `around`, `position_m`, `t`, `hops`, `corrections` | be at a place in another spacecraft's RIC frame, and stop there |
| `phase` | `around`, `in_track_m`, `revs`, `corrections` | be that far along another's orbit (negative is behind) after a number of revolutions |
| `altitude` | `altitude_m` | be on a circular orbit at that height, by a Hohmann transfer from a near-circular one |
| `inclination` | `inclination_deg` | tilt the orbit to the inertial equator, by one burn where it crosses it |

Each may have a `hold_s`, a stay before the next goal, and a `gate`: the burns after that hold
wait for a [go](#holds-go-and-no-go). A held place drifts unless it is on the target's orbit,
directly ahead or behind.

A waypoint without a `t` is reached at the best time in its share of the window: a way that
keeps the [approach rules](#approach-rules) before one that does not, then the cheapest, or
an earlier one within 0.1 m/s or 2% of it. Where no single arc keeps the rules the way is split into
up to 8 hops along a line; `hops` fixes the number. `route.options` lists every arrival time
compared, with its Δv and whether it keeps the rules.

The burns are first worked out on a light orbit model ([`sim/orbits.py`](../sim/orbits.py)), then
flown in a copy and corrected by what the copy did, up to 6 times, until each goal is
within its tolerance: 0.5 m or 0.2% of a waypoint's distance, 500 m of an orbit's height, 0.05° of
its tilt. A route is `met` when every goal is and no burn ended early.

A route starts from what the ground knows, so the live run misses by what the ground has
wrong, and the miss grows with the time the way takes. Planning the rest again at each hold
takes the errors so far out, and [corrections](#corrections) take out those of the leg being
flown. A live burn does not turn the vehicle, so a route to
be flown uses `thrusters`; `point` is for analysis. There is no search over the order of
goals, and no optimization of long low-thrust burns.

### Corrections

`corrections`, 0 to 3 and 0 by default, adds small burns along each arc of the way to a
waypoint or phase ([`sim/corrections.py`](../sim/corrections.py)). Each falls when half the
time then left has passed: at 1/2, 3/4 and 7/8 of the arc. One within 60 s of a burn is left out.

The plan fixes when a correction is flown and the place it aims for, not its Δv. The world works
that out at the tick it is due, from what the ground knows then: the pair's state by the
`[ground_model]` or the GNSS receivers, never the simulation's truth. The state is coasted to the
arrival on the light model, and the burn takes out the miss. It goes to the flight software as
any planned burn does, and spends fuel. On a leg with corrections the planned burns are sized when they
are due too: each departure from where the vehicle is, and the stop at the end, which leaves a
vehicle above or below its place the speed that keeps the place's orbit period, so it does not
slide away along the track.

A change to the plan is

- not made when it is smaller than the burn the ground's own errors would ask for, so that it
  would chase noise;
- cut to 75%, 50% or 25%, or left out, where the way after it would break an approach rule and
  the vehicle's way without it does not. A way that is not clear if thrust stops holds it back
  only where the plan's is clear;
- refused over 0.1 m/s, or half its arc's burn if that is more: the leg has gone wrong in a way
  that needs a new plan. A departure or stop is then flown as planned.

The prediction flies none, since its copy follows the ground's numbers exactly; its Δv and fuel leave
them out. [The spread](#the-spread) flies them: compare a route's spread with and without
corrections to see what they are worth. They need a prediction that starts from the estimate.

### Whether the navigation is good enough

The copy flies as if the ground were exactly right, so a route can be `met` and still be out of the
ground's reach. In a prediction from the estimate each waypoint and phase carries `foreseen`: the
miss that errors in the ground's knowledge alone make there (`miss_m`), carried to the arrival from
the last burn before it that is sized by a new estimate, or from the snapshot. It is set against what
the go/no-go board allows at a hold: 5 m, or 5% of the distance from the target (`allowed_m`).

Over that, the panel and the **Fly** dialog warn, and say why:

- `growth`: errors grow over the way; corrections, or planning again at the hold before, take them out;
- `navigation`: the ground does not know the place itself that well (`known_m`), as with GNSS
  receivers alone near a target; it needs better relative navigation.

It leaves out thrust and mass errors, and corrections held back by a rule or a limit, so the live miss
may be larger. A plan may be flown over the warning. [The spread](#the-spread) gives the full
picture.

## Approach rules

`[[approach]]` states how one spacecraft may close on another
([`sim/approach.py`](../sim/approach.py)); `scenarios/approach.toml` has one:

```toml
[[approach]]
spacecraft = "chaser"
around = "station"
axis = [0.0, -1.0, 0.0]   # up the corridor from the target
frame = "ric"             # or "body": the target's own axes
half_angle_deg = 15.0
radius_m = 5.0            # the corridor's radius at the target
length_m = 500.0          # how far out it must be flown in
contact_m = 20.0          # the nearest a drift inside the zone may come
drift_s = 5400.0          # how long a drift must stay clear

[[approach.speed_limit]]
within_m = 200.0
closing_mps = 0.2
```

| Rule | Broken when |
| --- | --- |
| keep-out | the spacecraft is inside a `[[keep_out]]` zone and not in the corridor |
| corridor | it is within `length_m` and outside the corridor |
| speed | the range closes faster than the lowest limit that applies at that range |

Every prediction of a scenario with either section lists where its track breaks a rule.
It also asks, at up to 121 points, what happens if thrust stops there: the pair coasts on the light
model for `drift_s`, and must stay out of the zone if it starts outside it, or beyond
`contact_m` if it starts inside.

The console asks the same of the live run every 2 seconds, from its true state.

## The spread

One copy shows where a plan leads if the ground is right. The **spread**
([`sim/spread.py`](../sim/spread.py)) shows how far the live run may miss: it flies 10 to
500 copies (100 by default), each one way the truth may be. A copy draws, about what the
ground knows and never about the simulation's truth:

| Error | Drawn from |
| --- | --- |
| position and velocity | `[ground_model.state]`, else the GNSS receiver's error model |
| attitude at each burn | the star tracker's error |
| mass, thrust, specific impulse | `[ground_model]`, about the ground's own numbers |

Each copy then flies the plan's burns as the ground would order them, sized by the ground's
mass and thrust, so a vehicle that is lighter than believed gets more Δv than was planned.
A coast has a spread too, from the state alone. A prediction started from the truth has
none, and neither has a scenario that gives the ground no error.

A GNSS receiver's error here is a random walk held within 3 times its `pos_sigma_m` and
`vel_sigma_m_s`. Its standard deviation is about twice them, and the copies draw from that
distribution. Receivers with the same `rng_seed`, the default, share one error on the live
run, while the copies draw each receiver's alone; give receivers their own seeds where
relative navigation matters.

The spread does not vary what the ground has no numbers for: attitude control during a
burn, the simulator's pulse rounding, and injected faults.

It reports, as the 5th percentile, median and 95th percentile of the copies:

- each pair's closest approach, and its **miss**: how far the pair's relative position is
  from the prediction's at the prediction's closest approach;
- how far each spacecraft ends from where the prediction puts it;
- the Δv each burn delivers, and how many copies cut it short;
- for a route, how far the copies are from each place when it is reached, and how many needed
  each [correction](#corrections) and how large;
- for each `[[keep_out]]` zone, how many copies enter it other than through an
  `[[approach]]` corridor:

```toml
[[keep_out]]
around = "deputy"
radius_m = 1000.0
```

The copies' draws depend only on the seed, so the same seed gives the same spread. They fly
in worker processes at low priority, so the live run keeps its pace: half the processors, at
most 4, or `ORRERY_SPREAD_WORKERS`. A run flies one spread at a time, beside its predictions,
and a spread can be cancelled.

Once a plan with a spread flies on the run, the panel also says whether the live run is
**inside** it: where 99% of the copies are at that moment. A run outside has something acting
on it that the ground's numbers do not explain.

## Flying a plan on the run

A finished plan can be flown on the run it was made from. Each maneuver becomes a
scheduled `burn` on the world's timeline (`sim/instructor.py`), due at the plan's time for
it. At that tick the world, as the ground:

1. takes the plan's inertial Δv (`dv_N`, as the copy flew it);
2. turns it into the body axis the vehicle points along then, and the force its
   thrusters give along that axis (the nearest they can push along, within 1°), capped at `FCS.Limits` `BurnMaxForceN`;
3. uplinks `FCS_CMD` `PropArmCmd` and `FCS_BURN` with that force, axis and the duration
   that gives the Δv by the ground's numbers: the mass the copy had at the burn and the
   thrust it believes. FCS sends one burn frame a tick, and the last
   thrusts only for the time left. A burn planned with thrust 3% too high falls 3% short.

The flight software flies the burn: it holds the body axis, not the inertial direction,
and the run's contact, limits and inhibits apply as to any command. A burn the vehicle
cannot fly then (no thrusters along the axis, a duration past `BurnMaxDurationS`) is
refused and logged. Every burn sent or refused is in `events.jsonl` with source `plan`,
and in the debrief.

One plan flies at a time. Withdrawing it drops the burns not yet due. While a plan
flies, or after, the run reports how far the live state is from the plan at the run's
newest row: range, speed and the offset in the planned vehicle's RIC frame. The
difference is what the flight software, the attitude and the ground's errors did that the
copy did not. The world's dynamics step also rounds each thruster pulse, by up to about a
third of a step.

### Holds: go and no-go

A route's burns are sent in stages. Flying it schedules those up to its first `gate`. From
the time that goal is reached until the hold ends, whoever conducts the run may call:

- **go**: the burns up to the next gate are scheduled;
- **no-go**: the rest are dropped.

With no call by the end of the hold the rest are not sent either. The board
([`sim/gates.py`](../sim/gates.py)) shows where the vehicle is against its hold point, its
drift, refused burns, the approach rules, whether a drift is clear, fuel against 1.2 times what the
burns ahead need, wheel speed, attitude rate, flight software mode, sunlight and ground
contact. It advises; a go over a red line is sent. The call and the board are kept in
`events.jsonl` and the debrief.

### Abort

An abort drops every plan's burns, sends `FCS_CMD` `BurnStopCmd` if the vehicle is burning, and
flies a retreat: the smallest burn, of 26 directions and straight away, up to 5 m/s, that the
thrusters can push along at the attitude now and whose drift stays clear. From inside a
zone the drift must also leave it, and come no nearer than 80% of the range now. Where the
drift is already clear and outside, no burn is sent. Where no burn does it, the abort says so,
having dropped and stopped the rest.

The world works the retreat out at the tick it applies, so a fast run does not outpace it.
The commands go up the ground link like any other: without contact the vehicle does not get them.
It needs a scenario with approach rules or a zone; **Withdraw** drops a plan's burns in any.

## What it reports

The copy writes a track ([`sim/track.py`](../sim/track.py)) whose time column continues
the run's, one row per second by default, and `prediction.json`:

| Field | Meaning |
| --- | --- |
| `from` | the snapshot's tick and run time |
| `until` | the run time the prediction reaches |
| `coast` | true when nothing commanded the copy |
| `base`, `plan` | the coast a plan is compared with, and its maneuvers |
| `start`, `ground` | `truth` or `estimate`, and for an estimate each vehicle's `orbit`, `attitude` and `rate` source and the ground's `mass`, `thrust` and `isp` as multiples of the true ones |
| `maneuvers` | each maneuver as flown: Δv planned and delivered (`dv_N` inertial), burn time, thrust, fuel, the mass at its start (`mass_kg`), the ground's thrust (`thrust_scale`), and why it `ended` (`complete`, `fuel`, `window`, `limit`) |
| `passes` | each station pass: `aos` and `los`, null where the window cuts it |
| `eclipses` | each `penumbra` and `umbra` interval per spacecraft, by a conical shadow |
| `closest` | each pair of spacecraft's closest approach: run time and range |
| `route` | for a route, each goal's arrival, hops, `miss` and `foreseen` miss, the `stages` and `options`, and whether it is `met`; else null |
| `safety` | the `rules`, `violations` and `drift` of the approach rules; null without any |
| `wall_s` | wall seconds the copy took |

## Before launch

**Plan before launch**, in the scenario editor or on a scenario's tile, opens the same page on a
scenario nothing flies: a **draft**. The editor saves the scenario first.
Its predictions start from the scenario's opening state, after the first tick, so every
sensor has a reading ([`sim/opening.py`](../sim/opening.py)); run times count from launch.
Coasts, routes, burns by hand and spreads work as they do on a run. A draft uses no flight slot.

**Fly with this plan** launches a run that flies the plan shown
([`control/launch_plan.py`](../control/launch_plan.py)). Control:

1. starts the run held after its first tick;
2. works the route out from where the spacecraft are, or predicts burns written by hand unchanged;
3. sends the burns as [flying a plan](#flying-a-plan-on-the-run) does, and resumes the run.

The burns keep their times at any pace, as the clock does not run while they are worked out. A
plan that meets its goals or keeps the approach rules before launch, and does not from the run's
start, is not sent: the run resumes, its page says why, and the plan is on its Plan page to
change or fly. A go/no-go still waits for its call. The launch is refused when the scenario file
differs from the text planned on.

A draft belongs to the scenario's exact text: the same text opens on the plans
it has, and an edit opens another. A run of that text lists the draft's routes on its Plan
page under **From before launch**; opening one works its burns out from where the run is. The
arrival times are kept while the first burn is at least three minutes away.

The world service keeps the 8 drafts opened last and control the last 50. Mission pack
effectors are not attached, as in every prediction.

## Using it

In the console, **Plan** on a run, or **Open the planner** in Visualize's **Plans** panel, opens
the run's planner page (`/runs/<run>/plan`). It lists every prediction and plan; the chosen one
fills the page:

- headlines: goals met, whether they hold with the ground's errors, approach rules, drift if
  thrust stops, Δv and closest approach;
- **Path**, one vehicle's motion about another from the side or from above, with the keep-out
  zone, the corridor, the goals, the burns, and the path the live run has flown over it.
  Scroll to zoom, drag to move. A scenario with one spacecraft shows its distance from the
  planet's centre instead;
- **Arrival times**, the Δv of reaching each waypoint at other times, and **Spread**;
- range and closing speed, with the allowed speed, above a timeline of burns, corrections,
  holds, passes and eclipses. Pointing at any of them marks the same moment on all;
- the goals, burns and rules as tables, beside the live approach.

Whoever conducts the run (the `instructor` role) can, while it flies:

1. press **Plan a route** and list where to be, which marks each waypoint on the path view, then
   press **Work out the burns**; the route starts from the run now, or from a finished
   prediction's snapshot with **Plan a route from here**;
2. choose how far ahead (90 minutes to 24 hours) and where to start (**What the ground
   knows** or **Truth, for analysis**), and press **Predict a coast**;
3. with a prediction shown, press **Plan burns by hand**, set each maneuver's vehicle, run
   time (`T+12:00`), method, frame and Δv, and press **Predict plan**;
4. with a plan shown, press **Change this route** or **Change its burns** to edit it and
   predict it again;
5. with a finished plan shown, press **Fly on the live run**; the page lists each burn
   as it is sent or refused, the live run's offset from the plan, and **Withdraw burns
   not yet fired**;
6. at a route's hold, read the board and call **Go** or **No-go**; at a hold or after one,
   **Plan the rest from here** opens the goals still ahead from the run's state now;
7. press **Abort** in a scenario with approach rules, whatever is flying;
8. under **Spread**, choose how many copies and press **Fly the spread**, for a prediction from
   what the ground knows; it can be cancelled while it runs;
9. delete a prediction; deleting a coast deletes the plans flown from its snapshot.

Visualize's Plans panel keeps the live approach, the go/no-go calls and the abort beside the
views, and chooses the prediction they draw: dashed on the globe (Earth-fixed and inertial
frames) and in RIC 3D about the selected spacecraft. **Step through it** puts the
prediction in the views in place of the run, so the time slider, the trails and the RIC
views run through the predicted future, with a plan's coast dashed beside it; the run
flies on meanwhile. Anyone who can see the run can see its predictions; they are kept
with the run and copied into its flight record.

Through control's API:

| Method | Path | Role | |
| --- | --- | --- | --- |
| `POST` | `/api/runs/{run}/predictions` | instructor | `{"horizon_s": 5400, "sample_s": 1, "start": "truth"}` for a coast (without `start`: the estimate where the scenario gives one, else the truth), `{"horizon_s": 5400, "from": "p1", "maneuvers": [...]}` for a plan; with `"route": {"spacecraft": "chaser", "goals": [...]}` in place of `maneuvers` to have them worked out; 400 for a plan the window cannot fly, 409 while one runs |
| `POST` | `/api/drafts` | instructor | `{"scenario_id": "examples/approach", "stem": "approach", "text": "..."}`: open a scenario before launch; its `id` stands for the run in the prediction, spread and track routes |
| `GET` | `/api/drafts/{draft}` | observer | the draft's spacecraft, rules and opening places |
| `POST` | `/api/runs` | instructor | with `"plan": "p2"`, a finished plan of the draft of the same text, the run flies it from its start; the run's `plan` holds `of`, its own `id`, `state` (`waiting`, `working`, `flying`, `failed`) and `error` |
| `GET` | `/api/runs/{run}/draft` | observer | the draft of the text a run flies and its predictions; a null `id` without one |
| `GET` | `/api/runs/{run}/predictions` | observer | every prediction with its state, base, start, plan, flight and summary |
| `DELETE` | `/api/runs/{run}/predictions/{id}` | instructor | the prediction and the plans from its snapshot; their ids |
| `POST` | `/api/runs/{run}/predictions/{id}/spread` | instructor | `{"copies": 100, "seed": 0}`: fly a finished prediction's spread, replacing an earlier one; its progress and findings are the prediction's `spread`; 409 while one runs |
| `DELETE` | `/api/runs/{run}/predictions/{id}/spread` | instructor | cancel a spread being flown, or delete a finished one |
| `POST` | `/api/runs/{run}/predictions/{id}/fly` | instructor | schedule a finished plan's burns on the run; 409 while another flies |
| `DELETE` | `/api/runs/{run}/predictions/{id}/fly` | instructor | drop a flying plan's burns not yet due |
| `GET` | `/api/runs/{run}/predictions/{id}/gates/{goal}` | observer | a flying route's hold and its board |
| `POST` | `/api/runs/{run}/predictions/{id}/gates/{goal}` | instructor | `{"call": "go"}` or `"no-go"`; 409 before the hold or after it |
| `GET` | `/api/runs/{run}/safety` | observer | the live run against its approach rules, with the retreat an abort would fly; null without rules |
| `POST` | `/api/runs/{run}/abort` | instructor | `{"vehicle": "chaser"}`: what was dropped, stopped and flown |
| `GET` | `/api/runs/{run}/predictions/{id}/deviation` | observer | the live run less the prediction now, or null outside its window; with a spread, each spacecraft's `sigmas` in it and whether it is `inside` |
| `GET` | `/api/predictions/{run}.{id}/track[/rows,/access,/path]` | observer | as a run's track |

A run has one prediction flying at a time, a horizon is at most seven days, and a plan
holds at most 20 maneuvers of at most 1000 m/s each.

From a snapshot file:

    uv run python -m sim.predict --scenario S.toml --state state.json --horizon 5400 --out DIR \
        [--plan plan.json] [--start estimate]

where `plan.json` is `{"maneuvers": [...], "base": "p1"}` or `{"route": {...}}`, and then its spread:

    uv run python -m sim.spread --scenario S.toml --dir DIR --copies 100 [--seed 0] [--workers 4]

`DIR` holds the `state.json` the prediction started from.
