"""A scenario's COSMOS setup as one zip, for someone to install in their own COSMOS.

The zip holds the orrery plugin gem, the plugin.txt for OpenC3's CFDP plugin (licensed
separately, so not included) and a README with the steps and every port COSMOS dials.
The installer sets the address COSMOS dials; nothing here talks to COSMOS.

    python -m codegen.cosmos_bundle SCENARIO OUT.zip [--slot-base N] [--no-truth]
"""

from __future__ import annotations

import argparse
import io
import sys
import tempfile
import zipfile
from pathlib import Path

from codegen import emit_plugin
from sim.fleet import GROUND_ENTITY, Vehicle, cfdp_route, flight_interface, truth_interface
from sim.pack_modules import PackModules

CFDP_GEM_FILE = "openc3-cosmos-cfdp-0.1.0.gem"
CFDP_TXT = "cfdp-plugin.txt"
LINK_HOST = emit_plugin.LINK_HOST
TRUTH_HOST = emit_plugin.TRUTH_HOST


def readme(stem: str, gem: str, vehicles: list[Vehicle], truth: bool) -> str:
    """Return the install steps and the ports COSMOS dials for each spacecraft."""
    rows = []
    for v in vehicles:
        p = v.ports
        rows.append(f"  {flight_interface(v):<24} {p.uplink} (commands), {p.downlink} (telemetry)")
        if truth:
            rows.append(f"  {truth_interface(v):<24} {p.truth_tcp}")
        rows.append(f"  {cfdp_route(v).interface:<24} {p.cfdp}")
    names = []
    for v in vehicles:
        var = emit_plugin.variables(v)
        names.append(f"  {var['sat']:<24} {v.cosmos_target}")
        if truth:
            names.append(f"  {var['truth']:<24} {v.truth_target}")
        names.append(f"  {var['cfdp']:<24} {cfdp_route(v).target} (in the CFDP plugin)")
    return f"""COSMOS setup for {stem}
{"=" * (17 + len(stem))}

Target names, as plugin variables with their defaults:
{chr(10).join(names)}
Each interface takes its target's name plus _INT. COSMOS refuses a target name
another installed plugin uses, so for a second run with the same spacecraft
names, give its targets new names, such as SAT_CHIEF_B.

1. Install the orrery plugin
   In COSMOS Admin > Plugins, upload
     {gem}
   Set the link_host variable to the address this COSMOS reaches the link service at
   ({LINK_HOST} by default) and truth_host to the address it reaches the truth gateway
   at ({TRUTH_HOST} by default), rename any target that clashes with an installed one,
   then install. Plugins for other runs stay installed; to reinstall this one,
   upgrade or uninstall it first.

2. Install the CFDP plugin (for file transfers; skip it to fly without them)
   Upload OpenC3's {CFDP_GEM_FILE}, which orrery does not ship. Set
   source_entity_id to {GROUND_ENTITY} and replace its plugin.txt with the contents
   of {CFDP_TXT}. In every INTERFACE line, change {LINK_HOST} to the
   address you gave link_host. If you renamed a cfdp_<name> variable, rename
   that spacecraft's CFDP_<NAME> and /cfdp-<name> the same way, then install.

3. Fly
   Press Fly in the orrery console. COSMOS connects once the spacecraft boot.

COSMOS dials these ports (link_host for SAT and CFDP, truth_host for TRUTH);
each must be reachable from COSMOS:
{chr(10).join(rows)}

To use this plugin with another run of the same scenario: that run may fly on other
ports, which its page in the orrery console lists. Edit the installed plugin and set
its port_uplink_<name>, port_downlink_<name> and port_truth_<name> variables, and
change the port in the CFDP plugin's INTERFACE lines. A scenario whose flight software
changed needs its own plugin; the run's page downloads it.

Between flights: COSMOS keeps each item's limits state, and the CFDP engines keep
transactions open from the last flight while CF numbers its transactions from 1
at every boot. Restart the CFDP microservices before a flight that moves files.
"""


def bundle(
    scenario: Path,
    truth: bool = True,
    slot_base: int = 0,
    packs: dict[str, emit_plugin.PackTarget] | None = None,
    modules: PackModules | None = None,
) -> bytes:
    """Return the zip of ``scenario``'s COSMOS setup for a run flying from ``slot_base``.

    A spacecraft in ``packs`` flies its mission pack's own COSMOS target, and ``modules`` is
    what the scenario's packs say of their Basilisk modules.
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "plugin"
        vehicles = emit_plugin.write_plugin(
            scenario, out, truth=truth, port_base=slot_base, packs=packs, modules=modules
        )
        gem = emit_plugin.build_gem(out, Path(tmp), emit_plugin.gem_name(scenario.stem, slot_base))
        timers = emit_plugin.scenario_cfdp_timers(scenario)
        cfdp = emit_plugin.cfdp_plugin_lines(vehicles, timers=timers)
        buffer = io.BytesIO()
        files = {
            gem.name: gem.read_bytes(),
            CFDP_TXT: ("\n".join(cfdp) + "\n").encode(),
            "README.txt": readme(scenario.stem, gem.name, vehicles, truth).encode(),
        }
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.external_attr = 0o100644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, data)
        return buffer.getvalue()


def main(argv: list[str] | None = None) -> int:
    """CLI entry: write a scenario's COSMOS setup zip."""
    ap = argparse.ArgumentParser(prog="cosmos_bundle", description=__doc__.splitlines()[0])
    ap.add_argument("scenario", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--slot-base", type=int, default=0, help="the run's first flight slot")
    ap.add_argument("--no-truth", action="store_true", help="SAT_ targets only")
    args = ap.parse_args(argv)
    try:
        data = bundle(args.scenario, truth=not args.no_truth, slot_base=args.slot_base)
    except (emit_plugin.PluginError, FileNotFoundError) as exc:
        print(f"cosmos_bundle: {exc}", file=sys.stderr)
        return 1
    args.out.write_bytes(data)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
