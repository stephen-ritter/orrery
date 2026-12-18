"""compose.yml service contract.

compose.yml is a fixed set of long-running services: nothing in it names a scenario or a
spacecraft, every image builds from the repository, and the link service publishes the
ground ports of every slot. COSMOS is not part of it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from sim.fleet import ports

REPO = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((REPO / "compose.yml").read_text())
SERVICES = DOC["services"]
FSW = sorted(name for name in SERVICES if re.fullmatch(r"fsw-\d+", name))


def _compose_available() -> bool:
    """Whether ``docker compose`` runs on this host."""
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "compose", "version"], capture_output=True, check=False, timeout=30
    )
    return probe.returncode == 0


needs_compose = pytest.mark.skipif(
    not _compose_available(), reason="docker compose is not available on this host"
)


def _published(service: dict) -> set[int]:
    out: set[int] = set()
    for spec in service.get("ports", []):
        host = str(spec).split(":")[0]
        low, _, high = host.partition("-")
        out.update(range(int(low), int(high or low) + 1))
    return out


def test_the_services_are_fixed_and_name_no_scenario() -> None:
    """compose.yml holds the seven kinds of service and no spacecraft or scenario names."""
    assert {"control", "console", "firmware", "world", "link", "render"} <= set(SERVICES)
    assert FSW, "no flight computer: no spacecraft could fly"
    text = yaml.safe_dump(SERVICES)
    for word in ("chief", "deputy", "pair_ops", ".toml"):
        assert word not in text, f"compose.yml names {word!r}: it must not change per scenario"


def test_every_image_builds_from_the_repository() -> None:
    """Each service's image has a build section rooted at the repository."""
    for name, service in SERVICES.items():
        build = service.get("build")
        assert build, f"{name} has no build section: `docker compose build` would skip it"
        assert build["context"] == ".", f"{name} builds outside the repository"
        assert (REPO / build["dockerfile"]).is_file(), f"{name}'s Dockerfile is missing"


def test_no_service_reaches_the_container_runtime() -> None:
    """No service mounts the Docker socket: nothing starts containers at run time."""
    for name, service in SERVICES.items():
        for volume in service.get("volumes", []):
            assert "docker.sock" not in str(volume), f"{name} can drive the container runtime"
        assert service.get("network_mode") != "host", f"{name} leaves the service network"


def test_the_link_service_publishes_every_slot_s_ground_ports() -> None:
    """The link service publishes each slot's downlink, uplink and CFDP; flight computers none."""
    want = set()
    for name in FSW:
        env = SERVICES[name]["environment"]
        index, slots = int(env["ORRERY_FSW_INDEX"]), int(env["ORRERY_FSW_SLOTS"])
        assert name == f"fsw-{index}", f"{name} claims index {index}"
        for slot in range(index * slots, (index + 1) * slots):
            want |= {ports(slot).downlink, ports(slot).uplink, ports(slot).cfdp}
        assert _published(SERVICES[name]) == set(), f"{name} publishes ports it must not"
    assert _published(SERVICES["link"]) == want, "the link service publishes the wrong ports"


def test_control_knows_every_flight_computer() -> None:
    """ORRERY_FSW_URLS lists every fsw service, so control can place every slot."""
    urls = SERVICES["control"]["environment"]["ORRERY_FSW_URLS"].split(",")
    assert sorted(u.split("//")[1].split(":")[0] for u in urls) == FSW


def test_the_world_publishes_the_truth_ports_of_every_slot() -> None:
    """COSMOS reads truth from the world's gateways, one TCP port per slot."""
    slots = sum(int(SERVICES[n]["environment"]["ORRERY_FSW_SLOTS"]) for n in FSW)
    want = {ports(slot).truth_tcp for slot in range(slots)}
    assert want <= _published(SERVICES["world"]), "a spacecraft's truth is unreachable"


def test_cosmos_is_absent_from_the_stack_document() -> None:
    """COSMOS is not a compose service; it is pinned by cosmos.lock."""
    assert not any("cosmos" in name or "openc3" in name for name in SERVICES)


@needs_compose
def test_compose_itself_accepts_the_documents() -> None:
    """Docker compose accepts compose.yml alone and with each of its overlays."""
    for files in (
        ["compose.yml"],
        ["compose.yml", "compose.dev.yml", "compose.gpu.yml"],
    ):
        args = [arg for f in files for arg in ("-f", f)]
        result = subprocess.run(
            ["docker", "compose", *args, "config", "--quiet"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, f"compose refused {files}: {result.stderr}"
