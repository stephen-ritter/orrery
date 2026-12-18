/*
 * fcs table layouts and the bounds their validators hold.
 *
 * The layouts mirror FCS/GainsTable, FCS/LimitsTable and FCS/MomentumTable in fcs.xml and
 * sim/fsw_tables.py;
 * the bounds mirror sim/fsw_tables.py (tests/test_fsw_tables.py fails on any drift).
 * Images are raw little-endian structs behind the cFE file and table headers.
 */
#ifndef FCS_TBL_H
#define FCS_TBL_H

#include "common_types.h"

#define FCS_GAINS_TBL_NAME      "Gains"
#define FCS_GAINS_TBL_FILE      "/cf/fcs_gains.tbl"
#define FCS_LIMITS_TBL_NAME     "Limits"
#define FCS_LIMITS_TBL_FILE     "/cf/fcs_limits.tbl"
#define FCS_MOMENTUM_TBL_NAME   "Momentum"
#define FCS_MOMENTUM_TBL_FILE   "/cf/fcs_momentum.tbl"

/* Gains: 0 < Kp <= FCS_TBL_KP_MAX on every axis [N m per rad/s]. */
#define FCS_TBL_KP_MAX 2000.0

/* Limits: 0 < WheelLimit <= max [rad/s]; beats, ages, burn caps and slew bounds within their ranges. */
#define FCS_TBL_WHEEL_LIMIT_MAX   10000.0
#define FCS_TBL_STALL_BEATS_MIN   1
#define FCS_TBL_STALL_BEATS_MAX   60
#define FCS_TBL_ONBOARD_AGE_MAX   60
#define FCS_TBL_BURN_FORCE_MAX_N  10000.0
#define FCS_TBL_BURN_DURATION_MAX_S 86400.0
#define FCS_TBL_SLEW_DONE_MAX_DEG 180.0
#define FCS_TBL_SLEW_RATE_MAX_DPS 10.0
#define FCS_TBL_SLEW_TIMEOUT_MAX_S 86400.0
#define FCS_TBL_SLEW_REARM_MAX_DEG 180.0
#define FCS_TBL_PROP_ARM_MAX_S    600.0

/* Momentum: gains and thresholds within their ranges; UnloadEnable is 0 or 1. */
#define FCS_TBL_BDOT_GAIN_MAX        1.0e12
#define FCS_TBL_DETUMBLE_RATE_MAX_DPS 10.0
#define FCS_TBL_DETUMBLE_FRAMES_MIN  1
#define FCS_TBL_DETUMBLE_FRAMES_MAX  3600
#define FCS_TBL_UNLOAD_GAIN_MAX      10.0
#define FCS_TBL_MOMENTUM_MAX_NMS     1000.0

/* FCS.Gains: rate-damping gain, torque = -Kp * omega. */
typedef struct
{
    double Kp[3]; /* per-axis proportional gain [N m per rad/s] */
} __attribute__((packed)) FCS_GainsTbl_t;

/* FCS.Limits: supervisor trip points and burn caps. */
typedef struct
{
    double WheelLimit;       /* per-wheel |speed| that trips ENABLED -> SAFE [rad/s]        */
    uint32 SensorStallBeats; /* housekeeping requests without a new sensor frame before SAFE */
    uint32 OnboardMaxAge;    /* sensor frames an onboard snapshot stays usable             */
    double BurnMaxForceN;    /* largest BURN force accepted [N]                            */
    double BurnMaxDurationS; /* longest BURN duration accepted [s]                         */
    double SlewDoneDeg;      /* attitude error under which a slew is complete [deg]        */
    double SlewDoneRateDps;  /* rate error under which a slew is complete [deg/s]          */
    double SlewTimeoutS;     /* time off the reference before NOT_CONVERGING [s]           */
    double SlewRearmDeg;     /* error past SlewDoneDeg that ends a completed slew [deg]    */
    double PropArmTimeoutS;  /* simulated seconds a PROP_ARM stays valid for a BURN [s]    */
} __attribute__((packed)) FCS_LimitsTbl_t;

/* FCS.Momentum: B-dot detumble and magnetic wheel unloading. */
typedef struct
{
    double BdotGain;            /* dipole = -BdotGain * dB/dt [A m^2 s/T]                 */
    double DetumbleExitRateDps; /* body rate under which DETUMBLE ends [deg/s]           */
    uint32 DetumbleExitFrames;  /* consecutive frames under the exit rate before SAFE    */
    uint32 UnloadEnable;        /* 1 lets UNLOAD_START run, 0 refuses it                  */
    double UnloadGain;          /* unloading torque per unit momentum error [1/s]        */
    double UnloadStopNms;       /* momentum error under which unloading ends [N m s]     */
    double UnloadTargetNms[3];  /* wheel momentum unloading drives toward, body [N m s]  */
} __attribute__((packed)) FCS_MomentumTbl_t;

_Static_assert(sizeof(FCS_GainsTbl_t) == 24, "Gains table drift vs fcs.xml");
_Static_assert(sizeof(FCS_LimitsTbl_t) == 72, "Limits table drift vs fcs.xml");
_Static_assert(sizeof(FCS_MomentumTbl_t) == 64, "Momentum table drift vs fcs.xml");

#endif /* FCS_TBL_H */
