"""The firmware service: stamps that agree with firmware.sh, a store keyed by stamp, its API.

The service stamps a tree with or without ``.git`` (an image holds a copy of the source, not
a checkout), and the stamp must be the one ``scripts/firmware.sh hash`` gives for the same
generated inputs, so a build is recognisable whichever side made it.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from codegen.emit_applist import render as render_applist
from codegen.emit_store import render as render_store
from codegen.emit_tables import default_header
from services import firmware
from services.agent import Request
from services.firmware import (
    Builder,
    Settings,
    Source,
    Store,
    applist_apps,
    build_server,
    generated_inputs,
)

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "firmware.sh"


def _scratch_tree(tmp_path: Path, *, git: bool) -> Path:
    """A tree with the guard, the cFS pin, one source, one README and a stray build dir."""
    repo = tmp_path / "repo"
    mission = repo / "cfs_mission" / "mission"
    (mission / "apps" / "fcs").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(GUARD, repo / "scripts" / "firmware.sh")
    shutil.copy(REPO / "cfs_mission" / "cfs.lock", repo / "cfs_mission" / "cfs.lock")
    (mission / "apps" / "fcs" / "fcs.c").write_text("void fcs(void) {}\n", encoding="utf-8")
    (mission / "README.md").write_text("prose is not hashed\n", encoding="utf-8")
    (repo / ".gitignore").write_text("cfs_mission/mission/build*/\n", encoding="utf-8")
    if git:
        for args in (
            ["init", "-q"],
            ["-c", "user.email=t@invalid", "-c", "user.name=test", "add", "-A"],
            ["-c", "user.email=t@invalid", "-c", "user.name=test", "commit", "-qm", "fixture"],
        ):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (mission / "build-old" / "junk.o").parent.mkdir(parents=True)
    (mission / "build-old" / "junk.o").write_bytes(b"\x7fELF")
    return repo


def _guard_hash(repo: Path, vehicle: str, generated: dict[str, str]) -> str:
    for rel, text in generated.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware.sh"), "hash"],
        cwd=repo,
        env={**os.environ, "ORRERY_VEHICLE": vehicle},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _inputs(apps: list[str], tables: str | None = None) -> dict[str, str]:
    return generated_inputs(
        "chief",
        render_applist(apps, "chief"),
        render_store([], "pair.toml"),
        default_header() if tables is None else tables,
    )


@pytest.mark.parametrize("apps", [["fcs"], ["fcs", "cam"], []])
def test_the_stamp_matches_the_guard(tmp_path: Path, apps: list[str]) -> None:
    """The service's stamp equals firmware.sh's hash over the same landed inputs."""
    repo = _scratch_tree(tmp_path, git=True)
    stamp = Source(repo).stamp(_inputs(apps))
    assert _guard_hash(repo, "chief", _inputs(apps)) == stamp


def test_a_tree_without_git_stamps_like_its_checkout(tmp_path: Path) -> None:
    """A copied tree (no .git) lists the same files git tracks, so the stamp is the same."""
    checkout = _scratch_tree(tmp_path / "a", git=True)
    copy = _scratch_tree(tmp_path / "b", git=False)
    assert Source(copy).tracked() == Source(checkout).tracked()
    assert Source(copy).stamp(_inputs(["fcs"])) == Source(checkout).stamp(_inputs(["fcs"]))


def test_the_shipped_tree_walk_matches_git(tmp_path: Path) -> None:
    """In this checkout, the walk a copied tree uses lists exactly what git tracks."""
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    source = Source(REPO)
    walked = [n for n in source._walk() if not n.endswith(".md") and n != "cfs_mission/cfs.lock"]
    assert sorted(walked) == sorted(source.tracked()), (
        "the image's copy of cfs_mission/ would stamp a different file set than the checkout"
    )


def test_the_stamp_follows_a_source_edit(tmp_path: Path) -> None:
    """Editing a tracked source moves the stamp; editing prose does not."""
    repo = _scratch_tree(tmp_path, git=False)
    source = Source(repo)
    before = source.stamp(_inputs(["fcs"]))
    (repo / "cfs_mission" / "mission" / "README.md").write_text("new prose\n", encoding="utf-8")
    assert source.stamp(_inputs(["fcs"])) == before
    (repo / "cfs_mission" / "mission" / "apps" / "fcs" / "fcs.c").write_text("int x;\n", "utf-8")
    assert source.stamp(_inputs(["fcs"])) != before


def test_the_compiler_moves_the_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same sources built by a different compiler get a different stamp."""
    repo = _scratch_tree(tmp_path, git=False)
    before = Source(repo).stamp(_inputs(["fcs"]))
    monkeypatch.setattr(firmware, "toolchain", lambda: "x86_64-other-linux-gnu 99.1.0")
    after = Source(repo).stamp(_inputs(["fcs"]))
    assert after != before, f"stamp {after[:12]} ignores the compiler"


def test_the_table_defaults_move_the_stamp(tmp_path: Path) -> None:
    """Two spacecraft whose table defaults differ get different stamps, and the guard agrees."""
    repo = _scratch_tree(tmp_path, git=True)
    source = Source(repo)
    other = default_header().replace("596.6", "500.0")
    assert other != default_header()
    assert source.stamp(_inputs(["fcs"], other)) != source.stamp(_inputs(["fcs"]))
    assert _guard_hash(repo, "chief", _inputs(["fcs"], other)) == source.stamp(
        _inputs(["fcs"], other)
    )


def test_the_applist_names_its_apps() -> None:
    """``applist_apps`` reads back the apps an app-list fragment names."""
    assert applist_apps(render_applist(["fcs", "cam"], "chief")) == ["fcs", "cam"]


def _staged(tmp_path: Path, marker: str) -> Path:
    staged = tmp_path / f"staged-{marker}"
    (staged / "exe" / "cpu1").mkdir(parents=True)
    (staged / "exe" / "cpu1" / "core-cpu1").write_text(marker, encoding="utf-8")
    return staged


def test_the_store_publishes_by_stamp_and_keeps_the_newest(tmp_path: Path) -> None:
    """A published build is found by stamp, archived whole, and the oldest beyond keep go."""
    store = Store(tmp_path / "store", keep=2)
    stamps = [f"{n:064x}" for n in (1, 2, 3)]
    for when, stamp in enumerate(stamps):
        facts = {"stamp": stamp, "vehicle": "chief", "apps": ["fcs"], "built": when}
        store.publish(_staged(tmp_path, stamp), facts)
    assert store.entry(stamps[0]) is None, "the store kept more builds than asked"
    assert [e["stamp"] for e in store.entries()] == [stamps[2], stamps[1]]
    latest = store.latest("chief")
    assert latest is not None and latest["stamp"] == stamps[2]
    with tarfile.open(store.tarball(stamps[2])) as tar:
        names = tar.getnames()
        core = tar.extractfile("exe/cpu1/core-cpu1")
        assert core is not None and core.read().decode() == stamps[2]
    assert "firmware.json" in names


def test_the_api_answers_stamps_and_serves_stored_builds(tmp_path: Path) -> None:
    """POST /stamps names the stamp and whether it is stored; the archive is downloadable."""
    repo = _scratch_tree(tmp_path, git=False)
    settings = Settings(source=repo, work=tmp_path / "work", keep=4, host="", port=0)
    builder = Builder(settings)
    server = build_server(builder)
    body = {
        "vehicle": "chief",
        "applist": render_applist(["fcs"], "chief"),
        "store_header": render_store([], "pair.toml"),
        "tables_header": default_header(),
    }

    def call(method: str, path: str, payload: object = None) -> tuple[int, object]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        reply = server.dispatch(Request(method, path, {}, {}, raw, {}))
        if reply.file is not None:
            return reply.status, reply.file.read_bytes()
        return reply.status, reply.json

    status, answer = call("POST", "/stamps", body)
    assert status == 200 and isinstance(answer, dict)
    stamp = answer["stamp"]
    assert stamp == Source(repo).stamp(_inputs(["fcs"]))
    assert answer["stored"] is False and answer["last"] is None
    assert call("GET", f"/firmware/{stamp}.tar.gz")[0] == 404

    builder.store.publish(
        _staged(tmp_path, "x"), {"stamp": stamp, "vehicle": "chief", "apps": ["fcs"]}
    )
    status, answer = call("POST", "/stamps", body)
    assert isinstance(answer, dict) and answer["stored"] is True
    assert answer["last"] == {"stamp": stamp, "apps": ["fcs"]}
    status, archive = call("GET", f"/firmware/{stamp}.tar.gz")
    assert status == 200 and isinstance(archive, bytes)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        assert "exe/cpu1/core-cpu1" in tar.getnames()
    status, job = call("POST", "/builds", body)
    assert status == 200 and isinstance(job, dict) and job["state"] == "ready", (
        "a stored build was queued to compile again"
    )
