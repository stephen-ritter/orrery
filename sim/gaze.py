"""GAZE: steer a body's -Z boresight at another body, from the world's own truth.

Boresight is -Z_B; attitude and error ride MRPs (the truth wire's
``sigma_BN``); the PD torque clamps to the wheel envelope and engages at a
planned absolute sim second (``sim.rendezvous_ats.gaze_engage_s``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from sim.forge_scenario import ForgeBody

#: gravitational parameter [m^3 s^-2], Basilisk's Earth constant, shared by
#: the rule's virtual-time step and the ground plan (sim.rendezvous_ats).
MU = 398600.4415e9

#: the wheel envelope the command is clamped to (N m); every spacecraft here
#: carries 2 N m wheels, so commanding past it lies about what the actuators feel.
TORQUE_MAX = 2.0

#: PD gains, tuned by the offline closed-loop sim (tests/test_rendezvous.py):
#: the error kinetics ``sddot = u/(4I)`` give omega_n = sqrt(KP/4I) and
#: zeta = KD/(2 I omega_n); KP 16 / KD 80 lands at zeta ~ 1.03 with a
#: settling time ~90 s from the 90-degree birth offset, peaking at
#: I*omega ~ 35 N m s against the 125 N m s wheel envelope.
KP = 16.0
KD = 80.0

#: the boresight, body frame: the camera looks down -Z_B.
BORESIGHT_B = np.array([0.0, 0.0, -1.0])

#: a 3-vector wherever it arrives (a tuple off the truth wire, an ndarray in
#: the sim); every entry converts with np.asarray.
Vec = Sequence[float] | np.ndarray


# ------------------------------------------------------------------ quaternions


def mrp_to_q(sigma: Vec) -> np.ndarray:
    """Basilisk's MRP ``sigma_BN`` -> the ``[BN]`` quaternion ``[e1, e2, e3, eta]``."""
    s = np.asarray(sigma[:3], dtype=float)  # accept the wire's 4-wide field too
    s2 = float(s @ s)
    return np.append(2.0 * s / (1.0 + s2), (1.0 - s2) / (1.0 + s2))


def as_q(attitude: Vec) -> np.ndarray:
    """Normalize an attitude to the ``[BN]`` quaternion ``[e1, e2, e3, eta]``.

    Accepts the 3-element MRP ``sigma_BN`` (what truth() and the truth wire
    carry) and a 4-element quaternion; the wire's field is 4-wide with
    padding at slot 3.
    """
    a = np.asarray(attitude, dtype=float)
    return mrp_to_q(a) if a.size == 3 else a


def q_to_matrix(q: Vec) -> np.ndarray:
    """Basilisk's ``[BN]`` direction-cosine matrix of ``q = [e1, e2, e3, eta]``.

    Convention of the state message and ``RigidBodyKinematics.EP2C``:
    ``v_B = C(q) v_N``; the body axes expressed inertially are the columns
    of ``C^T``.
    """
    e1, e2, e3, eta = (float(c) for c in q)
    return np.array(
        [
            [1 - 2 * (e2 * e2 + e3 * e3), 2 * (e1 * e2 + e3 * eta), 2 * (e1 * e3 - e2 * eta)],
            [2 * (e1 * e2 - e3 * eta), 1 - 2 * (e1 * e1 + e3 * e3), 2 * (e2 * e3 + e1 * eta)],
            [2 * (e1 * e3 + e2 * eta), 2 * (e2 * e3 - e1 * eta), 1 - 2 * (e1 * e1 + e2 * e2)],
        ]
    )


def matrix_to_q(c_bn: np.ndarray) -> np.ndarray:
    """A unit quaternion ``[e1, e2, e3, eta]`` from the ``[BN]`` matrix.

    The exact inverse of :func:`q_to_matrix` (``v_B = C(q) v_N``).
    Scalar-first Schaub-Haubold 2.33: in this convention ``e_i`` rides the
    NEGATIVE Levi-Civita differences (``e1 = (C12 - C21) / 4 eta``). Near the
    180-degree singularity (trace ~ -1) the largest-diagonal branch takes
    over; the last step rebuilds ``C`` and flips ``q`` if needed, since
    ``q`` and ``-q`` are one rotation.
    """
    c = np.asarray(c_bn, dtype=float)
    trace = float(np.trace(c))
    if trace > -1.0 + 1e-12:
        s = math.sqrt(trace + 1.0) * 2.0  # s = 4 * eta
        q = np.array(
            [
                (c[1, 2] - c[2, 1]) / s,
                (c[2, 0] - c[0, 2]) / s,
                (c[0, 1] - c[1, 0]) / s,
                0.25 * s,
            ]
        )
    else:  # 180-degree branch: eta ~ 0, take the largest diagonal first
        i = int(np.argmax(np.diag(c)))
        j, k = (i + 1) % 3, (i + 2) % 3
        e = np.zeros(3)
        e[i] = 0.5 * math.sqrt(max(0.0, 1.0 + c[i, i] - c[j, j] - c[k, k]))
        e[j] = c[j, i] / (4.0 * e[i]) if e[i] > 1e-12 else 0.0
        e[k] = c[k, i] / (4.0 * e[i]) if e[i] > 1e-12 else 0.0
        q = np.append(e, 0.0)
    q /= np.linalg.norm(q)
    if not np.allclose(q_to_matrix(q), c, atol=1e-8):
        q = -q  # the ONLY freedom left: q and -q are one rotation
    return q


def boresight_in_n(attitude: Vec) -> np.ndarray:
    """The camera axis ``-Z_B`` expressed in the inertial frame."""
    return q_to_matrix(as_q(attitude)).T @ BORESIGHT_B


def pointing_angle_rad(attitude: Vec, r_chaser: Vec, r_target: Vec) -> float:
    """The angle between the boresight and the true line of sight [rad]."""
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    axis = boresight_in_n(attitude)
    return float(np.arccos(np.clip(np.dot(axis, los), -1.0, 1.0)))


# ------------------------------------------------------------------ the rule


def mrp_error(sigma_cur: Vec, q_des: Vec) -> np.ndarray:
    """The tracking error MRP ``sigma_CR``: current relative to desired.

    Both attitudes pass through ``[BN]`` matrices (``C_CR = C_cur C_des^T``),
    never an eyeballed quaternion composition. Shortest-path flip keeps
    ``|sigma| <= 1``, past which the MRP rule pushes the long way around.
    """
    c_cur = q_to_matrix(as_q(sigma_cur))
    c_des = q_to_matrix(q_des)
    c_cr = c_cur @ c_des.T  # [CR] = [CN][NR]: zero error must read identity
    s = _dcm_to_mrp(c_cr)
    if float(np.linalg.norm(s)) > 1.0:  # shadow set: the SHORT way
        s = -s / float(s @ s)
    return s


def _dcm_to_mrp(c: np.ndarray) -> np.ndarray:
    """MRP from a ``[BN]`` matrix (Schaub-Haubold 3.115, spin about own axis)."""
    e = matrix_to_q(c)
    if e[3] < 0.0:
        e = -e  # the MRP takes the short rotation
    denom = 1.0 + e[3]
    if denom < 1e-12:  # 180 degrees: MRP blows up; land on the shadow side
        return np.array([1e-12, 0.0, 0.0])
    return e[:3] / denom


def bmat_mrp(sigma: np.ndarray) -> np.ndarray:
    """The kinematic matrix ``B(sigma)^T`` Basilisk's state integration obeys.

    Basilisk uses ``sigma_dot = 1/4 B(sigma)^T omega_bn_B``: the TRANSPOSE of
    Schaub's printed ``[B]`` and the QUARTER factor, not the half the Gibbs
    vector earns.
    """
    s = np.asarray(sigma, dtype=float)
    x, y, z = float(s[0]), float(s[1]), float(s[2])
    ss = x * x + y * y + z * z
    return np.array(
        [
            [1 - ss, -2.0 * z, 2.0 * y],
            [2.0 * z, 1 - ss, -2.0 * x],
            [-2.0 * y, 2.0 * x, 1 - ss],
        ]
    )


def desired_q(r_chaser: Vec, v_chaser: Vec, los_n: Vec) -> np.ndarray:
    """The attitude that points -Z_B along ``los_n``, roll keyed to the orbit normal.

    The frame is built body axes-in-inertial as columns: ``z_B = -los`` (so
    the boresight rides the LOS), camera ``y_B`` (its "up") the orbit normal
    projected normal to it, ``x_B = y_B x z_B``. The orbit normal keys the
    roll because the LOS at arrival rides nearly along the velocity, which
    would degenerate a velocity-keyed roll.
    """
    z_b = -np.asarray(los_n, dtype=float)
    z_b /= np.linalg.norm(z_b)
    h = np.cross(np.asarray(r_chaser, dtype=float), np.asarray(v_chaser, dtype=float))
    y_b = h - float(np.dot(h, z_b)) * z_b
    n = np.linalg.norm(y_b)
    if n < 1e-9:  # degenerate: LOS out of the plane
        helper = np.array([0.0, 0.0, 1.0]) if abs(z_b[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        y_b = helper - float(np.dot(helper, z_b)) * z_b
        n = np.linalg.norm(y_b)
    y_b /= n
    x_b = np.cross(y_b, z_b)  # cyclic y x z: z x y is LEFT-handed (det -1),
    # which the det() check below enforces.
    r_nb = np.column_stack([x_b, y_b, z_b])  # active: body axes as columns
    assert np.linalg.det(r_nb) > 0.999, "the desired frame must be right-handed"
    return matrix_to_q(r_nb.T)  # matrix_to_q rides [BN]: pass the transpose


def desired_rate(
    r_chaser: Vec,
    v_chaser: Vec,
    r_target: Vec,
    v_target: Vec,
    q_des: np.ndarray,
    eps: float = 1.0,
) -> np.ndarray:
    """The inertial-frame rate ``[rad/s]`` at which ``q_des`` itself turns.

    Stateless and exact to O(eps): every body is propagated ``eps`` seconds
    on a gravity-only step (both bodies and the rule share Basilisk's mu),
    the desired frame is rebuilt there, and the frame's rotation between the
    two instants becomes a rate.
    """
    r = np.asarray(r_chaser, dtype=float)
    v = np.asarray(v_chaser, dtype=float)
    rt = np.asarray(r_target, dtype=float)
    vt = np.asarray(v_target, dtype=float)
    a = -MU * r / float(np.linalg.norm(r)) ** 3
    at = -MU * rt / float(np.linalg.norm(rt)) ** 3
    r1 = r + eps * v + 0.5 * eps * eps * a
    v1 = v + eps * a
    rt1 = rt + eps * vt + 0.5 * eps * eps * at
    los1 = rt1 - r1
    los1 /= np.linalg.norm(los1)
    q1 = desired_q(r1, v1, los1)
    # omega_des from the two frames, no quaternion composition (the [BN]
    # product rule maps backwards): the active matrices d0, d1 give the
    # inertial skew (d1 - d0) d0^T / eps, whose vector is the rate.
    d1 = q_to_matrix(q1).T  # active: body axes (desired-at-t+eps) in inertial
    d0 = q_to_matrix(q_des).T
    skew = (d1 - d0) @ d0.T / eps
    omega_n = 0.5 * np.array(
        [skew[2, 1] - skew[1, 2], skew[0, 2] - skew[2, 0], skew[1, 0] - skew[0, 1]]
    )
    return q_to_matrix(q_des) @ omega_n  # into the desired body frame: rule's frame


def gaze_torque(
    attitude: Vec,
    omega_bn_b: Vec,
    r_chaser: Vec,
    v_chaser: Vec,
    r_target: Vec,
    v_target: Vec,
) -> np.ndarray:
    """The body-frame torque that steers -Z_B toward the target, N m.

    The error is the MRP ``sigma_CR``, the same representation the truth wire
    carries and Basilisk integrates; the damping rides the RATE ERROR
    ``omega - omega_des``, because a stare is a turn: damping the absolute
    rate would demand a torque the steady rotation never asks for and leave
    a permanent aim offset KD*n/KP. Schaub's tracking structure, no
    quaternion composition, clamped to ``TORQUE_MAX``.
    """
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    q_des = desired_q(r_chaser, v_chaser, los)
    s = mrp_error(attitude, q_des)  # as_q inside takes MRP or quaternion
    omega_des = desired_rate(r_chaser, v_chaser, r_target, v_target, q_des)
    # omega_des was born in the DESIRED frame and the rate is kept in the
    # CURRENT one; s rotates between them. Skipping the transport leaves an
    # error proportional to |s| x n, a slow aim drift that walks a stare out
    # of its band given an hour.
    omega_des = omega_des + np.cross(s, omega_des)
    u = -KP * s - KD * (np.asarray(omega_bn_b, dtype=float) - omega_des)
    norm = float(np.linalg.norm(u))
    if norm > TORQUE_MAX:
        u *= TORQUE_MAX / norm
    return u


def gaze_wrap(
    base: Callable[[np.ndarray], None],  # the channel's own apply_torque
    chaser: ForgeBody,  # the gazing vehicle
    target: ForgeBody,  # the vehicle it stares at
    engage_s: float,
) -> Callable[[np.ndarray], None]:
    """Wrap an apply_torque door so the world adds the stare after ``engage_s``.

    The loop owns the tick's commanded torque (the FCS answer, or zero while
    the loop sleeps); the gaze law rides the same write door, engaged at the
    absolute sim second the ground plan chose, and reads the spacecraft's
    own truth.
    """

    def apply(torque: np.ndarray) -> None:
        extra = np.zeros(3)
        t = chaser.truth()
        if t.sim_time_s >= engage_s:
            tt = target.truth()
            extra = gaze_torque(
                t.sigma_bn,
                t.omega_bn_b,
                t.r_bn_n,
                t.v_bn_n,
                tt.r_bn_n,
                tt.v_bn_n,
            )
        base(np.asarray(torque, dtype=float) + extra)

    return apply
