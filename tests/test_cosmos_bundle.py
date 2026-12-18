"""A scenario's COSMOS setup zip: the plugin gem, the CFDP plugin.txt and the README."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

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
    """Every file COSMOS needs is in the zip, and the host given reaches every interface."""
    z = zipfile.ZipFile(io.BytesIO(cosmos_bundle.bundle(PAIR, "10.1.2.3")))
    names = z.namelist()
    gems = [n for n in names if n.endswith(".gem")]
    assert len(gems) == 1 and gems[0].startswith("openc3-cosmos-orrery-"), names
    assert {"cfdp-plugin.txt", "README.txt"} <= set(names), names
    plugin = _plugin_txt(z.read(gems[0]))
    assert "VARIABLE ground_host 10.1.2.3" in plugin
    assert "TARGET TRUTH_CHIEF TRUTH_CHIEF" in plugin
    cfdp = z.read("cfdp-plugin.txt").decode()
    assert "tcpip_client_interface.rb 10.1.2.3 5060 5060" in cfdp, cfdp
    readme = z.read("README.txt").decode()
    assert "SAT_CHIEF_INT            10.1.2.3:5051 (commands), :5050 (telemetry)" in readme


def test_without_truth_the_plugin_and_readme_carry_flight_targets_only() -> None:
    """No TRUTH_ target, interface or port when truth is left out."""
    z = zipfile.ZipFile(io.BytesIO(cosmos_bundle.bundle(PAIR, truth=False)))
    gem = next(n for n in z.namelist() if n.endswith(".gem"))
    assert "TRUTH_CHIEF" not in _plugin_txt(z.read(gem))
    assert "TRUTH_" not in z.read("README.txt").decode()


@pytest.mark.parametrize("host", ["", "a b", "<%= x %>", "x" * 254, 'h"'])
def test_a_host_that_is_not_a_name_or_address_is_refused(host: str) -> None:
    """The host goes into plugin.txt, so only name and address characters pass."""
    with pytest.raises(ValueError, match="not a host name or address"):
        cosmos_bundle.bundle(PAIR, host)
