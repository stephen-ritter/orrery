# Adding a spacecraft

A new spacecraft is one `[[spacecraft]]` block in a scenario. `sim/fleet.py`
assigns its flight slot and ports from the block's position, and the control
service boots it in that slot on a flight computer. Nothing in `compose.yml`
names a spacecraft, so adding one is a scenario edit only.

This guide adds a third spacecraft, `relay`.

## 1. The scenario

Copy the deputy block in `sim/scenarios/pair_ops.toml` and rename it. The
block's **position** sets its ports and its **name** sets its ground identity;
you never write ports:

```toml
[[spacecraft]]
name = "relay"          # -> COSMOS targets SAT_RELAY and TRUTH_RELAY
# ... copy the deputy block's [spacecraft.*] sections
```

Ports for block N (`sim/fleet.py`):

| Port | Where | Block N |
| --- | --- | --- |
| telemetry, uplink | link service, published | `5050+2N`, `5051+2N` (from block 5 on, two higher: `5060` and `5061` belong to block 0's CFDP) |
| CFDP | link service, published | `5060` for block 0, `5300+N` for the rest |
| truth | world, published | `5150+2N` |
| radio: `gs_tcp`, `cf_tcp` | flight computer, internal | `5400+2N`, `5401+2N`, `5500+N` |
| sensor, command, truth ZMQ | world, internal | `5580+20N`, `5581+20N`, `5590+20N` |
| COSMOS CFDP engine | COSMOS | `2910+N` |

The third block (N=2) gets telemetry `5054`, uplink `5055`, truth `5154`,
sensor `5620` and command `5621`.

## 2. Flight slots

A run flies in consecutive free slots: block N flies in slot `base + N`, where the
Fly dialog's reservation (or the launch, without one) picks `base`. `compose.yml` declares the flight computers: `fsw-<i>`
hosts slots `i*K … i*K+K-1` (`ORRERY_FSW_SLOTS=K`). `python -m control status`
shows how many slots the services offer; a scenario with more spacecraft than
slots is refused before anything builds. To fly more, raise `ORRERY_FSW_SLOTS`
or copy `fsw-1` with the next index and list it in `control`'s
`ORRERY_FSW_URLS`, then widen the ground ports the `link` service publishes and
the truth ports the `world` service publishes to cover the new slots.

Spacecraft names must be lowercase letters, digits, `_` or `-`, starting with a
letter or digit; the console and `control` reject others before launch.

## 3. Fly it

```bash
uv run python -m control plan sim/scenarios/pair_ops.toml   # or your scenario file
uv run python -m control run sim/scenarios/pair_ops.toml
uv run python -m control status
```

`tests/test_control_plan.py` covers slots and ports, and
`tests/test_compose_contract.py` covers `compose.yml`; `uv run pytest` reports
a broken rule before anything launches.
