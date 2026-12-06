"""A verdict is only worth reading once the craft has stated it.

``sim/fit_report_probe.py`` reads a live craft, and a live craft publishes
housekeeping from boot while ``bsk_link``'s fit handshake latches seconds later
(measured at MET 00:00:05.6 on the fleet plant). ``FIT_VERDICT`` 0 is not a
verdict - it is "no verdict yet" - so a gate that waits for the PRESENCE of a fit
read and then asserts ``MATCHED`` is really asking how many pre-handshake rows
happened to reach the beacon first. That is how ``fit-report`` went red on
2026-12-06 while both craft were publishing ``FIT MATCHED`` beside it.

The law is the yard's own, from the clock and time-authority benches: *waits
already sitting in the socket buffer PREDATE the order they would grade*, and
*silence is never a pass*. These tests pin it offline so the probe cannot drift
back to sampling before the craft has answered. The verdict itself is still flown
live by ``scripts/check_fit_report.sh``; nothing here substitutes for it.
"""

from __future__ import annotations

import re

from sim.parts import REPO

PROBE = REPO / "sim" / "fit_report_probe.py"

# The craft's own storage (`self.fit = None`) is not a read of the vehicle, and the
# helper's predicate tests FIT_VERDICT inside `self.` - both would trip a naive scan.
FIT_READ = re.compile(r"\b(?!self\.)\w+\.fit\b")
WAIT_CALL = re.compile(r"wait_for\(\s*lambda[^:]*:\s*(.{0,140})", re.DOTALL)


def _source() -> str:
    return PROBE.read_text(encoding="utf-8")


def test_no_gate_waits_on_the_bare_presence_of_a_fit_read() -> None:
    """`bool(x.fit)` is truthy whatever the verdict byte inside it carries."""
    offenders = [
        body
        for body in WAIT_CALL.findall(_source())
        if ".fit" in body and "FIT_VERDICT" not in body
    ]
    assert not offenders, (
        "fit_report_probe waits on a fit READ, not on a stated verdict; a row published "
        f"before the handshake carries FIT_VERDICT 0: {offenders}"
    )


def test_the_verdict_wait_refuses_the_undecided_byte() -> None:
    """The helper exists precisely to reject 0; pin that it still does."""
    helper = _source().split("def wait_for_verdict", 1)[1].split("\n    @property", 1)[0]
    assert "FIT_VERDICT" in helper and "!= 0" in helper, (
        "wait_for_verdict must gate on FIT_VERDICT != 0 - 0 means the craft has not decided"
    )


def test_a_stalled_wait_names_itself() -> None:
    """Giving up quietly is how a bench starts passing on silence."""
    waiter = _source().split("def wait_for(", 1)[1].split("def wait_for_verdict", 1)[0]
    assert "raise AssertionError" in waiter and "timed out" in waiter, (
        "wait_for must fail with a named timeout rather than returning False"
    )


def test_every_fit_read_is_preceded_by_the_verdict_wait() -> None:
    """Any method that reads the craft's fit bytes must first hear a verdict."""
    src = _source()
    for match in re.finditer(r"\n    def (\w+)\(", src):
        name, body = match.group(1), src[match.start() :]
        nxt = re.search(r"\n    def \w+\(", body[1:])
        body = body[: nxt.start() + 1] if nxt else body
        read = FIT_READ.search(body)
        if name == "wait_for_verdict" or not read:
            continue
        gate = body.find("wait_for_verdict(")
        assert 0 <= gate < read.start(), (
            f"{name}() reads the craft's fit bytes before asking for a verdict; put "
            "wait_for_verdict() ahead of the first read"
        )
