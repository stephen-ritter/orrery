#!/usr/bin/env bash
# The law ledger: every gate in the registry, on one page, with its claim.
#
# WHY THIS EXISTS (owner ruling, 2026-12-09). The live fleet grew to 54 seats
# while the system holds roughly twenty distinct claims about behavior, and a
# full sweep burns ~3.3 wall hours to re-audit a scaffolding that fails far more
# often than the craft does. The rework - phases over one boot, preflights for
# conditions, two fast scenarios, retirement of subsumed seats - may only fold
# or retire a seat when its CLAIM has a named, cheaper home. That map is this
# ledger; nothing may be deleted that this page cannot trace.
#
# Source of truth is scripts/verify.sh itself: the registry lines already carry
# tier|name|claim|driver. This script mirrors them; the doc is generated, never
# hand-edited. Regenerate it in the same commit that touches the registry.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO/docs/law_ledger.md"

uv run python - "$REPO/scripts/verify.sh" "$OUT" <<'PY'
import re
import sys
from datetime import datetime, timezone

verify, out = sys.argv[1], sys.argv[2]
TIERS = ("offline", "build", "live", "census")
rows = []
for line in open(verify, encoding="utf-8"):
    parts = line.strip().strip('",').split("|")
    if len(parts) >= 3 and parts[0] in TIERS:
        claim = parts[2].strip()
        driver = ""
        m = re.search(r"scripts/[a-z0-9_]+\.sh", line)
        if m:
            driver = m.group(0)
        rows.append((parts[0], parts[1].strip(), claim, driver))

by_tier: dict[str, list] = {}
for tier, name, claim, driver in rows:
    by_tier.setdefault(tier, []).append((name, claim, driver))

stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
w = open(out, "w", encoding="utf-8")
w.write("# Law ledger\n\n")
w.write(
    "Generated from `scripts/verify.sh` - regenerate with `bash scripts/law_ledger.sh`.\n\n"
    f"Stamped {stamp}. A seat may be folded or retired ONLY when its claim moves to a\n"
    "named home (a phase, a preflight, or another seat) - the retirement row must say\n"
    "where. A claim with no seat and no preflight fails the build (the ratchet).\n\n"
)
for tier in TIERS:
    seats = by_tier.get(tier, [])
    w.write(f"## {tier} - {len(seats)} gate(s)\n\n")
    w.write("| gate | claim | driver |\n| --- | --- | --- |\n")
    for name, claim, driver in seats:
        # A folded claim must be readable AS folded on the map: the note is the
        # point of the line, so it is not the part to truncate away. The claim
        # keeps its own words and the home is named in bold.
        shown = claim
        folded = re.search(r"\[(FOLDED[^]]*)\]", claim)
        if folded:
            home = re.search(r"(scripts/(?:phase_[a-z0-9_]+|tour_session)\.sh)", folded.group(1))
            tail = f" -> `{home.group(1)}`" if home else ""
            head = claim[: folded.start()].strip()
            shown = f"{head[:120].rstrip()} **[folded{tail}]**"
        w.write(f"| `{name}` | {shown[:200]} | `{driver}` |\n")
    w.write("\n")
counts = {t: len(by_tier.get(t, [])) for t in TIERS}
w.write(
    f"Total: {sum(counts.values())} gates. The daily path flies offline + build + "
    f"{counts['live']} live gates; {counts['census']} are held for the census beat "
    "(verify.sh --census), owed when firmware or the station moves. This page is what "
    "must map onto the scenarios, claim for claim.\n"
)
w.close()
print(f"law ledger: {sum(counts.values())} gates written to {out}")
PY
