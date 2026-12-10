"""The static compose.yml carries the fleet's service contract and is hand-editable.

These tests pin what must survive any edit: the container naming the teardown
matches, the root-only resolver chain, the sync dependency every engine service
has, pinned volumes, host networking, and COSMOS staying out.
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


def test_the_shipped_services_are_the_twin_yard() -> None:
    """Services: two inits, chief/deputy pairs, one world; no renderer service.
    
    The scene generator is a host process scripts/renderer.sh stages: no image, no
    X server, no licensed mount.
    """
    assert set(SERVICES) == {
        "mission",
        "sync",
        "chief",
        "deputy",
        "truth-chief",
        "truth-deputy",
        "world",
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
    assert SERVICES["mission"]["user"] != "0:0"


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
    for name in ENGINE - {"sync"}:
        assert SERVICES[name]["user"] != "0:0", name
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


def test_the_scene_socket_has_no_service_in_this_document() -> None:
    """The compose document has no renderer service and no trace of one.
    
    The scene generator is a host process the launcher stages; the world keeps one
    environment line naming which generator wrote its record (empty when no camera
    world is up).
    """
    assert "camera" not in SERVICES, "the renderer is staged by scripts/renderer.sh, not composed"
    text = (REPO / "compose.yml").read_text()
    # What a renderer service would need, named by shape rather than name: an
    # image, a read-only mount of a fetched unpack, an X server, and a profiles
    # block. A re-add trips on one of these whatever it is called.
    for retired in ("orrery-viz", "viz.Dockerfile", "xvfb-run", "Xvfb", "profiles:"):
        assert retired not in text, f"{retired} belongs to the renderer that used to live here"
    world = SERVICES["world"]["environment"]
    assert world["ORRERY_RENDERER_RECORD"] == "${ORRERY_RENDERER_RECORD:-}"


def test_the_staged_renderer_is_a_swept_host_process() -> None:
    """scripts/renderer.sh stages the generator as a host process the launcher cleans.
    
    A world with [[camera]] gets a generator, a world without one gets nothing. The
    generator binds the scene socket and waits, so the script never connects to it:
    readiness is read from the kernel's socket table, a fact about its own bind;
    a probe connection while the world waits would poison its latch. A listener
    that is not ours is refused before anything starts.
    
    The pidfile and record sit beside the fleet's other state and are removed on
    `down`: a renderer that outlives its world answers the next run with a stale
    scene. What ran is written down.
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

    door = (REPO / "scripts" / "fleet.sh").read_text()
    assert 'RENDERER="${RENDERER:-scryer}"' in door, "the scene socket has one answerer"
    assert 'bash "$REPO/scripts/renderer.sh" stage' in door, "the launcher stages the scene generator with the world"
    assert 'bash "$REPO/scripts/renderer.sh" down' in door, "and takes it down with the world"
    assert "COMPOSE_PROFILES" not in door, "there is no profile left to attach for a camera"


def test_volumes_are_declared_and_name_pinned() -> None:
    """Undeclared volumes make compose reject the document.
    
    Unpinned names get the project prefix, so each project would rebuild its own
    engine venv.
    """
    for vol in ("orrery-bsk-venv", "orrery-bsk-eds"):
        assert DOC["volumes"][vol]["name"] == vol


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
    """Parse and interpolate compose.yml with the real parser; requires docker."""
    subprocess.run(
        ["docker", "compose", "-f", str(REPO / "compose.yml"), "config", "--quiet"],
        check=True,
        capture_output=True,
        timeout=60,
    )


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
        env={**os.environ, "ORRERY_FACTORY_VEHICLES": "sparrow"},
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
