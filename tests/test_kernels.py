"""``sim.kernels``: the report a yard start depends on, without a network.

A plant naming a second gravitating body cannot build without Basilisk's default
kernel set, and the yard's engine containers run with ``HOME=/tmp``, so the
cache they read is a volume path this module owns. What is graded here is the
module's own contract - which kernels it asks for, how it speaks when one is
missing, and that a kernel it wrote is readable by the UID a world runs as.
Whether the kernels are ON DISK is a property of the machine, so ``--check`` is
graded on its report, never on a return code.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from Basilisk.utilities.supportDataTools import dataFetcher
from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS

from sim import kernels


def test_the_report_covers_basilisks_own_default_set() -> None:
    """Every default kernel, in Basilisk's order, with a path and a name."""
    rows = kernels.ensure(fetch=False)
    assert len(rows) == len(list(DEFAULT_KERNELS))
    for (name, path, fetched, error), member in zip(rows, DEFAULT_KERNELS, strict=True):
        assert name == str(getattr(member, "name", member))
        assert str(path), f"{name} has no path to read from"
        assert fetched is False, "--check must never claim a fetch"
        assert error in ("", "absent"), f"{name}: unexpected {error!r}"


def test_a_failed_fetch_is_a_line_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unreachable kernel is reported and the loop goes on.

    ``sync`` runs this before every yard: a traceback on a machine that happens
    to be offline would bury the reason under a stack, and the reason is the
    thing the operator needs (network once, into the named cache).
    """

    def boom(member: object) -> Path:
        raise FileNotFoundError("no route to NAIF")

    monkeypatch.setattr(dataFetcher, "get_path", boom)
    rows = kernels.ensure(fetch=True)
    assert rows, "nothing to report"
    for name, _, fetched, error in rows:
        assert fetched is False, f"{name}: a failed fetch cannot have fetched"
        assert "FileNotFoundError" in error and name, error


def test_a_written_kernel_is_readable_by_every_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0600 is pooch's default and it is wrong for a shared volume.

    ``sync`` writes as root; a world reads as the host UID. The warm-up opens
    the read bits so a second UID on a machine is not locked out of a plant it
    did not fetch.
    """
    f = tmp_path / "de430.bsp"
    f.write_bytes(b"x")
    f.chmod(0o600)
    monkeypatch.setattr(dataFetcher, "get_path", lambda member: f)
    rows = kernels.ensure(fetch=True)
    assert rows and not rows[0][3], rows
    assert f.stat().st_mode & 0o044 == 0o044, stat.filemode(f.stat().st_mode)


def test_check_speaks_one_line_per_kernel(capsys: pytest.CaptureFixture[str]) -> None:
    """The report is the interface: a header naming the cache, a line each."""
    rc = kernels.main(["--check"])
    out = capsys.readouterr().out.splitlines()
    assert rc in (0, 1), "a check reports, it does not crash on a cold cache"
    assert out[0].startswith("sim.kernels: checking "), out[0]
    assert len(out) >= 1 + len(list(DEFAULT_KERNELS)), out
    assert any("de430" in line for line in out), "the ephemeris is never named"
