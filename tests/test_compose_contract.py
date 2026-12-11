"""The static compose.yml carries the fleet's service contract and is hand-editable.

These tests pin what must survive any edit: the container naming the teardown
matches, the root-only resolver chain and the host ids every other service must
name rather than default, the sync dependency every engine service has, pinned
volumes, host networking, and COSMOS staying out.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((REPO / "compose.yml").read_text())
SERVICES = DOC["services"]
ENGINE = {"sync", "truth-chief", "truth-deputy", "world"}
# Compose requires the host ids rather than defaulting them, so every real-parser call
# names them the way scripts/fleet.sh does.
IDS = {**os.environ, "ORRERY_UID": str(os.getuid()), "ORRERY_GID": str(os.getgid())}
NO_IDS = {k: v for k, v in os.environ.items() if k not in ("ORRERY_UID", "ORRERY_GID")}


def requires_host_ids(user: str) -> bool:
    """The service names the host ids and offers no root fallback."""
    return ":?" in user and ":-0" not in user


def test_the_shipped_services_are_the_twin_yard() -> None:
    """Services: two inits, chief/deputy pairs, one world, one scene generator.

    `render` is the generator the cameras fly on, built at the commit scryer.lock
    pins: no X server, no licensed mount, and nothing depends on it.
    """
    assert set(SERVICES) == {
        "mission",
        "sync",
        "chief",
        "deputy",
        "truth-chief",
        "truth-deputy",
        "world",
        "render",
    }


def test_the_cold_start_lives_in_this_document() -> None:
    """Both images build from their Dockerfiles; both inits finish before the fleet.

    A cold clone plus `docker compose up` must boot a fleet: the images arrive by
    `build:`, the mission by the mission service, the Python world by sync, and
    nothing that consumes them starts before they finish.
    """
    assert SERVICES["mission"]["build"]["dockerfile"] == "cfs.Dockerfile"
    assert SERVICES["sync"]["build"]["dockerfile"] == "basilisk.Dockerfile"
    mission_cmd = SERVICES["mission"]["command"]
    assert mission_cmd[:2] == ["bash", "-c"] and len(mission_cmd) == 3
    for step in ("scripts/fetch_cfs.sh", "./build.sh"):
        assert step in mission_cmd[2]
    done = {"condition": "service_completed_successfully"}
    for name in ("chief", "deputy"):
        assert SERVICES[name]["depends_on"] == {"mission": done}, name
    for name in ("truth-chief", "truth-deputy", "world"):
        assert SERVICES[name]["depends_on"] == {"sync": done}, name
    # the mission builds INTO this checkout, so it writes the host's files
    assert requires_host_ids(SERVICES["mission"]["user"]), "a root mission build is root-owned"


def test_container_names_follow_the_convention_the_yard_sweeps_on() -> None:
    """Every container the fleet owns is named orrery-*."""
    for svc in SERVICES.values():
        assert str(svc["container_name"]).startswith("orrery-")
    assert SERVICES["world"]["container_name"] == "orrery-world"


def test_the_resolver_is_the_only_root_and_its_chain_reaches_bash_whole() -> None:
    """Root builds, host UID owns: the chain must be one bash -c script.

    A string command at an ENTRYPOINT-less image is argv, not shell: an
    `a && b` chain would run only `a` and exit 0 regardless.
    """
    sync = SERVICES["sync"]
    assert sync["user"] == "0:0"
    assert "depends_on" not in sync
    cmd = sync["command"]
    assert isinstance(cmd, list) and cmd[:2] == ["bash", "-c"] and len(cmd) == 3
    for step in ("uv sync --frozen", "edslink/build.sh", "chown -R"):
        assert step in cmd[2]
    for name in set(SERVICES) - {"sync"}:
        assert requires_host_ids(SERVICES[name]["user"]), name
    for name in ENGINE - {"sync"}:
        assert SERVICES[name]["depends_on"] == {
            "sync": {"condition": "service_completed_successfully"}
        }, name


def test_ports_arrive_through_the_environment_with_stock_defaults() -> None:
    """fleet.sh exports the derived port numbers; the file defaults to twin_ops."""
    env = SERVICES["chief"]["environment"]
    assert env["ORRERY_TLM_PORT"] == "${CHIEF_BEACON:-5050}"
    assert env["ORRERY_ZMQ_SENSOR_ENDPOINT"] == "tcp://127.0.0.1:${CHIEF_SENSOR:-5580}"
    env = SERVICES["deputy"]["environment"]
    assert env["ORRERY_TLM_PORT"] == "${DEPUTY_BEACON:-5052}"
    assert env["ORRERY_ZMQ_CMD_ENDPOINT"] == "tcp://127.0.0.1:${DEPUTY_CMD:-5601}"


def test_the_world_takes_scenario_duration_and_fit_knobs_from_the_environment() -> None:
    """The launcher passes scenario and fit knobs; the defaults fly the stock twin world."""
    cmd = SERVICES["world"]["command"]
    assert "${ORRERY_SCENARIO:-/work/sim/scenarios/twin_ops.toml}" in cmd
    assert "--duration ${ORRERY_DURATION:-600}" in cmd
    # Pace is a switch, not a hard-coded brake: unset keeps 1x watch mode, an
    # EMPTY value runs the world flat out, which is what scripts/mission.sh asks
    # for because its claims are in sim seconds. The no-colon form is load-bearing:
    # `${VAR:-x}` would treat empty as unset.
    assert "--zmq ${ORRERY_PACE_ARG---pace}" in cmd
    assert "${ORRERY_FIT_ARGS:-}" in cmd


def test_the_scene_generator_is_composed_from_the_pin() -> None:
    """`render` is in the document, built from docker/render.Dockerfile.

    It is not an init service and nothing depends on it: the door stages it only for
    a scenario carrying [[camera]]. It OWNS the scene socket - binds tcp/5556, the
    world connects out - so readiness is its own bind and no service can wait on it.
    Host networking is what lets a world on the host stack reach that bind.
    """
    render = SERVICES["render"]
    assert render["image"] == "orrery-render:dev"
    assert render["build"]["dockerfile"] == "render.Dockerfile"
    assert render["network_mode"] == "host"
    assert "depends_on" not in render, "the door stages the generator; nothing waits on its bind"
    assert "profiles" not in render, (
        "a camera world asks for the service, it is not hidden behind one"
    )
    assert render["command"][:2] == ["--bind", "tcp://127.0.0.1:${CHIEF_VIZ:-5556}"]
    assert render["command"][2:] == ["--assets", "/opt/scryer/assets"]
    assert any(v.endswith(":/state") for v in render["volumes"]), (
        "a harness that asks for the frames it was served reads them back from /state"
    )
    text = (REPO / "compose.yml").read_text()
    # What the retired licensed player needed, named by shape rather than name: an
    # image of its own, a read-only mount of a fetched unpack, an X server.
    for retired in ("orrery-viz", "viz.Dockerfile", "xvfb-run", "Xvfb", "profiles:"):
        assert retired not in text, f"{retired} belongs to the renderer that used to live here"
    world = SERVICES["world"]["environment"]
    assert world["ORRERY_RENDERER_RECORD"] == "${ORRERY_RENDERER_RECORD:-}"


def test_the_render_image_builds_the_generator_the_lock_pins() -> None:
    """The build stage is a toolchain; the runtime layer is a loader and an ICD.

    Headless is not device-free: Vulkan needs a loader plus an ICD, so the runtime
    stage carries Mesa's software rasterizer and a machine with no GPU still draws.
    A device override is a separate overlay file, never an edit to this service.
    """
    text = (REPO / "docker" / "render.Dockerfile").read_text()
    assert text.count("FROM ") == 2, "the Rust toolchain stays out of the layer every seat pulls"
    assert "mesa-vulkan-drivers" in text, "no GPU is a working configuration, not a refusal"
    assert "libvulkan1" in text, "the loader is what makes the binary runnable at all"
    assert "cargo build --release --locked" in text, "the crate's own Cargo.lock is the build"
    assert 'ENTRYPOINT ["/usr/local/bin/scryer"]' in text
    for device in ("docker/render-dri.yml", "docker/render-nvidia.yml"):
        assert (REPO / device).is_file(), f"{device} is how a seat asks for its own GPU"


def test_the_staged_renderer_is_swept_whatever_runs_it() -> None:
    """scripts/renderer.sh stages the generator and its teardown, image or host.

    A world with [[camera]] gets a generator, a world without one gets nothing. The
    generator binds the scene socket and waits, so the script never connects to it:
    readiness is read from the kernel's socket table, a fact about its own bind;
    a probe connection while the world waits would poison its latch. A listener
    that is not ours is refused before anything starts.

    Both backends are swept and both write a record beside the fleet's other state:
    a renderer that outlives its world answers the next run with a stale scene, and
    a record naming a generator that draws nothing is a lie a manifest repeats.
    """
    script = (REPO / "scripts" / "renderer.sh").read_text()
    assert r"\[\[camera\]\]" in script, "a world without a camera stages no renderer"
    assert "already has a listener" in script, "a squatter on the scene socket is refused"
    assert "/dev/tcp" not in script, "no probe connection: the socket is OURS to bind"
    assert "ss -tln" in script, "readiness is our own bind, read from the socket table"
    assert "fleet_${stem}_renderer.pid" in script, "orrery owns the pid it starts"
    assert "fleet_${stem}_renderer.json" in script, "what ran is written where /state reaches it"
    assert "${file%.pid}.json" in script, "a record outliving its renderer is a lie"
    assert "cargo build --release -p scryer" in script, "a cold machine gets the fixing command"
    assert '--bind "tcp://127.0.0.1:$PORT"' in script, "the URI is colon-form"
    assert "--assets" in script, "bodies and maps come from the generator's own assets"
    assert "VK_ICD_FILENAMES" in script, "a box with no GPU is told what a box with no GPU needs"

    # the container backend: the same four rules, one service instead of a pid
    assert "$COMPOSE stop render" in script, "a container renderer is swept on `down` too"
    assert "fleet_*_renderer.json" in script, "a container record is swept with its container"
    assert 'command -v "${COMPOSE%% *}"' in script, (
        "a seat with no runtime still clears its records"
    )
    assert "logs --tail" in script, "a generator that binds nothing says why in its own words"
    assert "org.opencontainers.image.revision" in script, "the record names the commit it drew from"

    door = (REPO / "scripts" / "fleet.sh").read_text()
    assert 'RENDERER="${RENDERER:-scryer}"' in door, "the scene socket has one answerer"
    assert 'bash "$REPO/scripts/renderer.sh" stage' in door, (
        "the launcher stages the scene generator with the world"
    )
    assert 'bash "$REPO/scripts/renderer.sh" down' in door, "and takes it down with the world"
    assert "COMPOSE_PROFILES" not in door, "there is no profile left to attach for a camera"


def test_volumes_are_declared_and_name_pinned() -> None:
    """Undeclared volumes make compose reject the document.

    Unpinned names get the project prefix, so each project would rebuild its own
    engine venv.
    """
    for vol in ("orrery-bsk-venv", "orrery-bsk-eds"):
        assert DOC["volumes"][vol]["name"] == vol


def test_the_kernel_cache_is_warmed_where_every_engine_reads_it() -> None:
    """A second gravity body is unbuildable without ephemeris kernels on disk.

    ``sync`` fetches Basilisk's default set into the venv volume before anything
    else starts (``sim/kernels.py``), and every service that runs the engine's
    python reads the SAME path: those containers run with ``HOME=/tmp``, so
    pooch's default cache is container-local and each `up` would re-download the
    ephemeris - or fail outright with no network. One path, warmed once, by the
    service that already owns the volume; the volume is mounted at both ends,
    which is what makes sync's fetch the world's read.
    """
    sync = SERVICES["sync"]
    assert "sim.kernels" in " ".join(sync["command"]), "sync no longer warms the kernels"
    cache = "/opt/engine/support_data"
    assert sync["environment"]["BSK_SUPPORT_DATA_CACHE"] == cache
    readers = [
        (name, svc)
        for name, svc in SERVICES.items()
        if "/opt/engine/venv/bin/python" in " ".join(map(str, svc.get("command") or []))
    ]
    assert readers, "no service runs the engine's python"
    for name, svc in readers:
        env = svc.get("environment") or {}
        assert env.get("BSK_SUPPORT_DATA_CACHE") == cache, f"{name} reads another cache"
        # the cache rides the venv volume, so a fetch by sync is a read for them
        assert any("/opt/engine" in str(v) for v in svc.get("volumes", [])), f"{name} cannot see it"


def test_every_service_shares_the_host_network_like_the_launcher_did() -> None:
    """The fleet speaks on well-known ports; network isolation would stop it."""
    for svc in SERVICES.values():
        assert svc["network_mode"] == "host"


def test_cosmos_is_absent_from_the_yard_document() -> None:
    """The station is its own pinned world (cosmos.lock), never a service."""
    text = (REPO / "compose.yml").read_text().lower()
    for svc in SERVICES.values():
        assert "cosmos" not in str(svc).lower()
        assert "openc3" not in str(svc).lower()
    assert "image:" in text  # sanity: services exist to inspect


def test_compose_itself_accepts_the_document() -> None:
    """Parse and interpolate compose.yml with the real parser; requires docker.

    Both faces of the host-id rule: with the ids the document configures, and without
    them it refuses, because a document that defaults them builds as root into the
    checkout it is standing in.
    """
    subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--quiet"],
        check=True,
        capture_output=True,
        timeout=60,
        env=IDS,
    )
    refused = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--quiet"],
        capture_output=True,
        text=True,
        timeout=60,
        env=NO_IDS,
    )
    assert refused.returncode != 0, "compose.yml defaulted the host ids"
    assert "ORRERY_UID" in refused.stderr + refused.stdout


def test_bash_actually_sees_the_loop_compose_does_not_eat_it() -> None:
    """Grade what the container's bash receives, not what the document says.

    Compose interpolates a bare `$v` into nothing at config time and escapes a
    literal `$` as `$$` in the config output; that escaped form is the single `$`
    bash wakes with.
    """
    out = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env={**IDS, "ORRERY_FACTORY_VEHICLES": "sparrow"},
    )
    assert 'The "v" variable is not set' not in out.stderr
    doc = json.loads(out.stdout)
    script = doc["services"]["mission"]["command"][2]
    assert "for v in $$ORRERY_FACTORY_VEHICLES" in script
    assert 'ORRERY_VEHICLE="$$v"' in script


def test_the_factory_face_mounts_each_birds_plane_and_builds_planes_by_name() -> None:
    """ORRERY_FACTORY fan-out, pinned as a document fact.

    The mission init loops over the vehicles its launcher names (an empty
    environment means the all-parts union, the unchanged default face), and each
    craft's service mounts ${ORRERY_PLANE_<BIRD>} OVER the shared build path: the
    container-visible world does not change, only whose build output answers at
    that path. The defaults are the union, so an unset environment leaves this
    document's behavior byte-identical.
    """
    mission = SERVICES["mission"]
    assert mission["environment"]["ORRERY_FACTORY_VEHICLES"] == "${ORRERY_FACTORY_VEHICLES:-}"
    script = mission["command"][2]
    assert "for v in $$ORRERY_FACTORY_VEHICLES" in script
    assert 'ORRERY_VEHICLE="$$v"' in script
    assert "else ./build.sh all; fi" in script  # the union remains the fallback
    for bird in ("chief", "deputy"):
        vols = SERVICES[bird]["volumes"]
        assert "${ORRERY_REPO:-.}:/work" in vols, f"{bird} lost the repo mount"
        plane = next(v for v in vols if v.endswith(":/work/cfs_mission/mission/build"))
        assert plane.startswith(f"${{ORRERY_PLANE_{bird.upper()}:-./cfs_mission/mission/build}}")
