"""A scenario's COSMOS setup zip: the plugin gem, the CFDP plugin.txt and the README."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

from codegen import cosmos_bundle

PAIR = Path(__file__).resolve().parents[1] / "sim" / "scenarios" / "pair_ops.toml"


def _plugin_txt(gem: bytes) -> str:
    with tarfile.open(fileobj=io.BytesIO(gem)) as outer:
        data = outer.extractfile("data.tar.gz")
        assert data is not None
        with tarfile.open(fileobj=io.BytesIO(data.read()), mode="r:gz") as inner:
            member = inner.extractfile("plugin.txt")
            assert member is not None
            return member.read().decode()


def test_the_zip_holds_the_gem_the_cfdp_plugin_txt_and_the_readme() -> None:
    """Every file COSMOS needs is in the zip; the orrery plugin asks for the host it dials."""
    z = zipfile.ZipFile(io.BytesIO(cosmos_bundle.bundle(PAIR)))
    names = z.namelist()
    gems = [n for n in names if n.endswith(".gem")]
    assert len(gems) == 1 and gems[0].startswith("openc3-cosmos-orrery-pair_ops-slot0-"), names
    assert {"cfdp-plugin.txt", "README.txt"} <= set(names), names
    plugin = _plugin_txt(z.read(gems[0]))
    assert "VARIABLE link_host host.docker.internal" in plugin
    assert "VARIABLE truth_host host.docker.internal" in plugin
    assert (
        "tcpip_client_interface.py <%= link_host %>"
        " <%= port_uplink_chief %> <%= port_downlink_chief %> 10.0" in plugin
    )
    assert "VARIABLE port_uplink_chief 5051\nVARIABLE port_downlink_chief 5050\n" in plugin
    assert "VARIABLE port_truth_chief 5150" in plugin
    assert "TARGET TRUTH_CHIEF <%= truth_chief %>" in plugin
    cfdp = z.read("cfdp-plugin.txt").decode()
    assert "tcpip_client_interface.rb host.docker.internal 5060 5060" in cfdp, cfdp
    readme = z.read("README.txt").decode()
    assert "Set the link_host variable" in readme
    assert "SAT_CHIEF_INT            5051 (commands), 5050 (telemetry)" in readme
    assert "sat_chief                SAT_CHIEF" in readme


def test_without_truth_the_plugin_and_readme_carry_flight_targets_only() -> None:
    """No TRUTH_ target, interface or port when truth is left out."""
    z = zipfile.ZipFile(io.BytesIO(cosmos_bundle.bundle(PAIR, truth=False)))
    gem = next(n for n in z.namelist() if n.endswith(".gem"))
    assert "TRUTH_CHIEF" not in _plugin_txt(z.read(gem))
    assert "port_truth_" not in _plugin_txt(z.read(gem)), "a truth port with no truth target"
    assert "TRUTH_" not in z.read("README.txt").decode()


def test_a_run_at_a_slot_base_gets_that_blocks_ports() -> None:
    """The plugin, the CFDP plugin.txt and the README follow the run's first slot."""
    z = zipfile.ZipFile(io.BytesIO(cosmos_bundle.bundle(PAIR, slot_base=3)))
    gem = next(n for n in z.namelist() if n.endswith(".gem"))
    plugin = _plugin_txt(z.read(gem))
    assert "VARIABLE port_uplink_chief 5057\nVARIABLE port_downlink_chief 5056\n" in plugin
    assert "host.docker.internal 5303 5303" in z.read("cfdp-plugin.txt").decode()
    assert (
        "SAT_CHIEF_INT            5057 (commands), 5056 (telemetry)"
        in z.read("README.txt").decode()
    )
