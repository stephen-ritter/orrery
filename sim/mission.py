"""ONE MISSION, ONE REPORT.

One satellite on one plant (``sim/scenarios/camera_downlink.toml``, the
widest plane: imaging, storage, and a store the ground may request files
from), flown through the project's capabilities in one timeline, graded into
one report that says which of them worked.

One timeline still isolates, because the claims are ordered by how much they
damage: read-only first, commands that must be refused early (a refusal
hurts nothing), the productive work in the middle, the fault in the tail,
and the reboot last because a reboot ends everything by construction.

The features, and what each one is really asking:

    boot identity        the craft comes up, the world is publishing, and the
                         instrument housekeeping answers when asked
    attitude control     the closed loop from truth telemetry: a pointing
                         command is met with torque only while the
                         controller holds authority
    command door         the vehicle obeys a numbered command, and refuses a
                         bare one, a replay, and a gap - the ground's count
                         is rule
    commanded imaging    a shutter pulse is obeyed and the recorder counts it
    store inventory      the store's published manifest agrees with the frame
                         counters, so "we saved it" is a fact and not a hope
    file downlink        the ground names a file, it arrives intact, and the
                         craft's own end-of-transfer verdict says clean
    scheduled actions    a command stored aboard fires on the world's frame -
                         the craft carries its own future and executes it
    comms recovery       the ground link is cut and restored; the next
                         request lands with no restart anywhere on the craft
    scope                one vehicle was woken, so exactly one vehicle is on
                         the wire - the plant is not leaking a second one
    reboot recovery      the craft is rebooted and comes back able to obey
                         again

Each feature records its evidence into a bundle (JSON, written even when a
feature fails or the run dies), so the report can be re-read without flying:

    uv run python -m sim.mission --grade-only

A feature with no evidence is a FAIL, never a skip: a check that reported
success because it saw nothing is the failure mode this bench exists to
avoid.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from codegen.eds2cosmos import build_eds  # noqa: E402
from sim import gcc_link, mission_chapters  # noqa: E402
from sim.cam_probe import set_config as cam_set_config  # noqa: E402
from sim.cam_probe import snap as cam_snap  # noqa: E402
from sim.command_count import FCS_ENABLE_FC, FCS_NOOP_FC, FcsCounters  # noqa: E402
from sim.fcs_probe import FrameLog  # noqa: E402
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd  # noqa: E402

SEND_VCC_FC = 1  # gs_tcp.xml: FC 1 asks the craft for one fresh count row now
CAM_SEND_HK_FC = 0  # cam_app.xml: FC 0 answers with instrument housekeeping
#: The entity the ground CFDP engine receives as: it drops a PDU addressed to any other
#: number, and says so only in its own log, so a wrong address is a silent no-file.
GROUND_ENTITY = int(os.environ.get("ORRERY_CFDP_GROUND_ENTITY", "23"))
#: CF's own class numbering, 0 = class 1, 1 = class 2. A class-1 file of more than 64
#: segments (64 x 480 B) reaches the station's engine whole in byte count and never
#: closes there, so the yard asks acknowledged.
DOWNLINK_CLASS = int(os.environ.get("ORRERY_CFDP_CLASS", "1"))
BUCKET = "cosmos-openc3-buckets-1"
BUCKET_DIR = "/data/config/DEFAULT/targets_modified/CFDP/tmp"
CF_ROOT = "/work/cfs_mission/mission/build/exe/cpu1/cf"  # the craft container's real /cf
EOT_WAIT_S = 45  # CF notices a dead peer when its channel timer expires: 30 s + margin
BOOT_TIMEOUT_S = 150


def sh(*args: str) -> subprocess.CompletedProcess[str]:
    """Run one host command, capturing everything, never raising on rc!=0."""
    return subprocess.run(args, capture_output=True, text=True, check=False)


class Mission:
    """The flight, the evidence, and the verdicts, in one object."""

    def __init__(self, container: str, out: Path, runtime: str = "docker") -> None:
        """Bind to one craft container, its EDS model, and where evidence goes."""
        self.container = container
        self.runtime = runtime
        self.out = out
        self.out.mkdir(parents=True, exist_ok=True)
        self.pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
        self.log = FrameLog(self.pkts)
        self.client: GroundClient | None = None
        self.results: list[dict[str, object]] = []
        self.prefix = f"mission_{int(time.time())}_"
        # the newest row of each packet a feature grades against, and the
        # camera rows seen, so "exactly one vehicle" is measured rather than
        # assumed
        self._vcc_pkt: bytes | None = None
        self._cam_pkt: bytes | None = None
        self._fcs_pkt: bytes | None = None
        self._cam_seen: list[bytes] = []
        self._manifest_rows: list[str] = []
        self.started = time.monotonic()

    # --- the ground: sessions, telemetry, the craft's own console
    # ----------------
    def session(self) -> GroundClient:
        """Open a counted ground session, announcing it so the door doesn't refuse us.

        A new session restarts the count at 1 while the vehicle remembers the last
        number it heard, so every session here RESYNCS on connect. The alternative
        is a bench that refuses to speak the vehicle's own rule and then reports the
        vehicle as broken.
        """
        if self.client is not None:
            self.client.close()
        self.client = GroundClient(
            tlm_port=5050, cmd_port=5051, resync_msgid=self.pkts["GS_TCP_RESYNC"].msgid
        )
        return self.client

    @property
    def ground(self) -> GroundClient:
        """The live session, unwrapped once.

        A feature that ran without one is a bug in the run order, and it says so rather
        than unwrapping an Optional at every call site (which is how a `None` check gets
        forgotten on the tenth one).
        """
        if self.client is None:
            raise AssertionError("no ground session open: main() opens it before any feature")
        return self.client

    def send(self, packet: bytes) -> None:
        """Send one command on the counted session."""
        self.ground.send_packet(packet)

    def drain(self, seconds: float, want: int = 0) -> int:
        """Collect telemetry for a while; stop early once `want` new rows landed."""
        deadline = time.monotonic() + seconds
        got = 0
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            self.log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            got += 1
            if want and got >= want:
                break
        return got

    def console(self) -> str:
        """The craft's own console: its words are evidence, rc alone is not."""
        return sh(self.runtime, "logs", "--tail", "4000", self.container).stdout

    def started_at(self) -> str:
        """When this container last booted: the one clock that cannot lie about a restart.

        `docker logs` survives a restart, so any "wait for the boot line" test passes
        against the PREVIOUS boot - the reboot feature reported "back in 0s" until
        this stamp existed.
        """
        return sh(
            self.runtime, "inspect", "-f", "{{.State.StartedAt}}", self.container
        ).stdout.strip()

    def console_since(self, stamp: str) -> str:
        """The craft's console from a boot stamp onward - that boot, and only that boot."""
        return sh(self.runtime, "logs", "--since", stamp, "--tail", "2000", self.container).stdout

    def wait_console_after(
        self, stamp: str, patterns: list[str], timeout: float
    ) -> tuple[bool, float]:
        """Wait for each pattern to appear in the console of the boot that started at `stamp`.

        Counting occurrences is not enough either - one boot prints some markers more
        than once - and the PREVIOUS boot's start stamp admits that whole boot, so the
        window is taken at the moment of the restart.
        """
        began = time.monotonic()
        while time.monotonic() - began < timeout:
            log = self.console_since(stamp)
            if all(re.search(p, log) for p in patterns):
                return True, time.monotonic() - began
            time.sleep(1.0)
        return False, time.monotonic() - began

    def boot_stamp_now(self) -> str:
        """UTC now, in the form `docker logs --since` reads: the restart window's floor."""
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def craft_path(self, cf_path: str) -> str:
        """Translate a CF virtual path into the file the craft's filesystem opens.

        The manifest publishes `/cf/img/frame_1_2.png`; inside the container that
        file lives under the repo mount at the build's cf dir. Asking the craft to
        hash the virtual name fails, and a failed source hash is how a healthy
        transfer once read as "sha DIFFERENT".
        """
        if cf_path.startswith("/cf/"):
            return CF_ROOT + cf_path[len("/cf") :]
        return cf_path

    def hash_in_craft(self, path: str) -> str:
        """Hash a file at the SOURCE end, inside the craft.

        The store is a capacity-limited ring: the oldest image had already left disk
        when this bench hashed it after the transfer, and a healthy downlink read as
        a corrupt one. The source is hashed while the file is still young, and the
        file is chosen the same way.
        """
        out = sh(
            self.runtime, "exec", self.container, "sha256sum", self.craft_path(path)
        ).stdout.split()
        return out[0] if out else ""

    def ask_hk(self) -> None:
        """Ask for fresh instrument and flight-software housekeeping."""
        self.send(build_cmd(self.pkts["CAM_SEND_HK"].msgid, CAM_SEND_HK_FC))
        self.send(build_cmd(self.pkts["FCS_CMD"].msgid, 0))  # FCS NOOP also refreshes its row

    def ask_vcc(self) -> None:
        """Ask the command door for a fresh row of its ledger."""
        self.send(build_cmd(self.pkts["GS_TCP_CMD"].msgid, SEND_VCC_FC))

    def vcc_row(self) -> dict[str, int]:
        """The door's own ledger, read back from the vehicle."""
        m = self.pkts["GS_TCP_VCC_TLM"]
        if self._vcc_pkt is None:
            return {}
        pkt = self._vcc_pkt
        return {
            name: int(m.wire_get(pkt, f".{name}"))
            for name in ("Vcc", "Accepted", "RejectedTagged", "RejectedBare", "Resyncs")
        }

    def cam_hk(self) -> dict[str, int]:
        """Instrument housekeeping: what the camera has recorded and kept."""
        m = self.pkts["CAM_HK_TLM"]
        if self._cam_pkt is None:
            return {}
        pkt = self._cam_pkt
        return {
            name: int(m.wire_get(pkt, f".{name}"))
            for name in ("FramesRecorded", "FramesStored", "FramesTransferred", "SnapshotCmds")
        }

    def fcs_count(self) -> int | None:
        """How many commands the flight software has taken."""
        if self._fcs_pkt is None:
            return None
        return FcsCounters(self._fcs_pkt, self.pkts["FCS_HK_TLM"]).command

    def watch_telemetry(self, seconds: float) -> int:
        """Collect, and remember the newest row of each packet we grade against."""
        want = {
            self.pkts["GS_TCP_VCC_TLM"].msgid: "_vcc_pkt",
            self.pkts["CAM_HK_TLM"].msgid: "_cam_pkt",
            self.pkts["FCS_HK_TLM"].msgid: "_fcs_pkt",
        }
        deadline = time.monotonic() + seconds
        seen = 0
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            mid = int.from_bytes(pkt[:2], "big")
            self.log.feed(mid, pkt)
            seen += 1
            attr = want.get(mid)
            if attr:
                setattr(self, attr, pkt)
            if mid == self.pkts["CAM_HK_TLM"].msgid:
                self._cam_seen.append(pkt)
        return seen

    def wait_event(self, seconds: float, needle: str) -> tuple[bool, float]:
        """Collect telemetry until the craft's own event stream carries `needle`.

        The wire is the record here, not `docker logs`: the events arrive in order
        with the frames, so a needle found after a command was sent cannot belong to
        an earlier boot or an earlier rung.
        """
        mark = len(self.log.evs_events)
        began = time.monotonic()
        deadline = began + seconds
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            self.log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            if any(needle in text for _n, _e, text in self.log.evs_events[mark:]):
                return True, time.monotonic() - began
        return False, time.monotonic() - began

    # --- the ground station's landing folder
    # ------------------------------------
    def bucket(self, *args: str) -> str:
        """Run something in the ground station's landing folder."""
        return sh(self.runtime, "exec", BUCKET, *args).stdout

    def request(self, src: str, dst: str) -> dict[str, object]:
        """Ask the craft to send us a file, then ask the ground what it made of it.

        The craft's end-of-transfer verdict means "the bytes left". A class-1 file whose
        close never reaches the engine, and a file addressed to an entity the engine is
        not, both carry a status of no error and leave nothing on ground disk, so the
        engine's own row rides beside the craft's.
        """
        # FcsCfdpDown_Payload_t, packed: the entity, the class, three filler bytes, then
        # the two paths. The function code and checksum are build_cmd's, not this body's,
        # and the handler ignores a command whose length is not exactly this struct's.
        payload = (
            struct.pack("<IB3x", GROUND_ENTITY, DOWNLINK_CLASS)
            + src.encode().ljust(64, b"\0")
            + dst.encode().ljust(64, b"\0")
        )
        self.send(build_cmd(self.pkts["FCS_CFDP_DOWN"].msgid, 0, payload))
        eot = self.pkts["CF_EOT_TLM"].msgid
        deadline = time.monotonic() + EOT_WAIT_S
        while time.monotonic() < deadline:
            pkt = self.ground.recv_packet(deadline)
            if pkt is None:
                continue
            mid = int.from_bytes(pkt[:2], "big")
            self.log.feed(mid, pkt)
            if mid == eot and len(pkt) > 52 and dst.encode() in pkt:
                w = [int.from_bytes(pkt[16 + 4 * i : 20 + 4 * i], "little") for i in range(9)]
                return {
                    "state": w[3],
                    "txn_stat": w[4],
                    "fsize": w[7],
                    **self.ground_verdict(dst),
                }
        return {"error": "no end-of-transfer verdict", **self.ground_verdict(dst)}

    def ground_verdict(self, dst: str, tries: int = 5, wait_s: float = 1.5) -> dict[str, object]:
        """The station's engine row for one landing name, or why it cannot be had.

        FINISHED means the file was written; ACTIVE means every byte arrived and no close
        came; no row means the engine refused it, for want of an entity it owns or an id
        it still remembers from a craft that has since restarted its sequence.
        """
        try:
            from sim.cf_put import _cfdp_get
            from sim.cosmos_api import login
        except ImportError as exc:
            return {"ground": f"station api unavailable ({exc})"}
        try:
            token = login()
        except Exception as exc:
            return {"ground": f"engine not asked ({exc})"}
        found: dict[str, object] | None = None
        for _ in range(tries):
            try:
                rows = _cfdp_get(token, "/cfdp/transactions")
            except Exception as exc:
                return {"ground": f"engine not asked ({exc})"}
            if not isinstance(rows, list):
                return {"ground": f"engine answered {rows!r}"}
            matches = [
                r for r in rows if isinstance(r, dict) and r.get("destination_file_name") == dst
            ]
            if matches:
                found = matches[-1]
                break
            time.sleep(wait_s)
        if found is None:
            return {"ground": f"the engine has no row for {dst}"}
        state, code = found.get("state"), found.get("condition_code")
        # The engine's byte count is only news when the engine did not finish the file:
        # "every byte arrived and nothing closed" is the failure this row exists to catch.
        detail = "" if (state, code) == ("FINISHED", "NO_ERROR") else f" {found.get('progress')} B"
        return {
            "ground": f"engine {found.get('id')} {state}{detail} {code}",
            "ground_state": state,
        }

    def ensure_link(self) -> None:
        """Make sure the station's transfer interface is dialled, and say what we found."""
        try:
            from sim.cosmos_api import login, rpc
        except ImportError as exc:
            print(f"  link: cannot reach the station api ({exc}); file features will fail")
            return
        tok = login()
        rows = cast("list[list]", rpc(tok, "get_all_interface_info"))
        state = next((r[1] for r in rows if r[0] == "CFDP_INT"), "ABSENT")
        if state != "CONNECTED":
            rpc(tok, "connect_interface", "CFDP_INT")
            state = "CONNECTED (asked)"
        print(f"  transfer interface CFDP_INT: {state}")

    # --- reporting
    # ---------------------------------------------------------------
    def record(self, feature: str, ok: bool, evidence: str, why: str = "") -> None:
        """Log one verdict with the evidence that earned it, and print it now."""
        self.results.append(
            {
                "feature": feature,
                "verdict": "PASS" if ok else "FAIL",
                "evidence": evidence,
                "why": why,
            }
        )
        print(f"  {'PASS' if ok else 'FAIL'}  {feature:<20} {evidence[:96]}", flush=True)

    def report(self) -> int:
        """Print the mission report, write the bundle, return the exit code."""
        failed = [r for r in self.results if r["verdict"] == "FAIL"]
        wall = time.monotonic() - self.started
        print("\n" + "=" * 78)
        n_ok, n_all = len(self.results) - len(failed), len(self.results)
        print(
            f"MISSION REPORT   {n_ok}/{n_all} features passed   "
            f"wall {int(wall // 60)}m{int(wall % 60):02d}s"
        )
        print("=" * 78)
        for r in self.results:
            mark = "ok  " if r["verdict"] == "PASS" else "FAIL"
            print(f"  {mark} {r['feature']:<20} {r['evidence']}")
            if r["why"]:
                print(f"       └─ {r['why']}")
        bundle = self.out / "bundle.json"
        bundle.write_text(
            json.dumps({"wall_s": round(wall, 1), "results": self.results}, indent=2),
            encoding="utf-8",
        )
        print(f"\n  evidence bundle: {bundle}")
        return 1 if failed else 0


# --- the features, in flight order
# --------------------------------------------
def f_boot_identity(m: Mission) -> None:
    """The craft came up, the world is publishing, and housekeeping answers."""
    markers = [
        r"gs_tcp downlink :5050 uplink :5051",
        r"FCS App Initialized",
        r"CAM App Initialized",
    ]
    log = m.console()
    seen = [p for p in markers if re.search(p, log)]
    m.watch_telemetry(6)
    frames = m.log.sensor_count
    m.ask_hk()
    m.watch_telemetry(6)
    hk = m.cam_hk()
    ok = len(seen) == 3 and frames >= 3 and bool(hk)
    m.record(
        "boot identity",
        ok,
        f"boot markers {len(seen)}/3, {frames} sensor frames, "
        f"camera hk read: recorded={hk.get('FramesRecorded')} stored={hk.get('FramesStored')}",
        "" if ok else "the craft never booted clean, or the world never published",
    )


def f_command_door(m: Mission) -> None:
    """The count is rule: obey the next number, refuse a bare one, a replay, a gap."""
    m.session()
    m.ask_vcc()
    m.watch_telemetry(4)
    base = m.vcc_row()
    if not base:
        m.record(
            "command door",
            False,
            "the craft never answered with its count ledger",
            "without a baseline row nothing here can be graded",
        )
        return
    # a command the vehicle must obey, so the later refusals mean something
    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    enabled = m.vcc_row()

    # the three ways a frame is refused: no number, an old number, a skipped one
    m.ground.send_unstamped(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_NOOP_FC))
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_bare = m.vcc_row()

    frame = build_cmd(m.pkts["FCS_CMD"].msgid, FCS_NOOP_FC)
    stamped_at = m.ground.gcc
    m.ground.send_packet(frame)
    m.watch_telemetry(3)
    m.ground.send_replay(frame, stamped_at)  # the SAME bytes under the SAME count
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_replay = m.vcc_row()

    gap_target = m.ground.gcc + 2  # one number skipped on purpose
    m.ground.cmd.sendall(gcc_link.stamp(gap_target) + frame)
    m.ground.gcc = gap_target
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_gap = m.vcc_row()

    m.ground.resync(m.pkts["GS_TCP_RESYNC"].msgid)
    m.watch_telemetry(4)
    m.ask_vcc()
    m.watch_telemetry(4)
    after_resync = m.vcc_row()
    obeyed = after_resync["Accepted"] > base["Accepted"]

    bare_ok = after_bare["RejectedBare"] >= base["RejectedBare"] + 1
    tag_ok = after_gap["RejectedTagged"] >= after_replay["RejectedTagged"] + 1
    replay_ok = after_replay["RejectedTagged"] >= after_bare["RejectedTagged"] + 1
    resync_ok = after_resync["Resyncs"] >= base["Resyncs"] + 1
    ok = bare_ok and replay_ok and tag_ok and resync_ok and obeyed
    # an obeyed command is what makes the refusals mean something: a door that
    # refuses absolutely everything would score well on the runs above
    ok = ok and enabled["Accepted"] > base["Accepted"]
    m.record(
        "command door",
        ok,
        f"accepted {base['Accepted']}->{after_resync['Accepted']}, bare refused "
        f"{base['RejectedBare']}->{after_bare['RejectedBare']}, tagged refused "
        f"{after_bare['RejectedTagged']}->{after_gap['RejectedTagged']}, resyncs "
        f"{base['Resyncs']}->{after_resync['Resyncs']}, obeyed-after-resync={obeyed}",
        "" if ok else f"bare={bare_ok} replay={replay_ok} gap={tag_ok} resync={resync_ok}",
    )


def f_commanded_imaging(m: Mission) -> None:
    """A shutter pulse is obeyed, and the recorder counts what it bought."""
    m.ask_hk()
    m.watch_telemetry(5)
    before = m.cam_hk()
    # shutter is a switch (0|1) and the rate must be positive: the craft refuses either
    # mistake, and a refused config makes every later pulse come back as "no camera
    # commanded yet" - a bench bug dressed up as a flight bug.
    # ... rate=0"), so the mission commands a real render cadence and says so.
    m.send(cam_set_config(m.pkts["CAM_SET_CONFIG"], seq=1, shutter=1, camera_id=1, rate_s=2.0))
    m.watch_telemetry(3)
    for i in (2, 3):
        m.send(cam_snap(m.pkts["CAM_CMD"], seq=i))
        m.watch_telemetry(3)
    m.ask_hk()
    m.watch_telemetry(6)
    after = m.cam_hk()
    snaps = after["SnapshotCmds"] - before["SnapshotCmds"]
    grew = after["FramesRecorded"] > before["FramesRecorded"]
    ok = snaps >= 2 and grew
    m.record(
        "commanded imaging",
        ok,
        f"shutter pulses counted {before['SnapshotCmds']}->{after['SnapshotCmds']}, frames "
        f"recorded {before['FramesRecorded']}->{after['FramesRecorded']}",
        "" if ok else "the pulse was not counted, or no frame followed it",
    )


def f_store_inventory(m: Mission) -> None:
    """The store's manifest agrees with its counters: 'we saved it' is checkable."""
    m.ask_hk()
    m.watch_telemetry(4)
    low = m.cam_hk().get("FramesStored", 0)
    dst = f"{m.prefix}manifest.txt"
    eot = m.request("/cf/manifest.txt", dst)
    landed = m.bucket("cat", f"{BUCKET_DIR}/{dst}")
    rows = [ln for ln in landed.splitlines()[1:] if ln.strip()]
    m.ask_hk()
    m.watch_telemetry(4)
    high = m.cam_hk().get("FramesStored", 0)
    ok = (
        "error" not in eot
        and eot.get("txn_stat") == 0
        and len(rows) >= 1
        and low <= len(rows) <= high + 1
    )
    m.record(
        "store inventory",
        ok,
        f"manifest lists {len(rows)} file(s) against counters {low}..{high}, "
        f"txn_stat={eot.get('txn_stat')}",
        "" if ok else f"manifest vs counters disagrees: {eot}",
    )
    m._manifest_rows = rows


def f_file_downlink(m: Mission) -> None:
    """The ground names a file; it arrives, byte-identical, with the craft's word on it."""
    rows = m._manifest_rows
    if not rows:
        # Rows come from the inventory feature, so empty here can mean it did not run at
        # all: --only a subset is not the same claim as that feature having failed.
        m.record(
            "file downlink", False, "no manifest rows to pick from", "store inventory fills them"
        )
        return
    # The NEWEST row, not the first: the store is a capacity ring, so the oldest
    # image can leave disk between the manifest read and the request.
    src = rows[-1].split(",")[0].strip()
    # hashed at the source end, INSIDE the craft, before the request names it: a hash
    # taken on the host after the transfer can only prove the bench's own race, which
    # is what once read as "sha DIFFERENT" on a transfer that was healthy
    source_hash = m.hash_in_craft(src)
    dst = f"{m.prefix}{Path(src).name}"
    eot = m.request(src, dst)
    if "error" in eot:
        m.record("file downlink", False, str(eot), "the craft never gave a transfer verdict")
        return
    landed = m.bucket("sha256sum", f"{BUCKET_DIR}/{dst}").split()
    ok = bool(landed) and bool(source_hash) and eot["txn_stat"] == 0 and landed[0] == source_hash
    ground = str(eot.get("ground", "engine not asked"))
    m.record(
        "file downlink",
        ok,
        f"{Path(src).name}: {eot['fsize']} B sha {'identical' if ok else 'DIFFERENT'}, "
        f"{ground}, craft txn_stat={eot['txn_stat']}",
        ""
        if ok
        else f"craft state={eot.get('state')}/{eot.get('txn_stat')}, "
        f"craft {source_hash[:12] or 'unreadable'} / ground {(landed or ['none'])[0][:12]}",
    )


def f_comms_recovery(m: Mission) -> None:
    """Cut the ground link, restore it, and ask for a file with no restart anywhere."""
    try:
        from sim.cosmos_api import login, rpc
    except ImportError as exc:  # pragma: no cover - the station is not optional
        m.record("comms recovery", False, f"cannot reach the station api: {exc}", "")
        return
    tok = login()
    rpc(tok, "disconnect_interface", "CFDP_INT")
    time.sleep(5)
    m.request("/cf/manifest.txt", f"{m.prefix}cut.txt")  # expected not to land
    rpc(tok, "connect_interface", "CFDP_INT")
    back = False
    for _ in range(30):
        rows = cast("list[list]", rpc(tok, "get_all_interface_info"))
        if any(r[0] == "CFDP_INT" and r[1] == "CONNECTED" for r in rows):
            back = True
            break
        time.sleep(2)
    eot = (
        m.request("/cf/manifest.txt", f"{m.prefix}after.txt")
        if back
        else {"error": "link never returned"}
    )
    ok = back and "error" not in eot and eot.get("txn_stat") == 0
    m.record(
        "comms recovery",
        ok,
        f"link re-dialled={back}, next request txn_stat={eot.get('txn_stat')}, "
        f"craft restarted={'no' if 'shutdown' not in m.console()[-2000:].lower() else 'yes'}",
        "" if ok else f"recovery verdict: {eot}",
    )


def f_scope(m: Mission) -> None:
    """One vehicle was woken, so exactly one vehicle is on the wire."""
    declared = re.findall(
        r'name\s*=\s*"(chief|deputy)"',
        (REPO / "sim/scenarios/camera_downlink.toml").read_text(encoding="utf-8"),
    )
    # CameraId 0 is the unconfigured boot default ("camera unconfigured (CameraId
    # 0)"), not a second camera: only a numbered camera is evidence of a vehicle.
    cams = {
        n for n in (int(m.pkts["CAM_HK_TLM"].wire_get(p, ".CameraId")) for p in m._cam_seen) if n
    }
    hk = m.cam_hk()
    log = m.console()
    named = set(re.findall(r"vehicle[= ](chief|deputy)", log))
    one_only = declared == ["chief"] and named in (set(), {"chief"})
    ok = one_only and bool(hk)
    m.record(
        "scope",
        ok,
        f"plant declares {declared}, console names {sorted(named) or 'chief by table'}, "
        f"camera ids seen on the wire={sorted(cams) or 'none'}",
        "" if ok else f"a second vehicle appeared: {named}",
    )


def f_reboot_recovery(m: Mission) -> None:
    """Reboot the craft: it must come back able to obey, and the door re-armed."""
    boot = m.started_at()
    floor = m.boot_stamp_now()
    sh(m.runtime, "restart", m.container)
    up, took = m.wait_console_after(
        floor, [r"gs_tcp downlink", r"CAM App Initialized"], BOOT_TIMEOUT_S
    )
    if up and m.started_at() == boot:
        up = False  # the container never restarted, so there was nothing to recover
    if not up:
        m.record("reboot recovery", False, f"craft never came back within {BOOT_TIMEOUT_S}s", "")
        return
    time.sleep(5)
    m.session()
    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(6)
    m.ask_vcc()
    m.ask_hk()
    m.watch_telemetry(8)
    row = m.vcc_row()
    hk = m.cam_hk()
    ok = bool(row) and row.get("Accepted", 0) >= 1 and bool(hk)
    m.record(
        "reboot recovery",
        ok,
        f"back in {int(took)}s on a NEW boot stamp, accepted={row.get('Accepted')}, "
        f"camera hk={bool(hk)}",
        "" if ok else "the craft came back but would not obey, or went silent",
    )


FEATURES = [
    ("boot identity", f_boot_identity),
    # BEFORE the door on purpose: the door hands the controller authority, and the
    # attitude chapter's first claim is that nothing is commanding torque until then.
    ("attitude control", mission_chapters.f_attitude),
    ("command door", f_command_door),
    ("commanded imaging", f_commanded_imaging),
    ("store inventory", f_store_inventory),
    ("file downlink", f_file_downlink),
    ("scheduled actions", mission_chapters.f_scheduled_actions),
    ("comms recovery", f_comms_recovery),
    ("scope", f_scope),
    ("reboot recovery", f_reboot_recovery),
]


def main(argv: list[str] | None = None) -> int:
    """Fly the mission, or re-read the last one's evidence."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--container", default="", help="the craft container to fly and to read logs from"
    )
    ap.add_argument("--runtime", default="docker")
    ap.add_argument("--out", default=str(REPO / "state" / "mission"))
    ap.add_argument("--only", default="", help="comma list of feature names to run (debugging)")
    ap.add_argument(
        "--grade-only", action="store_true", help="print the last run's report, fly nothing"
    )
    args = ap.parse_args(argv)

    out = Path(args.out)
    if args.grade_only:
        bundle = out / "bundle.json"
        if not bundle.exists():
            print(f"no evidence bundle at {bundle}: fly the mission first")
            return 2
        data = json.loads(bundle.read_text(encoding="utf-8"))
        print(f"MISSION REPORT (re-read of {bundle})   wall {data['wall_s']:.0f}s")
        bad = 0
        for r in data["results"]:
            mark = "ok  " if r["verdict"] == "PASS" else "FAIL"
            bad += r["verdict"] == "FAIL"
            print(f"  {mark} {r['feature']:<20} {r['evidence']}")
            if r["why"]:
                print(f"       └─ {r['why']}")
        return 1 if bad else 0

    if not args.container:
        print("sim.mission: --container is required (scripts/mission.sh raises the plant)")
        return 2

    m = Mission(args.container, out, args.runtime)
    m.session()
    m.ensure_link()
    wanted = [f.strip() for f in args.only.split(",") if f.strip()]
    print(f"\n=== ONE MISSION: one satellite, {len(FEATURES)} features, one report ===")
    for name, fn in FEATURES:
        if wanted and not any(w in name for w in wanted):
            continue
        print(f"\n--- {name}")
        try:
            fn(m)
        except Exception as exc:  # a broken feature must not lose the rest of the run
            m.record(
                name,
                False,
                f"crashed: {type(exc).__name__}: {exc}",
                "graded as FAIL, never skipped",
            )
    if m.client is not None:
        m.ground.close()
    m.bucket("sh", "-c", f"rm -f {BUCKET_DIR}/{m.prefix}*")
    return m.report()


if __name__ == "__main__":
    sys.exit(main())
