"""The uplink has ONE door, and the door stamps in ONE line.

COMMAND-COUNT starts here, before any byte of the GCC wire is written. The rung puts
a four-byte ground command count ahead of every frame on the uplink port and makes
`gs_tcp` peel it before its packet-boundary loop (`gs_tcp.c:544`, which today finds
each frame by the CCSDS length field). The moment that peel expects four bytes, an
unstamped sender does not merely skip the law - it makes the vehicle lose the frame
boundary for **everything behind it**, because a CCSDS primary header read as a
counter is a garbage length. So the door must be provably one door before the wire
changes shape, and "I believe everything goes through `send_packet`" is not a proof:
it is the kind of belief that survives until the flight where it does not.

Measured on 2026-12-07, which is what the records below freeze:

  * 122 tracked Python files, 22 of them constructing a `GroundClient`, and SIX
    importing the stdlib `socket` module at all. Four are the door or the truth
    stream. The other two - `sim/wire_audit.py` (captures the beacon and diffs it
    against the generated defs) and `sim/contact_door_probe.py` (dials the truth
    gateway; its commands go through the door like everyone else's) - were found by
    this file's own scan, after a `grep 'socket.socket('` pass reported a tidy
    four-file world. The grep missed them because they connect with
    `socket.create_connection`. That is the whole argument for scanning the AST and
    for writing down what the scan sees: the belief was wrong on the first try, and
    an unstamped sender is not a bench bug - it is a corrupted uplink.
  * Two writes inside the door: `self.cmd` (the uplink) and `self.tlm` (the beacon,
    and only ever on purpose - the beacon refuses injection and counts the attempt).
  * 62 tracked shell scripts. Five dial a TCP port through `/dev/tcp/`, all five as a
    liveness probe inside `timeout 1`, none writing a byte to the descriptor.
  * The station is a SECOND ground. `cosmos_plugin/plugin.txt` carries one WRITE
    protocol per uplink interface, and that protocol patches `CCSDS_LENGTH` in place
    at a fixed bit offset **in whatever buffer it is handed**. Which is why the GCC
    prepend goes at the END of that chain, not the front: a prepend ahead of the
    length protocol writes the length field four bytes off-frame, and the frame then
    dies in the peel loop with no explanation anyone would guess. The record below
    holds the chain's ORDER, so landing that protocol is a deliberate edit to a law
    rather than a line added to a file nobody reads.

Two discriminators do the work, and both are load-bearing. The scan is by AST, not
grep, because `sim/eds_link.py` carries `sock.send(...)` in its module docstring as a
codec illustration - a text scan would either flag a lie or force an exception that
hides the real one. And the scope is "imports the stdlib `socket` module", because
the yard also runs a ZeroMQ link (the sim<->mission bridge, lockstep, the truth
stream over ZMQ), whose `context.socket(...)` and `push.send(...)` are the same
method names on a transport that cannot inject a command frame. A law that flagged
them would be widened away inside a week; a law about TCP is a law that stays.

Adding a name to either record is a decision about the craft refusing to obey. The
truth stream is a legitimate answer for a socket; it is not a legitimate answer for a
command frame.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "cosmos_plugin" / "plugin.txt"
DOOR = "sim/ground_probe.py"

OPENERS = frozenset({"socket", "create_connection", "bind", "connect", "listen", "accept"})
#: Socket-specific names only. `write` is deliberately absent: files use it too, and a
#: law that flags every log line is a law that gets widened until it means nothing.
WRITERS = frozenset({"send", "sendall", "sendto", "sendmsg"})

#: Every tracked Python that owns a TCP socket, and what it owns. Anything absent
#: here that opens a socket has quietly become a second door to the craft.
SOCKET_OWNERS: dict[str, str] = {
    DOOR: "the door itself: one cmd socket (uplink) and one tlm socket (beacon)",
    "sim/truth_client.py": "the truth stream reader: its own port, and it never writes a frame",
    "sim/truth_gateway.py": "the truth stream server: writes its own framing, never a command",
    "tests/test_truth_client.py": "a slow reader and a fake gate, both on the truth port",
    "sim/wire_audit.py": "dials the BEACON with create_connection, captures frames, writes nothing",
    "sim/contact_door_probe.py": "dials the truth gateway; its commands go through the door",
}

#: Every Python that writes bytes to a socket, other than the door. The truth
#: stream's framing is its own business; a command frame appearing here is the exact
#: accident COMMAND-COUNT exists to prevent.
SOCKET_WRITERS: dict[str, str] = {
    "sim/truth_gateway.py": "sends truth frames to its subscribed clients",
    "tests/test_truth_client.py": "sends a gate packet to a fake truth client",
}

#: The door's own outlets to the uplink, and what each one is for. `send_packet` is
#: the law: it stamps. `send_unstamped` is the experiment that proves the vehicle
#: notices a ground without a law - the same shape as `send_on_beacon`, which exists
#: only to prove the beacon refuses. A third outlet is a second door with a better
#: name.
UPLINK_OUTLETS: dict[str, str] = {
    "send_packet": "stamps the count, then writes: every mission command leaves here",
    "send_replay": "rewrites the same bytes under an OLD count: the only way to prove "
    "the door refuses a duplicate",
    "send_unstamped": "writes bare, on purpose, so a bench can prove the craft notices",
}

#: Files allowed to write to the BEACON port, which must not work. One exists so the
#: refusal is proven rather than assumed; a second means someone started using the
#: beacon as a door, and the craft is the one that will tell us, in flight, by
#: ignoring it.
BEACON_WRITERS: dict[str, str] = {
    DOOR: "send_on_beacon, called once by the ground round trip to prove the beacon refuses",
}

#: The uplink interfaces and their WRITE protocol chain, IN ORDER. C2 appended the
#: GCC stamper to the END of each list - never the front - because a field-patching
#: protocol runs against the buffer it is handed, so a prepend ahead of it moves the
#: CCSDS length field off-frame. The appended line is the station's numbering law
#: (COMMAND-COUNT): a chain without it is a station the vehicle refuses.
UPLINK_WRITE_PROTOCOLS: dict[str, list[str]] = {
    "GS_TCP_INT": [
        "openc3/interfaces/protocols/length_protocol.py",
        "lib/gcc_stamp_protocol.py",
    ],
    "GS_TCP2_INT": [
        "openc3/interfaces/protocols/length_protocol.py",
        "lib/gcc_stamp_protocol.py",
    ],
}


def tracked(suffixes: tuple[str, ...]) -> list[Path]:
    """Tracked files of the given kinds, in git's own order."""
    listing = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    here = str(Path(__file__).relative_to(REPO))
    return [
        REPO / name
        for name in listing
        if name.endswith(suffixes) and name != here and (REPO / name).is_file()
    ]


def _calls(source: str, origin: str = "<source>") -> list[tuple[str, str]]:
    """Every ``receiver.method`` call in a module, as (method, full call name).

    Takes source text rather than a path so the law's teeth can be tested against a
    synthetic smuggler without touching the tree.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as broken:  # pragma: no cover - the tree is checked elsewhere
        raise AssertionError(f"{origin} does not parse: {broken}") from broken
    return [
        (node.func.attr, ast.unparse(node.func))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]


def _uses_stdlib_socket(source: str) -> bool:
    """Does this module import stdlib `socket`, the only way to open a TCP session?

    ZeroMQ's `context.socket()` / `push.send()` share the method names but not the
    transport: the sim<->mission link cannot inject a command frame, so it is out
    scope for a law about the uplink door.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(
                alias.name == "socket" or alias.name.startswith("socket.") for alias in node.names
            ):
                return True
        elif isinstance(node, ast.ImportFrom) and node.module == "socket":
            return True
    return False


def _scan() -> dict[str, dict[str, list[str]]]:
    """Per file: the TCP-opening and TCP-writing calls it actually executes."""
    found: dict[str, dict[str, list[str]]] = {}
    for path in tracked((".py",)):
        name = str(path.relative_to(REPO))
        text = path.read_text(encoding="utf-8")
        if not _uses_stdlib_socket(text):
            continue
        calls = _calls(text, name)
        opened = [call for method, call in calls if method in OPENERS]
        written = [call for method, call in calls if method in WRITERS]
        if opened or written:
            found[name] = {"open": opened, "write": written}
    return found


def _write_chain(text: str) -> dict[str, list[str]]:
    """Each interface's PROTOCOL WRITE list, in declared order."""
    chain: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        declared = re.match(r"^(?:INTERFACE|STREAM|OBJECT_REF)\s+(\S+)", line)
        if declared:
            current = declared.group(1)
            chain.setdefault(current, [])
            continue
        write = re.match(r"^\s+PROTOCOL\s+WRITE\s+(\S+)", line)
        if write and current is not None:
            chain[current].append(write.group(1))
    return chain


def test_only_the_door_owns_a_socket() -> None:
    """No second door appeared to the craft's ports."""
    offenders = {
        name: hits["open"]
        for name, hits in _scan().items()
        if name not in SOCKET_OWNERS and hits["open"]
    }
    assert not offenders, (
        "these files open a TCP socket and are not in SOCKET_OWNERS, so the yard now has more "
        f"than one door: {offenders}"
    )


def test_no_command_frame_bypasses_the_door() -> None:
    """Nothing writes to a socket outside the door except the truth stream."""
    offenders = {
        name: hits["write"]
        for name, hits in _scan().items()
        if name not in set(SOCKET_WRITERS) | {DOOR} and hits["write"]
    }
    assert not offenders, (
        f"these files write bytes to a socket outside the door: {offenders}. A frame that skips "
        "GroundClient.send_packet also skips the ground command count, and once gs_tcp peels "
        "four bytes it corrupts the stream behind it"
    )


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    """One named function in a module, failing loudly if it is not exactly one."""
    found = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1, f"{name} must be defined exactly once"
    return found[0]


def _writes_in(func: ast.FunctionDef) -> list[str]:
    """Every socket write inside a function, as source text."""
    return [
        ast.unparse(node)
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITERS
    ]


def test_the_door_has_exactly_the_outlets_on_the_record() -> None:
    """The uplink leaves the yard through two named functions, and no others.

    This is the claim the rung is built on: the ground command count is attached in
    ONE place, so no sender can drift out of it and `build_cmd` stays
    byte-identical. The one exception is the bare outlet a bench uses to prove the
    craft notices - named on the record rather than discovered in a flight.
    """
    tree = ast.parse((REPO / DOOR).read_text(encoding="utf-8"))
    owners = sorted(
        func.name
        for func in ast.walk(tree)
        if isinstance(func, ast.FunctionDef) and any("self.cmd." in w for w in _writes_in(func))
    )
    assert owners == sorted(UPLINK_OUTLETS), (
        f"functions writing the uplink socket: {owners}, recorded: {sorted(UPLINK_OUTLETS)}. A "
        "third one is a second door that skips the count"
    )


def test_the_stamped_outlet_stamps_and_the_bare_outlet_does_not() -> None:
    """The stamped outlet's wire shape is one expression; the bare one stays bare."""
    tree = ast.parse((REPO / DOOR).read_text(encoding="utf-8"))

    stamped = _function(tree, "send_packet")
    assert _writes_in(stamped) == ["self.cmd.sendall(gcc_link.stamp(self.gcc) + data)"], (
        f"send_packet writes {_writes_in(stamped)}: the count must be prepended in this one "
        "expression, which is what turns 'every command is counted' into a fact about the code"
    )
    # the counter advances AND wraps: a stuck counter is a duplicate waiting to be
    # refused, and a counter that cannot wrap is a ground that crashes at frame
    # 268,435,456 instead of announcing a resync.
    advances = [
        ast.unparse(node.value)
        for node in ast.walk(stamped)
        if isinstance(node, ast.Assign)
        and any(getattr(target, "attr", "") == "gcc" for target in node.targets)
    ]
    assert len(advances) == 1, f"send_packet must advance the counter exactly once: {advances}"
    assert "&" in advances[0], f"the counter must wrap by the law, not overflow: {advances[0]}"

    bare = _function(tree, "send_unstamped")
    assert _writes_in(bare) == ["self.cmd.sendall(data)"], (
        f"the bare outlet must write bare: {_writes_in(bare)}"
    )
    assert not any(
        isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "stamp"
        for node in ast.walk(bare)
    ), "send_unstamped proves the craft notices a bare frame; stamping makes it a lie"


def test_the_replay_outlet_replays_and_never_counts() -> None:
    """A replay must be byte-honest: the caller's stamp, same bytes, counter untouched.

    Enforcement makes this a law and not a nicety: if `send_replay` advanced the
    session counter, the bench's "duplicate" would be a legal new frame and the
    gate would grade a fiction. The counter is the door's memory; refusing to
    touch it is what makes a replay a replay. And `resync()` announces THROUGH
    the door - a numbered command like any other - never around it.
    """
    tree = ast.parse((REPO / DOOR).read_text(encoding="utf-8"))
    replay = _function(tree, "send_replay")
    assert _writes_in(replay) == ["self.cmd.sendall(gcc_link.stamp(counter) + data)"], (
        f"send_replay writes {_writes_in(replay)}: it must stamp the CALLER'S count, "
        "the one the original frame carried - stamping a fresh one is not a replay"
    )
    # attribute nodes, not source text: the docstring MENTIONS self.gcc to say
    # it stays untouched, and a law that misreads its own prose is a law that
    # gets widened away
    touched = [
        ast.unparse(node)
        for node in ast.walk(replay)
        if isinstance(node, ast.Attribute) and node.attr == "gcc"
    ]
    assert not touched, f"send_replay must never touch the session counter: {touched}"

    resync = _function(tree, "resync")
    assert _writes_in(resync) == [], "resync() must not write the socket itself"
    calls = [ast.unparse(node) for node in ast.walk(resync) if isinstance(node, ast.Call)]
    assert any(c.startswith("self.send_packet") for c in calls), (
        f"resync() must announce as a numbered command via send_packet: {calls}"
    )


def test_the_beacon_is_still_only_proved_refused() -> None:
    """The beacon port stays a single deliberate experiment, in one named file."""
    writers = {
        name
        for name, hits in _scan().items()
        if any("self.tlm.send" in call or "tlm.sendall" in call for call in hits["write"])
    }
    assert writers == set(BEACON_WRITERS), (
        f"files writing the beacon port: {sorted(writers)}, recorded: {sorted(BEACON_WRITERS)}. "
        "The beacon accepts nothing; using it as a door is a mission decision, not a convenience"
    )
    tree = ast.parse((REPO / DOOR).read_text(encoding="utf-8"))
    callers = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send_on_beacon"
    ]
    assert len(callers) == 1, f"expected one deliberate beacon write, found {callers}"


def test_the_station_writes_one_protocol_per_uplink_interface() -> None:
    """The station's WRITE chain is known and ordered, so the prepend has a home."""
    chain = _write_chain(PLUGIN.read_text(encoding="utf-8"))
    for name, expected in UPLINK_WRITE_PROTOCOLS.items():
        assert name in chain, (
            f"{name} vanished from plugin.txt: the station no longer speaks to that gs_tcp pool"
        )
        assert chain[name] == expected, (
            f"{name}'s WRITE chain is {chain[name]}, recorded as {expected}. The ORDER is the "
            "law: a prepend BEFORE the length protocol makes it patch CCSDS_LENGTH four bytes "
            "off-frame. Update the record in this file only with that consequence in hand"
        )


def test_the_records_themselves_hold() -> None:
    """The law cannot be satisfied by emptying it.

    Every name in the writer and beacon records must also own a socket, and the door
    must appear in both of its own records: a cleared list would otherwise turn the
    two laws above into a shrug.
    """
    assert DOOR in SOCKET_OWNERS and DOOR in BEACON_WRITERS
    assert set(SOCKET_WRITERS) <= set(SOCKET_OWNERS), (
        f"writers that do not own a socket: {sorted(set(SOCKET_WRITERS) - set(SOCKET_OWNERS))}"
    )
    scanned = _scan()
    for name in SOCKET_OWNERS:
        assert name in scanned, (
            f"{name} is recorded as a TCP owner but no longer opens one: retire the name"
        )


def test_the_scan_sees_a_smuggled_sender() -> None:
    """The law has teeth, and it does not bark at prose.

    A gate that cannot see the violation it exists to catch is a comment. Both
    directions are checked here: a synthetic second door must classify as opening AND
    writing, and `sim/eds_link.py`'s docstring example (`sock.send(...)`) must not.
    """
    smuggler = (
        "import socket\n"
        "def smuggle(payload):\n"
        "    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    sock.connect(('127.0.0.1', 5051))\n"
        "    sock.sendall(payload)\n"
    )
    methods = {method for method, _call in _calls(smuggler, "smuggler")}
    assert {"socket", "connect", "sendall"} <= methods, methods
    prose = _calls('"""The codec is used like: sock.send(bytes(frame))."""\nX = 1\n')
    assert prose == [], f"a docstring was read as a call: {prose}"
    # the smuggler is in scope (it imports the stdlib module), and so is the spelling
    # grep missed; the ZeroMQ link is not, which is what keeps this law from being
    # widened away the first time it complains about the sim bridge.
    assert _uses_stdlib_socket(smuggler)
    assert _uses_stdlib_socket("import socket\ns = socket.create_connection(('127.0.0.1', 5051))\n")
    assert not _uses_stdlib_socket("import zmq\nctx = zmq.Context()\n"), (
        "zmq must stay out of scope"
    )


def test_the_chain_law_can_read_the_wrong_order() -> None:
    """The C0b mistake this record exists to prevent is detectable, not assumed.

    A prepend declared BEFORE the length protocol is the bug: it makes the length
    field get patched four bytes off-frame. If the parser could not tell that chain
    from the correct one, the record would be decoration.
    """
    wrong = _write_chain(
        "INTERFACE GS_TCP_INT\n"
        "  PROTOCOL WRITE lib/protocol_gcc.rb\n"
        "  PROTOCOL WRITE openc3/interfaces/protocols/length_protocol.py 32 16 7 1\n"
    )
    right = _write_chain(
        "INTERFACE GS_TCP_INT\n"
        "  PROTOCOL WRITE openc3/interfaces/protocols/length_protocol.py 32 16 7 1\n"
        "  PROTOCOL WRITE lib/protocol_gcc.rb\n"
    )
    assert wrong["GS_TCP_INT"][0].endswith("protocol_gcc.rb"), wrong
    assert right["GS_TCP_INT"][-1].endswith("protocol_gcc.rb"), right
    assert wrong != right, "the parser lost declaration order, so this law cannot see the bug"


def test_shell_scripts_dial_ports_but_send_no_frames() -> None:
    """`/dev/tcp/` stays a liveness probe; no shell script becomes a command source."""
    offenders = []
    for path in tracked((".sh",)):
        name = str(path.relative_to(REPO))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "/dev/tcp/" not in line:
                continue
            if re.search(r">&\d|<\s*(echo|printf|cat)|\b(echo|printf|cat)\b.*>&", line):
                offenders.append(f"{name}:{number}: {line.strip()}")
    assert not offenders, (
        "a shell script is writing bytes to a TCP descriptor, which is an unstamped ground: "
        + "; ".join(offenders)
    )
