"""The per-config digest ledger: baselines with provenance, re-anchors with receipts.

The debt this closes is P7's, stated there as "every acceptance run records
``sha256(TOML + registry + app list)`` beside its trajectory digest"; the
FIRMWARE-FACTORY arc makes it load-bearing (per-vehicle firmwares mean an
anchor must know which configuration earned it). Before this module, anchors
were bare hex files in ``tests/baselines/``: the yard compared physics to
them, but they remembered nothing about what they vouched FOR.

Laws, in order of the lies each prevents:

* **One source.** Digests live here, never embedded in bench scripts or
  mirrored in files. A consumer asks by name; a missing name REFUSES loudly
  with the command that heals it - silence is not an expectation.
* **Config is recorded.** Every anchor stores ``config_hash``: the owner's
  P7 formula over the scenario document, the parts-registry semantics
  digest, and the vehicle's rendered wake list. The hash keys the
  CONFIGURATION, not the flight - two anchors may share a config (the same
  world flown by different acceptance procedures, e.g. pair-anchored and
  scheduled flights of ``chief.toml``) and must never share it silently
  after a scenario edit: ``check`` warns when the current config drifts
  under an anchor, which is how "the TOML changed and nobody re-learned"
  stops being a surprise three benches later.
* **The document is hashed canonically.** ``tomllib`` then a canonical JSON
  rendering: comments and layout cannot move the key (the ledger's own
  vocabulary test for prose honesty aside, a comment edit re-anchoring
  eight baselines is noise that would train everyone to ignore the
  ledger); any SEMANTIC edit - duration, pin, part, tie - moves it. That
  refinement of "sha256(TOML)" is deliberate and recorded here.
* **Re-anchoring is WRITTEN.** ``re-anchor`` refuses without a reason,
  re-stamps the config hash from the current tree, and appends a journal
  event naming old digest, new digest, old and new config, date. The
  baseline is never hand-edited; the journal is the audit trail the
  digest law always asked for by hand.
* **First flight LEARNS, never overwrites.** ``learn`` (the fly_fleet
  find-a-baseline policy, made an explicit verb) adds an anchor only when
  the name is absent; moving an anchor is ``re-anchor`` and cannot be
  accidental.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LEDGER_PATH = REPO / "registry" / "digest_ledger.toml"
JOURNAL_PATH = REPO / "registry" / "digest_journal.toml"

_ANCHOR_KEYS = ("name", "digest", "scenario", "vehicle", "config_hash", "anchored", "note")


class LedgerError(SystemExit):
    """A ledger refusal that names its own cure; exit code 2, one loud block."""

    def __init__(self, *lines: str) -> None:
        """Every refusal line names the verb that heals it."""
        super().__init__(2)
        for line in lines:
            print(f"DIGEST LEDGER REFUSES: {line}", file=sys.stderr)


# --------------------------------------------------------------------------------------
# the config key (P7 formula: TOML + registry + app list)
# --------------------------------------------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def canonical_toml_bytes(path: Path) -> str:
    """Canonical JSON of the parsed document: comments invisible, semantics exact."""
    with path.open("rb") as fh:
        doc = tomllib.load(fh)
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)


def config_components(scenario: Path, vehicle: str) -> tuple[str, str, str]:
    """The three P7 inputs, each as its own hex - exposed so sensitivity is testable."""
    from codegen.emit_startup import load_apps, startup_table  # deferred: cheap imports,
    from sim.parts import load_registry, registry_digest  # but the ledger CLI must boot fast

    parts = load_registry()
    apps = load_apps(parts=parts)
    table = startup_table(apps, parts, scenario, vehicle)
    return (
        _sha(canonical_toml_bytes(scenario)),
        registry_digest(parts),
        _sha(table),
    )


def config_hash(scenario: Path, vehicle: str) -> str:
    """``sha256( sha256(canonical TOML) + registry digest + sha256(wake list) )``."""
    toml_hex, registry_hex, wake_hex = config_components(scenario, vehicle)
    return _sha(f"{toml_hex}\n{registry_hex}\n{wake_hex}")


# --------------------------------------------------------------------------------------
# the ledger and its journal
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Anchor:
    """One accepted anchor: a digest, the config that earned it, its date."""

    name: str
    digest: str
    scenario: str
    vehicle: str
    config_hash: str
    anchored: str
    note: str = ""


def _is_sha(text: str) -> bool:
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text)


def load_anchors() -> dict[str, Anchor]:
    """The whole ledger; a missing file is an empty ledger, not an error."""
    if not LEDGER_PATH.is_file():
        return {}
    with LEDGER_PATH.open("rb") as fh:
        data = tomllib.load(fh)
    anchors = {
        row["name"]: Anchor(**{k: row.get(k, "") for k in _ANCHOR_KEYS})
        for row in data.get("anchor", [])
    }
    if len(anchors) != len(data.get("anchor", [])):
        raise LedgerError("registry/digest_ledger.toml carries a duplicate anchor name")
    return anchors


def expected(name: str) -> Anchor:
    """The anchor a consumer grades against; absence refuses loudly."""
    anchor = load_anchors().get(name)
    if anchor is None:
        raise LedgerError(
            f"no anchor {name!r} in {LEDGER_PATH.name}",
            f"first flight learns it: uv run python -m sim.digest_ledger learn {name} "
            "--scenario <toml> --vehicle <name> --digest <64-hex>",
        )
    return anchor


def _render(anchors: list[Anchor]) -> str:
    lines = [
        "# The per-config digest ledger. Do not hand-edit: the verbs of",
        "# `python -m sim.digest_ledger` (learn, re-anchor) are the only writers,",
        "# and every one of them signs registry/digest_journal.toml.",
        "# See sim/digest_ledger.py for the laws.",
    ]
    for a in anchors:
        lines += ["", "[[anchor]]"]
        lines += [
            f'name = "{a.name}"',
            f'digest = "{a.digest}"',
            f'scenario = "{a.scenario}"',
            f'vehicle = "{a.vehicle}"',
            f'config_hash = "{a.config_hash}"',
            f'anchored = "{a.anchored}"',
        ]
        if a.note:
            lines += [f'note = "{a.note}"']
    return "\n".join(lines) + "\n"


def _journal_event(verb: str, name: str, *, old: Anchor | None, new: Anchor, reason: str) -> None:
    entry = [
        "",
        "[[event]]",
        f'date = "{date.today().isoformat()}"',
        f'verb = "{verb}"',
        f'name = "{name}"',
        f'old_digest = "{old.digest if old else ""}"',
        f'new_digest = "{new.digest}"',
        f'old_config_hash = "{old.config_hash if old else ""}"',
        f'new_config_hash = "{new.config_hash}"',
        f'scenario = "{new.scenario}"',
        f'vehicle = "{new.vehicle}"',
        f'reason = "{reason}"',
    ]
    header = (
        ""
        if JOURNAL_PATH.is_file()
        else "# The digest journal: append-only, written only by sim/digest_ledger.py.\n"
    )
    with JOURNAL_PATH.open("a") as fh:
        fh.write(header + "\n".join(entry) + "\n")


def learn(name: str, scenario: Path, vehicle: str, digest: str, note: str = "") -> Anchor:
    """First flight of a new world anchors; it never overwrites (that is re-anchor)."""
    if not _is_sha(digest):
        raise LedgerError(f"digest for {name!r} is not 64 hex chars: {digest!r}")
    anchors = load_anchors()
    if name in anchors:
        raise LedgerError(
            f"anchor {name!r} already exists at {anchors[name].digest}",
            "moving an anchor is `re-anchor NAME --digest D --reason R`, never `learn`",
        )
    anchor = Anchor(
        name=name,
        digest=digest,
        scenario=str(scenario),
        vehicle=vehicle,
        config_hash=config_hash(scenario, vehicle),
        anchored=date.today().isoformat(),
        note=note,
    )
    anchors[name] = anchor
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(_render([anchors[n] for n in sorted(anchors)]))
    _journal_event("learn", name, old=None, new=anchor, reason=note or "first flight")
    return anchor


def re_anchor(
    name: str, digest: str, reason: str, scenario: Path | None = None, vehicle: str | None = None
) -> Anchor:
    """A WRITTEN re-anchor: reason mandatory, config re-stamped, journal appended."""
    if not reason.strip():
        raise LedgerError("re-anchor refuses without a reason - the journal is the whole point")
    if not _is_sha(digest):
        raise LedgerError(f"digest for {name!r} is not 64 hex chars: {digest!r}")
    anchors = load_anchors()
    old = anchors.get(name)
    if old is None:
        raise LedgerError(f"no anchor {name!r} to re-anchor (a first flight uses `learn`)")
    scen = Path(scenario or old.scenario)
    veh = vehicle or old.vehicle
    if not scen.is_file():
        raise LedgerError(
            f"anchor {name!r} points at {scen}, which no longer exists",
            "name the new file or retire the anchor deliberately",
        )
    anchor = Anchor(
        name=name,
        digest=digest,
        scenario=str(scen),
        vehicle=veh,
        config_hash=config_hash(scen, veh),
        anchored=date.today().isoformat(),
        note=old.note,
    )
    anchors[name] = anchor
    LEDGER_PATH.write_text(_render([anchors[n] for n in sorted(anchors)]))
    _journal_event("re-anchor", name, old=old, new=anchor, reason=reason)
    return anchor


def retire(name: str, reason: str) -> Anchor:
    """Retirement is as written as re-anchoring.

    A baseline that stops being graded leaves the ledger through this door,
    journal-signed, never by an editor. (camera_ops_digest arrived this way:
    a file no bench compared.)
    """
    if not reason.strip():
        raise LedgerError("retire refuses without a reason")
    anchors = load_anchors()
    old = anchors.get(name)
    if old is None:
        raise LedgerError(f"no anchor {name!r} to retire")
    del anchors[name]
    LEDGER_PATH.write_text(_render([anchors[n] for n in sorted(anchors)]))
    _journal_event("retire", name, old=old, new=old, reason=reason)
    return old


def check(name: str, digest: str) -> tuple[bool, bool, Anchor, str]:
    """Grades a flight against the anchor: digest is the gate, config drift is the warning."""
    anchor = expected(name)
    current = config_hash(Path(anchor.scenario), anchor.vehicle)
    return digest == anchor.digest, current == anchor.config_hash, anchor, current


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """The ledger's only interface: expected, key, current-key, check, learn, re-anchor, list."""
    ap = argparse.ArgumentParser(
        prog="digest_ledger", description="per-config digest ledger (see module docstring)"
    )
    verbs = ap.add_subparsers(dest="verb", required=True)
    for name, help_text in (
        ("expected", "print the anchor's digest (loud refusal when absent)"),
        ("key", "print the anchor's recorded config hash"),
    ):
        p = verbs.add_parser(name, help=help_text)
        p.add_argument("name")
    p = verbs.add_parser("current-key", help="compute the config hash of a live scenario")
    p.add_argument("--scenario", required=True, type=Path)
    p.add_argument("--vehicle", required=True)
    p = verbs.add_parser("check", help="grade a digest; warn on config drift")
    p.add_argument("name")
    p.add_argument("--digest", required=True)
    p = verbs.add_parser("learn", help="anchor a first flight (name must be new)")
    p.add_argument("name")
    p.add_argument("--scenario", required=True, type=Path)
    p.add_argument("--vehicle", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--note", default="")
    p = verbs.add_parser("retire", help="drop an anchor, with a reason, into the journal")
    p.add_argument("name")
    p.add_argument("--reason", required=True)
    p = verbs.add_parser("re-anchor", help="move an anchor, with a reason, into the journal")
    p.add_argument("name")
    p.add_argument("--digest", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--scenario", type=Path)
    p.add_argument("--vehicle")
    verbs.add_parser("list", help="one line per anchor")
    args = ap.parse_args(argv)

    if args.verb == "expected":
        print(expected(args.name).digest)
    elif args.verb == "key":
        print(expected(args.name).config_hash)
    elif args.verb == "current-key":
        print(config_hash(args.scenario, args.vehicle))
    elif args.verb == "check":
        ok_digest, ok_config, anchor, current = check(args.name, args.digest)
        print(f"{args.name}: digest {'MATCH' if ok_digest else 'MOVED'} (anchor {anchor.digest})")
        if not ok_config:
            print(
                f"{args.name}: WARNING config drifted since anchoring "
                f"({anchor.config_hash[:12]} -> {current[:12]}) - the scenario or wake "
                "list moved; if this flight is the new truth, `re-anchor` with a reason"
            )
        if not ok_digest:
            raise LedgerError(
                f"digest MOVED for {args.name!r}: anchored {anchor.digest}, flight {args.digest}",
                "physics re-founds loudly or not at all: re-anchor with a reason "
                "only after the change is legitimate",
            )
    elif args.verb == "retire":
        anchor = retire(args.name, args.reason)
        print(f"retired {args.name} (was {anchor.digest}, journaled)")
    elif args.verb == "learn":
        anchor = learn(args.name, args.scenario, args.vehicle, args.digest, args.note)
        print(
            f"anchored {args.name} at {anchor.digest} "
            f"(config {anchor.config_hash[:12]}, {anchor.anchored})"
        )
    elif args.verb == "re-anchor":
        anchor = re_anchor(args.name, args.digest, args.reason, args.scenario, args.vehicle)
        print(
            f"re-anchored {args.name} to {anchor.digest} "
            f"(config {anchor.config_hash[:12]}, journaled)"
        )
    elif args.verb == "list":
        for a in load_anchors().values():
            print(
                f"{a.name:28} {a.digest}  {a.scenario} {a.vehicle} "
                f"cfg {a.config_hash[:12]}  {a.anchored}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
