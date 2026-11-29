"""Ground-side CFDP PUT: hand the craft a file over the air it already has.

The ATS arc needs a way to get a composed table image into the craft's /cf. Until
today the bench wrote it there directly - ``/cf`` is a bind mount of this tree, so
"uploading" a table meant ``write_bytes`` on a host path. That is not an upload,
and the moment the craft is a container on another box it is a lie. CFDP is the
mission's existing file path, proven in the other direction by the downlink gate
(``scripts/check_cam_downlink.sh``: the ground names a file from the manifest and
receives it byte-identical), and the vendor engine behind ``CFDP_INT`` answers
``POST /cfdp/put``. This module is the upload half of that pipe, with the words the
yard measured for it.

THE LAWS, each one measured on this yard on 2026-11-28 and not read off CCSDS 727.0:

1. **The destination is the sender's to name.** CF builds the move target from the
   metadata PDU's destination file name and stores what it is told: a PUT aimed at
   ``/ram/x.txt`` came back ``CF 84: successfully retained file as /ram/x.txt``, and
   one aimed at a directory that does not exist was accepted just the same (and
   then died at the move). CF enforces nothing, so the rule "files land under /cf,
   one directory deep" is a rule the GROUND writes, and this module is where it is
   written. The mission chose flat because that is where its tables and images
   already live; nesting is a shape this yard has never flown successfully.
2. **A file name is 19 characters.** ``OS_MAX_FILE_NAME`` is 20, the last byte is
   the NUL, and OSAL checks it *at the move*, after receiving and checksumming the
   whole file: a 21-character name produced ``CF 83: cannot move file to ...,
   error=-104`` (``OS_FS_ERR_NAME_TOO_LONG``) and the engine reported the
   combination that gives this law away - ``delivery_code: DATA_COMPLETE`` next to
   ``file_status: FILESTORE_REJECTION``. The bytes arrived; the craft refused to
   keep them. A genuinely missing file is ``-1``, so ``-104`` is not "not found".
   The same ceiling gates the DOWNLINK: a craft file with a 21-character name
   cannot be read out either. Both numbers come from the mission's own EDS config
   (``CORE_API_MAX_FILE_LEN``/``CORE_API_MAX_PATH_LEN``, which CF then adopts as
   ``CF_FILENAME_MAX_NAME``), so the ground refuses with the numbers the craft was
   built with rather than with a guess.
3. **One transaction in flight per craft.** CF holds an RX transaction slot until
   its 30 s inactivity timer recycles it: a bench that fires two puts and reads the
   answer afterwards is told ``CF 60: dropping packet from 23 transaction number
   0x7 due max RX transactions reached``. So :func:`put` waits unless you explicitly
   tell it not to.
4. **Completion is a combination, never one field.** An abandoned transfer reports
   ``condition_code: NO_ERROR`` (measured: ``Abandoned ... progress: 91136`` with
   ``NO_ERROR``), and a file that landed but could not be stored reports
   ``NO_ERROR``-free but ``DATA_COMPLETE``. A PUT is good when the indication is
   ``Transaction-Finished`` and all three of ``condition_code == NO_ERROR``,
   ``file_status == FILESTORE_SUCCESS``, ``delivery_code == DATA_COMPLETE`` hold.
5. **The engine reads its source from a bucket, not from your disk - and it asks for
   it by bare name.** The bytes are staged in the station's ``config`` bucket under
   ``cfdp/<name>`` (the CFDP plugin's own ``handshake.txt`` names that shape), but the
   ``source_file_name`` that fetches them is ``<name>``: the engine already resolves it
   inside its staging directory. The prefixed key is the DANGEROUS failure rather than
   the safe one - measured, a PUT naming ``cfdp/x.bin`` crossed the air empty and
   finished ``NO_ERROR / FILESTORE_SUCCESS / DATA_COMPLETE`` and the craft retained a
   zero-byte file. The gateway will not take the bytes from HTTP - its bucket proxy
   answers an unsigned ``PUT`` with ``AccessDenied: AWS authentication requires a valid
   Date`` and its JSON-RPC carries JSON strings, which cannot carry a binary table
   image - so staging goes through the bucket's own container, the same way the
   downlink gate already reaches it.
6. **The station's HTTP is not uniform, in three ways.** The JSON-RPC gateway takes
   the scope in a header; the CFDP microservice demands it in the QUERY STRING and
   answers ``401 Scope is required`` to the header alone. Its reply bodies are not all
   JSON: ``/cfdp/subscribe`` answers a bare stream id (``1795900881364-0``) and
   ``POST /cfdp/put`` a bare transaction id (``23__33``), while the indication and
   transaction pages are JSON - a client that parses everything decodes the id as a
   number and dies on the remainder. And an unknown QUERY PARAMETER is not refused:
   ``/cfdp/indications?cursor=<id>`` answers 200 with the stream from its beginning,
   because the parameter is named ``continuation`` and the misspelling is ignored. A
   page read that way is not an error, it is somebody else's history.
7. **The bearer adapts to the bird, or the transfer dies quietly.** The craft's
   ceiling is ``CF_MAX_PDU_SIZE`` (512, ``orrery_defs/eds/config.xml``); the engine's
   default 1024-byte segment encodes a 1039-byte PDU and the mission bridge answers
   ``bad segment length 1039 (want 5..1028): link reset``. The station MIB therefore
   chunks to 480 - the craft's own ``outgoing_file_chunk_size`` - and a refusal here
   is a station misconfiguration, not a file problem.

The completion law has a second half that lives in firmware and belongs to the
bearer, not to the ground: the craft polls its CFDP input pipe at most
``rx_max_messages_per_wakeup`` (5) messages per pass and ``CF_AppMain`` sleeps in
``CF_RCVMSG_TIMEOUT`` (100 ms) between passes, so it eats ~50 PDUs/s out of a
16-deep queue while a file upload arrives at wire speed. The bus dropped the
excess and its only testimony was ``CFE_SB 25: Pipe Overflow ... sender CF_TCP`` -
a named sender and no named loser - and CF then waited 30 s for segments that had
been thrown away. ``cf_tcp`` now paces itself to that rate. Nothing here can see
the pacing happen except through the absence of a finished transaction, which is
exactly what :func:`wait_for` refuses to wait forever on, so the upload gate greps
for both halves: an SB overflow that never appears and a pacing line that does.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from codegen.eds_model import Constants
from sim.cosmos_api import BASE, SCOPE, login, rpc

#: The craft's CFDP entity id, as the mission MIB names it (``station-cfdp``).
ENTITY = int(os.environ.get("ORRERY_CF_ENTITY", "25"))
#: The station's CFDP interface: the engine that dials the craft's ``cf_tcp``.
INTERFACE = "CFDP_INT"
#: Where a PUT's source bytes wait, and how the yard reaches them. The root is
#: the engine's ``root_path`` (loaded as /DEFAULT/targets_modified/CFDP/tmp by
#: scripts/cosmos_stack.sh): the ONE prefix Script Runner's bucket user may
#: PutObject into, so a pilot staged from a script and a bench staged from here
#: wait at the same door. Old law (/cfdp, pre 2026-11-28) was unwritable there.
BUCKET = os.environ.get("ORRERY_BUCKET_CONTAINER", "cosmos-openc3-buckets-1")
BUCKET_DIR = os.environ.get("ORRERY_BUCKET_DIR", "/data/config/DEFAULT/targets_modified/CFDP/tmp")
RUNTIME = os.environ.get("ORRERY_RUNTIME", "docker")
#: The engine-relative prefix a PUT source key starts with.
STAGE_PREFIX = "DEFAULT/targets_modified/CFDP/tmp"
#: Volumes a ground PUT may aim at. Measured: the craft stores wherever OSAL mounts
#: a file system (/ram accepted a file happily), so this list IS the policy.
SANCTIONED_VOLUMES = ("/cf",)

CONFIG_XML = (
    Path(__file__).resolve().parent.parent / "cfs_mission/mission/orrery_defs/eds/config.xml"
)


class CfPutError(Exception):
    """A PUT the ground refuses to send. Nothing left the station."""


class CraftRefused(Exception):
    """The craft took the bytes and said no, or never finished saying anything."""


@dataclass(frozen=True)
class NameLaws:
    """The two length ceilings the craft was built with."""

    max_file_len: int
    max_path_len: int

    @property
    def max_file_name(self) -> int:
        """Longest file name the craft can keep (the last byte is the NUL)."""
        return self.max_file_len - 1

    @property
    def max_path(self) -> int:
        """Longest virtual path the craft can keep."""
        return self.max_path_len - 1


def name_laws(config: Path = CONFIG_XML) -> NameLaws:
    """The mission's own length ceilings, read from its EDS config.

    The same ``<Define>``s CF is compiled from (``CF/FILENAME_MAX_NAME`` resolves
    to ``CFE_MISSION/CORE_API_MAX_FILE_LEN``), so a refusal here is the craft's
    refusal, quoted back before the air is used.
    """
    constants = Constants()
    constants.load_mission_file(config)
    return NameLaws(
        max_file_len=int(constants.value_text("CFE_MISSION/CORE_API_MAX_FILE_LEN")),
        max_path_len=int(constants.value_text("CFE_MISSION/CORE_API_MAX_PATH_LEN")),
    )


def check_destination(dest: str, laws: NameLaws | None = None) -> str:
    """Return ``dest`` if the craft could keep a file there; refuse with the law.

    Every refusal here is a measured craft failure moved upstream of the wire:
    a long name is ``error=-104`` and a discarded complete file, and a volume the
    mission does not sanction is a file the craft will happily store somewhere the
    mission then has to explain.
    """
    laws = laws or name_laws()
    if not dest.startswith("/"):
        raise CfPutError(f"{dest!r}: a destination must be absolute (CF joins dest_dir + name)")
    parts = [part for part in dest.split("/") if part]
    volume = "/" + parts[0] if parts else "/"
    if volume not in SANCTIONED_VOLUMES:
        raise CfPutError(
            f"{dest!r}: volume {volume} is not one of {SANCTIONED_VOLUMES} - the craft WILL "
            "store anywhere OSAL mounts, so the ground is the only one who can say no"
        )
    basename = parts[-1] if parts else ""
    if dest.endswith("/") or len(parts) < 2 or not basename:
        raise CfPutError(f"{dest!r}: names a directory, and CF moves to a file")
    if len(parts) > 2:
        raise CfPutError(
            f"{dest!r}: mission files live flat in {volume}/ - a nested destination is one the "
            "mission has never flown, and the one flight that tried it (a directory that did "
            "not exist) was accepted at metadata time and then simply died"
        )
    if len(dest) > laws.max_path:
        # OS_TranslatePath checks the whole path before the last component, so the
        # ground refuses in the same order the craft refuses, or the two messages
        # would disagree about which law a name like /cf/yyy...y breaks.
        raise CfPutError(
            f"{dest!r} is {len(dest)} characters; the craft keeps {laws.max_path} "
            f"(OS_MAX_PATH_LEN {laws.max_path_len}): OS_FS_ERR_PATH_TOO_LONG"
        )
    if len(basename) > laws.max_file_name:
        raise CfPutError(
            f"{basename!r} is {len(basename)} characters; the craft keeps "
            f"{laws.max_file_name} (OS_MAX_FILE_NAME {laws.max_file_len}). A longer name "
            "arrives complete and is then thrown away: 'cannot move file ..., error=-104'"
        )
    return dest


def check_stage_key(name: str) -> str:
    """Refuse a stage name that cannot be a bucket key (law 5: the key IS the source)."""
    if "/" in name or name in ("", ".", ".."):
        raise CfPutError(f"{name!r} is not a single bucket key name under {STAGE_PREFIX}/")
    return name


# --------------------------------------------------------------------------- #
# the station's side: REST in the query string, JSON-RPC in a header          #
# --------------------------------------------------------------------------- #


def _cfdp_reply(raw: bytes) -> object:
    """Decode one CFDP microservice body.

    Not every endpoint speaks JSON. ``/cfdp/subscribe`` answers a bare Redis stream
    id (``1795900881364-0``, which json.loads reads as the number 1795900881364 and
    then chokes on "-0": "Extra data: line 1 column 14") and ``POST /cfdp/put``
    answers the bare transaction id (``23__33``, which is not JSON at all), while
    the indication and transaction pages are JSON. So JSON is tried and text is the
    fallback, measured at both endpoints.
    """
    text = raw.decode().strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _cfdp_get(token: str, path: str, **params: object) -> object:
    """One CFDP microservice GET. The scope goes in the QUERY (law 6)."""
    query = urllib.parse.urlencode({"scope": SCOPE, **params})
    req = urllib.request.Request(
        f"{BASE}{path}?{query}", method="GET", headers={"Authorization": token}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return _cfdp_reply(resp.read())


def _cfdp_post(token: str, path: str, body: dict[str, object]) -> object:
    """One CFDP microservice POST, scope in the query again."""
    query = urllib.parse.urlencode({"scope": SCOPE})
    req = urllib.request.Request(
        f"{BASE}{path}?{query}",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return _cfdp_reply(resp.read())


def interface_state(token: str) -> str:
    """``CFDP_INT``'s state as the station last saw it.

    ``get_all_interface_info`` is the call this gateway answers - one row per
    interface, name then state. The more natural-sounding ``get_interface_status``
    answers HTTP 500 (measured the first time this module tried to dial), so the
    rows are read rather than a per-interface endpoint that is not there.
    """
    info = rpc(token, "get_all_interface_info")
    rows = info if isinstance(info, list) else []
    for row in rows:
        if isinstance(row, list) and row and row[0] == INTERFACE:
            return str(row[1]) if len(row) > 1 else "UNKNOWN"
    return "UNKNOWN"


def dial(token: str, timeout: float = 60.0) -> str:
    """Make sure the engine's socket to the craft is open; return its state.

    A retry is not always a redial: the interface can sit in ATTEMPTING on a dead
    socket, and asking to connect again then does nothing. Measured on the second
    spike flight - the disconnect first, then dial, then watch the craft say
    ``cfdp engine connected (total N)``. That sentence is the craft's own, so a
    caller who needs certainty reads the craft's console; this returns the
    station's belief, which is the same thing until it isn't.
    """
    state = interface_state(token)
    if state == "CONNECTED":
        return state
    try:
        rpc(token, "disconnect_interface", INTERFACE)
    except Exception:  # nothing to disconnect is not an error worth carrying onward
        pass
    rpc(token, "connect_interface", INTERFACE)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = interface_state(token)
        if state == "CONNECTED":
            return state
        time.sleep(1.0)
    return state


def stage(name: str, data: bytes) -> str:
    """Put bytes where the engine can read them and return the PUT's source key.

    The engine reads its source from a bucket (law 5), and the only door the yard
    has into that bucket for BINARY bytes is the bucket's own container: the
    gateway's bucket proxy wants a signed S3 request, and its JSON-RPC would carry
    the image as a JSON string. ``scripts/check_cam_downlink.sh`` reaches the same
    container the same way for the other half of this pipe.
    """
    check_stage_key(name)
    probe = subprocess.run(
        [RUNTIME, "exec", BUCKET, "mkdir", "-p", BUCKET_DIR],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        raise CfPutError(
            f"the station's bucket container {BUCKET!r} is not reachable via {RUNTIME!r}: "
            f"{probe.stderr.strip()[:160] or 'no output'} - is the COSMOS stack up?"
        )
    write = subprocess.run(
        [RUNTIME, "exec", "-i", BUCKET, "sh", "-c", f"cat > {BUCKET_DIR}/{name}"],
        input=data,
        capture_output=True,
        check=False,
    )
    if write.returncode != 0:
        raise CfPutError(f"staging {name!r} in the config bucket failed (rc={write.returncode})")
    return f"{STAGE_PREFIX}/{name}"


def unstage(name: str) -> None:
    """Take the staged bytes back out of the bucket. Best effort, and says so."""
    subprocess.run(
        [RUNTIME, "exec", BUCKET, "sh", "-c", f"rm -f {BUCKET_DIR}/{name}"],
        capture_output=True,
        check=False,
    )


def cursor(token: str) -> str:
    """The current CFDP indication cursor: everything after this belongs to this PUT.

    The reply is a bare stream id (``1795900881364-0``), and it is the value the
    indications page wants in ``continuation``, not in a ``cursor`` parameter.
    """
    return str(_cfdp_get(token, "/cfdp/subscribe"))


def page_records(reply: object) -> list[dict[str, object]]:
    """The records on one CFDP page: the indications page calls them `indications`."""
    if isinstance(reply, list):
        return [item for item in reply if isinstance(item, dict)]
    if isinstance(reply, dict):
        for key in ("indications", "transactions", "result"):
            raw = reply.get(key)
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict)]
    return []


def page_continuation(reply: object, fallback: str) -> str:
    """Where the next page begins, as the engine named it on this one."""
    if isinstance(reply, dict):
        value = reply.get("continuation")
        if isinstance(value, str) and value:
            return value
    return fallback


def poll_indications(token: str, since: str) -> tuple[list[dict[str, object]], str]:
    """Everything newer than ``since``, plus the cursor to ask from next time.

    One page per call, and the cursor advances even when the page is empty - which
    is what most pages of a wait loop are. The parameter is ``continuation`` and
    there is no error for getting it wrong: measured, ``cursor=<id>`` is answered
    HTTP 200 with the stream from its very beginning, because an unknown parameter
    is simply ignored. A wait loop that misspells its cursor does not fail, it reads
    yesterday's indications and reports the last transaction's verdict for this one.
    """
    reply = _cfdp_get(token, "/cfdp/indications", continuation=since, limit=1000)
    return page_records(reply), page_continuation(reply, since)


def indications(token: str, since: str, limit: int = 50) -> list[dict[str, object]]:
    """Indications posted after ``since``, oldest first, over as many pages as exist."""
    page = since
    found: list[dict[str, object]] = []
    for _ in range(limit):
        records, nxt = poll_indications(token, page)
        if not records:
            break
        found.extend(records)
        if nxt == page:
            break  # the engine repeated its cursor: there is nothing newer to ask for
        page = nxt
    return found


def transaction_ledger(token: str) -> list[dict[str, object]]:
    """The engine's transaction records: one per PUT it has attempted.

    The page is a bare JSON list, and finished transactions are only on it when
    ``active=false`` is asked for - which is the whole point, since the row that
    settles a PUT describes a transaction that has already finished.
    """
    return page_records(_cfdp_get(token, "/cfdp/transactions", active="false"))


def transaction_row(token: str, txn: str) -> dict[str, object] | None:
    """The engine's own record of one transaction, while it still holds it."""
    for row in transaction_ledger(token):
        if txn in (row.get("id"), row.get("transaction_id")):
            return row
    return None


def is_good(finished: dict[str, object]) -> bool:
    """Law 4: the combination, or it is not a completed upload."""
    return (
        finished.get("condition_code") == "NO_ERROR"
        and finished.get("file_status") == "FILESTORE_SUCCESS"
        and finished.get("delivery_code") == "DATA_COMPLETE"
    )


def shipped(row: dict[str, object] | None, size: int) -> bool:
    """Law 4's fourth field: the engine's byte count must equal what it was handed.

    The three-field combination is necessary and not sufficient. Measured
    2026-11-28 with a source name the engine could not open: the transaction
    finished ``NO_ERROR / FILESTORE_SUCCESS / DATA_COMPLETE`` with ``progress: 0``
    and the craft retained a ZERO-BYTE file. A file pipe that reports an empty
    transfer as a success is a pipe that needs a byte count, not an opinion.
    """
    return row is not None and row.get("progress") == size


def wait_for(
    token: str,
    txn: str,
    since: str,
    timeout: float = 120.0,
    expect_bytes: int | None = None,
) -> dict[str, object]:
    """Wait for the engine's ``Transaction-Finished`` for ``txn``; raise if it is not good.

    The finish indication arrives about a second after the engine's last
    file-data PDU on a healthy craft; 30 s is CF's inactivity timer, and a verdict
    that takes that long is a craft that starved, so the default is well past
    healthy and well past the failure worth reporting.

    ``expect_bytes`` adds the ledger check (see :func:`shipped`): the verdict's own
    fields cannot tell a full file from an empty one that was never read.
    """
    deadline = time.monotonic() + timeout
    page = since
    seen: list[dict[str, object]] = []
    finished: dict[str, object] | None = None
    other: list[str] = []
    while time.monotonic() < deadline and finished is None:
        records, page = poll_indications(token, page)
        for update in records:
            seen.append(update)
            if update.get("indication_type") != "Transaction-Finished":
                continue
            if update.get("transaction_id") == txn:
                finished = update
            else:
                other.append(str(update.get("transaction_id")))
        if finished is None:
            time.sleep(0.25)
    if finished is None:
        raise CraftRefused(
            f"transaction {txn}: no Transaction-Finished within {timeout:.0f} s "
            f"(other transactions finished: {other or 'none'}; indications seen: "
            + json.dumps([u.get("indication_type") for u in seen])
            + ")"
        )
    if not is_good(finished):
        raise CraftRefused(
            f"transaction {txn} finished as condition={finished.get('condition_code')} "
            f"file={finished.get('file_status')} delivery={finished.get('delivery_code')}"
        )
    if expect_bytes is not None:
        row = transaction_row(token, txn)
        if not shipped(row, expect_bytes):
            raise CraftRefused(
                f"transaction {txn} moved {row.get('progress') if row else 'no'} bytes of "
                f"{expect_bytes}: the verdict is clean and the file is not the file. A source "
                f"the engine cannot open ships empty and reports DATA_COMPLETE - ledger row "
                + json.dumps(row, sort_keys=True)
            )
    return finished


def put(
    local: Path,
    dest: str,
    token: str | None = None,
    *,
    stage_name: str | None = None,
    wait: bool = True,
    timeout: float = 120.0,
    keep_staged: bool = False,
) -> dict[str, object]:
    """Upload ``local`` to the craft's ``dest`` and return the craft's verdict.

    The order is the law's: check the destination before the bytes go anywhere
    (the ground composer is the upload verifier), stage them where the engine can
    read them, dial, send, then wait for the combination - never for one field.
    """
    laws = name_laws()
    check_destination(dest, laws)
    data = local.read_bytes()
    if len(data) == 0:
        raise CfPutError(f"{local}: a zero-length file is not a table image")
    token = token or login()
    name = check_stage_key(stage_name or local.name)
    # Staged under cfdp/<name> in the config bucket, and asked for by NAME: the engine
    # resolves source_file_name against its own staging directory, so the bucket key with
    # the prefix on it is a source it cannot open - and it then ships an empty file,
    # byte-for-byte nothing, and calls it DATA_COMPLETE (measured 2026-11-28, progress 0).
    stage(name, data)
    try:
        if dial(token) != "CONNECTED":
            raise CraftRefused(f"{INTERFACE} is not CONNECTED: the craft's cf_tcp is not answering")
        before = cursor(token)
        txn = str(
            _cfdp_post(
                token,
                "/cfdp/put",
                {
                    "destination_entity_id": ENTITY,
                    "source_file_name": name,
                    "destination_file_name": dest,
                    "transmission_mode": "ACKNOWLEDGED",
                },
            )
        )
        if "refused" in txn.lower():
            raise CraftRefused(f"the station refused the PUT: {txn}")
        if not wait:
            return {"transaction_id": txn}
        return wait_for(token, txn, before, timeout, expect_bytes=len(data))
    finally:
        if not keep_staged:
            unstage(name)


# --------------------------------------------------------------------------- #
# the refusals, runnable without a station                                    #
# --------------------------------------------------------------------------- #

#: (destination, expected outcome) for :func:`refusal_demo`. Each expectation names
#: the measured craft failure the check exists to make unnecessary.
REFUSAL_CASES: tuple[tuple[str, str], ...] = (
    ("/cf/sc_ats_tbl1.tbl", "ok"),
    ("/cf/" + "x" * 15 + ".tbl", "ok"),  # exactly at the 19-character ceiling
    ("/cf/" + "x" * 16 + ".tbl", "name"),  # the measured -104 case: 21 characters
    ("/cf/nested/dir/x.tbl", "nested"),  # one deep is the mission's law; the rest is unmeasured
    ("/ram/x.tbl", "volume"),  # measured: the craft stores this file happily
    ("cf/x.tbl", "absolute"),
    ("/cf/", "basename"),
    ("/cf/" + "y" * 60, "path"),  # OS_TranslatePath's first refusal, so this one is too
)


def refusal_verdict(dest: str, laws: NameLaws | None = None) -> str:
    """'ok' or the name of the law ``dest`` breaks - the same code the flight path uses."""
    try:
        check_destination(dest, laws)
    except CfPutError as exc:
        text = str(exc)
        for tag, needle in (
            ("absolute", "must be absolute"),
            ("volume", "is not one of"),
            ("basename", "names a directory"),
            ("nested", "live flat in"),
            ("path", "OS_MAX_PATH_LEN"),
            ("name", "the craft keeps"),
        ):
            if needle in text:
                return tag
        return f"unreadable refusal: {text}"
    return "ok"


def refusal_demo() -> int:
    """Print each refusal case with the verdict the module gives; 0 only if all agree."""
    laws = name_laws()
    print(
        f"name laws from {CONFIG_XML.name}: OS file length {laws.max_file_len} "
        f"(keep {laws.max_file_name}), path length {laws.max_path_len} (keep {laws.max_path})"
    )
    failed = 0
    for dest, want in REFUSAL_CASES:
        got = refusal_verdict(dest, laws)
        ok = got == want
        failed += 0 if ok else 1
        basename = dest.rsplit("/", 1)[-1]
        print(
            f"{'ok  ' if ok else 'FAIL'} {dest[:46]:<46} name={len(basename):<3} want {want:<9} "
            f"got {got}"
        )
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    """Four modes, one per call: --refuses, --name PATH, --dial, --put <local> <dest>."""
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "--refuses":
        return refusal_demo()
    if argv[0] == "--dial":
        # The station's belief, printed. A gate that needs the craft's belief reads the
        # craft's own "cfdp engine connected" line, because dial() can only report here.
        state = dial(login())
        print(f"{INTERFACE}: {state}")
        return 0 if state == "CONNECTED" else 1
    if argv[0] == "--name":
        if len(argv) != 2:
            print("--name wants one path", file=sys.stderr)
            return 2
        verdict = refusal_verdict(argv[1])
        print(f"{argv[1]}: {verdict}")
        return 0 if verdict == "ok" else 1
    if argv[0] == "--put":
        if len(argv) != 3:
            print("--put wants <local-file> <craft-destination>", file=sys.stderr)
            return 2
        try:
            verdict = put(Path(argv[1]), argv[2])
        except (CfPutError, CraftRefused) as exc:
            print(f"PUT refused: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(verdict, sort_keys=True))
        return 0
    print(f"unknown mode {argv[0]!r}; try --help", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
