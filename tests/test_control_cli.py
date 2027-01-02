"""The run commands of ``python -m control``: what each sends and what it prints."""

from __future__ import annotations

from typing import Any

import pytest

from control import cli


class _Client:
    """A control service with one flying run that accepts every command."""

    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.run_id: str | None = None

    def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        if method == "GET":
            return {"active_runs": [{"id": "r1", "stem": "chief", "status": "flying"}]}
        self.sent.append(body)
        return {"ok": True, "tick": 4, "sim_time_s": 4.0, "id": "c1", "at": 64.0}


def _run(*argv: str) -> tuple[Any, int]:
    client = _Client()
    args = cli._parser().parse_args(list(argv))
    code = args.func(client, args)
    return client.sent[-1], code


def test_a_fault_and_a_command_go_now_or_at_a_time(capsys: pytest.CaptureFixture[str]) -> None:
    """``--in`` and ``--at`` wrap the command that is sent without them."""
    fault = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}
    assert _run("inject", "chief", "rw1", "fail") == (fault, 0)
    later = {"kind": "later", "in_s": 60.0, "action": fault}
    assert _run("inject", "chief", "rw1", "fail", "--in", "60") == (later, 0)
    assert "set for t=64 s as c1" in capsys.readouterr().out
    burn = {
        "kind": "uplink",
        "vehicle": "chief",
        "packet": "FCS_BURN",
        "fc": 0,
        "args": {"ForceN": 2, "AxisB": [1, 0, 0.5]},
    }
    sent, _ = _run("send", "chief", "FCS_BURN", "ForceN=2", "AxisB=1,0,0.5", "--at", "90")
    assert sent == {"kind": "later", "at": 90.0, "action": burn}
    assert _run("cancel", "c1")[0] == {"kind": "cancel", "id": "c1"}


def test_contact_reads_as_which_way_passes() -> None:
    """Both, one and neither direction each have their own words."""
    words = [
        cli._contact_text({"access": None, "uplink": up, "downlink": down})
        for up, down in ((True, True), (True, False), (False, True), (False, False))
    ]
    assert words == ["in contact", "commands only", "telemetry only", "out of contact"]
