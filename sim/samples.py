"""Per-tick samples: each spacecraft's truth and FCS mode at every tick, for grading.

``samples.jsonl`` starts with a header line, then holds one line per tick:

    {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0, "spacecraft": ["chief"]}
    {"t": 1.0, "chief": {"omega": [...], "sigma": [...], "battery": 0.6, "fuel_kg": null,
                         "wheel_rads": 12.5, "wheels_rads": [12.5, -3.1, 0.4], "fcs_mode": 1,
                         "pointing_mode": "sun_safe", "pointing_error_deg": 3.2,
                         "pdu": {"undervoltage": false, "trips": 0, "on": ["obc", "payload"]},
                         "zones_c": {"battery": 4.1},
                         "payload": {"collecting": true, "target": "delta", "pointed": true,
                                     "storage_fill_percent": 12.5, "stored_bits": 250000.0,
                                     "failed_partition": null},
                         "downlink": {"rate_bps": 64000.0, "utilisation": 0.4,
                                      "rate_dropped": 0, "queued_bytes": 0},
                         "link": {"delay_s": 1.282, "uplink_in_flight": 1,
                                  "downlink_in_flight": 12, "access": true,
                                  "uplink": true, "downlink": true},
                         "momentum": {"wheels_nms": 0.84, "unloading": true},
                         "modules": {"nav_att": {"omega_BN_B": [0.01, 0.0, -0.02]}}}}

``t`` is on the clock ``events.jsonl`` uses. ``omega`` (rad/s, body) and ``sigma`` (MRP) are
truth; ``battery`` is the state of charge as a fraction, ``wheel_rads`` the fastest wheel
and ``wheels_rads`` each wheel's signed speed; a quantity the spacecraft lacks is null.
``fcs_mode`` is what the flight software's step ack reported for the tick (0 disabled,
1 enabled, 2 safe), null without lockstep.
``pointing_mode`` and ``pointing_error_deg`` are the active pointing mode and the attitude
error to its reference, null without ``[[spacecraft.fsw.modes]]``.
``pdu`` holds the undervoltage cutoff, its trip count and the closed switches, null without
``[pdu.<vehicle>]``; ``zones_c`` each body-mounted thermal node's true temperature [deg C].
``payload`` holds whether the instrument produces data, over which target, whether truth
points at that target within ``max_error_deg``, and the storage fill, null without
``[payload.<vehicle>]``. ``downlink`` is the link emulator's rate cap in force, the share
of it used over the last second and the telemetry frames it dropped, null before the
emulator reports; ``link`` its one-way delay in force [s], the frames in flight each way,
whether a ground station has the spacecraft in contact (``access``, null without a station)
and whether each direction is open, null before it reports.
``momentum`` holds the norm of the total wheel momentum in the
body frame [N m s] and whether the magnetorquers apply an fcs dipole outside DETUMBLE (fcs unloading
the wheels), null without wheels. ``modules`` holds each ``[[telemetry.<vehicle>]]`` set's
fields as the module wrote them, a number or a flat list, null without sets.
``relative_nav`` holds the range the relative navigation sensor's estimate has to its target
[m] and whether that is fit to steer on, null without a sensor or before its first
measurement. ``ranges_m`` holds the true distance to every other spacecraft.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from sim.forge_scenario.body import ForgeBody

FORMAT = "orrery-samples"
VERSION = 1
#: The step-ack FCS mode in which the magnetorquers run B-dot rather than unloading.
FCS_MODE_DETUMBLE = 3
#: The samples file name, in the world's workspace and in the flight record.
SAMPLES_FILE = "samples.jsonl"


def body_sample(body: ForgeBody, fcs_mode: int | None) -> dict[str, Any]:
    """Return one spacecraft's sample for the current tick."""
    truth = body.truth()
    speeds = body.wheel_speeds
    fuel = body.fuel_remaining_kg()
    pointing_error: float | None = None
    if body.has_sim_guidance:
        error_deg, _rate, valid = body.tracking_error()
        pointing_error = error_deg if valid else None
    return {
        "omega": [float(v) for v in truth.omega_bn_b],
        "sigma": [float(v) for v in truth.sigma_bn],
        "battery": body.battery_fraction(),
        "fuel_kg": None if fuel is None else float(fuel),
        "wheel_rads": None if speeds is None else float(np.max(np.abs(speeds))),
        "wheels_rads": None if speeds is None else [float(v) for v in speeds],
        "fcs_mode": fcs_mode,
        "pointing_mode": body.pointing_mode,
        "pointing_error_deg": pointing_error,
        "pdu": pdu_sample(body),
        "zones_c": {name: round(t, 3) for name, t in body.zone_temperatures().items()},
        "payload": payload_sample(body, pointing_error),
        "downlink": body.downlink_load,
        "link": body.link_flight,
        "momentum": momentum_sample(body, fcs_mode),
        "modules": body.module_sample(),
        "relative_nav": relative_sample(body),
    }


def relative_sample(body: ForgeBody) -> dict[str, Any] | None:
    """The relative navigation estimate's range and whether it is usable, or None without one."""
    fix = body.relative_fix()
    if fix is None:
        return None
    distance = round(float(np.linalg.norm(fix["r_H"])), 3)
    return {"target": fix["target"], "range_m": distance, "usable": fix["usable"]}


def momentum_sample(body: ForgeBody, fcs_mode: int | None) -> dict[str, Any] | None:
    """The wheels' total momentum and whether fcs is unloading them, or None without wheels."""
    momentum = body.wheel_momentum_b()
    if momentum is None:
        return None
    unloading = body.has_torquers and body.fcs_torquing and fcs_mode != FCS_MODE_DETUMBLE
    return {"wheels_nms": round(float(np.linalg.norm(momentum)), 6), "unloading": unloading}


def payload_sample(body: ForgeBody, pointing_error: float | None) -> dict[str, Any] | None:
    """The payload's collection and storage fill, or None without a payload.

    ``pointed`` holds while the active pointing mode is the collected target's and the
    true attitude error is within the payload's ``max_error_deg``.
    """
    payload = body.payload
    if payload is None:
        return None
    facts = body.payload_facts()
    target = body.payload_target()
    facts["pointed"] = (
        target is not None
        and body.pointing_mode == target.mode
        and pointing_error is not None
        and pointing_error <= payload.max_error_deg
    )
    return facts


def pdu_sample(body: ForgeBody) -> dict[str, Any] | None:
    """The PDU's cutoff, trip count and closed switches, or None without a PDU."""
    if not body.has_pdu:
        return None
    return {
        "undervoltage": body.undervoltage,
        "trips": body.pdu_stats["trips"],
        "on": [name for name, on in body.switch_states().items() if on],
    }


class SampleRecorder:
    """Append one line per tick to ``samples.jsonl``; a tick listener of the lockstep driver."""

    def __init__(
        self,
        path: Path,
        bodies: Sequence[ForgeBody],
        fcs_modes: Callable[[], Sequence[int | None]],
        time_origin_s: float,
    ) -> None:
        """Write the header; ``fcs_modes`` returns each body's last reported FCS mode."""
        self.path = path
        self.bodies = list(bodies)
        self.fcs_modes = fcs_modes
        header = {
            "format": FORMAT,
            "version": VERSION,
            "time_origin_s": float(time_origin_s),
            "spacecraft": [body.name for body in self.bodies],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(header) + "\n", encoding="utf-8")

    def tick(self, sim_time_s: float) -> None:
        """Append the tick's line."""
        modes = list(self.fcs_modes())
        row: dict[str, Any] = {"t": float(sim_time_s)}
        for body, mode in zip(self.bodies, modes, strict=True):
            row[body.name] = body_sample(body, mode)
        places = {body.name: body.place_N for body in self.bodies}
        for name, here in places.items():
            row[name]["ranges_m"] = {
                other: round(float(np.linalg.norm(there - here)), 3)
                for other, there in places.items()
                if other != name
            }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")


def last_sample(path: Path, tail_bytes: int = 1 << 16) -> dict[str, Any] | None:
    """Return the newest tick line of a samples file, or None before the first tick."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - tail_bytes))
            lines = handle.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        return row if isinstance(row, dict) and "t" in row else None
    return None


def link_delays(row: dict[str, Any] | None) -> dict[str, float]:
    """Return each spacecraft's one-way link delay from a tick line."""
    out: dict[str, float] = {}
    for name, sample in (row or {}).items():
        link = sample.get("link") if isinstance(sample, dict) else None
        if isinstance(link, dict) and isinstance(link.get("delay_s"), int | float):
            out[name] = float(link["delay_s"])
    return out


def link_contact(row: dict[str, Any] | None) -> dict[str, dict[str, bool | None]]:
    """Return each spacecraft's station access and open link directions from a tick line."""
    out: dict[str, dict[str, bool | None]] = {}
    for name, sample in (row or {}).items():
        link = sample.get("link") if isinstance(sample, dict) else None
        if isinstance(link, dict) and "access" in link:
            out[name] = {key: link[key] for key in ("access", "uplink", "downlink")}
    return out


def read_samples(path: Path) -> tuple[dict[str, Any], Iterator[dict[str, Any]]]:
    """Return a samples file's header and an iterator over its tick lines.

    Raises ValueError when the header is missing or names another format.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError(f"{path} is empty")
    header = json.loads(lines[0])
    if header.get("format") != FORMAT or header.get("version") != VERSION:
        raise ValueError(f"{path} is not an {FORMAT} v{VERSION} file")
    rows = (json.loads(line) for line in lines[1:] if line.strip())
    return header, rows
