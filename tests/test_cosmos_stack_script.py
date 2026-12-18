"""Static checks on scripts/cosmos_stack.sh's plugin install path."""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "cosmos_stack.sh"


def test_the_stack_installs_the_default_plugin() -> None:
    """The script installs pair_ops' plugin through sim.cosmos_ground."""
    text = STACK.read_text(encoding="utf-8")
    assert "sim.cosmos_ground prepare sim/scenarios/pair_ops.toml" in text
    assert "GEM_VERSION" not in text, "the gem version comes from the generated files"


def test_a_failed_install_stops_the_script_before_it_says_serving() -> None:
    """A prepare that fails exits 1; SERVING is printed only after it succeeds."""
    text = STACK.read_text(encoding="utf-8")
    prepare = text.index("sim.cosmos_ground prepare")
    assert "exit 1" in text[prepare : text.index("SERVING")]
    assert text.rstrip().endswith('echo "COSMOS stack up, orrery plugin loaded and SERVING"')
