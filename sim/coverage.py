"""Coverage ledger loader and renderer.

`registry/coverage.toml` is authoritative; `docs/coverage.md` is this module's
output. bskforge's schema is imported only inside the union helpers.
"""

from __future__ import annotations

import argparse
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Union, get_args, get_origin

REPO = Path(__file__).resolve().parent.parent
COVERAGE = REPO / "registry" / "coverage.toml"
DOC = REPO / "docs" / "coverage.md"

BEGIN = "<!-- BEGIN GENERATED (registry/coverage.toml via sim/coverage.py) -->"
END = "<!-- END GENERATED -->"

# Allowed type statuses; the ledger header defines each.
STATUSES = frozenset({"landed", "barrier", "catalog-unlanded", "command-path", "refused"})
AREA_STATUSES = frozenset({"used", "unused-with-reason", "banned"})

# The first missing hop, from the vocabulary of docs/adding_a_sensor.md.
FIRST_HOPS = frozenset(
    {
        "",  # nothing missing: it flies
        "scenario-block",
        "registry-row",
        "container-xml",
        "provider",
        "consumer",
        "compare-mode",
        "command-path",
        "fsw-command",
        "check",
        "decision",
    }
)

# registry/coverage.toml keeps short owner codes; the generated page shows
# these labels.
OWNER_LABELS = {
    "digest": "the per-configuration digest round",
    "authority": "the control-authority round",
    "imaging": "the imaging round",
    "constellation": "the constellation round",
}

KINDS = frozenset({"sensor", "effector", "disturbance", "power"})

_TYPE_KEYS = frozenset(
    {
        "name",
        "kind",
        "status",
        "bskforge",
        "wire",
        "command_path",
        "first_hop",
        "scenarios",
        "owner",
        "why",
    }
)
_AREA_KEYS = frozenset({"name", "status", "why"})


@dataclass(frozen=True)
class TypeEntry:
    """One part type row in the ledger."""

    name: str
    kind: str  # "sensor" | "effector" | "disturbance" | "power"
    status: str
    bskforge: str
    wire: str = ""
    command_path: str = ""
    first_hop: str = ""
    scenarios: tuple[str, ...] = ()
    owner: str = ""
    why: str = ""

    @property
    def supported(self) -> bool:
        """Whether a reading of the bus can see this part today."""
        return self.status in {"landed", "barrier"}


@dataclass(frozen=True)
class AreaEntry:
    """One scenario-section row in the ledger."""

    name: str
    status: str
    why: str = ""


@dataclass(frozen=True)
class Coverage:
    """The whole ledger, with the queries the tests and the doc need."""

    types: tuple[TypeEntry, ...]
    areas: tuple[AreaEntry, ...]
    _by_name: dict[str, TypeEntry] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Index by type name without letting a mutable dict enter __eq__."""
        object.__setattr__(self, "_by_name", {t.name: t for t in self.types})

    def by_name(self, name: str) -> TypeEntry | None:
        """The entry for a type, or None: callers decide whether absent is a bug."""
        return self._by_name.get(name)

    @property
    def sensors(self) -> list[TypeEntry]:
        """Sensor rows, in ledger order."""
        return [t for t in self.types if t.kind == "sensor"]

    @property
    def effectors(self) -> list[TypeEntry]:
        """Actuator rows: the parts that push."""
        return [t for t in self.types if t.kind == "effector"]

    @property
    def disturbances(self) -> list[TypeEntry]:
        """Disturbance-model rows: they actuate too, but nobody commands them."""
        return [t for t in self.types if t.kind == "disturbance"]

    @property
    def power(self) -> list[TypeEntry]:
        """Electrical-family rows: they spend and store, command nothing."""
        return [t for t in self.types if t.kind == "power"]

    def names_by_status(self, status: str) -> set[str]:
        """Every type carrying a status."""
        return {t.name for t in self.types if t.status == status}

    def count(self, status: str) -> int:
        """How many types carry a status."""
        return sum(1 for t in self.types if t.status == status)

    def area_count(self, status: str) -> int:
        """How many scenario sections carry a status."""
        return sum(1 for a in self.areas if a.status == status)


def _clean(text: str) -> str:
    """Collapse to one line: the ledger wraps, the generated doc must not."""
    return " ".join(text.split())


def load_coverage(path: str | Path = COVERAGE) -> Coverage:
    """Read the ledger, refusing unknown keys and unclassified statuses.

    Strict here so a typo fails with a name rather than dropping a row in
    silence.
    """
    data: dict[str, Any] = tomllib.loads(Path(path).read_text(encoding="utf-8"))

    types: list[TypeEntry] = []
    for raw in data.get("type", []):
        unknown = set(raw) - _TYPE_KEYS
        if unknown:
            raise ValueError(
                f"coverage: type {raw.get('name')!r} has unknown key(s) {sorted(unknown)}"
            )
        entry = TypeEntry(
            name=str(raw["name"]),
            kind=str(raw["kind"]),
            status=str(raw["status"]),
            bskforge=str(raw.get("bskforge", "")),
            wire=str(raw.get("wire", "")),
            command_path=str(raw.get("command_path", "")),
            first_hop=str(raw.get("first_hop", "")),
            scenarios=tuple(str(s) for s in raw.get("scenarios", ())),
            owner=str(raw.get("owner", "")),
            why=str(raw.get("why", "")),
        )
        if entry.kind not in KINDS:
            raise ValueError(f"coverage: {entry.name}: kind must be one of {sorted(KINDS)}")
        if entry.status not in STATUSES:
            raise ValueError(
                f"coverage: {entry.name}: unknown status {entry.status!r} (use {sorted(STATUSES)})"
            )
        if entry.first_hop not in FIRST_HOPS:
            raise ValueError(f"coverage: {entry.name}: unknown first_hop {entry.first_hop!r}")
        types.append(entry)

    areas: list[AreaEntry] = []
    for raw in data.get("area", []):
        unknown = set(raw) - _AREA_KEYS
        if unknown:
            raise ValueError(
                f"coverage: area {raw.get('name')!r} has unknown key(s) {sorted(unknown)}"
            )
        area = AreaEntry(
            name=str(raw["name"]), status=str(raw["status"]), why=str(raw.get("why", ""))
        )
        if area.status not in AREA_STATUSES:
            raise ValueError(f"coverage: area {area.name}: unknown status {area.status!r}")
        areas.append(area)

    if not types or not areas:
        raise ValueError("coverage: the ledger is empty - that is not a classification")
    return Coverage(types=tuple(types), areas=tuple(areas))


# --- the upstream unions (what bskforge exposes) -----------------------------


def schema_sensor_types() -> set[str]:
    """Every first-class sensor type in bskforge's schema union."""
    from bskforge.schema.sensors import SensorConfig

    return _discriminator_names(SensorConfig)


def schema_effector_types() -> set[str]:
    """Every first-class effector type (actuators and disturbance models)."""
    from bskforge.schema.effectors import EffectorConfig

    return _discriminator_names(EffectorConfig)


def schema_hardware_blocks() -> set[str]:
    """Hardware declared INSIDE an effector block: [spacecraft.effectors.fuel_tank].

    Derived from the schema, not hand-kept: an optional field whose type is
    another effector-schema model is a block; lists of devices stay out.
    """
    from bskforge.schema import effectors as effector_schema
    from bskforge.schema.effectors import EffectorConfig

    blocks: set[str] = set()
    for variant in get_args(get_args(EffectorConfig)[0]):
        for name, member in variant.model_fields.items():
            if get_origin(member.annotation) is not Union:
                continue
            for arg in get_args(member.annotation):
                if getattr(arg, "__module__", "") == effector_schema.__name__ and hasattr(
                    arg, "model_fields"
                ):
                    blocks.add(name)
    return blocks


def schema_craft_hardware_blocks() -> set[str]:
    """Hardware declared at CRAFT level: ``[spacecraft.power]``.

    Not derived from field shape: a craft-level optional model is as likely a
    scenario knob as hardware. A section is hardware when a parts row mounts
    a wire on it, and the loader refuses rows naming types the schema lacks.
    """
    from bskforge.schema.spacecraft import SpacecraftSection

    from sim.parts import load_registry

    claims = {t for row in load_registry() for t in row.bskforge_types}
    return {name for name in claims if name in SpacecraftSection.model_fields}


def schema_disturbance_types() -> set[str]:
    """Every environmental disturbance model bskforge can build.

    A separate union upstream: disturbances have no command path, so they are
    kept apart from actuators.
    """
    from bskforge.schema.effectors import DisturbanceConfig

    return _discriminator_names(DisturbanceConfig)


def schema_area_names() -> set[str]:
    """Every scenario section bskforge's root schema accepts.

    Private attributes are excluded: loader bookkeeping, not capabilities.
    """
    from bskforge.schema.root import ScenarioConfig

    return {name for name in ScenarioConfig.model_fields if not name.startswith("_")}


def _discriminator_names(config: Any) -> set[str]:  # noqa: ANN401 - pydantic model class
    names: set[str] = set()
    for variant in get_args(get_args(config)[0]):
        default = variant.model_fields["type"].default
        if isinstance(default, str):
            names.add(default)
    return names


# --- rendering --------------------------------------------------------------


def owner_label(owner: str) -> str:
    """Who will close this gap, in words a reader can act on.

    A code with no label is an error, not a fallback.
    """
    if not owner:
        return ""
    try:
        return OWNER_LABELS[owner]
    except KeyError:
        raise KeyError(
            f"coverage: owner {owner!r} has no reader-facing label "
            "- add one to sim/coverage.py OWNER_LABELS"
        ) from None


def _cell(text: str) -> str:
    """Keep a table cell on one line and harmless."""
    return _clean(text).replace("|", "\\|") or "—"


def render_doc(text: str, cov: Coverage) -> str:
    """Replace the GENERATED region of ``docs/coverage.md`` with the ledger.

    Callers compare the result against the file they read, so an edit inside
    the region that does not come from this function fails the check.
    """
    if BEGIN not in text or END not in text:
        raise ValueError("coverage: the doc has no GENERATED region - restore the markers")

    total = len(cov.types)
    landed, barrier = cov.count("landed"), cov.count("barrier")
    areas_used = cov.area_count("used")
    lines = [
        BEGIN,
        "",
        f"**{landed + barrier} of {total} part types are supported on the bus** "
        f"({landed} landed, {barrier} as the barrier tick); "
        f"**{areas_used} of {len(cov.areas)} scenario sections are used**. "
        "Everything upstream builds; every gap below is ours. The counts are "
        "computed from `registry/coverage.toml`, and a hand-edit inside this "
        "region fails the coverage check.",
        "",
        "## Sensors",
        "",
        "| type | status | on the wire | first missing hop | owner |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += _type_rows(cov.sensors, wire_column=True)
    lines += [
        "",
        "## Effectors",
        "",
        "An effector's *telemetry* is knowledge and rides a row; its *actuation* is",
        'a command path and never earns a MsgId (docs/adding_a_sensor.md, "Start',
        'here: which kind of thing are you adding?").',
        "",
        "| type | status | command path | first missing hop | owner |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += _type_rows(cov.effectors, wire_column=False)
    lines += [
        "",
        "## Disturbance models",
        "",
        "Not commanded, not sensed: these change the world the plant lives in,",
        "which is exactly why they move every pinned trajectory.",
        "",
        "| type | status | how it enters the world | first missing hop | owner |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += _type_rows(cov.disturbances, wire_column=False)
    lines += [
        "",
        "## Power",
        "",
        "The electrical family spends and stores; the read-only law says it",
        "watches the mission and never steers it.",
        "",
        "| type | status | on the wire | first missing hop | owner |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += _type_rows(cov.power, wire_column=True)
    lines += [
        "",
        "## Scenario sections",
        "",
        "| section | status | why |",
        "| --- | --- | --- |",
    ]
    lines += [f"| `{a.name}` | {a.status} | {_cell(a.why)} |" for a in cov.areas]

    lines += ["", "## The reasons, in full", ""]
    for entry in (*cov.sensors, *cov.effectors, *cov.disturbances, *cov.power):
        owner = f" · owner: **{owner_label(entry.owner)}**" if entry.owner else ""
        lines.append(f"- **`{entry.name}`** — {entry.status}{owner}. {_clean(entry.why)}")
    lines += [
        "",
        "## What the statuses mean",
        "",
        "| status | meaning |",
        "| --- | --- |",
        "| `landed` | a landed row in `registry/parts.toml`, and the circuit flies |",
        "| `barrier` | crosses as the sim's own tick; deliberately never a row |",
        "| `catalog-unlanded` | bskforge builds it, we have no row and no wire yet |",
        "| `command-path` | it actuates, so it lands through `fcs`/`sc`, not a MsgId |",
        "| `refused` | a decision with a reason, not a gap |",
        "| `banned` (sections) | refused at load, by profile rather than by omission |",
        "",
        "## Reading this file",
        "",
        "- **Completeness is enforced.** A new sensor, effector or disturbance type",
        "  upstream, or a new scenario section, fails our build until it appears here.",
        "  The ledger is checked against bskforge's live schema unions, never a copy.",
        "- **`landed` is bidirectional.** A row that lands without a classification, and",
        "  a classification whose row has gone, both fail the offline checks.",
        "- **`banned` has teeth.** Every fleet here is read through bskforge's audited",
        "  profile (`sim/fleet_policy.py` asks for it), so a file that wires hardware in",
        "  by hand is refused at load, before validation; the policy tests prove the",
        "  refusal fires, that no unaudited door exists, and that our fleets pass.",
        "- **Every gap costs something specific.** Each unlanded part names its first",
        '  missing hop from a fixed vocabulary and carries a reason; "eventually" is',
        "  not a classification, and the offline checks say so.",
        "- **Upstream is not the constraint.** bskforge ships a builder for every one of",
        f'  the {total} types listed here, so not one gap above is "Basilisk cannot".',
        "  That is why this ledger lives beside the parts registry: the parts exist,",
        "  and what remains is what this project has decided not to wire yet.",
        END,
    ]

    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    return head + "\n".join(lines) + tail


def _type_rows(entries: list[TypeEntry], *, wire_column: bool) -> list[str]:
    rows = []
    for entry in entries:
        middle = entry.wire if wire_column else entry.command_path
        rows.append(
            f"| `{entry.name}` | {entry.status} | {_cell(middle)} | "
            f"{f'`{entry.first_hop}`' if entry.first_hop else '—'} | "
            f"{owner_label(entry.owner) or '—'} |"
        )
    return rows


# --- command line -----------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """`--check` says whether the page matches the ledger; `--write` refreshes it."""
    parser = argparse.ArgumentParser(
        description="render registry/coverage.toml into docs/coverage.md"
    )
    parser.add_argument("--write", action="store_true", help="regenerate the page")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report whether the page matches the ledger; exit 1 if it does not (the default)",
    )
    args = parser.parse_args(argv)

    cov = load_coverage()
    current = DOC.read_text(encoding="utf-8")
    rendered = render_doc(current, cov)
    if args.write:
        if rendered == current:
            print("coverage: docs/coverage.md already current")
            return 0
        DOC.write_text(rendered, encoding="utf-8")
        print("coverage: docs/coverage.md regenerated from registry/coverage.toml")
        return 0
    if rendered != current:
        print("coverage: docs/coverage.md is stale - run `uv run python -m sim.coverage --write`")
        return 1
    print(f"coverage: docs/coverage.md matches the ledger ({len(cov.types)} part types)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
