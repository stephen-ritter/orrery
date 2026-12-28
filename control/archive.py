"""Pack a run's or a flight record's files into one zip, and take a record back from one.

Only regular files under each root are packed, never a symlink, so an archive holds nothing
from outside the record. Images and archives are stored as they are; text is deflated.
An upload is untrusted: a record joins the others only after every check passes, by one rename.
"""

from __future__ import annotations

import datetime as dt
import errno
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

#: A flight record's directory name: the scenario's stem and when the flight ended.
FLIGHT_NAME = re.compile(r"^[A-Za-z0-9_-]+-\d{8}T\d{6}Z$")
#: The largest zip an upload may send.
MAX_UPLOAD_BYTES = 4 << 30
#: The most an upload may unpack to, counted as it is written.
MAX_UNPACKED_BYTES = 16 << 30
MAX_FILES = 200_000
_CHUNK = 1 << 20

#: Suffixes already compressed, which deflating only slows.
_STORED = {".png", ".jpg", ".jpeg", ".zip", ".gz", ".gem"}


def new_flight(flights_root: Path, stem: str, ended: dt.datetime) -> Path:
    """Make and return an empty record folder for a flight of ``stem`` that ended at ``ended``.

    Its name takes the first second from ``ended`` that no other record of ``stem`` has, so
    runs that end together keep a record each.
    """
    flights_root.mkdir(parents=True, exist_ok=True)
    while True:
        out = flights_root / f"{stem}-{ended:%Y%m%dT%H%M%SZ}"
        try:
            out.mkdir()
        except FileExistsError:
            ended += dt.timedelta(seconds=1)
        else:
            return out


def files_under(root: Path) -> list[Path]:
    """Return the regular files under ``root``, sorted, skipping symlinks and what they lead to."""
    out: list[Path] = []
    if not root.is_dir() or root.is_symlink():
        return out
    for folder, dirs, names in os.walk(root, followlinks=False):
        base = Path(folder)
        dirs[:] = [d for d in dirs if not (base / d).is_symlink()]
        out += [base / n for n in names if not (base / n).is_symlink() and (base / n).is_file()]
    return sorted(out)


def write_archive(parts: list[tuple[str, Path]]) -> Path:
    """Write each ``(folder, root)``'s files under ``folder/`` in a new zip; return its path."""
    handle = tempfile.NamedTemporaryFile(prefix="orrery-", suffix=".zip", delete=False)
    handle.close()
    out = Path(handle.name)
    try:
        with zipfile.ZipFile(out, "w", allowZip64=True) as archive:
            for folder, root in parts:
                for path in files_under(root):
                    arcname = f"{folder}/{path.relative_to(root).as_posix()}"
                    stored = path.suffix.lower() in _STORED
                    archive.write(
                        path, arcname, zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
                    )
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    return out


class ArchiveError(ValueError):
    """An upload control refuses."""

    def __init__(self, message: str, status: int = 422) -> None:
        """Carry the HTTP status the API answers with."""
        super().__init__(message)
        self.status = status


def _record_files(archive: zipfile.ZipFile) -> tuple[str, list[zipfile.ZipInfo]]:
    """Return the one flight record's name in ``archive`` and its files; refuse unsafe paths."""
    entries = archive.infolist()
    if len(entries) > MAX_FILES:
        raise ArchiveError(f"the zip holds {len(entries)} files; the most is {MAX_FILES}", 413)
    records: dict[str, list[zipfile.ZipInfo]] = {}
    for entry in entries:
        parts = entry.filename.rstrip("/").split("/")
        if "\\" in entry.filename or any(p in ("", ".", "..") for p in parts):
            raise ArchiveError(f"the zip holds an unsafe path: {entry.filename!r}")
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise ArchiveError(f"the zip holds a symlink: {entry.filename!r}")
        if FLIGHT_NAME.match(parts[0]) and len(parts) > 1 and not entry.is_dir():
            records.setdefault(parts[0], []).append(entry)
    if len(records) != 1:
        found = ", ".join(sorted(records)) or "none"
        raise ArchiveError(
            f"the zip must hold one flight record folder, <scenario>-<time>/; found {found}"
        )
    return next(iter(records.items()))


def _unpack(archive: zipfile.ZipFile, files: list[zipfile.ZipInfo], into: Path) -> None:
    """Write ``files`` under ``into`` without their top folder, up to ``MAX_UNPACKED_BYTES``."""
    written = 0
    for entry in files:
        target = into.joinpath(*entry.filename.split("/")[1:])
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(entry) as source, target.open("xb") as out:
            while chunk := source.read(_CHUNK):
                written += len(chunk)
                if written > MAX_UNPACKED_BYTES:
                    raise ArchiveError(
                        f"the record unpacks to more than {MAX_UNPACKED_BYTES} bytes", 413
                    )
                out.write(chunk)


def import_flight(path: Path, flights_root: Path, check: Callable[[Path], object]) -> str:
    """Add the flight record in the zip at ``path`` to ``flights_root``; return its name.

    ``check`` reads the unpacked record as the flight list does; whatever it raises refuses the
    upload, since one unreadable record would fail the whole list. A name already held is
    refused, never replaced.
    """
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=flights_root))
    try:
        with zipfile.ZipFile(path) as archive:
            name, files = _record_files(archive)
            if (flights_root / name).exists():
                raise ArchiveError(f"flight record {name} is already here", 409)
            record = staging / name
            _unpack(archive, files, record)
        report = record / "report.json"
        if not report.is_file() or not isinstance(json.loads(report.read_text("utf-8")), dict):
            raise ArchiveError(f"{name} has no report.json object, so it is not a flight record")
        try:
            check(record)
        except Exception as exc:
            raise ArchiveError(f"{name} does not read as a flight record: {exc}") from exc
        record.rename(flights_root / name)
        return name
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise ArchiveError(f"the zip does not read: {exc}") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ArchiveError("control has no room for this record", 507) from exc
        raise ArchiveError(f"the record does not unpack: {exc.strerror}") from exc
    except ArchiveError:
        raise
    except ValueError as exc:
        raise ArchiveError(f"report.json does not read: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
