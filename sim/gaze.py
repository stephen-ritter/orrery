"""GAZE: steer a body's -Z boresight at another body, from the world's own truth.

The yard's cameras are body-fixed, and every "gaze" before this rung was a
born-attitude (a born ``-90 deg about X`` that survives a co-moving pair).
A transferring vehicle cannot be born pointed: the line-of-sight to the
target swings tens of degrees while the orbit changes shape. So the pointing
is a law, not an angle - and this module is that law, pure numpy, testable
without a world.

One law, three facts:

* **Boresight is -Z_B.** The yard's camera convention (the twin gaze
  comments say it: ``body -Z along -Y - straight BACK``). Pointing the
  camera at a target means holding body ``-Z`` along the line of sight.
* **The truth rides MRPs.** Basilisk's state message and the yard's truth
  wire both carry ``sigma_BN`` as the three-element modified Rodrigues
  parameter - the wire's EDS type says ``Quaternion`` (four doubles wide),
  but only three are ever written, and that padding slot is precisely why
  the burn ledger starts at double 14. The law accepts the MRP wherever
  the world speaks MRP and converts to a quaternion/matrix only where a
  matrix is natural (building the desired frame), converting at that one
  border - never composing quaternions to form an error (see fact three).
* **The wheels own the authority.** The commanded torque is a body-frame
  PD on the MRP tracking error ``sigma_CR`` (current relative to
  desired) - proportional on the error itself, derivative on the true
  body rate - clamped to the wheel envelope (2 N m on the yard's plants).
  Schaub's tracking structure, on the representation the truth wire
  actually rides; quaternion composition deliberately does not (under the
  ``[BN]`` convention the measured product rule maps backwards, and a law
  built on the other reading stares anti-solar forever).
  The law never touches thrust: burns fly born-quiet, the stare flies on
  wheels (the rendezvous sequence's one collision - pointing vs. body-axis
  burn legs - is resolved by the flight sequence, not by the law).

Engagement is an absolute sim second, decided before the flight by the
ground plan (``sim.rendezvous_ats.gaze_engage_s``): a stored schedule and a
world law must agree on the second the stare begins, and the bench refuses
the pair if they disagree.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from sim.forge_scenario import ForgeBody

#: gravitational parameter [m^3 s^-2] - Basilisk's Earth constant, shared by
#: the law's virtual-time step and the ground plan (sim.rendezvous_ats).
MU = 398600.4415e9

#: the wheel envelope the command is clamped to (N m) - the yard's plants
#: all carry 2 N m wheels; commanding past it lies about what the plant feels.
TORQUE_MAX = 2.0

#: PD gains, tuned by the offline closed-loop sim (tests/test_rendezvous.py)
#: on the plant's numbers: the error kinetics ``sddot = u/(4I)`` give
#: omega_n = sqrt(KP/4I) and zeta = KD/(2 I omega_n); KP 16 / KD 80 lands
#: at zeta ~ 1.03 with a settling time ~90 s from the 90-degree birth
#: offset. Momentum stays honest on the way: the slew rides the 2 N m clamp
#: to a peak rate ~0.09 rad/s, I*omega ~ 35 N m s against the 125 N m s
#: wheel envelope, and the residual drag of the rate feedforward
#: (none, at constant rotation) leaves the wheels free. An underdamped
#: choice rings past the FOV band; a heavier-KD one creeps (KP/KD sets the
#: slow pole - KP 4 / KD 100 needed 450 s and the bench would time out
#: honestly failing).
KP = 16.0
KD = 80.0

#: the boresight, body frame: the camera looks down -Z_B.
BORESIGHT_B = np.array([0.0, 0.0, -1.0])

#: a 3-vector wherever it arrives: a tuple off the truth wire, an ndarray
#: inside the numpy sim - every entry here immediately does np.asarray,
#: and the type rides the union so neither door lies to the checker.
Vec = Sequence[float] | np.ndarray


# ------------------------------------------------------------------ quaternions


def mrp_to_q(sigma: Vec) -> np.ndarray:
    """Basilisk's MRP ``sigma_BN`` -> the ``[BN]`` quaternion ``[e1, e2, e3, eta]``."""
    s = np.asarray(sigma[:3], dtype=float)  # accept the wire's 4-wide field too
    s2 = float(s @ s)
    return np.append(2.0 * s / (1.0 + s2), (1.0 - s2) / (1.0 + s2))


def as_q(attitude: Vec) -> np.ndarray:
    """Normalize an attitude to the ``[BN]`` quaternion ``[e1, e2, e3, eta]``.

    Accepts the world's 3-element MRP ``sigma_BN`` and a 4-element
    quaternion alike: the truth() call and the truth WIRE both carry the
    MRP (the wire's field is 4-wide, but its slot 3 is padding - the
    witness slices three), and a quaternion is accepted for the one place
    the module carries one: the desired attitude ``desired_q`` builds.
    """
    a = np.asarray(attitude, dtype=float)
    return mrp_to_q(a) if a.size == 3 else a


def q_to_matrix(q: Vec) -> np.ndarray:
    """Basilisk's ``[BN]`` direction-cosine matrix of ``q = [e1, e2, e3, eta]``.

    Convention of the state message and ``RigidBodyKinematics.EP2C``:
    ``v_B = C(q) v_N``. So the body axis ``a_B`` expressed INERTIALLY is
    ``C^T a_B``, and a body frame built as COLUMNS in the inertial frame
    is ``C^T`` (the active matrix).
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

    The exact inverse of :func:`q_to_matrix` (both ride Basilisk's
    convention: ``v_B = C(q) v_N``; the columns of ``C^T`` are the body
    axes expressed inertially). Scalar-first Schaub-Haubold 2.33: the
    antisymmetric half of ``C`` is ``-2 eta E`` in this convention - so
    ``e_i`` rides the NEGATIVE Levi-Civita differences (``e1 = (C12 - C21)
    / 4 eta``; an eyeballed sign here cost this yard two fake-diverging
    stares). Near the 180-degree singularity (trace ~ -1) the
    largest-diagonal branch takes over, and the last step is the honest
    one: rebuild ``C`` and compare - ``q`` and ``-q`` are one rotation,
    nothing else can be wrong, and no sign of eta is asserted by hand.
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
    """The angle between the boresight and the true line of sight [rad].

    This is the rendezvous witness itself: not a claim about the camera's
    pixels at kilometre range (one pixel is not a witness), but the exact
    geometry the pixels would live in.
    """
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    axis = boresight_in_n(attitude)
    return float(np.arccos(np.clip(np.dot(axis, los), -1.0, 1.0)))


# ------------------------------------------------------------------ the law


def mrp_error(sigma_cur: Vec, q_des: Vec) -> np.ndarray:
    """The tracking error MRP ``sigma_CR``: current relative to desired.

    Built with Basilisk's own convention chain, never an eyeballed
    quaternion composition: convert both attitudes to ``[BN]`` matrices,
    ``C_CR = C_DN^T`` applied left (the current-to-desired map is the
    desired's transpose pre-multiplying the current), then to the MRP the
    kinematics actually integrate. Shortest-path flip: ``|sigma| <= 1``,
    because past the 180-degree shadow switch the MRP law pushes the long
    way around.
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

    MEASURED against the yard's own truth (2026-12-02, chief.toml, born
    tumbling): ``sigma_dot = 1/4 B(sigma)^T omega_bn_B`` - the TRANSPOSE
    of Schaub's printed ``[B]`` (his ``[tilde]`` convention transposes the
    skew half) and the QUARTER, not the half the Gibbs vector earns.
    Guessing either factor costs an orbit of staring at a six-degree
    offset, so the yard measured it once and wrote it down.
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
    projected normal to it, ``x_B = y_B x z_B``. The orbit normal is the
    roll key on purpose: the LOS at arrival rides nearly along the velocity,
    which would degenerate a velocity-keyed roll at the one moment that
    matters, while it stays perpendicular to an in-plane LOS by construction.
    """
    z_b = -np.asarray(los_n, dtype=float)
    z_b /= np.linalg.norm(z_b)
    h = np.cross(np.asarray(r_chaser, dtype=float), np.asarray(v_chaser, dtype=float))
    y_b = h - float(np.dot(h, z_b)) * z_b
    n = np.linalg.norm(y_b)
    if n < 1e-9:  # degenerate: LOS out of the plane (equatorial-LOS assumption broke)
        helper = np.array([0.0, 0.0, 1.0]) if abs(z_b[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        y_b = helper - float(np.dot(helper, z_b)) * z_b
        n = np.linalg.norm(y_b)
    y_b /= n
    x_b = np.cross(y_b, z_b)  # cyclic y x z: z x y is LEFT-handed (det -1),
    # measured here, and the det() wall below is what says so.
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
    on a gravity-only step (both bodies and the law share Basilisk's mu),
    the desired frame is rebuilt there, and the frame's rotation between
    the two instants becomes a rate. No hidden memory, no truth history -
    the same information the law already had, asked one second later.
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
    # product rule maps backwards - measured): the active matrices d0, d1
    # give the inertial skew (d1 - d0) d0^T / eps, whose vector is the rate.
    d1 = q_to_matrix(q1).T  # active: body axes (desired-at-t+eps) in inertial
    d0 = q_to_matrix(q_des).T
    skew = (d1 - d0) @ d0.T / eps
    omega_n = 0.5 * np.array(
        [skew[2, 1] - skew[1, 2], skew[0, 2] - skew[2, 0], skew[1, 0] - skew[0, 1]]
    )
    return q_to_matrix(q_des) @ omega_n  # into the desired body frame: law's frame


def gaze_torque(
    attitude: Vec,
    omega_bn_b: Vec,
    r_chaser: Vec,
    v_chaser: Vec,
    r_target: Vec,
    v_target: Vec,
) -> np.ndarray:
    """The body-frame torque that steers -Z_B toward the target, N m.

    The error is the MRP ``sigma_CR`` (current relative to desired), the
    same representation the truth wire carries and Basilisk integrates;
    the damping rides the RATE ERROR ``omega - omega_des`` (the desired
    frame's own rotation, finite-differenced through gravity), because a
    stare is a TURN: damping the absolute rate would demand a torque the
    steady rotation never asks for, and the price is a permanent aim
    offset KD*n/KP - measured at ~0.05 rad for the orbital rate here.
    Schaub's tracking structure otherwise: no quaternion composition (the
    ``[BN]`` product rule maps BACKWARDS, measured, and a law built on the
    optimistic reading stares anti-solar forever), and a clamp to
    ``TORQUE_MAX`` - the wheels are the envelope and a command that lies
    about it grades a plant the world does not have.
    """
    los = np.asarray(r_target, dtype=float) - np.asarray(r_chaser, dtype=float)
    los /= np.linalg.norm(los)
    q_des = desired_q(r_chaser, v_chaser, los)
    s = mrp_error(attitude, q_des)  # as_q inside takes MRP or quaternion
    omega_des = desired_rate(r_chaser, v_chaser, r_target, v_target, q_des)
    # omega_des was born in the DESIRED frame; the rate is kept in the
    # CURRENT one, and s (small at hold, but the whole point of a hold)
    # rotates between them. Skipping the transport leaves an error
    # proportional to |s| x n - measured as a slow ~1e-5 rad/s aim drift,
    # the one slope that walks a stare out of its band given an hour.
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

    The rig owns the tick's commanded torque (the FCS answer, or zero while
    the loop sleeps); the gaze law is world-side authority riding the SAME
    write door, gated on the absolute sim second the ground plan chose.
    Reads the plant's own truth, so law and witness see one reality.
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
