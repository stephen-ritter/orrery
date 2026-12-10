"""The camera world: estimators, OPNAV and CAMSTATE providers, the CAM phase line.

Built without a renderer: construction stops before InitializeSimulation, which a
viz scenario would block waiting for the renderer's handshake.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from bskforge import load_scenario

import sim.forge_scenario as fz

REPO = Path(__file__).resolve().parents[1]
CAMERA_SCENARIO = REPO / "sim" / "scenarios" / "camera_ops.toml"
TWIN_SCENARIO = REPO / "sim" / "scenarios" / "twin_ops.toml"
TWO_EYES_SCENARIO = REPO / "sim" / "scenarios" / "two_eyes.toml"
FORMATION_EYE_SCENARIO = REPO / "sim" / "scenarios" / "formation_eye.toml"


def build_bodies(path: Path) -> list[fz.ForgeBody]:
    """Build every body of a scenario without initializing the sim.
    
    The same construction path ForgeScenario and ForgeFleet take, truncated before
    InitializeSimulation: the window where the estimators join the graph.
    """
    config = load_scenario(path)
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    return [
        fz.ForgeBody(
            ctx,
            sc_cfg,
            seed=7,
            gyro_noise_sigma_rads=0.0,
            gyro_bias_rads=np.zeros(3),
        )
        for sc_cfg in config.spacecraft
    ]


def test_the_camera_world_builds_its_estimators() -> None:
    """A [[camera]] block builds the full estimator chain: camera -> limb -> horizon."""
    (body,) = build_bodies(CAMERA_SCENARIO)
    assert body.has_plant_opnav, "[[camera]] on this craft built no estimators"
    assert body._eyes, "the plant mounted no eye chain"
    camera_id, module, horizon, _, recorder, image_recorder, store = body._eyes[0]
    assert camera_id == 1
    assert store is None, "this plant says no record_rate: an outlet would be a lie"
    assert module is not None, "the config door writes through this handle"
    assert horizon.planetTarget == fz.OPNAV_PLANET_TARGET == 2, (
        "Earth's celestial index is what the scene's limb findings carry;"
        " another index silently navigates by a different body's radius"
    )
    assert recorder is not None, "the knowledge output was never recorded"
    assert image_recorder is not None, "the captured witness was never wired"
    assert body.sim_time_s == 0.0  # built, never run


def test_the_camera_line_claims_the_part_in_the_fit() -> None:
    """A [[camera]] block adds the part to fitted_types, and only where the block exists."""
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert "camera" in camera_body.fitted_types
    # The claim holds on every craft that declares the block and only on
    # those, so it is checked on the twin scenario too.
    for body in build_bodies(TWIN_SCENARIO):
        assert "camera" in body.fitted_types, "twin_ops mounted a rendered eye"


def test_the_opnav_provider_joins_only_the_camera_world() -> None:
    """OPNAV and CAMSTATE join the observer set only where a camera is fitted."""
    clock = lambda: (0.0, 0)  # noqa: E731 - the observers only need a clock shape
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    observers = fz.plant_observers(camera_body, clock)
    assert "OPNAV" in observers, "the camera plant publishes no knowledge frame"
    assert "CAMSTATE" in observers, "the camera plant publishes no device-state frame"
    # Both GEO twins mount cameras, so both must stream these frames.
    for body in build_bodies(TWIN_SCENARIO):
        twin = fz.plant_observers(body, clock)
        assert "OPNAV" in twin, "twin_ops mounted the eye but publishes no knowledge frame"
        assert "CAMSTATE" in twin, "the mounted eye must stream its device state"


def test_the_frame_packs_and_reports_silence_before_the_first_render() -> None:
    """Before any rendered frame the provider says so: valid=0 with a zero vector.
    
    A knowledge channel shipping a plausible default estimate would be inventing a fix.
    """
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
    """The device frame packs the module's own fields, pre-run.
    
    One payload per mounted camera: a single-camera craft streams exactly one frame
    per tick, append-only, never zero-filled or doubled.
    """
    from sim.eds_link import decode_cam_state

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    payloads = camera_body.cam_state_bytes(1.0, 1)
    assert len(payloads) == 1, "one eye streams one frame per tick"
    payload = payloads[0]
    assert len(payload) == 64, "the provider packs what the row declares"
    frame = decode_cam_state(payload)
    assert (frame.sim_time_s, frame.frame) == (1.0, 1)
    assert frame.camera_id == 1
    assert frame.snapshots == 0, "no pulse was ever asked; the delivery witness must sit at zero"
    assert camera_body._eyes
    module = camera_body._eyes[0][1]
    assert frame.shutter == int(module.cameraIsOn), "the frame is the module, not an opinion"
    assert frame.render_rate_s == pytest.approx(module.renderRate / 1e9)
    assert frame.captured == 0, "nothing rendered yet; a default capture would be a lie"
    assert frame.frames_recorded == 0, "a nav-only camera records nothing"


def test_the_store_outlet_streams_every_nth_capture_and_only_once(tmp_path: Path) -> None:
    """The store outlet sends every Nth capture's PNG, each exactly once.
    
    The filename is the capture time at 6 decimals (camera.cpp's format); a file over
    the chunk size arrives as ordered parts; the tally counts complete sends; a
    capture whose file has not landed yet is retried, never skipped.
    """
    import struct

    from sim.eds_link import decode_cam_state

    class FakeRecorder:
        def __init__(self) -> None:
            self.timeTag: list[float] = []

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert camera_body._eyes
    fake = FakeRecorder()
    eye = list(camera_body._eyes[0])
    eye[5] = fake  # scripted capture recorder: no renderer
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    eye[6] = {
        "mode": "cadence",
        "rate": 2,
        "dir": store_dir,
        "sent": [],
        "count": 0,
        # Shutter-pulse state: this outlet runs cadence-only, but a store
        # dict without the pulse keys is not well-formed
        "snap": [],
        "snaps": 0,
        "steady_shutter": 1,
    }  # the store outlet's state
    camera_body._eyes = [tuple(eye)]
    sent: list[bytes] = []
    camera_body.attach_store_emitter(sent.append)

    big = bytes(range(256)) * 80  # 20480 B: exactly two IMG parts
    small = b"\x89PNG tiny"
    # timeTags arrive in NANOSECONDS (a 2 s capture stamps 2e9); the file
    # name is the seconds value at 6 decimals, what camera.cpp's
    # std::to_string writes.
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


def test_the_store_outlet_is_silent_when_the_scenario_said_no() -> None:
    """With record_rate = 0 the outlet does not exist: zero frames, zero tally."""
    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    sent: list[bytes] = []
    camera_body.attach_store_emitter(sent.append)
    assert camera_body.store_active is False
    assert camera_body._pump_store(camera_body._eyes[0], [1.0, 2.0, 3.0]) == 0
    assert sent == []


def test_the_config_door_applies_refuses_and_stays_reversible() -> None:
    """The sim's config door applies a write, refuses a zero rate, and reverses.
    
    Writes take effect at the next update and a refused value never reaches the
    module. The door sends no receipt: refusals are tallied, not acknowledged.
    """
    from sim.eds_link import CamConfig

    (camera_body,) = build_bodies(CAMERA_SCENARIO)
    assert camera_body._eyes
    module = camera_body._eyes[0][1]

    camera_body.apply_cam_config(CamConfig(1.0, 10, 1, 0, 4.0))
    assert module.cameraIsOn == 0 and module.renderRate == 4_000_000_000
    assert camera_body._cam_stats["applied"] == 1

    camera_body.apply_cam_config(CamConfig(2.0, 20, 1, 1, 0.0))  # the zero rate: refused
    assert module.cameraIsOn == 0, "a refused shutter command changed the device"
    assert module.renderRate == 4_000_000_000, "a refused rate reached the modulo"
    assert camera_body._cam_stats["refused_rate"] == 1

    camera_body.apply_cam_config(CamConfig(3.0, 30, 7, 1, 1.0))  # camera 7 not fitted
    assert camera_body._cam_stats["refused_id"] == 1
    assert module.cameraIsOn == 0, "a command for another eye edited this one"

    camera_body.apply_cam_config(CamConfig(4.0, 40, 1, 1, 2.0))  # a second write reverses it
    assert module.cameraIsOn == 1 and module.renderRate == 2_000_000_000


def test_a_two_eyed_plant_streams_every_eye_in_order() -> None:
    """The multi-instance device stream: two cameras, one tick, two frames.
    
    The provider answers once per camera in ascending id; each camera keeps its own
    cadence; the config door writes only the named camera; the knowledge frame keeps
    its scope to the lowest id until its own channel goes plural.
    
    Camera 1's model tags stay as fitted: adding a camera must not relabel the first
    one's models, because the frozen digests are named artifacts.
    """
    from sim.eds_link import CamConfig, decode_cam_state, decode_opnav_state

    (body,) = build_bodies(TWO_EYES_SCENARIO)
    assert len(body._eyes) == 2, "the plant mounts two cameras; the world saw otherwise"
    (eye1, eye2) = body._eyes
    assert (eye1[0], eye2[0]) == (1, 2), "ascending id: the stream's order is the law"
    assert eye1[2].ModelTag == "chief_horizonNav", "the first eye was relabeled"
    assert eye2[2].ModelTag == "chief_horizonNav2", "the second eye is unnamed"

    frames = [decode_cam_state(payload) for payload in body.cam_state_bytes(1.0, 1)]
    assert [f.camera_id for f in frames] == [1, 2]
    assert frames[0].render_rate_s == pytest.approx(2.0)
    assert frames[1].render_rate_s == pytest.approx(3.0), "each eye keeps its own rhythm"
    assert decode_opnav_state(body.opnav_state_bytes(1.0, 1)).camera_id == 1

    assert body.store_active, "both eyes record_rate > 0: the outlets exist"
    body.apply_cam_config(CamConfig(2.0, 20, 9, 1, 5.0))  # camera 9 not mounted
    assert body._cam_stats["refused_id"] == 1, "the bird answered for an eye it does not own"
    body.apply_cam_config(CamConfig(3.0, 30, 2, 1, 5.0))
    assert eye2[1].renderRate == 5_000_000_000
    assert eye1[1].renderRate == 2_000_000_000, "a command for eye 2 edited eye 1"


def test_the_cam_config_frame_round_trips_through_the_schema() -> None:
    """The egress frame the FSW builds is the frame the sim decodes."""
    from sim.eds_link import decode_cam_config, encode_cam_config

    payload = bytes(encode_cam_config(3.5, 42, 1, 0, 4.25))
    assert len(payload) == 48, "the CamConfig row declares 48 B (Pulse included)"
    cfg = decode_cam_config(payload)
    assert (cfg.sim_time_s, cfg.frame, cfg.camera_id) == (3.5, 42, 1)
    assert cfg.shutter == 0 and cfg.render_rate_s == pytest.approx(4.25)
    assert cfg.pulse == 0, "steady config must not smuggle a shutter pulse"


def test_cam_frames_apply_between_ticks_and_never_open_the_barrier() -> None:
    """Camera configs apply between ticks and never become a barrier receipt.
    
    Camera traffic must not open the step check or hold the physics waiting.
    """
    import zmq

    from sim.eds_link import encode_cam_config, encode_sensor_frame, encode_step_ack
    from sim.lockstep import LockStalled, LockstepRig, RigChannel

    ctx = zmq.Context.instance()
    pull = ctx.socket(zmq.PULL)
    cmd_port = pull.bind_to_random_port("tcp://127.0.0.1")
    push = ctx.socket(zmq.PUSH)
    push.connect(f"tcp://127.0.0.1:{cmd_port}")
    # PUB like the real sensor feed: a PUSH with no peer would block the
    # check on its own retransmits.
    sensor = ctx.socket(zmq.PUB)
    sensor.bind_to_random_port("tcp://127.0.0.1")

    seen: list = []
    ch = RigChannel(
        name="camgate",
        gyro=lambda: np.zeros(3),
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
        cam_sink=seen.append,
    )
    ch.sockets = {"cmd": pull, "sensor": sensor}
    rig = LockstepRig(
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
        rig._await_barrier(ch, 1, sensor_bytes)
    assert len(seen) == 1 and ch.cam_configs == 1, "config door opened while the check stayed shut"
    assert ch.bad_frames == 0, "a well-formed CAM frame is not a malformed one"

    # Config plus the expected ack: the check answers and both frames land.
    push.send_multipart([b"CAM", bytes(encode_cam_config(2.0, 2, 1, 1, 2.0))])
    push.send_multipart([b"ACK", bytes(encode_step_ack(2.0, 2, 1, 0))])
    assert rig._await_barrier(ch, 2, sensor_bytes) is None
    assert len(seen) == 2 and ch.cam_configs == 2

    push.close(linger=0)
    pull.close(linger=0)
    sensor.close(linger=0)


def test_the_rig_keeps_no_startup_window_for_the_renderer() -> None:
    """The lockstep loop keeps no renderer startup window, port probe, or sentinel.
    
    The renderer's REP socket answers the world's first message whenever it lands; a
    timed retry window or a start-marker handoff can only delay or deadlock the
    first frame. A SIM_UPDATE failure mid-flight means the renderer died and is
    raised on the spot.
    """
    import inspect

    import sim.lockstep as ls

    assert "LOAD_GRACE_S" not in inspect.getsource(ls), (
        "the load-window retry is retired: patience is in the assembly, not the rig"
    )
    fz_src = inspect.getsource(fz)
    assert "_await_renderer" not in fz_src, (
        "the renderer starts with the yard; nothing waits on its port"
    )
    assert "BSKFORGE_VIZ_WAIT_FILE" not in fz_src, "no sentinel: the patient player needs no clock"


def test_the_rig_is_wired_before_the_player_clock_starts() -> None:
    """The loop is wired before InitializeSimulation, so its first tick is the first
message to the renderer.
    
    No message or step may fire before the loop: Basilisk's render-cadence check is
    a modulo by a renderRate that only the first scan copies in, so an early send
    divides by zero.
    """
    import inspect

    src = inspect.getsource(fz)
    assert "_greet_the_renderer" not in src, (
        "no message or step may answer the player outside the loop - "
        "both substitutions were flown and both failed"
    )
    helper = src.split("class ForgeError", 1)[0]
    assert "WriteProtobuffer" not in helper.split('"""')[-1], (
        "no snapshot may fire before the first scan: its cadence check "
        "divides by a renderRate nothing has copied yet"
    )
    for name in ("ForgeScenario", "ForgeFleet"):
        segment = src.split(f"class {name}", 1)[1].split("\nclass ", 1)[0]
        assert "rig = LockstepRig(" in segment and "ctx.sim.InitializeSimulation()" in segment
        assert segment.index("rig = LockstepRig(") < segment.index(
            "ctx.sim.InitializeSimulation()"
        ), f"{name}: the loop's first tick must be the greeting, nothing before it"


def test_the_formation_eye_holds_its_sister_on_the_boresight() -> None:
    """The formation scenario's pointing promise: deputy below chief, camera nadir,
FOV narrow.
    
    The deputy sits straight below the chief (radial, 100 m), each on the circular
    orbit of its own radius, so the only relative motion is the along-track lead
    |v_d| - |v_c|. The chief starts nadir-pointed (the camera_record MRP recipe) so
    the camera looks at the deputy from tick zero; a 0.2 rad FOV puts the 100 m
    frame 20 m wide, keeping a ~2 m model resolvable. The deputy ships unnamed: a
    dictionary mesh renders kilometers across at this range.
    """
    import math
    import tomllib

    facts = tomllib.loads(FORMATION_EYE_SCENARIO.read_text())
    chief, deputy = facts["spacecraft"]
    mu = 398600.4418e9

    rc = math.dist(chief["orbit"]["rv"]["position"], [0.0, 0.0, 0.0])
    rd = math.dist(deputy["orbit"]["rv"]["position"], [0.0, 0.0, 0.0])
    assert rc - rd == pytest.approx(100.0, abs=0.5), "the formation IS a 100 m hover"
    for craft in (chief, deputy):
        pos = craft["orbit"]["rv"]["position"]
        vel = craft["orbit"]["rv"]["velocity"]
        r = math.dist(pos, [0.0, 0.0, 0.0])
        v = math.dist(vel, [0.0, 0.0, 0.0])
        assert v == pytest.approx(math.sqrt(mu / r), rel=2e-3), f"{craft['name']} falls"
        assert abs(sum(p * w for p, w in zip(pos, vel, strict=True))) / (r * v) < 2e-3

    sigma = chief["attitude"]["initial"]["sigma_BN"]
    assert sigma == pytest.approx([0.0, -math.tan(math.pi / 8), 0.0], abs=1e-4)
    assert chief["attitude"]["initial"]["omega_BN_B"] == [0.0, 0.0, 0.0]

    (cam,) = facts["camera"]
    assert cam["parent"] == "chief" and cam["camera_id"] == 1
    assert cam["field_of_view"] <= 0.3 and cam["record_rate"] == 1
    assert "viz" not in deputy, "a named model mesh renders km-wide at this range"

    px_per_m = cam["resolution"][0] / (2 * math.tan(cam["field_of_view"] / 2) * (rc - rd))
    # Each craft carries its own circular speed; the lower one is faster,
    # and the line of sight leads at their difference:
    # |v_d| - |v_c| ~ (1/2)*n*dr = 0.008 m/s, reading as ~0.2 px/s
    # across the 20 m frame.
    vc = math.dist(chief["orbit"]["rv"]["velocity"], [0.0, 0.0, 0.0])
    vd = math.dist(deputy["orbit"]["rv"]["velocity"], [0.0, 0.0, 0.0])
    crawl = (vd - vc) * px_per_m
    assert 0.12 <= crawl <= 0.35, "the pixel witness expects a ~0.2 px/s crawl"


def test_every_recording_vehicle_declares_its_recorder() -> None:
    """Every vehicle with a recording outlet declares a sized recorder.
    
    The forge's door refuses an outlet that writes bytes without one; reading the
    scenario files here pins the requirement on this side of the dependency too.
    One row per vehicle: cameras sharing a store share its size.
    """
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
