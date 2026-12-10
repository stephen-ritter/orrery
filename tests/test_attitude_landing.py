"""A registered part in a scenario TOML feeds its observer frame.

The quaternion on the ATTSTATE wire is the device's own, scalar-first per Basilisk's
C2EP, and differs from truth by the sigma the same line declared.
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

import sim.forge_scenario as fz
from sim.eds_link import available
from sim.truth_exhibits import _angle_gap_rad, _mrp_to_quat

SCENARIOS = fz.DEFAULT_SCENARIO.parent

_MINIMAL_TOML = """\
[simulation]
duration = 10.0
[simulation.dt]
dynamics = 1.0
fsw = 1.0
[world]
central_body = "earth"
[[spacecraft]]
name = "{name}"
[spacecraft.orbit]
type = "elements"
[spacecraft.orbit.elements]
a = 7.0e6
{extra}"""

_STAR_TAIL = """\
[[spacecraft.sensors]]
type = "starTracker"
name = "st"
sigma_SB = [0.0, 0.0, 0.0]
white_noise = 1.0e-4
"""

# the same part with its noise model omitted: legal TOML, no declared bound
_IDEAL_ST = """\
[[spacecraft.sensors]]
type = "starTracker"
name = "st"
"""


def _write(tmp_path: Path, name: str, extra: str) -> Path:
    path = tmp_path / name
    path.write_text(_MINIMAL_TOML.format(name="sc1", extra=extra), encoding="utf-8")
    return path


def test_one_toml_line_adds_the_registered_part(tmp_path: Path) -> None:
    """One [[spacecraft.sensors]] line puts ATTSTATE on the wire.
    
    The observer topic is keyed from registry/parts.toml; the codec and the consumer
    are shared machinery nothing else had to learn about.
    """
    bare = fz.ForgeScenario(_write(tmp_path, "bare.toml", ""))
    assert not bare.body.has_plant_attitude
    assert "ATTSTATE" not in bare._rig.channels[0].observers

    fitted = fz.ForgeScenario(_write(tmp_path, "st.toml", _STAR_TAIL))
    assert fitted.body.has_plant_attitude
    observers = fitted._rig.channels[0].observers
    # One fitted device feeds two frames: the onboard bundle and the registry
    # opinion frame, published in channel-insertion order.
    assert list(observers) == ["ONBOARD", "ATTSTATE"]


def test_an_undeclared_sigma_stops_the_truth_gate(tmp_path: Path) -> None:
    """A fitted device with no declared noise has no bound to check against.
    
    The acceptance verdicts are multiples of this sigma, so a missing or zero
    white_noise makes both meaningless and declared_sigmas raises. A device that was
    never fitted reports None.
    """
    from sim.truth_exhibits import declared_sigmas

    bare = tmp_path / "bare_sigmas.toml"
    bare.write_text(_MINIMAL_TOML.format(name="sc1", extra=""), encoding="utf-8")
    assert declared_sigmas(bare)["sc1"] == {"gnss": None, "attitude": None, "opnav": None}

    for label, extra in (("ideal", _IDEAL_ST), ("zero", _IDEAL_ST + "white_noise = 0.0\n")):
        path = tmp_path / f"st_{label}.toml"
        path.write_text(_MINIMAL_TOML.format(name="sc1", extra=extra), encoding="utf-8")
        with pytest.raises(ValueError, match=r"sc1/attitude.*white_noise"):
            declared_sigmas(path)


@pytest.mark.skipif(not available(), reason="run edslink/build.sh for the EDS runtime")
def test_attitude_frame_is_the_device_opinion(tmp_path: Path) -> None:
    """ATTSTATE is 48 B plain LE; the quaternion is the device's own, scalar-first.
    
    Read scalar-first against truth the gap is noise; scalar-last it is the attitude
    itself, so the two conventions cannot be confused.
    """
    scenario = fz.ForgeScenario(_write(tmp_path, "st.toml", _STAR_TAIL))
    scenario.run_to(2.0)
    payload = scenario.body.attitude_state_bytes(scenario.body.sim_time_s, 0)
    assert len(payload) == 48, "registry row: SimTimeS + Frame + StqBn[4]"
    _, _, q0, q1, q2, q3 = struct.unpack("<dQ4d", payload)
    q_scalar_first = (q0, q1, q2, q3)

    sigma = tuple(scenario.body.truth().sigma_bn[:3])
    q_truth = _mrp_to_quat(sigma)
    gap = _angle_gap_rad(q_scalar_first, q_truth)
    assert gap < 1.0e-3, f"scalar-first reading does not agree with truth: {gap:.3e} rad"
    assert gap > 1.0e-6, f"an ideal device is an oracle, not a star tracker: {gap:.3e} rad"
    assert gap < 5.0e-4, f"over 3*sqrt(3) sigma of a 1e-4 rad device: {gap:.3e} rad"

    wrong = (q1, q2, q3, q0)  # the scalar-last reading
    assert _angle_gap_rad(wrong, q_truth) > 1.0, (
        "scalar-last accidentally agreed - the pin no longer discriminates"
    )
