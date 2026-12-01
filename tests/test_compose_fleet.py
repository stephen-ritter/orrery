"""The compose fan-out is derived, refused, and byte-identical (FACTORY 3a).

`codegen/compose_fleet.py` decides which birds a scenario adds to the
services compose.yml already writes by hand. Three laws, three test
families: canonical scenarios gain NOTHING (the byte-identical law -
`twin_ops` composes the graph it always did); a stranger's pair is chief's
exact shape with name and truth-instance swapped (a generated bird must
not be a cheaper citizen); and bad names are refused at the door with a
sentence, not discovered as an empty docker log.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from codegen.compose_fleet import (
    REFUSE,
    REPO,
    main,
    overlay_text,
    unknown,
    write_overlay,
)
from sim.fleet import scenario_vehicles

SCENARIOS = REPO / "sim" / "scenarios"


def _scenario(tmp_path: Path, *names: str) -> Path:
    lines = "".join(f'[[spacecraft]]\nname = "{n}"\n\n' for n in names)
    path = tmp_path / "world.toml"
    path.write_text(lines, encoding="utf-8")
    return path


def _overlay_doc(scenario: Path) -> dict:
    """Parse the overlay the way compose will see it: ALIVE BESIDE the template.

    The generated services borrow compose.yml's YAML anchors
    (`*engine-volumes`, `*engine-env`); docker compose parses the `-f` list
    into one document stream, so anchors cross the file boundary. The test
    mirrors that merge exactly - concatenating in `-f` order and loading it
    as one YAML document - which also proves the anchors are real.
    """
    text = overlay_text(scenario_vehicles(scenario))
    assert text, "expected an overlay for a stranger scenario"
    merged = (REPO / "compose.yml").read_text(encoding="utf-8") + text
    return yaml.safe_load(re.sub(r"\$\{[^}]*\}", "RESOLVED", merged))


def test_canonical_scenarios_gain_no_overlay() -> None:
    """The byte-identical law: what compose.yml names stays compose.yml's."""
    for name in ("twin_ops.toml", "chief.toml", "camera_ops.toml"):
        scen = SCENARIOS / name
        assert overlay_text(scenario_vehicles(scen)) == "", f"{name}: gained an overlay"


def test_write_overlay_lands_nothing_for_the_union_fleet(tmp_path: Path) -> None:
    """A canonical `up` must not even touch the overlay path."""
    dest = tmp_path / "fleet.yml"
    assert write_overlay(SCENARIOS / "twin_ops.toml", dest) is None
    assert not dest.exists()


def test_a_stranger_gains_exactly_chiefs_shape(tmp_path: Path) -> None:
    """Generated citizenship is not second-class: same keys, same law.

    Comparing the generated `sparrow` block against compose.yml's own chief
    block (names substituted) is the pin: when chief's shape grows, this
    test fails until the generator grows with it - a silent divergence
    between the hand-written and generated birds is exactly what the
    overlay must never become.
    """
    scen = _scenario(tmp_path, "chief", "sparrow")
    doc = _overlay_doc(scen)
    services = doc["services"]
    assert set(services) == {"sparrow", "truth-sparrow"}

    hand = yaml.safe_load((REPO / "compose.yml").read_text(encoding="utf-8"))
    for gen_name, ref_name in (("sparrow", "chief"), ("truth-sparrow", "truth-chief")):
        gen, ref = services[gen_name], hand["services"][ref_name]
        assert set(gen) == set(ref), f"{gen_name}: service keys diverged from {ref_name}"
        assert set(gen["environment"]) == set(ref["environment"]), f"{gen_name}: env law diverged"
        for key in ("image", "container_name", "network_mode", "working_dir", "depends_on"):
            gen_v = str(gen[key]).replace("sparrow", "chief")
            assert gen_v == str(ref[key]), f"{gen_name}.{key} != {ref_name}'s"


def test_truth_gateway_gets_the_block_index(tmp_path: Path) -> None:
    """The gateway's --instance IS the port slot; block order decides it."""
    scen = _scenario(tmp_path, "chief", "deputy", "sparrow")
    doc = _overlay_doc(scen)
    cmd = doc["services"]["truth-sparrow"]["command"]
    assert cmd == "/opt/engine/venv/bin/python -m sim.truth_gateway --instance 2 --name sparrow"


def test_the_overlay_names_the_env_the_launcher_exports(tmp_path: Path) -> None:
    """One port authority: the bird reads <NAME>_BEACON, as fleet.sh exports it."""
    text = overlay_text(scenario_vehicles(_scenario(tmp_path, "sparrow")))
    for var in ("SPARROW_BEACON", "SPARROW_UPLINK", "SPARROW_SENSOR", "SPARROW_CMD"):
        assert f"${{{var}:-}}" in text, f"overlay lost the launcher's {var}"
    assert "ORRERY_PLANE_SPARROW" in text  # the plane law, same scheme as chief


@pytest.mark.parametrize(
    ("name", "phrase"),
    [
        ("world", "machinery"),
        ("truth-sparrow", "machinery"),
        ("mission", "machinery"),
        ("Sparrow", "legal service name"),
        ("deputy-shadow", "beacon"),
        ("chief_two", "beacon"),
    ],
)
def test_bad_names_refuse_with_a_sentence(tmp_path: Path, name: str, phrase: str) -> None:
    """Reserved, illegal and collision names all die at the door, naming the why."""
    scen = _scenario(tmp_path, name)
    with pytest.raises(ValueError, match=phrase):
        unknown(scenario_vehicles(scen))


def test_a_digit_first_name_is_a_legal_bird(tmp_path: Path) -> None:
    """`9lives` starts with a digit yet names a sane container: it flies."""
    strangers = unknown(scenario_vehicles(_scenario(tmp_path, "9lives")))
    assert [v.name for v in strangers] == ["9lives"]


def test_the_cli_is_a_door_not_a_crash(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """fleet.sh grades the exit code: refusal is REFUSE, with the cure on stderr."""
    scen = _scenario(tmp_path, "world")
    assert main(["--scenario", str(scen)]) == REFUSE
    assert "machinery" in capsys.readouterr().err


def test_a_stranger_alone_still_flies_the_law(tmp_path: Path) -> None:
    """A one-bird scenario (the first bird) is a legal fleet: overlay, no refusals."""
    scen = _scenario(tmp_path, "sparrow")
    strangers = unknown(scenario_vehicles(scen))
    assert [v.name for v in strangers] == ["sparrow"]
    doc = _overlay_doc(scen)
    assert doc["services"]["sparrow"]["environment"]["ORRERY_VEHICLE"] == "sparrow"
    dest = tmp_path / "out" / "fleet.yml"
    assert write_overlay(scen, dest) == dest
    # bytes-stable: the second call rewrites nothing
    before = dest.read_bytes()
    assert write_overlay(scen, dest) == dest
    assert dest.read_bytes() == before
