"""The per-config digest ledger: a key that senses, verbs that refuse.

The first rung of the firmware-factory arc: before any per-vehicle
firmware exists, an anchor must already remember the configuration that
earned it. Two properties carry the whole rung, and the suite pins both:

* the config key is SENSITIVE to each of its three inputs (scenario
  semantics, parts registry, rendered wake list) and INSENSITIVE to comment and layout -
  the latter is what stops a prose edit from re-anchoring eight baselines
  and training the yard to ignore the ledger;
* the ledger's verbs REFUSE loudly - a missing anchor names the learn
  command, `learn` never overwrites, `re-anchor` never runs without a
  reason, and every mutation leaves a journal event.

The write-tests redirect the ledger and journal into a tmp directory; the
real registry/digest_ledger.toml is only ever READ here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import sim.digest_ledger as dl
from sim.digest_ledger import Anchor, config_hash

REPO = Path(__file__).resolve().parents[1]
CHIEF = REPO / "sim/scenarios/chief.toml"
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64


@pytest.fixture
def tmp_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the shelf and the journal; the real ledger is left alone."""
    ledger = tmp_path / "digest_ledger.toml"
    journal = tmp_path / "digest_journal.toml"
    monkeypatch.setattr(dl, "LEDGER_PATH", ledger)
    monkeypatch.setattr(dl, "JOURNAL_PATH", journal)
    return ledger


# ---------------------------------------------------------------------------------
# the config key
# ---------------------------------------------------------------------------------


def test_config_hash_is_deterministic() -> None:
    """Two calls, one answer: the key is a fact of the tree, not a roll."""
    assert config_hash(CHIEF, "chief") == config_hash(CHIEF, "chief")


def test_comment_edit_does_not_move_the_key(tmp_path: Path) -> None:
    """Layout is not semantics: the ledger must not blink at prose."""
    text = CHIEF.read_text()
    copy = tmp_path / "chief.toml"
    copy.write_text(text + "\n# a comment that means nothing to tomllib\n")
    assert config_hash(copy, "chief") == config_hash(CHIEF, "chief")


def test_semantic_edit_moves_the_key(tmp_path: Path) -> None:
    """One duration changed is one world changed: the key must follow."""
    text = CHIEF.read_text()
    assert "duration = 120.0" in text
    copy = tmp_path / "chief.toml"
    copy.write_text(text.replace("duration = 120.0", "duration = 121.0", 1))
    assert config_hash(copy, "chief") != config_hash(CHIEF, "chief")


def test_registry_edit_moves_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The config key's registry term is load-bearing, not decoration."""
    import sim.parts

    real_hash = config_hash(CHIEF, "chief")
    monkeypatch.setattr(sim.parts, "registry_digest", lambda parts: "f" * 64)
    assert config_hash(CHIEF, "chief") != real_hash


def test_wake_list_edit_moves_the_key() -> None:
    """Two vehicles of one scenario differ exactly in their wake list.

    twin_cam's chief carries the cam app, its blind deputy does not.
    """
    twin = REPO / "sim/scenarios/twin_cam.toml"
    assert config_hash(twin, "chief") != config_hash(twin, "deputy")


def test_missing_vehicle_refuses_not_invents(tmp_path: Path) -> None:
    """A key over a vehicle the scenario never wrote is a refusal, not a hash."""
    from codegen.emit_startup import StartupDoorError

    with pytest.raises(StartupDoorError):
        config_hash(CHIEF, "no_such_bird")


# ---------------------------------------------------------------------------------
# the verbs
# ---------------------------------------------------------------------------------


def test_expected_of_absent_anchor_names_its_cure(
    tmp_ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Silence is not an expectation: absence exits 2 naming the learn verb."""
    with pytest.raises(SystemExit) as exc:
        dl.expected("pair_anchored_digest")
    assert exc.value.code == 2
    assert "learn" in capsys.readouterr().err  # every refusal names its cure


def test_learn_then_check_holds(tmp_ledger: Path) -> None:
    """An anchor learns with a live config hash and grades flights against it."""
    anchor = dl.learn("demo_digest", CHIEF, "chief", DIGEST_A, note="test")
    assert anchor.config_hash == config_hash(CHIEF, "chief")
    ok_digest, ok_config, graded, _current = dl.check("demo_digest", DIGEST_A)
    assert ok_digest and ok_config and graded.digest == DIGEST_A
    # digest is the gate and config drift is the warning: check() reports
    # both as flags (its CLI turns the first into a refusal, benches act on
    # the verdict). A moved flight never silently equals a held config.
    ok_digest, ok_config, _anchor, _current = dl.check("demo_digest", DIGEST_B)
    assert not ok_digest and ok_config


def test_learn_never_overwrites(tmp_ledger: Path) -> None:
    """First flight learns; moving an anchor is re-anchor, never a second learn."""
    dl.learn("demo_digest", CHIEF, "chief", DIGEST_A)
    with pytest.raises(SystemExit):
        dl.learn("demo_digest", CHIEF, "chief", DIGEST_B)
    # ...and the refusal left the first anchor whole.
    assert dl.expected("demo_digest").digest == DIGEST_A


def test_re_anchor_requires_reason_and_journals(tmp_ledger: Path) -> None:
    """A moved anchor without a reason is refused; with one, the journal remembers."""
    journal = dl.JOURNAL_PATH
    dl.learn("demo_digest", CHIEF, "chief", DIGEST_A)
    with pytest.raises(SystemExit):
        dl.re_anchor("demo_digest", DIGEST_B, reason="   ")
    moved = dl.re_anchor("demo_digest", DIGEST_B, reason="physics legitimately moved: test")
    assert moved.digest == DIGEST_B
    text = journal.read_text()
    assert 'verb = "learn"' in text and 'verb = "re-anchor"' in text
    assert f'old_digest = "{DIGEST_A}"' in text and f'new_digest = "{DIGEST_B}"' in text


def test_re_anchor_of_absent_anchor_refuses(tmp_ledger: Path) -> None:
    """You cannot re-anchor what never flew - learn is the only door in."""
    with pytest.raises(SystemExit):
        dl.re_anchor("ghost_anchor", DIGEST_A, reason="cannot re-anchor what never flew")


def test_retire_is_written(tmp_ledger: Path) -> None:
    """Retirement leaves through a journaled door, reason mandatory."""
    dl.learn("demo_digest", CHIEF, "chief", DIGEST_A)
    with pytest.raises(SystemExit):
        dl.retire("demo_digest", reason="")
    dl.retire("demo_digest", reason="no bench compared it")
    with pytest.raises(SystemExit):
        dl.expected("demo_digest")
    assert 'verb = "retire"' in dl.JOURNAL_PATH.read_text()


def test_ledger_round_trips_through_toml(tmp_ledger: Path) -> None:
    """The rendered ledger re-parses to exactly the anchors written."""
    dl.learn("demo_one", CHIEF, "chief", DIGEST_A, note="one")
    dl.learn("demo_two", CHIEF, "chief", DIGEST_B, note="two")
    anchors = dl.load_anchors()
    assert set(anchors) == {"demo_one", "demo_two"}
    assert all(isinstance(a, Anchor) for a in anchors.values())
    assert anchors["demo_one"].note == "one"


# ---------------------------------------------------------------------------------
# the real ledger's own integrity (read-only)
# ---------------------------------------------------------------------------------


def test_seeded_anchors_match_their_scenarios() -> None:
    """Every seeded anchor's config hash still equals today's tree.

    This is the migration's own receipt: if a scenario's semantics moved
    between seeding and this test, the drift check goes red and a written
    re-anchor is owed - exactly the behavior the ledger exists to force.
    """
    for anchor in dl.load_anchors().values():
        current = config_hash(Path(anchor.scenario), anchor.vehicle)
        assert current == anchor.config_hash, (
            f"anchor {anchor.name}: config drifted ({anchor.config_hash[:12]} -> "
            f"{current[:12]}); re-anchor with a reason"
        )
