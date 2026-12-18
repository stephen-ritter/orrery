"""A scenario's COSMOS setup as one zip, for someone to install in their own COSMOS.

The zip holds the orrery plugin gem, the plugin.txt for OpenC3's CFDP plugin (licensed
separately, so not included) and a README with the steps, the host and every port COSMOS
dials. Nothing here talks to COSMOS.

    python -m codegen.cosmos_bundle SCENARIO OUT.zip [--host HOST] [--no-truth]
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

CFDP_GEM_FILE = "openc3-cosmos-cfdp-0.1.0.gem"
CFDP_TXT = "cfdp-plugin.txt"
#: Host names and addresses a COSMOS install may use: no spaces, quotes or ERB.
_HOST_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_:[]")


def check_host(host: str) -> str:
    """Return ``host`` stripped, or raise ValueError when it is not a host name or address."""
    host = host.strip()
    if not host or len(host) > 253 or not set(host) <= _HOST_CHARS:
        raise ValueError(f"not a host name or address: {host!r}")
    return host


def readme(stem: str, gem: str, vehicles: list[Vehicle], host: str, truth: bool) -> str:
    """Return the install steps and the ports COSMOS dials for each spacecraft."""
    rows = []
    for v in vehicles:
        p = v.ports
        rows.append(
            f"  {flight_interface(v):<24} {host}:{p.uplink} (commands), :{p.downlink} (telemetry)"
        )
        if truth:
            rows.append(f"  {truth_interface(v):<24} {host}:{p.truth_tcp}")
        rows.append(f"  {cfdp_route(v).interface:<24} {host}:{p.cfdp}")
    targets = ", ".join(
        t for v in vehicles for t in (v.cosmos_target, v.truth_target)[: 2 if truth else 1]
    )
    return f"""COSMOS setup for {stem}
{"=" * (17 + len(stem))}

Targets: {targets}.

1. Install the orrery plugin
   In COSMOS Admin > Plugins, upload
     {gem}
   Set the ground_host variable to the address this COSMOS reaches orrery at
   ({host} as generated), then install.
   It replaces any earlier openc3-cosmos-orrery plugin; uninstall that first if
   COSMOS keeps both.

2. Install the CFDP plugin (for file transfers; skip it to fly without them)
   Upload OpenC3's {CFDP_GEM_FILE}, which orrery does not ship. Set
   source_entity_id to {GROUND_ENTITY}, replace its plugin.txt with the contents of
   {CFDP_TXT}, then install.

3. Fly
   Press Fly in the orrery console. COSMOS connects once the spacecraft boot.

COSMOS dials these ports on {host}; each must be reachable from COSMOS:
{chr(10).join(rows)}

Between flights: COSMOS keeps each item's limits state, and the CFDP engines keep
transactions open from the last flight while CF numbers its transactions from 1
at every boot. Restart the CFDP microservices before a flight that moves files.
"""


def bundle(scenario: Path, host: str = emit_plugin.GROUND_HOST, truth: bool = True) -> bytes:
    """Return the zip of ``scenario``'s COSMOS setup for COSMOS reaching orrery at ``host``."""
    host = check_host(host)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "plugin"
        vehicles = emit_plugin.write_plugin(scenario, out, truth=truth, host=host)
        gem = emit_plugin.build_gem(out, Path(tmp))
        timers = emit_plugin.scenario_cfdp_timers(scenario)
        cfdp = emit_plugin.cfdp_plugin_lines(vehicles, timers=timers, host=host)
        buffer = io.BytesIO()
        files = {
            gem.name: gem.read_bytes(),
            CFDP_TXT: ("\n".join(cfdp) + "\n").encode(),
            "README.txt": readme(scenario.stem, gem.name, vehicles, host, truth).encode(),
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
    ap.add_argument("--host", default=emit_plugin.GROUND_HOST)
    ap.add_argument("--no-truth", action="store_true", help="SAT_ targets only")
    args = ap.parse_args(argv)
    try:
        data = bundle(args.scenario, args.host, truth=not args.no_truth)
    except (emit_plugin.PluginError, ValueError, FileNotFoundError) as exc:
        print(f"cosmos_bundle: {exc}", file=sys.stderr)
        return 1
    args.out.write_bytes(data)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
