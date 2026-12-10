"""The scene generator's pin: scryer.lock holds the version, and this module enforces it.

A frame from a camera is evidence about the program that drew it, so the generator
is a versioned part of a flight, not a tool a seat happens to have. scryer publishes
no tags, which makes the commit the only version fact available and the reason the
pin must be a full 40-hex commit: a branch name would move under a rebuild and
silently change what every camera draws.

The rules tested here are the ones that keep the lock the only copy of that fact:

* the lock parses, names a 40-hex commit, and the home is an https clone URL;
* neither the Dockerfile nor the build script carries a copy of the commit, so an
  edited pin cannot be ignored by a build that reused a cached ARG line;
* the build takes the pin as build args and checks the checkout against it, and the
  paths the lock calls required are the paths the build actually checks;
* the door stages the image by default, so a machine with no Rust toolchain and no
  scryer checkout still flies cameras.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "scryer.lock"
DOCKERFILE = REPO / "docker" / "render.Dockerfile"
IMAGE_SH = REPO / "scripts" / "image.sh"
RENDERER_SH = REPO / "scripts" / "renderer.sh"
FLEET_SH = REPO / "scripts" / "fleet.sh"


def _lock_field(field: str) -> str:
    match = re.search(rf'^{field}\s*=\s*"([^"]*)"', LOCK.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"{field} is not a quoted key in scryer.lock"
    return match.group(1)


def _required_paths() -> list[str]:
    text = LOCK.read_text(encoding="utf-8")
    block = text.split("[verify]", 1)
    assert len(block) == 2, "scryer.lock names no [verify] paths: the pin would build anything"
    return re.findall(r'^\s*"([^"]+)",$', block[1], re.MULTILINE)


# --- the lock file itself -----------------------------------------------------


def test_the_lock_names_a_full_commit_at_an_https_home() -> None:
    """No tags upstream means the commit is the only version fact, so it is full."""
    assert re.fullmatch(r"[0-9a-f]{40}", _lock_field("commit")), "a short pin is a moving pin"
    assert _lock_field("repository").startswith("https://github.com/"), (
        "a pin a fresh machine cannot clone unattended is not a pin"
    )


def test_the_required_paths_are_a_generator_and_its_assets() -> None:
    """The check proves the clone holds something buildable and drawable."""
    paths = _required_paths()
    assert "Cargo.lock" in paths, "an unlocked build resolves dependencies the yard never ran"
    assert "crates/scryer/src/main.rs" in paths, "the lock's binary must be in the tree"
    assert "assets/MANIFEST" in paths, "a generator with no bodies draws a blank sky"


# --- the pin stays in one file ------------------------------------------------


def test_neither_build_file_copies_the_commit() -> None:
    """A second copy of the pin is a second thing to forget to edit."""
    for path in (DOCKERFILE, IMAGE_SH):
        cited = re.findall(r"\b[0-9a-f]{40}\b", path.read_text(encoding="utf-8"))
        assert not cited, f"{path.name} hard-codes {cited[0]}: scryer.lock is the version"


def test_the_build_takes_the_pin_as_args_and_checks_the_checkout() -> None:
    """The lock is read by the script and passed in; the clone proves it landed."""
    image = IMAGE_SH.read_text(encoding="utf-8")
    assert "scryer_pin commit" in image, "the build reads the commit from scryer.lock"
    assert '--build-arg "SCRYER_REV=$scryer_rev"' in image, "the lock reaches the build"
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^ARG SCRYER_REV$", dockerfile, re.MULTILINE), (
        "an ARG default here is a pin that survives an edited lock"
    )
    assert 'rev-parse HEAD)" = "$SCRYER_REV"' in dockerfile, "a checkout off the pin is a failure"
    for path in _required_paths():
        assert path in dockerfile, f"scryer.lock requires {path}; the build never looks for it"


# --- the door's default is the image -----------------------------------------


def test_the_image_is_the_default_generator_and_the_host_build_is_named() -> None:
    """A cold machine renders because the default needs nothing but docker."""
    renderer = RENDERER_SH.read_text(encoding="utf-8")
    assert 'BACKEND="${RENDERER_BACKEND:-container}"' in renderer, (
        "the default backend must be the one the image carries"
    )
    assert 'RENDER_IMAGE="${RENDER_IMAGE:-orrery-render:dev}"' in renderer
    assert "up -d render" in renderer, "the door starts the generator as the composed service"
    assert '"backend":"container"' in renderer and '"device":"%s"' in renderer, (
        "a flight record says which generator and which device drew it"
    )

    door = FLEET_SH.read_text(encoding="utf-8")
    assert "scryer | scryer-host)" in door, "a seat's own build is a named choice, not a fallback"
    assert "export RENDERER_BACKEND=host" in door, "and it reaches the stage through the backend"
