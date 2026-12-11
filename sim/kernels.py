"""Warm the SPICE kernels a world with a second gravitating body needs.

bskforge places any non-central gravity body by ephemerides alone, so a plant
naming one needs Basilisk's default kernel set. Engine containers run with
``HOME=/tmp``: left to pooch's default cache, every yard start would download
the ephemeris again and a machine without network could not raise such a plant
at all. ``compose.yml`` points ``BSK_SUPPORT_DATA_CACHE`` at the venv volume and
the ``sync`` service runs this before any world builds.

Run it directly to see where the kernels live and what is missing::

    uv run python -m sim.kernels --check      # report, change nothing
    uv run python -m sim.kernels              # fetch what is absent
"""

from __future__ import annotations

import argparse
import sys
from enum import Enum
from pathlib import Path

from Basilisk.utilities.supportDataTools import dataFetcher
from Basilisk.utilities.supportDataTools.spiceKernels import DEFAULT_KERNELS


def cache_dir() -> Path:
    """The directory this interpreter reads support data from."""
    return Path(dataFetcher.POOCH.path)


def _expected(member: Enum) -> Path:
    """Where a support-data member lives once obtained.

    A cloned Basilisk answers from its own ``supportData/`` tree; an installed
    one from the pooch cache. Only the cache is the yard's concern, and the
    probe is a hint for the report, never a decision: :func:`get_path` decides.
    """
    rel = dataFetcher.relpath(member)
    if dataFetcher.LOCAL_SUPPORT:
        local = dataFetcher.local_support_path(rel)
        if local is not None and local.exists():
            return local
    return cache_dir() / rel


def _readable(path: Path) -> None:
    """Open the group and other read bits pooch leaves closed.

    ``sync`` runs as root and a world reads as the host UID: a 0600 kernel in a
    shared volume is a plant that builds only on the machine that fetched it.
    """
    try:
        path.chmod(path.stat().st_mode | 0o044)
    except OSError:
        pass  # a read-only cache still answers reads


def ensure(*, fetch: bool = True) -> list[tuple[str, Path, bool, str]]:
    """Every default kernel with where it is and whether it was just fetched.

    Returns ``(name, path, fetched_now, error)`` rows in Basilisk's own order;
    ``error`` is empty when the kernel is on disk.
    """
    rows: list[tuple[str, Path, bool, str]] = []
    for member in DEFAULT_KERNELS:
        name = str(getattr(member, "name", member))
        if not fetch:
            path = _expected(member)
            ok = path.exists()
            rows.append((name, path, False, "" if ok else "absent"))
            continue
        was = _expected(member).exists()
        try:
            path = dataFetcher.get_path(member)
            _readable(path)
            rows.append((name, path, not was, ""))
        except Exception as exc:
            rows.append((name, _expected(member), False, f"{type(exc).__name__}: {exc}"))
    return rows


def main(argv: list[str] | None = None) -> int:
    """Fetch (or check) the default kernel set; speak one line per kernel."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report what is on disk, fetch nothing")
    args = ap.parse_args(argv)

    print(f"sim.kernels: {'checking' if args.check else 'cache'} {cache_dir()}")
    bad = 0
    for name, path, fetched, error in ensure(fetch=not args.check):
        if error:
            bad += 1
            word, size = "FAILED", "-"
        else:
            word = "fetched" if fetched else "present"
            size = f"{path.stat().st_size / 2**20:.1f} MiB" if path.exists() else "-"
        print(f"  {word:<7} {name:<16} {size:>10}  {path}")
    if bad:
        print(
            f"sim.kernels: {bad} kernel(s) unavailable. A plant naming a second gravity "
            f"body cannot build without them; fetch needs network once, into "
            f"{cache_dir()} (override with BSK_SUPPORT_DATA_CACHE).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
