#!/usr/bin/env bash
# Retire a live seat into a phase - the same seven steps, every time.
#
# WHY A SCRIPT DOES THIS (owner ruling, 2026-12-09; learned the hard way the
# same hour): the first three folds each failed on their own bookkeeping - a
# quote left unbalanced so bash stopped parsing the ladder, a driver moved
# before the registry stopped naming it so the driver-existence test went red,
# and a uniform-shape assumption that would have silently dropped the fifth
# field (|ground) from a registry line. None of those is a judgment call. They
# are sequence and quoting, and sequence belongs in a script.
#
# The rule the script cannot enforce, and the operator must: the phase has
# already flown LIVE, green, on a standing yard, and it grades the SAME plant
# the seat graded. A phase that grades a different scenario grades the yard,
# not the law - that is how the clock fold was rejected by measurement, not by
# argument. Say it out loud before running this, and put it in the note.
#
# Usage: scripts/fold_into_phase.sh <gate> <phase-script> <note>
# After it runs: bash scripts/verify.sh --tier offline, commit, then
# bash scripts/verify.sh --only <gate> on the clean tree (a live gate refuses
# a dirty tree by design - the receipt is git status).
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
GATE="${1:?usage: fold_into_phase.sh <gate> <phase-script> <note>}"
PHASE="${2:?usage: fold_into_phase.sh <gate> <phase-script> <note>}"
NOTE="${3:?usage: fold_into_phase.sh <gate> <phase-script> <note>}"

[ -f "$PHASE" ] || { echo "REFUSES: no phase at $PHASE - a claim needs a home before the seat moves" >&2; exit 1; }
bash -n "$PHASE" || { echo "REFUSES: $PHASE does not parse" >&2; exit 1; }
grep -q "orrery-world" "$PHASE" || {
    echo "REFUSES: $PHASE does not refuse a yard that is not standing" >&2
    exit 1
}
# A phase may NAME the yard-raising command in its failure text (an operator
# reading a refusal should be told the cure). It may not RUN one: strip
# comments and echoes first, then look for a boot.
if grep -vE '^[[:space:]]*(#|echo)' "$PHASE" | grep -q "fleet\.sh"; then
    echo "REFUSES: a phase must not boot a yard; $PHASE runs fleet.sh" >&2
    exit 1
fi

# The ladder line, field by field: tier|name|claim|command|extras..., quoted
# once at each end. Preserved exactly except the two fields being folded.
# The seat's driver is read from the line BEFORE it is rewritten, so the file
# moved to the attic is the file the gate actually flew yesterday.
DRIVER="$(python3 - "$GATE" <<'PY'
import re
import sys
from pathlib import Path

gate = sys.argv[1]
for line in Path("scripts/verify.sh").read_text(encoding="utf-8").splitlines():
    if line.startswith(f'    "live|{gate}|'):
        found = re.search(r"bash scripts/(check_[a-z0-9_]+\.sh)", line)
        # A PATH, relative to the repo root, or the existence test below lies.
        # Both of this tool's first two runs failed here: group(0)[4:] left a
        # leading space, group(1) alone is a bare name. Neither is a file.
        print(f"scripts/{found.group(1)}" if found else "")
        break
PY
)"

python3 - "$GATE" "$PHASE" "$NOTE" <<'PY'
import sys
from pathlib import Path

gate, phase, note = sys.argv[1], sys.argv[2], sys.argv[3]
path = Path("scripts/verify.sh")
lines = path.read_text(encoding="utf-8").split("\n")
hits = [k for k, l in enumerate(lines) if l.startswith(f'    "live|{gate}|')]
if len(hits) != 1:
    raise SystemExit(f"REFUSES: {hits} registry lines for '{gate}'")
i = hits[0]
fields = lines[i].strip()[1:-1].split("|")
if fields[:2] != ["live", gate] or len(fields) < 4:
    raise SystemExit(f"REFUSES: unexpected shape on the '{gate}' line: {fields[:3]}")
if "FOLDED" in fields[2]:
    raise SystemExit(f"REFUSES: '{gate}' is already folded")
fields[2] += f" [FOLDED 2026-12-09 into {phase} - {note}]"
fields[3] = f"bash scripts/fleet.sh up sim/scenarios/twin_ops.toml && bash {phase} 0"
lines[i] = '    "' + "|".join(fields) + '"'
path.write_text("\n".join(lines), encoding="utf-8")
print(f"registry: '{gate}' now flies the phase ({len(fields)} fields preserved)")
PY
if ! bash -n scripts/verify.sh; then
    echo "REFUSES: the ladder no longer parses - nothing moved, ladder restored" >&2
    git checkout -- scripts/verify.sh
    exit 1
fi

if [ -n "$DRIVER" ] && [ -f "$DRIVER" ]; then
    git rm -q "$DRIVER"
    echo "deleted: $DRIVER (git history keeps it; the fold log entry is the proof)"
elif [ -n "$DRIVER" ]; then
    echo "REFUSES: the registry named $DRIVER and it is not on disk - an earlier fold" >&2
    echo "         stopped halfway. Restore it (git checkout -- $DRIVER) or drop the" >&2
    echo "         registry line, then re-run." >&2
    exit 1
else
    echo "note: the registry line named no check_*.sh driver, so no file moved"
fi
# A half fold is worse than none: the ladder would fly a phase while an
# unregistered wrapper still squats in scripts/, where the membership test will
# call it an un-decided bench. Say it here, loudly, before a commit.
if [ -n "$DRIVER" ] && [ -e "$DRIVER" ]; then
    echo "REFUSES: $DRIVER is still in place after the move" >&2
    exit 1
fi
bash scripts/law_ledger.sh
echo "next: bash scripts/verify.sh --tier offline, then commit, then --only $GATE"
