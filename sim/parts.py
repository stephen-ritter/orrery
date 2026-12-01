"""Parts registry loader: the sensor circuit as data.

Pure ``tomllib`` like ``sim/fleet.py`` - codegen, checks, and CI read the
registry without importing Basilisk. The registry is authoritative for the
WIRE MEANING of a part (topic, MsgId, container, consumer, exhibit); the
bskforge schema stays authoritative for the PHYSICS type, and
``registered_bskforge_types`` is the seam: a row may only name a type the
catalog actually has.

The registry drives generators in stages of adoption; until a surface
is generated, ``tests/test_parts.py`` pins that the row AGREES with the
hand-maintained source - a registry that lies fails CI like a wrong struct.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "registry" / "parts.toml"

# A fit mask is a uint32 on the wire and in the generated header: enough
# for a decade of parts here, and a registry that outgrows it fails the loader
# rather than silently aliasing two parts onto one bit.
FIT_BIT_CAPACITY = 32

# The manifest carries this many declared-id slots (BSK_LINK/FitManifest):
# each id-capable frame row takes one, in frame order, and an id mask is a
# uint32 over ids 1..32. Rows outgrowing the slots fail the loader, never
# the boot - the same law as the fit bits, one tier down.
FIT_ID_SLOT_CAPACITY = 4

# Hardware presence rides a uint64 over ``fit_type_list`` order:
# row-bit masks answer "which FRAMES does this bird claim", but a bundle
# row answers it for four instruments at once - a deleted magnetometer
# leaves the bundle bit set and every row verdict unchanged. Presence is
# therefore declared per HARDWARE TYPE, at the granularity the TOML (and
# the operator) actually speaks. Types outgrowing the mask fail the loader.
FIT_TYPE_CAPACITY = 64


@dataclass(frozen=True)
class Exhibit:
    """The acceptance promise a part arrives with (the coverage rule's two sides)."""

    kind: str  # "truth_pair" today; camera's truth-vs-image joins at CAM
    flight_packet: str
    truth_packet: str
    flight_pos: str
    truth_pos: str
    floor: float  # multiplier on sigma: under floor*sigma the wire is an oracle
    ceiling: str  # "3sqrt3" | "declared": over it the wires describe two worlds
    epoch: str  # "strict": raw pairs may not cross any epoch skew
    flight_vel: str = ""  # rate pair: empty when the part has no rate opinion
    truth_vel: str = ""
    # how the pair is compared: "vector3" = componentwise R/V-style vectors
    # bounded by (pos_sigma, vel_sigma); "rotation_mrp" = flight quaternion
    # (scalar-first) against truth MRP, one angle gap bounded by angle_sigma
    compare: str = "vector3"


@dataclass(frozen=True)
class Part:
    """One registry row: the part's physics type, wire identity, consumers."""

    name: str
    display: str
    kind: str  # "opinion" (one part, one frame) | "bundle" (legacy multi-part frame)
    landed: bool  # the circuit exists end to end; rows may register ahead of it
    bskforge_types: tuple[str, ...]
    plant_output: str
    zmq_topic: str
    eds_container: str
    container_bytes: int
    topic_offset: int
    topic_name: str
    mid_name: str
    evs_info: str
    evs_info_id: int
    evs_label: str
    consumer: str
    subscribers: tuple[str, ...] = ()
    declared: dict[str, str] = field(default_factory=dict)
    exhibit: Exhibit | None = None
    # payload apps this part brings onto a vehicle that mounts it; empty for
    # pure-row parts, whose frames ride the generic consumer. The startup
    # generator (codegen/emit_startup.py) turns these into wake-up lists.
    fsw_apps: tuple[str, ...] = ()
    # the mounts law: how many mount blocks of a named hardware type ONE
    # vehicle may carry (absent = single). A row may legislate only for the
    # types it names; rows naming one type must agree. The forge enforces
    # the law at world build - silently ignoring a duplicate mount was the
    # old silence, and silence is the one verdict this bench does not print.
    instances: dict[str, int] = field(default_factory=dict)
    # the instance id: the FIELD NAME in this row's container that says
    # WHICH device the frame carries (empty = the frame is one opinion with
    # no which). The boot handshake counts these per row, so a verdict can
    # name the instance that stalled, not just the part. The name resolves
    # against the EDS container at runtime: a typo streams no ids and the
    # handshake's own SILENT verdict names the claim that never arrived.
    instance_field: str = ""
    # declared behavior: this part owns a recorder outlet, or it is None.
    # The store generator iterates capabilities instead of naming parts,
    # so "which organs keep files" is a registry fact (behavior registry,
    # FACTORY rung 2: a piece's consequences are written once, elsewhere).
    store: "StoreCapability | None" = None
    # the stream law (FACTORY rung 4): the world->wire table lives in the
    # registry, not in the rig's control flow. A row that STREAMS its frame
    # names its slot in the publish order (1..N unique, no gaps - the order
    # is hashed into the digest ledger, so it is a wire contract, not a
    # detail; the file order already disagrees with it: gnss is row one,
    # the OBC's own view streams first), the FACT that says whether a plant
    # can feed it, and the rig PROVIDER that packs the container. The
    # firmware reads none of the three - the registry digest stays blind to
    # them on purpose, world wiring is not firmware semantics - but the
    # loader refuses half a wire, and the rig refuses at boot a row whose
    # fact or provider has no home: a frame that silently never streams is
    # the poisoning doctrine drawn at the wire layer.
    stream_slot: int = 0
    presence: str = ""
    provider: str = ""


@dataclass(frozen=True)
class StoreCapability:
    """A part's declared recorder outlet: what it writes, and where the world says so.

    ``payload`` is the identity the store ledger knows the recorder by;
    ``rate_block`` / ``rate_field`` name the scenario location where a
    mount's write rate is declared. A rate above zero means an outlet is
    writing bytes, and the store door requires a sized ``[[store]]`` row
    for that vehicle and payload - a writer with no recorder is refused,
    and a recorder no part declares is refused the other way.
    """

    payload: str
    rate_block: str
    rate_field: str


def _row_to_part(row: dict[str, Any]) -> Part:
    exhibit_raw = row.get("exhibit")
    exhibit = Exhibit(**exhibit_raw) if exhibit_raw else None
    types = row.get("bskforge_types")
    if types is None:
        types = (row["bskforge_type"],) if "bskforge_type" in row else ()
    return Part(
        name=row["name"],
        display=row["display"],
        kind=row.get("kind", "opinion"),
        landed=bool(row.get("landed", False)),
        bskforge_types=tuple(types),
        plant_output=row.get("plant_output", ""),
        zmq_topic=row["zmq_topic"],
        eds_container=row["eds_container"],
        container_bytes=int(row["container_bytes"]),
        topic_offset=int(row["topic_offset"]),
        topic_name=row["topic_name"],
        mid_name=row["mid_name"],
        evs_info=row.get("evs_info", ""),
        evs_info_id=int(row.get("evs_info_id", 0)),
        evs_label=row.get("evs_label", ""),
        consumer=row["consumer"],
        subscribers=tuple(row.get("subscribers", ())),
        declared=dict(row.get("declared", {})),
        exhibit=exhibit,
        fsw_apps=tuple(row.get("fsw_apps", ())),
        instances={str(t): int(n) for t, n in row.get("instances", {}).items()},
        instance_field=str(row.get("instance_field", "")),
        store=StoreCapability(**row["store"]) if "store" in row else None,
        stream_slot=int(row.get("stream_slot", 0)),
        presence=str(row.get("presence", "")),
        provider=str(row.get("provider", "")),
    )


def load_registry(path: str | Path = REGISTRY) -> list[Part]:
    """Every row, in file order, validated only for internal consistency.

    (Cross-checks against the real surfaces live in the test check.)
    """
    with Path(path).open("rb") as fh:
        doc = tomllib.load(fh)
    parts = [_row_to_part(row) for row in doc.get("part", [])]
    names = [p.name for p in parts]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate part names in {path}: {names}")
    offsets = [p.topic_offset for p in parts]
    if len(offsets) != len(set(offsets)):
        raise ValueError(f"duplicate topic_offset in {path}: {offsets}")
    mids = [p.mid_name for p in parts]
    if len(mids) != len(set(mids)):
        raise ValueError(f"duplicate mid_name in {path}: {mids}")
    topics = [p.zmq_topic for p in parts]
    if len(topics) != len(set(topics)):
        raise ValueError(f"duplicate zmq_topic in {path}: {topics}")
    payloads = [p.store.payload for p in parts if p.store is not None]
    dupe_payloads = sorted({x for x in payloads if payloads.count(x) > 1})
    if dupe_payloads:
        raise ValueError(
            f"{path}: one recorder payload claimed by two parts: {dupe_payloads} - "
            "the store ledger keys rows by payload, so two owners is two truths"
        )
    _validate_mounts_laws(parts, path)
    _validate_instance_fields(parts, path)
    _validate_stream_law(parts, path)
    return parts


def _validate_stream_law(parts: list[Part], path: str | Path) -> None:
    """A stream is a wire, so its slot is a contract: unique, dense, complete.

    The publish order is hashed into the digest ledger - the walk over these
    rows must reproduce the order the yard has flown, and a gap or a
    duplicate is a silent reshuffle of a published stream (rung 0's law for
    a new door: the order the ledger hashes is a wire contract, not file
    trivia). A streamed row without fact or provider, and a fact or
    provider on a row that streams nothing, are half a wire each - the
    frame that silently never streams starts exactly this way.
    """
    streamed = [p for p in parts if p.stream_slot]
    if any(p.stream_slot < 0 for p in streamed):
        raise ValueError(f"{path}: stream_slot counts from one; a negative slot names nothing")
    slots = [p.stream_slot for p in streamed]
    dupes = sorted({s for s in slots if slots.count(s) > 1})
    if dupes:
        raise ValueError(f"{path}: two frames claim one publish slot: {dupes}")
    if sorted(slots) != list(range(1, len(slots) + 1)):
        raise ValueError(f"{path}: stream slots skip a number: {sorted(slots)}")
    for p in streamed:
        missing = [n for n, v in (("presence", p.presence), ("provider", p.provider)) if not v]
        if missing:
            raise ValueError(
                f"{p.name}: a streamed row names no {' and no '.join(missing)} - "
                f"the fact says whether a plant can feed it, the provider packs it ({path})"
            )
    silent = sorted(p.name for p in parts if not p.stream_slot and (p.presence or p.provider))
    if silent:
        raise ValueError(
            f"{path}: presence/provider without a stream_slot is half a wire: {silent}"
        )


def _validate_instance_fields(parts: list[Part], path: str | Path) -> None:
    """An id is only countable on a frame that reaches firmware, in a slot that exists.

    Counting instances is the boot handshake's job, and the handshake only
    sees landed ``bsk_link`` rows: an id field on any other row is a promise
    no verdict can ever keep. And a fleet of id rows larger than the
    manifest's slots fails here, at the catalog, rather than at a boot where
    one row's ids would silently share another's mask.
    """
    for p in parts:
        if p.instance_field and not (p.landed and p.consumer == "bsk_link"):
            raise ValueError(
                f"{p.name}: instance_field counts ids on a frame firmware never carries ({path})"
            )
    cap = FIT_ID_SLOT_CAPACITY
    if len(id_rows(parts)) > cap:
        raise ValueError(f"{path}: id rows exceed the manifest's {cap} slots")
    types = fit_type_list(parts)
    if len(types) > FIT_TYPE_CAPACITY:
        raise ValueError(
            f"{path}: {len(types)} hardware types exceed the manifest's "
            f"{FIT_TYPE_CAPACITY}-bit presence mask"
        )


def _validate_mounts_laws(parts: list[Part], path: str | Path) -> None:
    """The mounts law grammar: legislate only for hardware you name, and never twice.

    A row fixes how many of a type one vehicle may carry only if the row
    carries that type's readings - a typo must not install a law for some
    other part's hardware. And where several rows name one type, they are
    several witnesses to one fact: a disagreement is refused like a row that
    lies about a topic, because the forge enforces whatever they agree on.
    """
    for p in parts:
        for t, limit in p.instances.items():
            if t not in p.bskforge_types:
                raise ValueError(
                    f"{p.name}: instances names {t}, which the row does not "
                    f"name as hardware ({path})"
                )
            if limit < 1:
                raise ValueError(
                    f"{p.name}: instances {t} = {limit}; a law of zero is a "
                    f"refusal to carry the part"
                )
    raised: dict[str, list[tuple[str, int]]] = {}
    for p in parts:
        for t, limit in p.instances.items():
            raised.setdefault(t, []).append((p.name, limit))
    for t, claims in raised.items():
        # agreement is about the LIMIT, not the author: two rows capping the
        # same hardware at four AGREE (the disagreement test predated multi-
        # row types and compared name-annotated strings, which makes two
        # agreeing rows a false refusal - first caught by sunaspect, which
        # caps the same css hardware the onboard frame already counts)
        if len({limit for _, limit in claims}) > 1:
            raise ValueError(
                f"{t}: rows disagree on its mounts law: "
                f"{', '.join(f'{name}={limit}' for name, limit in sorted(claims))} ({path})"
            )


def vehicle_mounted_types(doc: Mapping[str, Any], vehicle: str) -> set[str]:
    """Every bskforge type a vehicle's scenario sections mount.

    The ONE mount grammar, shared by whoever asks (the startup door scopes
    wake lists with it; the screens generator catalogs with it): sensors +
    effectors blocks by their `type`, plus the synthesized "camera" for
    every [[camera]] parented to the vehicle - the presence gate the
    registry rows already ride.
    """
    mounted: set[str] = set()
    for craft in doc.get("spacecraft", []):
        if str(craft.get("name")) != vehicle:
            continue
        for section in ("sensors", "effectors"):
            for device in craft.get(section, []):
                if "type" in device:
                    mounted.add(str(device["type"]))
    for camera in doc.get("camera", []):
        if str(camera.get("parent")) == vehicle:
            mounted.add("camera")
    return mounted


def registered_bskforge_types() -> set[str]:
    """Every physics type the registry claims.

    Checked against bskforge's schema union by the test gate (catalog
    before factory).
    """
    return {t for part in load_registry() for t in part.bskforge_types}


def mount_limits(parts: list[Part] | None = None) -> dict[str, int]:
    """How many mounts of each registered type ONE vehicle may carry.

    Every type a row names is under law: single unless a naming row raises
    the number. Types NO row names are absent - unlegislated physics the
    wire does not carry (the plant IMU, the command-path effectors) is not
    the registry's to count.
    """
    rows = load_registry() if parts is None else parts
    limits = {t: 1 for p in rows for t in p.bskforge_types}
    for p in rows:
        for t, limit in p.instances.items():
            limits[t] = limit
    return limits


def mount_law_violations(mounts: Iterable[str], parts: list[Part] | None = None) -> list[str]:
    """Sentences for every type mounted past its law, in first-breach order.

    ``mounts`` names every sensor/effector block the vehicle mounts, one
    entry per block. The forge speaks these with the vehicle's name in
    front; the arithmetic lives here, bare of Basilisk, so the law is
    unit-testable on a list like every other verdict.
    """
    limits = mount_limits(parts)
    counts: dict[str, int] = {}
    for t in mounts:
        counts[t] = counts.get(t, 0) + 1
    return [
        f"{count} {t} mounts; the registry law is {limits[t]} per vehicle"
        for t, count in counts.items()
        if t in limits and count > limits[t]
    ]


# --- the fit vocabulary        -------------------------------------------
#
# The boot handshake needs one agreed way to say WHICH parts a vehicle has,
# small enough to cross the airgap in eight bytes and stable enough that a
# flight binary and a running world can compare it without a human in the
# middle. That way is a bitmask over ``frame_rows`` order plus a digest of the
# rows' SEMANTICS: the binary bakes both in (codegen), the world recomputes
# both at runtime, and a disagreement means one of them is stale - the class of
# lie no size check can catch (a stale binary has a perfectly self-consistent
# size).


def frame_rows(parts: list[Part]) -> list[Part]:
    """The rows that exist in firmware: landed, consumed by ``bsk_link``.

    Registry order, unsorted: the bit index of a part IS its index here, the
    generated C table is rendered in the same order, and the test check pins
    that both sides agree - so the same number means the same part in Python,
    in the header, and in the operator's event log.
    """
    return [p for p in parts if p.landed and p.consumer == "bsk_link"]


def id_rows(parts: list[Part]) -> list[Part]:
    """The frame rows whose payloads carry an instance id, in slot order.

    Slot k of the manifest's declared-id region belongs to the k-th row
    here - the same order the generated frame table renders, so one number
    means the same row in the manifest, the C table, and the verdict.
    """
    return [p for p in frame_rows(parts) if p.instance_field]


def fit_type_list(parts: list[Part] | None = None) -> list[str]:
    """The hardware types a presence mask can speak, in mask-bit order.

    The union of every registry row's ``bskforge_types`` - the catalog's
    own vocabulary, sorted so the order is a fact about the names, not an
    accident of file order. A type no row names (the plant IMU whose
    reading rides the barrier frame, command-path thrusters) has no bit:
    the wire does not carry it, so presence is not the registry's to
    count - the same scoping law the mounts table keeps. Sorted order means
    inserting a name shifts the bits of every type that sorts after it, and
    that shift is why the digest covers the list: a stale binary decodes
    the mask wrong, and the digest says so at boot instead of mislabelling
    presence in silence.
    """
    rows = load_registry() if parts is None else parts
    return sorted({t for row in rows for t in row.bskforge_types})


def hk_fit_entry(type_name: str) -> str:
    """The OBC HK entry naming one hardware type's fitted state.

    The name rule lives here, once: ``Fitted`` + the type re-cased at its
    underscore boundaries with internal capitals kept (``fuel_tank`` ->
    FittedFuelTank, ``gpsReceiver`` -> FittedGpsReceiver). ``obc.xml`` is hand-authored in
    ``fit_type_list`` order like every other hand-written surface, and the
    test gate pins this derivation against the EDS entry list - a type
    landing without its HK row fails there, not on a screen six months on.
    """
    return "Fitted" + "".join(word[:1].upper() + word[1:] for word in type_name.split("_"))


def declared_types_mask(
    bskforge_types: Iterable[str],
    rows: list[Part] | None = None,
) -> int:
    """What hardware a vehicle DECLARES, as a mask over ``fit_type_list``.

    A declared type gets its bit; a type outside the catalog gets nothing
    (physics the wire does not name has no presence row - and no row to
    lie about). This is the world's honest statement of its own hardware,
    one tier below the manifest's row-claims: the row mask answers "which
    frames do I claim" and cannot see one instrument vanish inside a
    bundle, the type mask answers "what is on this bird", which is what
    the operator's screen was promised.
    """
    order = fit_type_list(rows)
    declared = set(bskforge_types)
    return sum(1 << bit for bit, name in enumerate(order) if name in declared)


def fit_bit(name: str) -> int:
    """The single bit a part occupies in a fit mask (``frame_rows`` order)."""
    names = [row.name for row in frame_rows(load_registry())]
    if len(names) > FIT_BIT_CAPACITY:
        raise ValueError(f"{len(names)} frame rows exceed the {FIT_BIT_CAPACITY}-bit fit mask")
    if name not in names:
        raise ValueError(f"{name}: no fit bit (a row must be landed with consumer=bsk_link)")
    return 1 << names.index(name)


def fit_mask(names: Iterable[str]) -> int:
    """A fit mask from part names - the eight bytes a vehicle's fit becomes."""
    mask = 0
    for name in names:
        mask |= fit_bit(name)
    return mask


def declared_mask(
    bskforge_types: Iterable[str],
    override: dict[str, bool] | None = None,
    rows: list[Part] | None = None,
    claims: Iterable[str] = (),
) -> int:
    """What a vehicle's manifest CLAIMS, as a fit mask.

    A row is claimed when the scenario declares ANY of the bskforge types that
    row covers (the onboard bundle row covers four instruments, so one CSS is
    enough to claim the frame). ``claims`` names rows a scenario declares
    DIRECTLY - infrastructure rows carry no bskforge type, and a referencing
    vehicle's bus really streams them; contact is the first such claim, and
    claiming nothing while streaming something would be its own lie.
    ``override`` injects a deliberate lie for acceptance - claim a part that is
    not there, hide one that is - and the driver prints every override, because
    no run may whisper one.

    Kept free of Basilisk and of ``self`` so the acceptance logic is unit-testable
    without a plant: the handshake's whole job is to catch two sources of truth
    disagreeing, so its own arithmetic must be checkable on a bare list.
    """
    declared_types = set(bskforge_types)
    direct_claims = set(claims)
    mask = 0
    for row in frame_rows(load_registry()) if rows is None else rows:
        claimed = bool(declared_types & set(row.bskforge_types)) or row.name in direct_claims
        if override and row.name in override:
            claimed = override[row.name]
        if claimed:
            mask |= fit_bit(row.name)
    return mask


def declared_id_masks(
    claims: Mapping[str, Iterable[int]],
    inject: Mapping[str, Iterable[int]] | None = None,
    rows: list[Part] | None = None,
) -> list[int]:
    """One uint32 per id row: the instance ids this vehicle CLAIMS to carry.

    ``claims`` maps a bskforge type to the ids its mounts carry; a row
    claims the union over the hardware it names. ``inject`` is the
    acceptance lie - ids this manifest claims that no device carries - and
    the driver prints every injection, because no run may whisper one. An
    id outside the 1..32 mask is refused by name: a claim that cannot be
    counted is a claim no verdict could judge.
    """
    table = frame_rows(load_registry()) if rows is None else rows
    ids = [r for r in table if r.instance_field]
    if inject:
        unknown = sorted(set(inject) - {r.name for r in ids})
        if unknown:
            raise ValueError(f"no id row(s): {unknown} (id rows: {sorted(r.name for r in ids)})")
    masks: list[int] = []
    for row in ids:
        claimed: set[int] = set()
        for t in row.bskforge_types:
            claimed.update(claims.get(t, ()))
        if inject and row.name in inject:
            claimed.update(inject[row.name])
        for value in sorted(claimed):
            if not 1 <= value <= 32:
                raise ValueError(f"{row.name}: instance id {value} does not fit the 1..32 mask")
        masks.append(sum(1 << (value - 1) for value in claimed))
    return masks


def registry_digest(parts: list[Part]) -> str:
    """8 hex chars over the rows' SEMANTICS - what a firmware is built from.

    Deliberately blind to ``display`` text, comments and ordering-only edits of
    unrelated fields: a reworded comment must never demand a mission rebuild,
    while a new topic, container, size or EVS id must. The generator bakes this
    into ``orrery_frames.h`` and the sim recomputes it, so a binary older than
    the catalog says so at boot instead of mis-decoding the new frame.
    """
    payload = "\n".join(
        (
            *(
                "|".join(
                    (
                        row.name,
                        row.zmq_topic,
                        row.eds_container,
                        str(row.container_bytes),
                        str(row.topic_offset),
                        row.mid_name,
                        str(row.evs_info_id),
                    )
                )
                for row in frame_rows(parts)
            ),
            # The presence vocabulary: the type mask's bit order is a
            # wire contract exactly like the frame rows' order, so a type
            # landing (or a rename shifting the sort) must demand a rebuild
            # like any container change - a stale binary would otherwise
            # decode presence with yesterday's mask and say so with a lie.
            "types|" + ",".join(fit_type_list(parts)),
        )
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:8]
