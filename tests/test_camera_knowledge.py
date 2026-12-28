"""Camera scenarios: OPNAV estimators, OPNAV and CAMSTATE providers, and CAM config frames.

Construction stops before InitializeSimulation, which would block on the renderer handshake.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import horizonOpNav
from Basilisk.utilities import SimulationBaseClass, macros
from bskforge import load_scenario

import sim.forge_scenario as fz
from sim.forge_scenario.camera import OPNAV_NOISE_SF

REPO = Path(__file__).resolve().parents[1]
CAMERA_SCENARIO = REPO / "sim" / "scenarios" / "camera_ops.toml"
PAIR_SCENARIO = REPO / "sim" / "scenarios" / "pair_ops.toml"
TWO_CAMERAS_SCENARIO = REPO / "sim" / "scenarios" / "two_cameras.toml"
FORMATION_CAMERA_SCENARIO = REPO / "sim" / "scenarios" / "formation_camera.toml"
LUNAR_PAIR_SCENARIO = REPO / "sim" / "scenarios" / "lunar_pair.toml"


def build_world(path: Path) -> tuple[Any, list[fz.ForgeBody]]:
    """Build a scenario's bodies and return them with the build context."""
    config = load_scenario(path)
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    return ctx, [
        fz.ForgeBody(
            ctx,
            sc_cfg,
            seed=7,
            gyro_noise_sigma_rads=0.0,
            gyro_bias_rads=np.zeros(3),
        )
        for sc_cfg in config.spacecraft
    ]


def build_bodies(path: Path) -> list[fz.ForgeBody]:
    """Build every body of a scenario without initializing the sim."""
    return build_world(path)[1]


def test_the_camera_world_builds_its_estimators() -> None:
    """A [[camera]] block builds the full estimator chain: camera -> limb -> horizon."""
    (body,) = build_bodies(CAMERA_SCENARIO)
    assert body.has_sim_opnav, "[[camera]] on this spacecraft built no estimators"
    assert body._cameras, "the simulation mounted no camera chain"
    camera_id, module, horizon, _, recorder, image_recorder, store = body._cameras[0]
    assert camera_id == 1
    assert store is None, "this sim declares no record_rate, so no store outlet is built"
    assert module is not None, "the config path writes through this handle"
    assert horizon.planetTarget == fz.OPNAV_PLANET_TARGET == 2, (
        "Earth's celestial index is what the scene's limb findings carry;"
        " another index silently navigates by a different body's radius"
    )
    assert horizon.noiseSF == OPNAV_NOISE_SF > 0, f"pixel noise scale {horizon.noiseSF}"
    assert recorder is not None, "the knowledge output was never recorded"
    assert image_recorder is not None, "the captured monitor was never wired"
    assert body.sim_time_s == 0.0  # built, never run


def test_a_limb_fit_with_the_configured_noise_has_a_finite_covariance() -> None:
    """A limb fit at OPNAV_NOISE_SF publishes a nonzero covariance for a clean limb arc."""
    sim = SimulationBaseClass.SimBaseClass()
    sim.CreateNewProcess("p").addTask(sim.CreateNewTask("t", macros.sec2nano(1)))
    horizon = horizonOpNav.horizonOpNav()
    horizon.noiseSF = OPNAV_NOISE_SF
    horizon.planetTarget = fz.OPNAV_PLANET_TARGET
    sim.AddModelToTask("t", horizon)
    camera = messaging.CameraConfigMsgPayload()
    camera.fieldOfView = 0.5
    camera.resolution = [512, 512]
    limb = messaging.OpNavLimbMsgPayload()
    limb.valid = 1
    limb.numLimbPoints = 200
    angles = np.linspace(0.0, np.pi, 200, endpoint=False)
    arc = np.column_stack([256 + 100 * np.cos(angles), 256 + 100 * np.sin(angles)])
    limb.limbPoints = arc.reshape(-1).tolist()
    inputs = (
        messaging.CameraConfigMsg().write(camera),
        messaging.OpNavLimbMsg().write(limb),
        messaging.NavAttMsg().write(messaging.NavAttMsgPayload()),
    )
    horizon.cameraConfigInMsg.subscribeTo(inputs[0])
    horizon.limbInMsg.subscribeTo(inputs[1])
    horizon.attInMsg.subscribeTo(inputs[2])
    recorder = horizon.opNavOutMsg.recorder()
    sim.AddModelToTask("t", recorder)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(0)
    sim.ExecuteSimulation()
    covariance = np.asarray(recorder.covar_C[-1]).reshape(3, 3)
    assert np.all(np.isfinite(covariance)), f"covariance {covariance}"
    assert np.all(np.diag(covariance) > 0), f"covariance diagonal {np.diag(covariance)}"


def test_the_estimator_is_told_where_the_vehicle_is_pointing() -> None:
    """With no declared estimator, horizonOpNav reads attitude from a truth pass.

    An unwritten NavAttMsg reads as identity attitude and horizonOpNav reports it valid.
    """
    from Basilisk.architecture import messaging
    from Basilisk.utilities import macros

    ctx, (body,) = build_world(CAMERA_SCENARIO)
    _, _, horizon, att_src, *_ = body._cameras[0]
    truth = ctx.modules_by_tag.get(f"{body.name}_opnavTruth")
    assert truth is not None, "the estimator has no attitude source mounted"
    assert horizon.attInMsg.isSubscribedTo(truth.attOutMsg)
    assert horizon.attInMsg.isSubscribedTo(att_src), "the camera carries another message"
    assert not horizon.attInMsg.headerPointer.isWritten, "nothing has ticked yet"

    # The SWIG stub declares this name as both module and class.
    state = messaging.SCStatesMsgPayload()
    state.r_BN_N = [7000e3, 0.0, 0.0]
    state.v_BN_N = [0.0, 7.5e3, 0.0]
    state.sigma_BN = [0.1, -0.2, 0.05]
    body.bundle.sc.scStateOutMsg.write(state, 0, macros.sec2nano(10.0))
    truth.SelfInit()
    truth.Reset(1)
    truth.UpdateState(macros.sec2nano(10.0))

    assert horizon.attInMsg.headerPointer.isWritten, "the estimator read a silent attitude"
    seen = [float(x) for x in horizon.attInMsg.read().sigma_BN]
    assert seen == pytest.approx([0.1, -0.2, 0.05])


def test_a_declared_estimator_replaces_the_truth_pass() -> None:
    """A declared estimator feeds the camera's horizon attitude, and no truth pass is mounted."""
    ctx, bodies = build_world(LUNAR_PAIR_SCENARIO)
    (deputy,) = [body for body in bodies if body._cameras]
    assert deputy.name == "deputy", "the camera of this scenario moved spacecraft"
    _, _, horizon, att_src, *_ = deputy._cameras[0]
    ukf = ctx.modules_by_tag["deputy_ukf"]
    assert horizon.attInMsg.isSubscribedTo(ukf.navStateOutMsg)
    assert horizon.attInMsg.isSubscribedTo(att_src), "the camera carries another message"
    assert f"{deputy.name}_opnavTruth" not in ctx.modules_by_tag


def test_the_camera_line_claims_the_part_in_the_equipment() -> None:
    """A [[camera]] block adds the part to installed_types, and only where the block exists."""
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert "camera" in camera_body.installed_types
    for body in build_bodies(PAIR_SCENARIO):
        assert "camera" in body.installed_types, "pair_ops mounted a rendered camera"


def test_the_opnav_provider_joins_only_the_camera_world() -> None:
    """OPNAV and CAMSTATE join the observer set only where a camera is installed."""
    clock = lambda: (0.0, 0)  # noqa: E731 - the observers only need a clock shape
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    observers = fz.sim_observers(camera_body, clock)
    assert "OPNAV" in observers, "the camera sim publishes no knowledge frame"
    assert "CAMSTATE" in observers, "the camera sim publishes no device-state frame"
    # Both GEO spacecraft in pair_ops mount cameras.
    for body in build_bodies(PAIR_SCENARIO):
        pair = fz.sim_observers(body, clock)
        assert "OPNAV" in pair, "pair_ops mounted the camera but publishes no knowledge frame"
        assert "CAMSTATE" in pair, "the mounted camera must stream its device state"


def test_the_frame_packs_and_reports_silence_before_the_first_render() -> None:
    """Before the first render, OPNAV reports valid=0 with a zero vector."""
    from sim.eds_link import decode_opnav_state

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    payload = camera_body.opnav_state_bytes(1.0, 1)
    assert len(payload) == 72, "the provider packs what the row declares"
    frame = decode_opnav_state(payload)
    assert (frame.sim_time_s, frame.frame) == (1.0, 1)
    assert frame.r_bn_b == (0.0, 0.0, 0.0), "silence is zeros, never a fake fix"
    assert frame.planet_id == fz.OPNAV_PLANET_TARGET
    assert frame.camera_id == 1
    assert not frame.valid and not frame.fault_detected


def test_the_camstate_frame_reports_the_device_as_built() -> None:
    """CAMSTATE packs the camera module's fields, one payload per mounted camera."""
    from sim.eds_link import decode_cam_state

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    payloads = camera_body.cam_state_bytes(1.0, 1)
    assert len(payloads) == 1, "one camera streams one frame per tick"
    payload = payloads[0]
    assert len(payload) == 64, "the provider packs what the row declares"
    frame = decode_cam_state(payload)
    assert (frame.sim_time_s, frame.frame) == (1.0, 1)
    assert frame.camera_id == 1
    assert frame.snapshots == 0, "no pulse was ever asked; the delivery monitor must sit at zero"
    assert camera_body._cameras
    module = camera_body._cameras[0][1]
    assert frame.shutter == int(module.cameraIsOn), "the frame is the module, not an opinion"
    assert frame.render_rate_s == pytest.approx(module.renderRate / 1e9)
    assert frame.captured == 0, "nothing rendered yet, so no capture is reported"
    assert frame.frames_recorded == 0, "a nav-only camera records nothing"


def test_the_store_outlet_streams_every_nth_capture_and_only_once(tmp_path: Path) -> None:
    """The store outlet sends every Nth capture's PNG exactly once, in ordered chunks.

    A capture whose file is not on disk yet is retried on the next publish.
    """
    import struct

    from sim.eds_link import decode_cam_state

    class FakeRecorder:
        """Scripted capture recorder."""

        def __init__(self) -> None:
            self.timeTag: list[float] = []

        def clear(self) -> None:
            self.timeTag = []

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert camera_body._cameras
    fake = FakeRecorder()
    camera = list(camera_body._cameras[0])
    camera[5] = fake  # scripted capture recorder: no renderer
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    camera[6] = {
        "mode": "cadence",
        "rate": 2,
        "dir": store_dir,
        "sent": set(),
        "count": 0,
        # Trigger keys are required even in cadence mode.
        "snap": [],
        "snaps": 0,
        "steady_shutter": 1,
    }  # the store outlet's state
    camera_body._cameras = [tuple(camera)]
    sent: list[bytes] = []
    camera_body.attach_store_emitter(sent.append)

    big = bytes(range(256)) * 80  # 20480 B: exactly two IMG parts
    small = b"\x89PNG tiny"
    # timeTag is in nanoseconds; the file name is seconds at 6 decimals (camera.cpp).
    for t, data in ((1.0, small), (2.0, big), (3.0, small), (4.0, small)):
        fake.timeTag.append(t * 1e9)
        (store_dir / f"{t:.6f}.png").write_bytes(data)

    payload = camera_body.cam_state_bytes(5.0, 5)[0]
    frame = decode_cam_state(payload)
    assert frame.frames_recorded == 2, "captures 2 and 4 are the record_rate=2 set"
    headers = [struct.unpack(camera_body.IMG_HEADER, f[:24]) for f in sent]
    assert [h[:2] for h in headers[:3]] == [(1, 2), (1, 2), (1, 4)]
    assert headers[0][2:] == (0, 2) and headers[1][2:] == (1, 2), "ordered parts, correct total"
    assert headers[2][2:] == (0, 1), "capture 4 is one part"
    rebuilt = b"".join(
        f[24:] for f in sent if struct.unpack(camera_body.IMG_HEADER, f[:24])[1] == 2
    )
    assert rebuilt == big, "the parts must rebuild the file byte for byte"
    assert len(sent) == 3, "1 part + 2 parts + 1 part"

    # same tick again: no capture is sent twice
    before = len(sent)
    frame2 = decode_cam_state(camera_body.cam_state_bytes(6.0, 6)[0])
    assert len(sent) == before and frame2.frames_recorded == 2, "exactly-once per capture"

    # a due capture with no file yet is retried, not lost
    fake.timeTag.append(5.0 * 1e9)
    fake.timeTag.append(6.0 * 1e9)
    frame3 = decode_cam_state(camera_body.cam_state_bytes(7.0, 7)[0])
    assert frame3.frames_recorded == 2 and len(sent) == before, "no file, no record"
    (store_dir / "6.000000.png").write_bytes(small)
    frame4 = decode_cam_state(camera_body.cam_state_bytes(8.0, 8)[0])
    assert frame4.frames_recorded == 3, "the file landed; the capture is finally recorded"


def test_a_published_frame_costs_the_new_captures_only(tmp_path: Path) -> None:
    """CAMSTATE examines only captures that arrived since its last publish."""
    from sim.eds_link import decode_cam_state

    class DrainRecorder:
        def __init__(self) -> None:
            self.timeTag: list[float] = []

        def clear(self) -> None:
            self.timeTag = []

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    fake = DrainRecorder()
    camera = list(camera_body._cameras[0])
    camera[5] = fake
    store_dir = tmp_path / "settled"
    store_dir.mkdir()
    camera[6] = {
        "mode": "cadence",
        "rate": 2,
        "dir": store_dir,
        "sent": {f"{t:.6f}.png" for t in range(1, 20_001)},
        "count": 0,
        "pumped": 0,
        "pending": [],
        "snap": [],
        "snaps": 0,
        "steady_shutter": 1,
    }
    camera_body._cameras = [tuple(camera)]
    camera_body.attach_store_emitter(lambda _payload: None)

    looked: list[int] = []
    real = camera_body._send_capture

    def counting(
        camera_id: int,
        ordinal: int,
        t: float,
        store: dict,
        *,
        note: str = "",
    ) -> str:
        looked.append(ordinal)
        return real(camera_id, ordinal, t, store, note=note)

    camera_body._send_capture = counting

    # 20,000 captures, all already sent.
    for t in range(1, 20_001):
        fake.timeTag.append(t * 1e9)
    decode_cam_state(camera_body.cam_state_bytes(598.0, 0)[0])

    # Four new captures; two fall on the cadence.
    looked.clear()
    for t in (20_001.0, 20_002.0, 20_003.0, 20_004.0):
        fake.timeTag.append(t * 1e9)
    (store_dir / "20002.000000.png").write_bytes(b"png")

    frame = decode_cam_state(camera_body.cam_state_bytes(600.0, 1)[0])
    assert looked == [20_002, 20_004], "the store captures that are new, and no other"
    assert frame.captured == 20_004
    assert frame.frames_recorded == 1, "a capture with no file on disk is not recorded"

    # The next publish retries the capture whose file landed, and nothing else.
    looked.clear()
    (store_dir / "20004.000000.png").write_bytes(b"png")
    frame2 = decode_cam_state(camera_body.cam_state_bytes(602.0, 2)[0])
    assert looked == [20_004], "only the retry of the absent capture, not a walk of the flight"
    assert frame2.frames_recorded == 2
    assert frame2.captured == 20_004


def test_the_store_outlet_is_silent_when_the_scenario_said_no() -> None:
    """With record_rate = 0 the outlet does not exist: zero frames, zero tally."""
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    sent: list[bytes] = []
    camera_body.attach_store_emitter(sent.append)
    assert camera_body.store_active is False
    assert camera_body._pump_store(camera_body._cameras[0], [1.0, 2.0, 3.0]) == 0
    assert sent == []


def test_the_config_check_applies_refuses_and_stays_reversible() -> None:
    """Camera config applies a write, refuses a zero rate or unknown id, and is reversible."""
    from sim.eds_link import CamConfig

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert camera_body._cameras
    module = camera_body._cameras[0][1]

    camera_body.apply_cam_config(CamConfig(1.0, 10, 1, 0, 4.0))
    assert module.cameraIsOn == 0 and module.renderRate == 4_000_000_000
    assert camera_body._cam_stats["applied"] == 1

    camera_body.apply_cam_config(CamConfig(2.0, 20, 1, 1, 0.0))  # the zero rate: refused
    assert module.cameraIsOn == 0, "a refused shutter command changed the device"
    assert module.renderRate == 4_000_000_000, "a refused rate reached the modulo"
    assert camera_body._cam_stats["refused_rate"] == 1

    camera_body.apply_cam_config(CamConfig(3.0, 30, 7, 1, 1.0))  # camera 7 not installed
    assert camera_body._cam_stats["refused_id"] == 1
    assert module.cameraIsOn == 0, "a command for another camera edited this one"

    camera_body.apply_cam_config(CamConfig(4.0, 40, 1, 1, 2.0))  # a second write reverses it
    assert module.cameraIsOn == 1 and module.renderRate == 2_000_000_000


def test_a_two_camera_sim_streams_every_camera_in_order() -> None:
    """Two cameras stream one CAMSTATE each per tick, in ascending id, with independent config.

    OPNAV covers the lowest id only. Camera 1 keeps its model tags so frozen digests hold.
    """
    from sim.eds_link import CamConfig, decode_cam_state, decode_opnav_state

    (body,) = build_bodies(TWO_CAMERAS_SCENARIO)
    assert len(body._cameras) == 2, "the simulation mounts two cameras; the world saw otherwise"
    (cam1, cam2) = body._cameras
    assert (cam1[0], cam2[0]) == (1, 2), "ascending id: the stream's order is the rule"
    assert cam1[2].ModelTag == "chief_horizonNav", "the first camera was relabeled"
    assert cam2[2].ModelTag == "chief_horizonNav2", "the second camera is unnamed"

    frames = [decode_cam_state(payload) for payload in body.cam_state_bytes(1.0, 1)]
    assert [f.camera_id for f in frames] == [1, 2]
    assert frames[0].render_rate_s == pytest.approx(2.0)
    assert frames[1].render_rate_s == pytest.approx(3.0), "each camera keeps its own rhythm"
    assert decode_opnav_state(body.opnav_state_bytes(1.0, 1)).camera_id == 1

    assert body.store_active, "both cameras record_rate > 0: the outlets exist"
    body.apply_cam_config(CamConfig(2.0, 20, 9, 1, 5.0))  # camera 9 not mounted
    assert body._cam_stats["refused_id"] == 1, "the vehicle answered for an camera it does not own"
    body.apply_cam_config(CamConfig(3.0, 30, 2, 1, 5.0))
    assert cam2[1].renderRate == 5_000_000_000
    assert cam1[1].renderRate == 2_000_000_000, "a command for camera 2 edited camera 1"


def test_the_cam_config_frame_round_trips_through_the_schema() -> None:
    """A CamConfig frame round-trips at 48 B."""
    from sim.eds_link import decode_cam_config, encode_cam_config

    payload = bytes(encode_cam_config(3.5, 42, 1, 0, 4.25))
    assert len(payload) == 48, "the CamConfig row declares 48 B (Pulse included)"
    cfg = decode_cam_config(payload)
    assert (cfg.sim_time_s, cfg.frame, cfg.camera_id) == (3.5, 42, 1)
    assert cfg.shutter == 0 and cfg.render_rate_s == pytest.approx(4.25)
    assert cfg.pulse == 0, "steady config must not smuggle a capture trigger"


def test_cam_frames_apply_between_ticks_and_never_open_the_barrier() -> None:
    """CAM frames apply on arrival and never satisfy the step barrier."""
    import zmq

    from sim.eds_link import encode_cam_config, encode_sensor_frame, encode_step_ack
    from sim.lockstep import LockStalled, LockstepChannel, LockstepDriver

    ctx = zmq.Context.instance()
    pull = ctx.socket(zmq.PULL)
    cmd_port = pull.bind_to_random_port("tcp://127.0.0.1")
    push = ctx.socket(zmq.PUSH)
    push.connect(f"tcp://127.0.0.1:{cmd_port}")
    # PUB like the real sensor feed: a PUSH with no peer would block.
    sensor = ctx.socket(zmq.PUB)
    sensor.bind_to_random_port("tcp://127.0.0.1")

    seen: list = []
    ch = LockstepChannel(
        name="camgate",
        gyro=lambda: np.zeros(3),
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
        cam_sink=seen.append,
    )
    ch.sockets = {"cmd": pull, "sensor": sensor}
    driver = LockstepDriver(
        None,
        control_period_s=1.0,
        channels=[ch],
        lockstep=True,
        ack_timeout_s=1.0,
        ack_retry_s=0.05,
    )
    sensor_bytes = bytes(encode_sensor_frame(1.0, (0.0, 0.0, 0.0), 1))

    # A config alone does not open the step check, but it is applied on arrival.
    push.send_multipart([b"CAM", bytes(encode_cam_config(1.0, 1, 1, 0, 4.0))])
    with pytest.raises(LockStalled):
        driver._await_barrier(ch, 1, sensor_bytes)
    assert len(seen) == 1 and ch.cam_configs == 1, (
        "config path opened while the capture path stayed shut"
    )
    assert ch.bad_frames == 0, "a well-formed CAM frame is not a malformed one"

    # Config plus the expected ack: the check answers and both frames land.
    push.send_multipart([b"CAM", bytes(encode_cam_config(2.0, 2, 1, 1, 2.0))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 1, 0))])
    assert driver._await_barrier(ch, 2, sensor_bytes) is None
    assert len(seen) == 2 and ch.cam_configs == 2

    push.close(linger=0)
    pull.close(linger=0)
    sensor.close(linger=0)


def _forge_source() -> str:
    """Return the source of every module in the `sim.forge_scenario` package."""
    package = Path(fz.__file__).parent
    return "".join(path.read_text(encoding="utf-8") for path in sorted(package.glob("*.py")))


def test_the_driver_keeps_no_startup_window_for_the_renderer() -> None:
    """The lockstep loop has no renderer startup window, port probe, or sentinel file."""
    import inspect

    import sim.lockstep as ls

    assert "LOAD_GRACE_S" not in inspect.getsource(ls), (
        "the load-window retry is retired: patience is in the assembly, not the driver"
    )
    fz_src = _forge_source()
    assert "_await_renderer" not in fz_src, (
        "the renderer starts with the stack; nothing waits on its port"
    )
    assert "BSKFORGE_VIZ_WAIT_FILE" not in fz_src, "no sentinel: the patient player needs no clock"


def test_the_driver_is_wired_before_the_player_clock_starts() -> None:
    """`LockstepDriver` is built before InitializeSimulation, so nothing renders early.

    Basilisk's render cadence divides by a renderRate the first scan sets.
    """
    src = _forge_source()
    assert "_greet_the_renderer" not in src, (
        "no message or step may answer the player outside the loop - "
        "both substitutions were flown and both failed"
    )
    assert "WriteProtobuffer" not in src, (
        "no snapshot may fire before the first scan: its cadence check "
        "divides by a renderRate nothing has copied yet"
    )
    for name in ("ForgeScenario", "ForgeFleet"):
        segment = src.split(f"class {name}", 1)[1].split("\nclass ", 1)[0]
        assert "driver = LockstepDriver(" in segment and "ctx.sim.InitializeSimulation()" in segment
        assert segment.index("driver = LockstepDriver(") < segment.index(
            "ctx.sim.InitializeSimulation()"
        ), f"{name}: the loop's first tick must be the greeting, nothing before it"


def test_the_formation_camera_holds_the_other_vehicle_on_the_boresight() -> None:
    """formation_camera puts the deputy 100 m below a nadir-pointing chief, both on circular orbits.

    The only relative motion is the along-track drift |v_d| - |v_c|.
    """
    import math
    import tomllib

    facts = tomllib.loads(FORMATION_CAMERA_SCENARIO.read_text())
    chief, deputy = facts["spacecraft"]
    mu = 398600.4418e9

    rc = math.dist(chief["orbit"]["rv"]["position"], [0.0, 0.0, 0.0])
    rd = math.dist(deputy["orbit"]["rv"]["position"], [0.0, 0.0, 0.0])
    assert rc - rd == pytest.approx(100.0, abs=0.5), "the formation IS a 100 m hover"
    for spacecraft in (chief, deputy):
        pos = spacecraft["orbit"]["rv"]["position"]
        vel = spacecraft["orbit"]["rv"]["velocity"]
        r = math.dist(pos, [0.0, 0.0, 0.0])
        v = math.dist(vel, [0.0, 0.0, 0.0])
        assert v == pytest.approx(math.sqrt(mu / r), rel=2e-3), f"{spacecraft['name']} falls"
        assert abs(sum(p * w for p, w in zip(pos, vel, strict=True))) / (r * v) < 2e-3

    sigma = chief["attitude"]["initial"]["sigma_BN"]
    assert sigma == pytest.approx([0.0, -math.tan(math.pi / 8), 0.0], abs=1e-4)
    assert chief["attitude"]["initial"]["omega_BN_B"] == [0.0, 0.0, 0.0]

    (cam,) = facts["camera"]
    assert cam["parent"] == "chief" and cam["camera_id"] == 1
    assert cam["field_of_view"] <= 0.3 and cam["record_rate"] == 1

    px_per_m = cam["resolution"][0] / (2 * math.tan(cam["field_of_view"] / 2) * (rc - rd))
    # |v_d| - |v_c| ~ (1/2)*n*dr = 0.008 m/s, about 0.2 px/s across the 20 m frame.
    vc = math.dist(chief["orbit"]["rv"]["velocity"], [0.0, 0.0, 0.0])
    vd = math.dist(deputy["orbit"]["rv"]["velocity"], [0.0, 0.0, 0.0])
    crawl = (vd - vc) * px_per_m
    assert 0.12 <= crawl <= 0.35, "the pixel monitor expects a ~0.2 px/s crawl"


def test_every_recording_vehicle_declares_its_recorder() -> None:
    """Every scenario vehicle with a recording camera declares a sized [[store]]."""
    import tomllib

    for path in sorted((REPO / "sim" / "scenarios").glob("*.toml")):
        doc = tomllib.loads(path.read_text())
        recording = {
            str(cam["parent"])
            for cam in doc.get("camera", [])
            if int(cam.get("record_rate", 0)) > 0 or cam.get("record_mode") == "snap"
        }
        if not recording:
            continue
        sized = {
            str(row["parent"])
            for row in doc.get("store", [])
            if int(row["capacity_bytes"]) > 0 and int(row["capacity_files"]) > 0
        }
        assert recording <= sized, (
            f"{path.name}: outlets write bytes with no sized recorder for "
            f"{sorted(recording - sized)}"
        )
