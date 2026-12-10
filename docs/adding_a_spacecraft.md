# Adding a spacecraft

The fleet is one file. A new vehicle is one `[[spacecraft]]` block: the
scenario names it, `sim/fleet.py` gives it a port slot, and the launcher
**generates** its container services (`codegen/compose_fleet.py`) beside
`compose.yml` at every `up`. `compose.yml` remains the hand-written face
of the two stock birds — `chief` and `deputy` — and the union template
every overlay stands on; you edit it only to change what the stock pair
is, never to add a bird. The stock pair is
`chief` + `deputy` (`sim/scenarios/twin_ops.toml`); this guide adds a
third, `relay`, and shows both what you do (nothing to compose) and what
the generator does for you.

## 1. The scenario

Copy the deputy block in `sim/scenarios/twin_ops.toml` and rename it. The
block **index** is the port slot and the **name** is the ground identity —
you never write ports anywhere:

```toml
[[spacecraft]]
name = "relay"          # -> COSMOS target SAT_RELAY, truth TRUTH_RELAY
# ... plant bodies: copy the deputy block's [spacecraft.*] sections
```

Ports derive from the slot (`sim/fleet.py`): the third vehicle lands on
beacon `5054`, uplink `5055`, sensor `5620`, command `5621`, truth `5170`.

## 2. compose.yml — untouched

`ORRERY_FACTORY=1 scripts/fleet.sh up` looks at the scenario's names, and
for every bird `compose.yml` does not already carry it lands a generated
overlay under orrery's state dir — one service pair per stranger,
`orrery-<name>` and `orrery-truth-<name>` — and prints what it added. The
generated pair is chief's exact shape with five things per bird swapped:
`name`, `container_name`, `ORRERY_VEHICLE`, the four `<NAME>_*` port env
reads (the launcher exports them from the scenario's slot — never typed),
and the truth relay's `--instance <slot>` beside `--name <name>`. It
also stacks the bird's own build plane over the shared path, so a
generated bird flies the firmware built for it — which is why the factory
face is not optional for strangers: the all-parts union is the stock
orrery's face, and a bird with no hand-written service has no union to
fall back to.

A name is refused before anything launches when it collides with orrery
machinery (`world`, `sync`, `mission`, `camera`, any `truth*`) or with a
stock bird's port block (`deputy-x` would read deputy's `DEPUTY_X_BEACON`
— two truths about one port). The generated overlay is a factory face:
regenerated at every `up`, never hand-edited. Re-run `up` after renaming
a bird; there is nothing else to update.

## 3. Fly it

```bash
scripts/fleet.sh up sim/scenarios/twin_ops.toml    # or your scenario file
scripts/fleet.sh status
scripts/fleet.sh down
```

`up` refuses a stranger without the factory word and refuses a name that
collides with orrery machinery or a stock bird's ports — both sentences
name the cure. `tests/test_compose_fleet.py` pins the generation contract
(a stranger gets chief's exact shape; the canonical fleet gains nothing),
and `tests/test_compose_contract.py` pins `compose.yml`'s own invariants:
if a scenario or the template breaks an orrery rule, `uv run pytest` says
which one before anything launches.
