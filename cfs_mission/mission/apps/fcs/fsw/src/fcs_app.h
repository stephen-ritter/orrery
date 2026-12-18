/*
 * fcs: flight control system. Applies rate-damping torque (-Kp * body rate) to
 * every sensor frame, runs the burn quota and the wheel/stall supervisor, and
 * acks every processed frame with BSK_LINK_STEP_ACK_TLM for the lockstep driver.
 * The loop starts DISABLED; ground enables it over the uplink (see fcs.xml).
 * Gains and limits come from the FCS.Gains and FCS.Limits tables (fcs_tbl.h).
 * SET_POINTING chooses the reference the onboard controller follows; fcs checks
 * it against the vehicle's mode catalogue and supervises the slew (fcs_pointing.c).
 * fcs keeps only checks that act on the frame showing the fault (wheel trip, stall
 * watchdog); LC rules on FCS_MON_TLM carry the rest and command SAFE through SC.
 * DETUMBLE runs B-dot on the magnetorquers and wheel unloading drives them against the
 * wheel momentum (fcs_momentum.c), both configured by FCS.Momentum.
 */

#ifndef FCS_APP_H
#define FCS_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "fcs_tbl.h"

/** Command/data pipe depth (per-tick sensor, onboard and guidance frames + a handful of commands). */
#define FCS_PIPE_DEPTH 16

/** SB receive timeout in ms. */
#define FCS_SB_TIMEOUT 500

/** Number of control axes. */
#define FCS_AXES 3

/** Registered tables, in handle order. */
#define FCS_TBL_GAINS  0
#define FCS_TBL_LIMITS   1
#define FCS_TBL_MOMENTUM 2
#define FCS_TBL_COUNT    3

/** Half-tick tolerance (s) so float rounding cannot close a burn quota one frame early. */
#define FCS_BURN_CLOSE_GUARD_S 0.05

/** Nominal thrust time per forwarded burn frame [s]: one simulation control period. */
#define FCS_BURN_TICK_S 1.0

typedef enum
{
    FCS_MODE_DISABLED = 0,
    FCS_MODE_ENABLED  = 1,
    FCS_MODE_SAFE     = 2, /* supervisor latch: loop stopped until ground recovers */
    FCS_MODE_DETUMBLE = 3  /* B-dot on the magnetorquers, wheels at zero torque; ends in SAFE */
} FCS_Mode_t;

/* Control modes and their owners; values match the fcs.xml enumeration. */
#define FCS_CONTROL_MODE_POINTING        1 /* torque on the wheels  */
#define FCS_CONTROL_MODE_STATION_KEEPING 2 /* force on the thrusters */
#define FCS_CONTROL_MODE_MOMENTUM        3 /* dipoles on the magnetorquers */
#define FCS_OWNER_ONBOARD       1
#define FCS_OWNER_GROUND    2

/* Pointing supervision states; values match the fcs.xml PointingState enumeration. */
#define FCS_POINTING_IDLE           0 /* no onboard controller on the wheels, or no modes */
#define FCS_POINTING_STAGED         1 /* a request waits for the simulation's answer      */
#define FCS_POINTING_SLEWING        2 /* off the reference, inside SlewTimeoutS           */
#define FCS_POINTING_CONVERGED      3 /* reached SlewDoneDeg and SlewDoneRateDps; held to SlewDoneDeg + SlewRearmDeg */
#define FCS_POINTING_NOT_CONVERGING 4 /* off the reference past SlewTimeoutS              */

/* GuidanceState LastResult values (bsk_link.xml). */
#define FCS_POINTING_RESULT_APPLIED 1
#define FCS_POINTING_RESULT_REFUSED 2

/* Wheel unloading states; values match the fcs.xml UnloadState enumeration. */
#define FCS_UNLOAD_IDLE   0
#define FCS_UNLOAD_ACTIVE 1

/** Params slots in SET_POINTING and the pointing frame. */
#define FCS_POINTING_SLOTS 6

/** One mode of the vehicle's catalogue (orrery_tables.h): accepted range per parameter slot. */
typedef struct
{
    const char *Name;
    uint8       Slots;                     /* parameter values the mode takes   */
    double      Low[FCS_POINTING_SLOTS];
    double      High[FCS_POINTING_SLOTS];
    uint8       Whole[FCS_POINTING_SLOTS]; /* 1: the slot holds a vehicle number */
} FCS_PointingMode_t;

typedef struct
{
    CFE_SB_PipeId_t Pipe;

    FCS_Mode_t Mode;

    /* Copies of the active tables, refreshed when table services report an update. */
    CFE_TBL_Handle_t TblHandles[FCS_TBL_COUNT];
    FCS_GainsTbl_t   Gains;
    FCS_LimitsTbl_t  Limits;
    FCS_MomentumTbl_t Momentum;

    /* Frame-stamped ENABLE/DISABLE, applied on PendingAuthFrame. */
    uint8  PendingMode;      /* FCS_Mode_t to enter */
    uint64 PendingAuthFrame;
    uint8  PendingAuthValid;

    /* Frame-stamped SET_CONTROL_MODE control-mode handover. SAFE and DISABLE keep it;
     * a simulation restart clears it. */
    uint8  PendingControlMode;       /* FCS_CONTROL_MODE_POINTING or FCS_CONTROL_MODE_STATION_KEEPING */
    uint8  PendingControlModeOwner;  /* FCS_OWNER_ONBOARD or FCS_OWNER_GROUND   */
    uint64 PendingControlModeFrame;
    uint8  PendingControlModeValid;

    uint32 CommandCounter;
    uint32 CommandErrorCounter;
    uint32 SensorFramesReceived;
    uint32 SensorFramesBadLen;   /* counted, never fatal */
    uint32 TorqueCommandsIssued;
    uint32 StepAcksIssued;       /* lockstep acks (every frame)               */
    uint32 StepAckFailCount;     /* failed ack publishes; the sim will hang  */
    uint32 StepAckResends;       /* re-acks of an already-processed frame    */
    uint64 LastFrameNumber;      /* highest frame this boot; a lower frame
                                  * means the simulation restarted           */
    uint32 TorquePublishFailCount;
    uint32 BurnPublishFailCount;

    double LastSimTimeS;
    double LastTorqueB[FCS_AXES];

    /* Supervisor: latest onboard snapshot. OnboardFrame is the sensor-frame
     * watermark of that snapshot (age in frames). */
    uint32 OnboardFramesReceived;
    uint32 OnboardBadLen;
    uint64 OnboardFrame;
    uint32 OnboardWheelCount; /* filled OnboardWheelSpeeds slots */
    double OnboardWheelSpeeds[ORRERY_MAX_WHEELS];
    double OnboardSunCosine;
    uint32 ModeTrips; /* ENABLED -> SAFE transitions this boot */

    /* The control mode kept in the critical data store, so a processor reset resumes it. */
    CFE_ES_CDSHandle_t CdsHandle;
    bool               CdsValid;
    uint8              CdsMode;

    /* Stall watchdog: watermark at the last HK request and requests since it moved.
     * tick_sch sends the requests on sensor frames; trips only from ENABLED and latches SAFE. */
    uint64 StallLastFrame;
    uint32 SensorSilenceBeats;

    /* Burn quota, timed in sim time from the newest frame at acceptance.
     * BurnSeq is the onboard burn id (wire BurnId, HK LastBurnId). */
    uint8  BurnActive; /* 1 while a quota is open                    */
    double BurnForceN;
    double BurnDurationS;
    double BurnAxisB[FCS_AXES]; /* unit, normalized at acceptance      */
    double BurnStartSimTimeS;
    double PropArmedAtS; /* sim time of the PROP_ARM in HkTlm PropArmed */
    uint64 BurnSeq;
    uint32 BurnFramesForwarded; /* cumulative this boot         */
    double BurnImpulseReported;  /* force x nominal tick, summed */

    /* Pointing: a staged request leaves on the next sensor frame; GuidanceState answers it. */
    uint8  PointingStaged;
    uint8  PointingStagedMode;
    uint8  PointingStagedCount;
    double PointingStagedParams[FCS_POINTING_SLOTS];
    uint64 PointingSeq;     /* requests sent this boot                     */
    uint64 PointingSentSeq; /* request awaiting the simulation, 0 for none */
    double PointingOffSinceS; /* sim time the attitude left the reference  */
    uint32 GuidanceFramesReceived;
    uint32 GuidanceBadLen;
    double GuidanceAttErrorDeg;  /* latest GuidanceState errors, for the monitor */
    double GuidanceRateErrorDps;
    uint8  GuidanceEngaged;      /* 1 while onboard control follows a valid reference */

    /* Fault-protection monitor inputs (FCS_MON_TLM). */
    double MonPrevOmega[FCS_AXES]; /* body rate of the previous frame          */
    uint32 ImuFrozenFrames;        /* consecutive frames with that rate        */
    uint32 GsAccepted;             /* gs_tcp's accepted-command count          */
    double CmdLastAcceptS;         /* sim time that count last moved           */
    uint32 MonPublishFailCount;

    /* Magnetorquers: the two newest magnetometer readings for B-dot, the wheel momentum
     * from the latest onboard state, and the unloading and detumble-exit state. */
    double MagB[FCS_AXES];
    double MagPrevB[FCS_AXES];
    double MagTimeS;
    double MagPrevTimeS;
    uint32 MagSamples;              /* readings since the run started        */
    double WheelMomentumB[FCS_AXES];
    double BodyRateDps;
    uint8  UnloadActive;
    uint8  DetumbleHandoverStaged;  /* wheels (and torquers) go to ground next frame */
    uint32 DetumbleCalmFrames;      /* consecutive frames under the exit rate */
    uint32 DipolePublishFailCount;

    FcsHkTlm_t HkTlm;
} FCS_AppData_t;

extern FCS_AppData_t FCS_AppData;

void FCS_AppMain(void);

void FCS_ClearSafe(uint8 ModeId);
void FCS_TripToSafe(void);
bool FCS_OnboardFresh(uint64 SensorFrame);
void FCS_EgressControlModeFrame(const BskSensorFrame_Payload_t *Sensor, uint8 ControlMode, uint8 Owner);
void FCS_HandleSetPointing(const CFE_SB_Buffer_t *BufPtr);
void FCS_EgressPointing(const BskSensorFrame_Payload_t *Sensor);
void FCS_IngestGuidance(const BskGuidanceState_Payload_t *State);
void FCS_PointingRestart(void);

void FCS_IngestMagnetometer(const BskOnboardState_Payload_t *State);
void FCS_MomentumStep(const BskSensorFrame_Payload_t *Sensor);
void FCS_MomentumRestart(void);
void FCS_HandleDetumble(void);
void FCS_HandleUnloadStart(void);
void FCS_HandleUnloadStop(void);
bool FCS_UnloadArmed(void);
double FCS_MomentumError(void);

#endif /* FCS_APP_H */
