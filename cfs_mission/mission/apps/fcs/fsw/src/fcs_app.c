/*
 * fcs: rate-damping flight control (see fcs_app.h). The control step runs on
 * sensor frame arrival, not on a timer. */

#include <math.h>
#include <string.h>

#include "cfe.h"
#include "cf_msgids.h"
#include "fcs_app.h"
#include "fcs_burn.h"
#include "fcs_events.h"
#include "fcs_version.h"
#include "orrery_tables.h"
#include "orrery_critical_tbl.h"

FCS_AppData_t FCS_AppData;

static void FCS_ExpirePropArm(void);

/* --------------------------------------------------------------------------
 */

/**
 * Latch SAFE; a trip cancels staged authority commands. With a sun_safe mode the
 * wheels go to onboard control in that mode on the next frame.
 */
void FCS_TripToSafe(void)
{
    FCS_AppData.Mode               = FCS_MODE_SAFE;
    FCS_AppData.ModeTrips++;
    FCS_AppData.HkTlm.Payload.Mode = (uint8)FCS_MODE_SAFE;
    FCS_AppData.PendingAuthValid   = 0;
    FCS_AppData.DetumbleHandoverStaged = 0;
#if ORRERY_FCS_SAFE_MODE_ID != 0
    FCS_AppData.PointingStaged          = 1;
    FCS_AppData.PointingStagedMode      = ORRERY_FCS_SAFE_MODE_ID;
    FCS_AppData.PointingStagedCount     = 0;
    memset(FCS_AppData.PointingStagedParams, 0, sizeof(FCS_AppData.PointingStagedParams));
    FCS_AppData.HkTlm.Payload.PointingState = FCS_POINTING_STAGED;
    FCS_AppData.PendingControlMode      = FCS_CONTROL_MODE_POINTING;
    FCS_AppData.PendingControlModeOwner = FCS_OWNER_ONBOARD;
    FCS_AppData.PendingControlModeFrame = FCS_AppData.LastFrameNumber + 1;
    FCS_AppData.PendingControlModeValid = 1;
    CFE_EVS_SendEvent(FCS_SAFE_POINTING_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "SAFE: onboard control takes the wheels in pointing mode %u from frame %llu",
                      (unsigned int)ORRERY_FCS_SAFE_MODE_ID,
                      (unsigned long long)FCS_AppData.PendingControlModeFrame);
#endif
}

/** End SAFE for a ground pointing command: the rate loop stays off, onboard control points. */
void FCS_ClearSafe(uint8 ModeId)
{
    if (FCS_AppData.Mode != FCS_MODE_SAFE)
    {
        return;
    }
    FCS_AppData.Mode               = FCS_MODE_DISABLED;
    FCS_AppData.HkTlm.Payload.Mode = (uint8)FCS_MODE_DISABLED;
    CFE_EVS_SendEvent(FCS_SAFE_CLEAR_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "SAFE->DISABLED by ground pointing command: onboard control follows mode %u",
                      (unsigned int)ModeId);
}

/* --------------------------------------------------------------------------
 */

/** Refuse a table value outside (Low, High], or [Low, High] when LowIncluded, naming the field. */
static int32 FCS_TblReject(const char *Table, const char *Field, double Value, bool LowIncluded, double Low,
                           double High)
{
    FCS_AppData.HkTlm.Payload.TableRejects++;
    CFE_EVS_SendEvent(FCS_TBL_REJECT_ERR_EID, CFE_EVS_EventType_ERROR, "FCS.%s rejected: %s = %g, need %s%g, %g]",
                      Table, Field, Value, LowIncluded ? "[" : "(", Low, High);
    return CFE_STATUS_VALIDATION_FAILURE;
}

/** True when Value is finite and inside (Low, High]. */
static bool FCS_InRange(double Value, double Low, double High)
{
    return isfinite(Value) && Value > Low && Value <= High;
}

/** Validation callback for FCS.Gains: every axis finite and 0 < Kp <= FCS_TBL_KP_MAX. */
static int32 FCS_ValidateGains(void *TblPtr)
{
    const FCS_GainsTbl_t *Tbl = (const FCS_GainsTbl_t *)TblPtr;
    static const char *const Names[FCS_AXES] = {"Kp[0]", "Kp[1]", "Kp[2]"};

    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        if (!FCS_InRange(Tbl->Kp[Axis], 0.0, FCS_TBL_KP_MAX))
        {
            return FCS_TblReject("Gains", Names[Axis], Tbl->Kp[Axis], false, 0.0, FCS_TBL_KP_MAX);
        }
    }
    return CFE_SUCCESS;
}

/** Validation callback for FCS.Limits: every field inside the ranges in fcs_tbl.h. */
static int32 FCS_ValidateLimits(void *TblPtr)
{
    const FCS_LimitsTbl_t *Tbl = (const FCS_LimitsTbl_t *)TblPtr;

    if (!FCS_InRange(Tbl->WheelLimit, 0.0, FCS_TBL_WHEEL_LIMIT_MAX))
    {
        return FCS_TblReject("Limits", "WheelLimit", Tbl->WheelLimit, false, 0.0, FCS_TBL_WHEEL_LIMIT_MAX);
    }
    if (Tbl->SensorStallBeats < FCS_TBL_STALL_BEATS_MIN || Tbl->SensorStallBeats > FCS_TBL_STALL_BEATS_MAX)
    {
        return FCS_TblReject("Limits", "SensorStallBeats", Tbl->SensorStallBeats, true, FCS_TBL_STALL_BEATS_MIN,
                             FCS_TBL_STALL_BEATS_MAX);
    }
    if (Tbl->OnboardMaxAge > FCS_TBL_ONBOARD_AGE_MAX)
    {
        return FCS_TblReject("Limits", "OnboardMaxAge", Tbl->OnboardMaxAge, true, 0, FCS_TBL_ONBOARD_AGE_MAX);
    }
    if (!FCS_InRange(Tbl->BurnMaxForceN, 0.0, FCS_TBL_BURN_FORCE_MAX_N))
    {
        return FCS_TblReject("Limits", "BurnMaxForceN", Tbl->BurnMaxForceN, false, 0.0, FCS_TBL_BURN_FORCE_MAX_N);
    }
    if (!FCS_InRange(Tbl->BurnMaxDurationS, 0.0, FCS_TBL_BURN_DURATION_MAX_S))
    {
        return FCS_TblReject("Limits", "BurnMaxDurationS", Tbl->BurnMaxDurationS, false, 0.0,
                             FCS_TBL_BURN_DURATION_MAX_S);
    }
    if (!FCS_InRange(Tbl->SlewDoneDeg, 0.0, FCS_TBL_SLEW_DONE_MAX_DEG))
    {
        return FCS_TblReject("Limits", "SlewDoneDeg", Tbl->SlewDoneDeg, false, 0.0, FCS_TBL_SLEW_DONE_MAX_DEG);
    }
    if (!FCS_InRange(Tbl->SlewDoneRateDps, 0.0, FCS_TBL_SLEW_RATE_MAX_DPS))
    {
        return FCS_TblReject("Limits", "SlewDoneRateDps", Tbl->SlewDoneRateDps, false, 0.0,
                             FCS_TBL_SLEW_RATE_MAX_DPS);
    }
    if (!FCS_InRange(Tbl->SlewTimeoutS, 0.0, FCS_TBL_SLEW_TIMEOUT_MAX_S))
    {
        return FCS_TblReject("Limits", "SlewTimeoutS", Tbl->SlewTimeoutS, false, 0.0, FCS_TBL_SLEW_TIMEOUT_MAX_S);
    }
    if (!FCS_InRange(Tbl->SlewRearmDeg, 0.0, FCS_TBL_SLEW_REARM_MAX_DEG))
    {
        return FCS_TblReject("Limits", "SlewRearmDeg", Tbl->SlewRearmDeg, false, 0.0, FCS_TBL_SLEW_REARM_MAX_DEG);
    }
    if (!FCS_InRange(Tbl->PropArmTimeoutS, 0.0, FCS_TBL_PROP_ARM_MAX_S))
    {
        return FCS_TblReject("Limits", "PropArmTimeoutS", Tbl->PropArmTimeoutS, false, 0.0, FCS_TBL_PROP_ARM_MAX_S);
    }
    return CFE_SUCCESS;
}

/** Validation callback for FCS.Momentum: gains, rates and thresholds inside the ranges in fcs_tbl.h. */
static int32 FCS_ValidateMomentum(void *TblPtr)
{
    const FCS_MomentumTbl_t *Tbl = (const FCS_MomentumTbl_t *)TblPtr;
    static const char *const Targets[FCS_AXES] = {"UnloadTargetNms[0]", "UnloadTargetNms[1]", "UnloadTargetNms[2]"};

    if (!FCS_InRange(Tbl->BdotGain, 0.0, FCS_TBL_BDOT_GAIN_MAX))
    {
        return FCS_TblReject("Momentum", "BdotGain", Tbl->BdotGain, false, 0.0, FCS_TBL_BDOT_GAIN_MAX);
    }
    if (!FCS_InRange(Tbl->DetumbleExitRateDps, 0.0, FCS_TBL_DETUMBLE_RATE_MAX_DPS))
    {
        return FCS_TblReject("Momentum", "DetumbleExitRateDps", Tbl->DetumbleExitRateDps, false, 0.0,
                             FCS_TBL_DETUMBLE_RATE_MAX_DPS);
    }
    if (Tbl->DetumbleExitFrames < FCS_TBL_DETUMBLE_FRAMES_MIN || Tbl->DetumbleExitFrames > FCS_TBL_DETUMBLE_FRAMES_MAX)
    {
        return FCS_TblReject("Momentum", "DetumbleExitFrames", Tbl->DetumbleExitFrames, true,
                             FCS_TBL_DETUMBLE_FRAMES_MIN, FCS_TBL_DETUMBLE_FRAMES_MAX);
    }
    if (Tbl->UnloadEnable > 1)
    {
        return FCS_TblReject("Momentum", "UnloadEnable", Tbl->UnloadEnable, true, 0, 1);
    }
    if (!FCS_InRange(Tbl->UnloadGain, 0.0, FCS_TBL_UNLOAD_GAIN_MAX))
    {
        return FCS_TblReject("Momentum", "UnloadGain", Tbl->UnloadGain, false, 0.0, FCS_TBL_UNLOAD_GAIN_MAX);
    }
    if (!FCS_InRange(Tbl->UnloadStopNms, 0.0, FCS_TBL_MOMENTUM_MAX_NMS))
    {
        return FCS_TblReject("Momentum", "UnloadStopNms", Tbl->UnloadStopNms, false, 0.0, FCS_TBL_MOMENTUM_MAX_NMS);
    }
    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        if (!isfinite(Tbl->UnloadTargetNms[Axis]) || fabs(Tbl->UnloadTargetNms[Axis]) > FCS_TBL_MOMENTUM_MAX_NMS)
        {
            return FCS_TblReject("Momentum", Targets[Axis], Tbl->UnloadTargetNms[Axis], true,
                                 -FCS_TBL_MOMENTUM_MAX_NMS, FCS_TBL_MOMENTUM_MAX_NMS);
        }
    }
    return CFE_SUCCESS;
}

/** Return the CRC table services holds for a table's active buffer, or 0 when unknown. */
static uint32 FCS_TblCrc(const char *Name)
{
    CFE_TBL_Info_t Info;

    if (CFE_TBL_GetInfo(&Info, Name) != CFE_SUCCESS)
    {
        return 0;
    }
    return Info.Crc;
}

/** Copy one table's active contents into the app's working copy and report it. */
static void FCS_ApplyTable(uint8 Which, const void *Active, uint64 InForceFrame)
{
    if (Which == FCS_TBL_GAINS)
    {
        memcpy(&FCS_AppData.Gains, Active, sizeof(FCS_AppData.Gains));
        memcpy(FCS_AppData.HkTlm.Payload.Kp, FCS_AppData.Gains.Kp, sizeof(FCS_AppData.HkTlm.Payload.Kp));
        FCS_AppData.HkTlm.Payload.GainsCrc = FCS_TblCrc("FCS." FCS_GAINS_TBL_NAME);
        FCS_AppData.HkTlm.Payload.GainsUpdates++;
        CFE_EVS_SendEvent(FCS_TBL_UPDATE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "FCS.Gains in force from frame %llu: Kp=%+.3g %+.3g %+.3g, CRC 0x%08X",
                          (unsigned long long)InForceFrame, FCS_AppData.Gains.Kp[0],
                          FCS_AppData.Gains.Kp[1], FCS_AppData.Gains.Kp[2],
                          (unsigned int)FCS_AppData.HkTlm.Payload.GainsCrc);
    }
    else if (Which == FCS_TBL_MOMENTUM)
    {
        memcpy(&FCS_AppData.Momentum, Active, sizeof(FCS_AppData.Momentum));
        FCS_AppData.HkTlm.Payload.MomentumCrc = FCS_TblCrc("FCS." FCS_MOMENTUM_TBL_NAME);
        FCS_AppData.HkTlm.Payload.MomentumUpdates++;
        CFE_EVS_SendEvent(FCS_TBL_UPDATE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "FCS.Momentum in force from frame %llu: B-dot gain %g, detumble exit %g deg/s for %u "
                          "frames, unload %s gain %g stop %g N m s, CRC 0x%08X",
                          (unsigned long long)InForceFrame, FCS_AppData.Momentum.BdotGain,
                          FCS_AppData.Momentum.DetumbleExitRateDps,
                          (unsigned int)FCS_AppData.Momentum.DetumbleExitFrames,
                          FCS_AppData.Momentum.UnloadEnable ? "enabled" : "disabled", FCS_AppData.Momentum.UnloadGain,
                          FCS_AppData.Momentum.UnloadStopNms, (unsigned int)FCS_AppData.HkTlm.Payload.MomentumCrc);
    }
    else
    {
        memcpy(&FCS_AppData.Limits, Active, sizeof(FCS_AppData.Limits));
        FCS_AppData.HkTlm.Payload.WheelLimit = FCS_AppData.Limits.WheelLimit;
        FCS_AppData.HkTlm.Payload.LimitsCrc  = FCS_TblCrc("FCS." FCS_LIMITS_TBL_NAME);
        FCS_AppData.HkTlm.Payload.LimitsUpdates++;
        CFE_EVS_SendEvent(FCS_TBL_UPDATE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "FCS.Limits in force from frame %llu: wheel %g rad/s, stall %u, age %u, "
                          "burn %g N/%g s, CRC 0x%08X",
                          (unsigned long long)InForceFrame, FCS_AppData.Limits.WheelLimit,
                          (unsigned int)FCS_AppData.Limits.SensorStallBeats,
                          (unsigned int)FCS_AppData.Limits.OnboardMaxAge, FCS_AppData.Limits.BurnMaxForceN,
                          FCS_AppData.Limits.BurnMaxDurationS, (unsigned int)FCS_AppData.HkTlm.Payload.LimitsCrc);
    }
}

/**
 * Serve table services (validation, activation, dump) and pick up a newly active table,
 * which the control step uses from InForceFrame. Force copies the active table even
 * without an update notice.
 */
static void FCS_ManageTables(uint64 InForceFrame, bool Force)
{
    void        *Active;
    CFE_Status_t Status;

    for (uint8 Which = 0; Which < FCS_TBL_COUNT; ++Which)
    {
        CFE_TBL_Manage(FCS_AppData.TblHandles[Which]);
        Status = CFE_TBL_GetAddress(&Active, FCS_AppData.TblHandles[Which]);
        if (Status == CFE_TBL_INFO_UPDATED || (Force && Status == CFE_SUCCESS))
        {
            FCS_ApplyTable(Which, Active, InForceFrame);
        }
        else if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(FCS_TBL_MANAGE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "table %u address unavailable (0x%08X): last good copy kept", (unsigned int)Which,
                              (unsigned int)Status);
            continue;
        }
        CFE_TBL_ReleaseAddress(FCS_AppData.TblHandles[Which]);
    }
}

/** Register every table and load its default image; any failure stops the app. */
static CFE_Status_t FCS_InitTables(void)
{
    static const struct
    {
        const char             *Name;
        const char             *File;
        size_t                  Size;
        CFE_TBL_CallbackFuncPtr_t Validate;
    } Tables[FCS_TBL_COUNT] = {
        [FCS_TBL_GAINS]  = {FCS_GAINS_TBL_NAME, FCS_GAINS_TBL_FILE, sizeof(FCS_GainsTbl_t), FCS_ValidateGains},
        [FCS_TBL_LIMITS] = {FCS_LIMITS_TBL_NAME, FCS_LIMITS_TBL_FILE, sizeof(FCS_LimitsTbl_t), FCS_ValidateLimits},
        [FCS_TBL_MOMENTUM] = {FCS_MOMENTUM_TBL_NAME, FCS_MOMENTUM_TBL_FILE, sizeof(FCS_MomentumTbl_t),
                              FCS_ValidateMomentum},
    };
    CFE_Status_t Status;
    bool         Recovered = false;

    for (uint8 Which = 0; Which < FCS_TBL_COUNT; ++Which)
    {
        Status = ORRERY_CriticalTblRegister(&FCS_AppData.TblHandles[Which], Tables[Which].Name, Tables[Which].Size,
                                            Tables[Which].Validate, Tables[Which].File, &Recovered);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(FCS_TBL_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "FCS.%s not registered or default %s not loaded: 0x%08X", Tables[Which].Name,
                              Tables[Which].File, (unsigned int)Status);
            return Status;
        }
        if (Recovered)
        {
            CFE_EVS_SendEvent(FCS_TBL_UPDATE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "FCS.%s recovered from the critical data store", Tables[Which].Name);
        }
    }
    FCS_ManageTables(0, true);
    return CFE_SUCCESS;
}

/** Write the control mode to the critical data store when it has changed. */
static void FCS_SaveMode(void)
{
    if (!FCS_AppData.CdsValid || FCS_AppData.CdsMode == (uint8)FCS_AppData.Mode)
    {
        return;
    }
    FCS_AppData.CdsMode = (uint8)FCS_AppData.Mode;
    CFE_ES_CopyToCDS(FCS_AppData.CdsHandle, &FCS_AppData.CdsMode);
}

/**
 * Serve table services, run the sensor-stall watchdog, then send housekeeping.
 * tick_sch sends the request on sensor frames, so a beat counts frames that reached the
 * scheduler and not fcs; a paused world sends no beats. */
static void FCS_SendHk(void)
{
    FCS_ManageTables(FCS_AppData.LastFrameNumber + 1, false);
    if (FCS_AppData.SensorFramesReceived != 0)
    {
        if (FCS_AppData.LastFrameNumber == FCS_AppData.StallLastFrame)
        {
            FCS_AppData.SensorSilenceBeats++;
        }
        else
        {
            FCS_AppData.StallLastFrame       = FCS_AppData.LastFrameNumber;
            FCS_AppData.SensorSilenceBeats   = 0;
        }
        if (FCS_AppData.SensorSilenceBeats >= FCS_AppData.Limits.SensorStallBeats &&
            FCS_AppData.Mode == FCS_MODE_ENABLED)
        {
            FCS_TripToSafe();
            CFE_EVS_SendEvent(FCS_SENSOR_STALL_ERR_EID, CFE_EVS_EventType_ERROR,
                              "rate feed stalled: frame %llu unchanged for %u housekeeping beats: "
                              "ENABLED->SAFE, torque stopped, ground recovery required",
                              (unsigned long long)FCS_AppData.LastFrameNumber,
                              (unsigned int)FCS_AppData.SensorSilenceBeats);
        }
    }
    else
    {
        /* No frame seen yet: nothing to watch. */
        FCS_AppData.StallLastFrame = FCS_AppData.LastFrameNumber;
    }

    FCS_AppData.HkTlm.Payload.WheelMomentumNms =
        sqrt(FCS_AppData.WheelMomentumB[0] * FCS_AppData.WheelMomentumB[0] +
             FCS_AppData.WheelMomentumB[1] * FCS_AppData.WheelMomentumB[1] +
             FCS_AppData.WheelMomentumB[2] * FCS_AppData.WheelMomentumB[2]);
    memcpy(FCS_AppData.HkTlm.Payload.WheelMomentumB, FCS_AppData.WheelMomentumB,
           sizeof(FCS_AppData.HkTlm.Payload.WheelMomentumB));
    FCS_AppData.HkTlm.Payload.BodyRateDps = FCS_AppData.BodyRateDps;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(FCS_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(FCS_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static const char *FCS_ModeName(FCS_Mode_t Mode)
{
    switch (Mode)
    {
        case FCS_MODE_ENABLED:
            return "ENABLED";
        case FCS_MODE_SAFE:
            return "SAFE";
        case FCS_MODE_DETUMBLE:
            return "DETUMBLE";
        default:
            return "DISABLED";
    }
}

/** True when the onboard snapshot is within Limits.OnboardMaxAge frames of SensorFrame. */
bool FCS_OnboardFresh(uint64 SensorFrame)
{
    if (FCS_AppData.OnboardFramesReceived == 0)
    {
        return false;
    }
    if (SensorFrame < FCS_AppData.OnboardFrame)
    {
        return false; /* snapshot from a newer session */
    }
    return (SensorFrame - FCS_AppData.OnboardFrame) <= FCS_AppData.Limits.OnboardMaxAge;
}

/** Largest |wheel speed| in the current knowledge snapshot. */
static double FCS_WorstWheelAbs(void)
{
    double Worst = 0.0;

    for (uint32 Wheel = 0; Wheel < FCS_AppData.OnboardWheelCount; ++Wheel)
    {
        double Magnitude = fabs(FCS_AppData.OnboardWheelSpeeds[Wheel]);
        if (Magnitude > Worst)
        {
            Worst = Magnitude;
        }
    }
    return Worst;
}

static bool FCS_WheelsAtLimit(void)
{
    return FCS_WorstWheelAbs() >= FCS_AppData.Limits.WheelLimit;
}

/* --------------------------------------------------------------------------
 */

/** Close the open burn quota; the caller sends the event saying why. */
static void FCS_CloseBurn(void)
{
    FCS_AppData.BurnActive              = 0;
    FCS_AppData.HkTlm.Payload.BurnState = 0;
}

/** The effector a control mode hands over, for events. */
static const char *FCS_ControlModeName(uint8 ControlMode)
{
    switch (ControlMode)
    {
        case FCS_CONTROL_MODE_STATION_KEEPING:
            return "station-keeping";
        case FCS_CONTROL_MODE_MOMENTUM:
            return "momentum";
        default:
            return "pointing";
    }
}

/** Publish a control-mode handover on the frame it takes effect; the simulation may refuse it. */
void FCS_EgressControlModeFrame(const BskSensorFrame_Payload_t *Sensor, uint8 ControlMode, uint8 Owner)
{
    BskControlModeCmdTlm_t ControlModePkt;
    CFE_Status_t   Status;

    CFE_MSG_Init(CFE_MSG_PTR(ControlModePkt.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID),
                 sizeof(ControlModePkt));
    ControlModePkt.Payload.SimTimeS = Sensor->SimTimeS;
    ControlModePkt.Payload.Frame    = Sensor->Frame;
    ControlModePkt.Payload.ControlMode      = ControlMode;
    ControlModePkt.Payload.Owner    = Owner;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(ControlModePkt.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(ControlModePkt.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(FCS_SET_CONTROL_MODE_APPLY_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "control-mode handover in force from frame %llu: %s to %s",
                          (unsigned long long)Sensor->Frame, FCS_ControlModeName(ControlMode),
                          (Owner == FCS_OWNER_GROUND) ? "ground" : "control mode");
    }
    else
    {
        /* Nothing reached the simulation, so the previous owner keeps the effector. */
        CFE_EVS_SendEvent(FCS_SET_CONTROL_MODE_TLM_ERR_EID, CFE_EVS_EventType_ERROR,
                          "control-mode handover frame publish rejected (status %d): control mode unchanged", (int)Status);
    }
}

/** Forward one burn frame for an open quota; called once per new sensor frame. */
static void FCS_EgressBurnFrame(const BskSensorFrame_Payload_t *Sensor)
{
    BskBurnCmdTlm_t Burn;
    CFE_Status_t    Status;
    double          ThrustS;

    if (!FCS_AppData.BurnActive)
    {
        return;
    }

    ThrustS = FCS_BurnTickThrustS(Sensor->SimTimeS - FCS_AppData.BurnStartSimTimeS, FCS_AppData.BurnDurationS);
    if (ThrustS <= 0.0)
    {
        FCS_CloseBurn();
        CFE_EVS_SendEvent(FCS_BURN_DONE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "burn %llu complete: %g N for %.2f s, %lu frames, reported %.4g N s (t=%.1fs)",
                          (unsigned long long)FCS_AppData.BurnSeq, FCS_AppData.BurnForceN, FCS_AppData.BurnDurationS,
                          (unsigned long)FCS_AppData.BurnFramesForwarded, FCS_AppData.BurnImpulseReported,
                          Sensor->SimTimeS);
        return;
    }

    CFE_MSG_Init(CFE_MSG_PTR(Burn.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_BURN_COMMAND_TLM_MID), sizeof(Burn));
    Burn.Payload.SimTimeS = Sensor->SimTimeS;
    Burn.Payload.ForceN   = FCS_AppData.BurnForceN;
    memcpy(Burn.Payload.AxisB, FCS_AppData.BurnAxisB, sizeof(Burn.Payload.AxisB));
    Burn.Payload.Frame   = Sensor->Frame;
    Burn.Payload.BurnId  = FCS_AppData.BurnSeq;
    Burn.Payload.ThrustS = ThrustS;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Burn.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Burn.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        FCS_AppData.BurnFramesForwarded++;
        FCS_AppData.BurnImpulseReported += FCS_AppData.BurnForceN * ThrustS;
        FCS_AppData.HkTlm.Payload.BurnState           = 1;
        FCS_AppData.HkTlm.Payload.BurnFramesForwarded = FCS_AppData.BurnFramesForwarded;
        FCS_AppData.HkTlm.Payload.BurnImpulseReported  = FCS_AppData.BurnImpulseReported;
    }
    else
    {
        if (FCS_AppData.BurnPublishFailCount == 0)
        {
            CFE_EVS_SendEvent(FCS_BURN_TLM_ERR_EID, CFE_EVS_EventType_ERROR,
                              "burn frame publish rejected: 0x%08X", (unsigned int)Status);
        }
        FCS_AppData.BurnPublishFailCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/** Ack a processed sensor frame for the lockstep driver, in every mode. */
static void FCS_StepAck(const BskSensorFrame_Payload_t *Sensor)
{
    BskStepAckTlm_t Ack;
    CFE_Status_t    Status;

    CFE_MSG_Init(CFE_MSG_PTR(Ack.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_STEP_ACK_TLM_MID), sizeof(Ack));
    Ack.Payload.SimTimeS      = Sensor->SimTimeS;
    Ack.Payload.Frame         = Sensor->Frame;
    Ack.Payload.Mode          = (uint8)FCS_AppData.Mode;
    Ack.Payload.TorquesIssued = FCS_AppData.TorqueCommandsIssued;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Ack.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Ack.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        FCS_AppData.StepAcksIssued++;
    }
    else if (FCS_AppData.StepAckFailCount == 0)
    {
        /* Report once: the simulation will hang waiting for this ack. */
        CFE_EVS_SendEvent(FCS_STEP_ACK_ERR_EID, CFE_EVS_EventType_ERROR, "step ack publish rejected: 0x%08X",
                          (unsigned int)Status);
        FCS_AppData.StepAckFailCount++;
    }
    else
    {
        FCS_AppData.StepAckFailCount++;
    }
}

/* --------------------------------------------------------------------------
 */

#if ORRERY_FAULT_PROTECTION
/**
 * Publish this frame's FCS_MON_TLM, then ask LC to sample every actionpoint against it.
 */
static void FCS_SendMonitor(const BskSensorFrame_Payload_t *Sensor)
{
    FcsMonTlm_t           Mon;
    OrreryLcSampleApCmd_t Sample;
    CFE_Status_t          Status;

    memset(&Mon, 0, sizeof(Mon));
    CFE_MSG_Init(CFE_MSG_PTR(Mon.TelemetryHeader), CFE_SB_ValueToMsgId(FCS_MON_TLM_MID), sizeof(Mon));
    Mon.Payload.Frame           = (uint32)Sensor->Frame;
    Mon.Payload.FcsMode         = (uint32)FCS_AppData.Mode;
    Mon.Payload.WheelCount      = FCS_AppData.OnboardWheelCount;
    Mon.Payload.MaxWheelSpeed   = (float)FCS_WorstWheelAbs();
    Mon.Payload.AttErrorDeg     = (float)FCS_AppData.GuidanceAttErrorDeg;
    Mon.Payload.RateErrorDps    = (float)FCS_AppData.GuidanceRateErrorDps;
    Mon.Payload.PointingEngaged = FCS_AppData.GuidanceEngaged;
    Mon.Payload.PointingState   = FCS_AppData.HkTlm.Payload.PointingState;
    Mon.Payload.ImuFrozenFrames = FCS_AppData.ImuFrozenFrames;
    if (FCS_AppData.OnboardFramesReceived != 0 && Sensor->Frame >= FCS_AppData.OnboardFrame)
    {
        Mon.Payload.OnboardAgeFrames = (uint32)(Sensor->Frame - FCS_AppData.OnboardFrame);
    }
    Mon.Payload.CmdSilenceS = (float)(Sensor->SimTimeS - FCS_AppData.CmdLastAcceptS);
    Mon.Payload.BodyRateDps      = (float)FCS_AppData.BodyRateDps;
    Mon.Payload.WheelMomentumNms = (float)FCS_MomentumError();
    Mon.Payload.UnloadArmed      = FCS_UnloadArmed() ? 1 : 0;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Mon.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Mon.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        memset(&Sample, 0, sizeof(Sample));
        CFE_MSG_Init(CFE_MSG_PTR(Sample.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_LC_SAMPLE_AP_MID),
                     sizeof(Sample));
        Sample.Payload.StartIndex = 0xFFFF; /* LC_ALL_ACTIONPOINTS */
        Sample.Payload.EndIndex   = 0xFFFF;
        Sample.Payload.UpdateAge  = 1;
        Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Sample.CommandHeader), true);
    }
    if (Status != CFE_SUCCESS)
    {
        if (FCS_AppData.MonPublishFailCount == 0)
        {
            CFE_EVS_SendEvent(FCS_MON_ERR_EID, CFE_EVS_EventType_ERROR,
                              "fault-protection monitor publish rejected: 0x%08X", (unsigned int)Status);
        }
        FCS_AppData.MonPublishFailCount++;
    }
}
#endif

/** Count frames whose body rate repeats the previous one exactly: a held IMU reading. */
static void FCS_TrackImu(const BskSensorFrame_Payload_t *Sensor)
{
    if (FCS_AppData.SensorFramesReceived > 1 &&
        memcmp(FCS_AppData.MonPrevOmega, Sensor->OmegaBnB, sizeof(FCS_AppData.MonPrevOmega)) == 0)
    {
        FCS_AppData.ImuFrozenFrames++;
    }
    else
    {
        FCS_AppData.ImuFrozenFrames = 0;
    }
    memcpy(FCS_AppData.MonPrevOmega, Sensor->OmegaBnB, sizeof(FCS_AppData.MonPrevOmega));
    if (FCS_AppData.SensorFramesReceived == 1)
    {
        FCS_AppData.CmdLastAcceptS = Sensor->SimTimeS; /* command silence counts from the first frame */
    }
}

/** Note when gs_tcp's accepted-command count moves, for the command-loss monitor. */
static void FCS_IngestGroundCount(const GsTcpVccTlm_t *Vcc)
{
    if (Vcc->Payload.Accepted != FCS_AppData.GsAccepted)
    {
        FCS_AppData.GsAccepted     = Vcc->Payload.Accepted;
        FCS_AppData.CmdLastAcceptS = FCS_AppData.LastSimTimeS;
    }
}

/* --------------------------------------------------------------------------
 */

/** Enter ENABLED, refused while SAFE and the wheels are still at the limit. */
static bool FCS_EnterEnabled(void)
{
    if (FCS_AppData.Mode == FCS_MODE_SAFE && FCS_OnboardFresh(FCS_AppData.LastFrameNumber) &&
        FCS_WheelsAtLimit())
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_ENABLE_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "ENABLE refused in SAFE: wheel %+.1f rad/s still at limit %.1f; load a higher "
                          "FCS.Limits WheelLimit or manage momentum first",
                          FCS_WorstWheelAbs(), FCS_AppData.Limits.WheelLimit);
        return false;
    }
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    FCS_AppData.Mode               = FCS_MODE_ENABLED;
    FCS_AppData.HkTlm.Payload.Mode = (uint8)FCS_MODE_ENABLED;
    /* Restart the stall watchdog from the current frame. */
    FCS_AppData.StallLastFrame     = FCS_AppData.LastFrameNumber;
    FCS_AppData.SensorSilenceBeats = 0;
    CFE_EVS_SendEvent(FCS_ENABLE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "control loop ENABLED: torque = -Kp * omega, Kp=%+.3g %+.3g %+.3g", FCS_AppData.Gains.Kp[0],
                      FCS_AppData.Gains.Kp[1], FCS_AppData.Gains.Kp[2]);
    return true;
}

static void FCS_EnterDisabled(void)
{
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    FCS_AppData.Mode               = FCS_MODE_DISABLED;
    FCS_AppData.HkTlm.Payload.Mode = (uint8)FCS_MODE_DISABLED;
    CFE_EVS_SendEvent(FCS_DISABLE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "control loop DISABLED: sensor frames still ingested, no torque commanded");
}

static void FCS_ControlStep(const BskSensorFrame_Payload_t *Sensor)
{
    BskTorqueCmdTlm_t Torque;
    CFE_Status_t      Status;

    /* The lockstep driver resends a frame until acked: re-ack a repeat without
     * re-running the step. A lower frame number means the simulation restarted. */
    if (Sensor->Frame == FCS_AppData.LastFrameNumber)
    {
        FCS_AppData.StepAckResends++;
        FCS_StepAck(Sensor);
        return;
    }
    if (Sensor->Frame < FCS_AppData.LastFrameNumber)
    {
        if (FCS_AppData.SensorFramesReceived != 0)
        {
            CFE_EVS_SendEvent(FCS_SESSION_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "basilisk session restarted: frame %llu after %llu",
                              (unsigned long long)Sensor->Frame,
                              (unsigned long long)FCS_AppData.LastFrameNumber);
        }
        FCS_AppData.SensorFramesReceived = 0;
        FCS_AppData.TorqueCommandsIssued = 0;
        FCS_AppData.HkTlm.Payload.SensorFramesReceived = 0;
        FCS_AppData.HkTlm.Payload.TorqueCommandsIssued = 0;
        /* Reset the stall watchdog to the new run. */
        FCS_AppData.StallLastFrame     = Sensor->Frame;
        FCS_AppData.SensorSilenceBeats = 0;
        FCS_AppData.ImuFrozenFrames    = 0;
        if (FCS_AppData.BurnActive)
        {
            /* A burn is timed in the old run's sim time: close it. */
            FCS_CloseBurn();
        }
        FCS_AppData.HkTlm.Payload.PropArmed = 0;
        if (FCS_AppData.PendingControlModeValid)
        {
            /* A staged handover refers to the old run's frame numbers: drop it. */
            FCS_AppData.PendingControlModeValid = 0;
        }
        FCS_PointingRestart();
        FCS_MomentumRestart();
    }
    FCS_AppData.LastFrameNumber = Sensor->Frame;

    FCS_AppData.SensorFramesReceived++;
    FCS_AppData.LastSimTimeS = Sensor->SimTimeS;
    FCS_TrackImu(Sensor);
    FCS_ExpirePropArm();

    /* Apply staged ENABLE/DISABLE before the supervisor check, so it is
     * supervised and actuates on this frame. A staged ENABLE can still be refused. */
    if (FCS_AppData.PendingAuthValid && Sensor->Frame >= FCS_AppData.PendingAuthFrame)
    {
        uint8 ModeAtApply = FCS_AppData.PendingMode;
        FCS_AppData.PendingAuthValid = 0;
        if (ModeAtApply == (uint8)FCS_MODE_ENABLED)
        {
            if (FCS_EnterEnabled())
            {
                CFE_EVS_SendEvent(FCS_SET_AUTH_APPLY_INF_EID, CFE_EVS_EventType_INFORMATION,
                                  "staged authority in force from frame %llu: ENABLED",
                                  (unsigned long long)Sensor->Frame);
            }
            else
            {
                CFE_EVS_SendEvent(FCS_SET_AUTH_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "staged ENABLE refused at frame %llu: the refusal stands, ground decides again",
                                  (unsigned long long)Sensor->Frame);
            }
        }
        else
        {
            FCS_EnterDisabled();
            CFE_EVS_SendEvent(FCS_SET_AUTH_APPLY_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "staged authority in force from frame %llu: DISABLED",
                              (unsigned long long)Sensor->Frame);
        }
    }

    /* Apply a staged control-mode handover regardless of mode: ground may use it
     * to move an effector away from a loop the supervisor stopped. */
    if (FCS_AppData.PendingControlModeValid && Sensor->Frame >= FCS_AppData.PendingControlModeFrame)
    {
        uint8 ControlModeAtApply = FCS_AppData.PendingControlMode;
        uint8 OwnerAtApply       = FCS_AppData.PendingControlModeOwner;
        FCS_AppData.PendingControlModeValid = 0;
        FCS_EgressControlModeFrame(Sensor, ControlModeAtApply, OwnerAtApply);
    }

    /* A staged pointing request rides this frame, in any mode: it sets the reference, not the effectors. */
    FCS_EgressPointing(Sensor);

    /* A table committed since the last frame is in force from this one. */
    FCS_ManageTables(Sensor->Frame, false);

    /* Supervisor first: no torque on the frame that shows a wheel at its limit. */
    if (FCS_AppData.Mode == FCS_MODE_ENABLED && FCS_OnboardFresh(Sensor->Frame) && FCS_WheelsAtLimit())
    {
        FCS_TripToSafe();
        CFE_EVS_SendEvent(FCS_MODE_SAFE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "wheel %+.1f rad/s at limit %.1f (t=%.1fs frame=%llu): ENABLED->SAFE, torque stopped, "
                          "ground recovery required",
                          FCS_WorstWheelAbs(), FCS_AppData.Limits.WheelLimit, Sensor->SimTimeS,
                          (unsigned long long)Sensor->Frame);
    }

    if (FCS_AppData.Mode == FCS_MODE_ENABLED)
    {
        CFE_MSG_Init(CFE_MSG_PTR(Torque.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_TORQUE_COMMAND_TLM_MID),
                     sizeof(Torque));
        Torque.Payload.SimTimeS = Sensor->SimTimeS;
        Torque.Payload.Frame    = Sensor->Frame;
        for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
        {
            Torque.Payload.TorqueSumB[Axis] = -FCS_AppData.Gains.Kp[Axis] * Sensor->OmegaBnB[Axis];
            FCS_AppData.LastTorqueB[Axis]   = Torque.Payload.TorqueSumB[Axis];
        }

        CFE_SB_TimeStampMsg(CFE_MSG_PTR(Torque.TelemetryHeader));
        Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Torque.TelemetryHeader), true);
        if (Status == CFE_SUCCESS)
        {
            FCS_AppData.TorqueCommandsIssued++;
            FCS_AppData.HkTlm.Payload.TorqueCommandsIssued = FCS_AppData.TorqueCommandsIssued;
        }
        else
        {
            if (FCS_AppData.TorquePublishFailCount == 0)
            {
                CFE_EVS_SendEvent(FCS_TORQUE_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "torque publish rejected: 0x%08X", (unsigned int)Status);
            }
            FCS_AppData.TorquePublishFailCount++;
        }
    }

    /* Dipoles and burn after torque, then the monitor; the ack goes last. */
    FCS_MomentumStep(Sensor);
    FCS_EgressBurnFrame(Sensor);
#if ORRERY_FAULT_PROTECTION
    FCS_SendMonitor(Sensor);
#endif

    /* Ack in every mode so the lockstep driver keeps stepping. */
    FCS_StepAck(Sensor);
}

/* --------------------------------------------------------------------------
 */

/**
 * Hand a control mode's effector to its control law or to ground. Validates the
 * mode, owner and stamp; the simulation reports its own refusals.
 */
static void FCS_HandleSetControlMode(const CFE_SB_Buffer_t *BufPtr)
{
    const FcsSetControlModeCmd_t *Cmd = (const FcsSetControlModeCmd_t *)BufPtr;
    size_t                Size;
    uint8                 ControlMode;
    uint8                 Mode;
    uint8                 Owner;
    uint64                ApplyFrame;
    BskSensorFrame_Payload_t Last;

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(FcsSetControlModeCmd_t))
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_CONTROL_MODE length %u, expected %u: ignored",
                          (unsigned int)Size, (unsigned int)sizeof(FcsSetControlModeCmd_t));
        return;
    }

    ControlMode        = Cmd->Payload.ControlMode;
    Mode       = Cmd->Payload.Mode;
    ApplyFrame = Cmd->Payload.ApplyFrame;
    if (ControlMode != FCS_CONTROL_MODE_POINTING && ControlMode != FCS_CONTROL_MODE_STATION_KEEPING &&
        ControlMode != FCS_CONTROL_MODE_MOMENTUM)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_CONTROL_MODE control mode %u unknown: need 1 (pointing), 2 (station-keeping) or 3 "
                          "(momentum): ignored",
                          (unsigned int)ControlMode);
        return;
    }
    if (Mode != 1 && Mode != 2)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_CONTROL_MODE mode %u unknown: need 1 (ENABLE) or 2 (DISABLE): ignored",
                          (unsigned int)Mode);
        return;
    }

    Owner              = (Mode == 1) ? FCS_OWNER_ONBOARD : FCS_OWNER_GROUND;
    FCS_AppData.HkTlm.Payload.CommandCounter++;

    if (ApplyFrame == 0 || ApplyFrame <= FCS_AppData.LastFrameNumber)
    {
        /* Immediate, or late (reported as an error). */
        if (ApplyFrame != 0)
        {
            CFE_EVS_SendEvent(FCS_SET_CONTROL_MODE_LATE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "SET_CONTROL_MODE apply frame %llu already past (last frame %llu): handed over on arrival",
                              (unsigned long long)ApplyFrame,
                              (unsigned long long)FCS_AppData.LastFrameNumber);
        }
        FCS_AppData.PendingControlModeValid = 0; /* replaces any staged command */
        memset(&Last, 0, sizeof(Last));
        Last.SimTimeS = FCS_AppData.LastSimTimeS;
        Last.Frame    = FCS_AppData.LastFrameNumber;
        FCS_EgressControlModeFrame(&Last, ControlMode, Owner);
        return;
    }

    /* Stage for FCS_ControlStep; a later command restages. */
    FCS_AppData.PendingControlMode      = ControlMode;
    FCS_AppData.PendingControlModeOwner = Owner;
    FCS_AppData.PendingControlModeFrame = ApplyFrame;
    FCS_AppData.PendingControlModeValid = 1;
    CFE_EVS_SendEvent(FCS_SET_CONTROL_MODE_STAGED_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "control-mode handover staged: %s to %s from frame %llu", FCS_ControlModeName(ControlMode),
                      (Owner == FCS_OWNER_GROUND) ? "ground" : "control mode",
                      (unsigned long long)ApplyFrame);
}

/* --------------------------------------------------------------------------
 */

static void FCS_HandleSetAuthority(const CFE_SB_Buffer_t *BufPtr)
{
    const FcsSetAuthorityCmd_t *Cmd = (const FcsSetAuthorityCmd_t *)BufPtr;
    size_t                      Size;
    uint8                       Mode;
    uint64                      ApplyFrame;

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(FcsSetAuthorityCmd_t))
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "SET_AUTHORITY length %u, expected %u: ignored",
                          (unsigned int)Size, (unsigned int)sizeof(FcsSetAuthorityCmd_t));
        return;
    }

    /* Mode uses the FCS_CMD codes: 1 ENABLE, 2 DISABLE. */
    Mode       = Cmd->Payload.Mode;
    ApplyFrame = Cmd->Payload.ApplyFrame;
    if (Mode != 1 && Mode != 2)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_AUTHORITY mode %u unknown: need 1 (ENABLE) or 2 (DISABLE): ignored",
                          (unsigned int)Mode);
        return;
    }

    if (ApplyFrame == 0 || ApplyFrame <= FCS_AppData.LastFrameNumber)
    {
        /* Immediate, or late (reported as an error). */
        if (ApplyFrame != 0)
        {
            CFE_EVS_SendEvent(FCS_SET_AUTH_LATE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "SET_AUTHORITY apply frame %llu already past (last frame %llu): mode entered on arrival",
                              (unsigned long long)ApplyFrame, (unsigned long long)FCS_AppData.LastFrameNumber);
        }
        FCS_AppData.PendingAuthValid = 0; /* replaces any staged command */
        if (Mode == 1)
        {
            FCS_EnterEnabled();
        }
        else
        {
            FCS_EnterDisabled();
        }
        return;
    }

    /* Stage for FCS_ControlStep; a later command restages, an immediate
     * ENABLE/DISABLE or a SAFE trip cancels it. */
    FCS_AppData.PendingMode      = (Mode == 1) ? (uint8)FCS_MODE_ENABLED : (uint8)FCS_MODE_DISABLED;
    FCS_AppData.PendingAuthFrame = ApplyFrame;
    FCS_AppData.PendingAuthValid = 1;
    CFE_EVS_SendEvent(FCS_SET_AUTH_STAGED_INF_EID, CFE_EVS_EventType_INFORMATION, "authority staged: %s from frame %llu",
                      (Mode == 1) ? "ENABLED" : "DISABLED", (unsigned long long)ApplyFrame);
}

/* --------------------------------------------------------------------------
 */

/** PROP_ARM: arm the latch valve for one BURN within FCS.Limits PropArmTimeoutS. */
static void FCS_HandlePropArm(void)
{
    FCS_AppData.HkTlm.Payload.PropArmed = 1;
    FCS_AppData.PropArmedAtS            = FCS_AppData.LastSimTimeS;
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    CFE_EVS_SendEvent(FCS_PROP_ARM_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "propulsion armed: BURN within %.0f s (t=%.1fs)", FCS_AppData.Limits.PropArmTimeoutS,
                      FCS_AppData.LastSimTimeS);
}

/** PROP_SAFE: close the latch valve without burning. */
static void FCS_HandlePropSafe(void)
{
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    CFE_EVS_SendEvent(FCS_PROP_ARM_INF_EID, CFE_EVS_EventType_INFORMATION, "propulsion safed%s (t=%.1fs)",
                      FCS_AppData.HkTlm.Payload.PropArmed ? "" : ": was not armed", FCS_AppData.LastSimTimeS);
    FCS_AppData.HkTlm.Payload.PropArmed = 0;
}

/** Drop an arm older than FCS.Limits PropArmTimeoutS of simulated time. */
static void FCS_ExpirePropArm(void)
{
    if (FCS_AppData.HkTlm.Payload.PropArmed &&
        FCS_AppData.LastSimTimeS - FCS_AppData.PropArmedAtS > FCS_AppData.Limits.PropArmTimeoutS)
    {
        FCS_AppData.HkTlm.Payload.PropArmed = 0;
        CFE_EVS_SendEvent(FCS_PROP_ARM_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "propulsion arm expired after %.0f s (t=%.1fs)", FCS_AppData.Limits.PropArmTimeoutS,
                          FCS_AppData.LastSimTimeS);
    }
}

/** FCS_BURN: open a quota of force along a body axis for a duration; one at a time, armed first. */
static void FCS_HandleBurn(const CFE_SB_Buffer_t *BufPtr)
{
    const FcsBurnCmd_t *Cmd = (const FcsBurnCmd_t *)BufPtr;
    size_t              Size;
    double              Force;
    double              Duration;
    double              Axis[FCS_AXES];
    double              NormSq  = 0.0;
    bool                Acceptable;

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(FcsBurnCmd_t))
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        FCS_AppData.HkTlm.Payload.BurnCommandsRefused++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "BURN length %u, expected %u: ignored",
                          (unsigned int)Size, (unsigned int)sizeof(FcsBurnCmd_t));
        return;
    }

    Force    = Cmd->Payload.ForceN;
    Duration = Cmd->Payload.DurationS;
    for (uint8 i = 0; i < FCS_AXES; ++i)
    {
        Axis[i] = Cmd->Payload.AxisB[i];
        NormSq += Axis[i] * Axis[i];
    }

    Acceptable = isfinite(Force) && Force > 0.0 && Force <= FCS_AppData.Limits.BurnMaxForceN && isfinite(Duration) &&
                 Duration > 0.0 && Duration <= FCS_AppData.Limits.BurnMaxDurationS && isfinite(Axis[0]) &&
                 isfinite(Axis[1]) && isfinite(Axis[2]) && NormSq > 1e-18;
    if (!Acceptable)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        FCS_AppData.HkTlm.Payload.BurnCommandsRefused++;
        CFE_EVS_SendEvent(FCS_BURN_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "BURN rejected (%.3g N along (%.3g %.3g %.3g) for %.3g s): need finite, 0 < F <= %g N, "
                          "0 < T <= %g s, non-degenerate axis",
                          Force, Axis[0], Axis[1], Axis[2], Duration, FCS_AppData.Limits.BurnMaxForceN,
                          FCS_AppData.Limits.BurnMaxDurationS);
        return;
    }

    if (FCS_AppData.BurnActive)
    {
        /* Quotas do not queue. */
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        FCS_AppData.HkTlm.Payload.BurnCommandsRefused++;
        CFE_EVS_SendEvent(FCS_BURN_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "BURN refused: burn %llu still open (%.1f s elapsed of %.1f s); BURNSTOP first - quotas "
                          "do not queue",
                          (unsigned long long)FCS_AppData.BurnSeq, FCS_AppData.LastSimTimeS - FCS_AppData.BurnStartSimTimeS,
                          FCS_AppData.BurnDurationS);
        return;
    }

    if (!FCS_AppData.HkTlm.Payload.PropArmed)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        FCS_AppData.HkTlm.Payload.BurnCommandsRefused++;
        CFE_EVS_SendEvent(FCS_PROP_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "BURN refused: propulsion not armed - PROP_ARM first (t=%.1fs)", FCS_AppData.LastSimTimeS);
        return;
    }
    FCS_AppData.HkTlm.Payload.PropArmed = 0;

    {
        const double Norm = sqrt(NormSq);
        for (uint8 i = 0; i < FCS_AXES; ++i)
        {
            FCS_AppData.BurnAxisB[i] = Axis[i] / Norm;
        }
    }
    FCS_AppData.BurnSeq++;
    FCS_AppData.BurnActive            = 1;
    FCS_AppData.BurnForceN            = Force;
    FCS_AppData.BurnDurationS         = Duration;
    FCS_AppData.BurnStartSimTimeS     = FCS_AppData.LastSimTimeS;

    FCS_AppData.HkTlm.Payload.BurnState              = 1;
    FCS_AppData.HkTlm.Payload.BurnCommandsAccepted++;
    FCS_AppData.HkTlm.Payload.LastBurnForceN         = Force;
    FCS_AppData.HkTlm.Payload.LastBurnId             = FCS_AppData.BurnSeq;
    memcpy(FCS_AppData.HkTlm.Payload.LastBurnAxisB, FCS_AppData.BurnAxisB,
           sizeof(FCS_AppData.HkTlm.Payload.LastBurnAxisB));
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    CFE_EVS_SendEvent(FCS_BURN_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "burn %llu opened: %g N along (%+.3g %+.3g %+.3g) for %.2f s (t=%.1fs)",
                      (unsigned long long)FCS_AppData.BurnSeq, Force, FCS_AppData.BurnAxisB[0],
                      FCS_AppData.BurnAxisB[1], FCS_AppData.BurnAxisB[2], Duration, FCS_AppData.LastSimTimeS);
}

/* --------------------------------------------------------------------------
 */

/* Relay a file downlink request to CF as TX_FILE. Keep=1: a request never
 * deletes onboard files. */
static void FCS_HandleCfdpDown(const CFE_SB_Buffer_t *BufPtr)
{
    const FcsCfdpDownCmd_t *Cmd = (const FcsCfdpDownCmd_t *)BufPtr;
    CfTxFileCmd_t              Tx;
    CFE_Status_t               Status;
    size_t                     Size;

    _Static_assert(sizeof(((const FcsCfdpDownCmd_t *)NULL)->Payload.SrcPath) ==
                       sizeof(((const CfTxFileCmd_t *)NULL)->Payload.SrcFilename),
                   "CFDP_DOWN path width drifted from the CF TX_FILE mirror");

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(FcsCfdpDownCmd_t))
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CFDP_DOWN_ERR_EID, CFE_EVS_EventType_ERROR,
                          "CFDP_DOWN length %u, expected %u: ignored", (unsigned int)Size,
                          (unsigned int)sizeof(FcsCfdpDownCmd_t));
        return;
    }
    if (Cmd->Payload.CfdpClass > 1 || Cmd->Payload.SrcPath[0] == '\0' || Cmd->Payload.DstName[0] == '\0')
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CFDP_DOWN_ERR_EID, CFE_EVS_EventType_ERROR,
                          "CFDP_DOWN rejected: class %u, empty path or name", (unsigned int)Cmd->Payload.CfdpClass);
        return;
    }

    memset(&Tx, 0, sizeof(Tx));
    CFE_MSG_Init(CFE_MSG_PTR(Tx.CommandHeader), CFE_SB_ValueToMsgId(CF_CMD_MID), sizeof(Tx));
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(Tx.CommandHeader), CF_TX_FILE_CC);
    Tx.Payload.CfdpClass = Cmd->Payload.CfdpClass;
    Tx.Payload.Keep      = 1; /* never delete the source file */
    Tx.Payload.ChanNum   = 0;
    Tx.Payload.Priority  = 0;
    Tx.Payload.DestId    = Cmd->Payload.DestEntityId;
    memcpy(Tx.Payload.SrcFilename, Cmd->Payload.SrcPath, sizeof(Tx.Payload.SrcFilename));
    memcpy(Tx.Payload.DstFilename, Cmd->Payload.DstName, sizeof(Tx.Payload.DstFilename));

    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Tx.CommandHeader), true);
    if (Status != CFE_SUCCESS)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CFDP_DOWN_ERR_EID, CFE_EVS_EventType_ERROR, "CFDP_DOWN relay rejected: 0x%08X",
                          (unsigned int)Status);
        return;
    }

    FCS_AppData.HkTlm.Payload.CommandCounter++;
    CFE_EVS_SendEvent(FCS_CFDP_DOWN_INF_EID, CFE_EVS_EventType_INFORMATION, "CFDP down: %s as %s -> entity %lu, class %u",
                      Tx.Payload.SrcFilename, Tx.Payload.DstFilename, (unsigned long)Cmd->Payload.DestEntityId,
                      (unsigned int)Cmd->Payload.CfdpClass);
}

static void FCS_HandleCmd(const CFE_SB_Buffer_t *BufPtr)
{
    CFE_MSG_FcnCode_t FcnCode = 0;
    size_t            Size;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    CFE_MSG_GetSize(&BufPtr->Msg, &Size);

    /* All FCS_CMD function codes are header-only (fcs.xml). */
    if (Size != sizeof(FcsNoopCmd_t))
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "CMD FC=%u bad length %u: ignored",
                          (unsigned int)FcnCode, (unsigned int)Size);
        return;
    }

    switch (FcnCode)
    {
        case 0: /* NOOP */
            FCS_AppData.HkTlm.Payload.CommandCounter++;
            CFE_EVS_SendEvent(FCS_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "FCS No-op command, Version %u.%u.%u, mode %s", FCS_APP_VERSION, FCS_APP_REV_MAJOR,
                              FCS_APP_REV_MINOR, FCS_ModeName(FCS_AppData.Mode));
            break;

        case 1: /* ENABLE */
            /* An immediate command cancels any staged ENABLE/DISABLE. */
            FCS_AppData.PendingAuthValid = 0;
            FCS_EnterEnabled();
            break;

        case 2: /* DISABLE */
            FCS_AppData.PendingAuthValid = 0;
            FCS_EnterDisabled();
            break;

        case 4: /* SAFE */
            FCS_AppData.HkTlm.Payload.CommandCounter++;
            if (FCS_AppData.Mode == FCS_MODE_SAFE)
            {
                CFE_EVS_SendEvent(FCS_SAFE_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "SAFE commanded at frame %llu: already SAFE",
                                  (unsigned long long)FCS_AppData.LastFrameNumber);
                break;
            }
            CFE_EVS_SendEvent(FCS_SAFE_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                              "SAFE commanded (t=%.1fs frame=%llu): %s->SAFE, torque stopped, ground recovery "
                              "required",
                              FCS_AppData.LastSimTimeS, (unsigned long long)FCS_AppData.LastFrameNumber,
                              FCS_ModeName(FCS_AppData.Mode));
            FCS_TripToSafe();
            break;

        case 5: /* DETUMBLE */
            FCS_HandleDetumble();
            break;

        case 6: /* UNLOAD_START */
            FCS_HandleUnloadStart();
            break;

        case 7: /* UNLOAD_STOP */
            FCS_HandleUnloadStop();
            break;

        case 8: /* PROP_ARM */
            FCS_HandlePropArm();
            break;

        case 9: /* PROP_SAFE */
            FCS_HandlePropSafe();
            break;

        case 3: /* BURNSTOP */
            /* Refused when no burn is open. */
            if (!FCS_AppData.BurnActive)
            {
                FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
                FCS_AppData.HkTlm.Payload.BurnCommandsRefused++;
                CFE_EVS_SendEvent(FCS_BURN_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "BURNSTOP refused: no burn in progress (t=%.1fs)", FCS_AppData.LastSimTimeS);
                break;
            }
            FCS_CloseBurn();
            FCS_AppData.HkTlm.Payload.CommandCounter++;
            CFE_EVS_SendEvent(FCS_BURNSTOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "BURNSTOP: burn %llu closed after %lu frames, reported %.4g N s (t=%.1fs)",
                              (unsigned long long)FCS_AppData.BurnSeq, (unsigned long)FCS_AppData.BurnFramesForwarded,
                              FCS_AppData.BurnImpulseReported, FCS_AppData.LastSimTimeS);
            break;

        default:
            FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
            CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Keep the control mode in the critical data store and resume a stored one: a processor reset
 * comes back ENABLED or SAFE as it left, and DETUMBLE comes back SAFE.
 */
static void FCS_ResumeMode(void)
{
    uint8        Stored = (uint8)FCS_MODE_DISABLED;
    CFE_Status_t Status = CFE_ES_RegisterCDS(&FCS_AppData.CdsHandle, sizeof(FCS_AppData.CdsMode), "Mode");

    if (Status != CFE_SUCCESS && Status != CFE_ES_CDS_ALREADY_EXISTS)
    {
        CFE_EVS_SendEvent(FCS_CDS_ERR_EID, CFE_EVS_EventType_ERROR,
                          "critical data store refused FCS.Mode: 0x%08X; a reset starts DISABLED",
                          (unsigned int)Status);
        return;
    }
    FCS_AppData.CdsValid = true;
    if (Status == CFE_ES_CDS_ALREADY_EXISTS &&
        CFE_ES_RestoreFromCDS(&Stored, FCS_AppData.CdsHandle) == CFE_SUCCESS)
    {
        if (Stored == (uint8)FCS_MODE_ENABLED)
        {
            FCS_AppData.Mode               = FCS_MODE_ENABLED;
            FCS_AppData.HkTlm.Payload.Mode = (uint8)FCS_MODE_ENABLED;
        }
        else if (Stored == (uint8)FCS_MODE_SAFE || Stored == (uint8)FCS_MODE_DETUMBLE)
        {
            FCS_TripToSafe();
        }
        if (FCS_AppData.Mode != FCS_MODE_DISABLED)
        {
            CFE_EVS_SendEvent(FCS_CDS_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "mode %s resumed from the critical data store (stored %u)",
                              FCS_ModeName(FCS_AppData.Mode), (unsigned int)Stored);
        }
    }
    FCS_AppData.CdsMode = (uint8)FCS_AppData.Mode;
    CFE_ES_CopyToCDS(FCS_AppData.CdsHandle, &FCS_AppData.CdsMode);
}

static int32 FCS_AppInit(void)
{
    CFE_Status_t Status;

    memset(&FCS_AppData, 0, sizeof(FCS_AppData));
    FCS_AppData.Mode = FCS_MODE_DISABLED;

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    Status = CFE_SB_CreatePipe(&FCS_AppData.Pipe, FCS_PIPE_DEPTH, "FCS.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(FCS_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08X",
                          (unsigned int)Status);
        return Status;
    }

    /* Sensor input, commands and HK requests share one pipe. */
    struct
    {
        uint32     Mid;
        const char *What;
    } Subscriptions[] = {
        {BSK_LINK_SENSOR_FRAME_TLM_MID, "sensor frame"},
        {BSK_LINK_ONBOARD_STATE_TLM_MID, "onboard state"},
        {FCS_CMD_MID, "commands"},
        {FCS_SET_AUTHORITY_MID, "authority rule"},
        {FCS_SET_CONTROL_MODE_MID, "control-mode handover"},
        {FCS_SET_POINTING_MID, "pointing mode"},
        {BSK_LINK_GUIDANCE_STATE_TLM_MID, "guidance state"},
        {FCS_CFDP_DOWN_MID, "file downlink request"},
        {FCS_BURN_MID, "burn quota request"},
        {FCS_SEND_HK_MID, "housekeeping request"},
        {GS_TCP_VCC_TLM_MID, "ground command count"},
    };

    for (size_t i = 0; i < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++i)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[i].Mid), FCS_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(FCS_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "subscribe %s (0x%04X) failed, status=%08X",
                              Subscriptions[i].What, (unsigned int)Subscriptions[i].Mid, (unsigned int)Status);
            return Status;
        }
    }

    /* Initialize HK once so the sequence count advances; the tables fill in their fields. */
    CFE_MSG_Init(CFE_MSG_PTR(FCS_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(FCS_HK_TLM_MID),
                 sizeof(FCS_AppData.HkTlm));
    FCS_AppData.HkTlm.Payload.Mode         = (uint8)FCS_AppData.Mode;
    FCS_AppData.HkTlm.Payload.TorquerCount = (uint8)ORRERY_FCS_TORQUER_COUNT;

    Status = FCS_InitTables();
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }
    FCS_ResumeMode();

    CFE_EVS_SendEvent(FCS_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "FCS App Initialized. Version %u.%u.%u, mode %s, Kp=%+.3g %+.3g %+.3g", FCS_APP_VERSION,
                      FCS_APP_REV_MAJOR, FCS_APP_REV_MINOR, FCS_ModeName(FCS_AppData.Mode), FCS_AppData.Gains.Kp[0],
                      FCS_AppData.Gains.Kp[1], FCS_AppData.Gains.Kp[2]);
#if ORRERY_FCS_SAFE_MODE_ID != 0
    CFE_EVS_SendEvent(FCS_SAFE_PLAN_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "SAFE hands the wheels to onboard control in pointing mode %u (sun_safe)%s",
                      (unsigned int)ORRERY_FCS_SAFE_MODE_ID,
                      ORRERY_FAULT_PROTECTION ? "; LC fault protection samples every frame" : "");
#else
    CFE_EVS_SendEvent(FCS_SAFE_PLAN_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "SAFE stops torque only: this vehicle has no sun_safe mode under onboard control%s",
                      ORRERY_FAULT_PROTECTION ? "; LC fault protection samples every frame" : "");
#endif

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

void FCS_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = FCS_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            Status = CFE_SB_ReceiveBuffer(&BufPtr, FCS_AppData.Pipe, FCS_SB_TIMEOUT);
            FCS_SaveMode();
            if (Status != CFE_SUCCESS)
            {
                continue;
            }

            CFE_SB_MsgId_t    MsgId;
            CFE_SB_MsgId_Atom_t MsgIdValue;
            size_t            Size;

            CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
            MsgIdValue = CFE_SB_MsgIdToValue(MsgId);
            CFE_MSG_GetSize(&BufPtr->Msg, &Size);

            switch (MsgIdValue)
            {
                case BSK_LINK_SENSOR_FRAME_TLM_MID:
                    if (Size == sizeof(BskSensorFrameTlm_t))
                    {
                        const BskSensorFrameTlm_t *Frame = (const BskSensorFrameTlm_t *)BufPtr;
                        FCS_ControlStep(&Frame->Payload);
                        FCS_AppData.HkTlm.Payload.SensorFramesReceived = FCS_AppData.SensorFramesReceived;
                        FCS_AppData.HkTlm.Payload.LastSimTimeS         = FCS_AppData.LastSimTimeS;
                        memcpy(FCS_AppData.HkTlm.Payload.LastTorqueB, FCS_AppData.LastTorqueB,
                               sizeof(FCS_AppData.HkTlm.Payload.LastTorqueB));
                    }
                    else
                    {
                        FCS_AppData.SensorFramesBadLen++;
                        FCS_AppData.HkTlm.Payload.SensorFramesBadLen = FCS_AppData.SensorFramesBadLen;
                    }
                    break;

                case BSK_LINK_ONBOARD_STATE_TLM_MID:
                    /* Supervisor and HK input only; the control step uses SensorFrame. */
                    if (Size == sizeof(BskOnboardStateTlm_t))
                    {
                        const BskOnboardStateTlm_t *State = (const BskOnboardStateTlm_t *)BufPtr;
                        double                      Sun   = 0.0;

                        FCS_AppData.OnboardFramesReceived++;
                        FCS_AppData.OnboardFrame = State->Payload.Frame;
                        FCS_AppData.OnboardWheelCount = (State->Payload.WheelCount < ORRERY_MAX_WHEELS)
                                                            ? (uint32)State->Payload.WheelCount
                                                            : ORRERY_MAX_WHEELS;
                        memcpy(FCS_AppData.OnboardWheelSpeeds, State->Payload.WheelSpeeds,
                               sizeof(FCS_AppData.OnboardWheelSpeeds));
                        for (uint8 Sensor = 0; Sensor < ORRERY_CSS_COUNT; ++Sensor)
                        {
                            /* HK reports the largest sun-sensor cosine. */
                            if (State->Payload.CssCos[Sensor] > Sun)
                            {
                                Sun = State->Payload.CssCos[Sensor];
                            }
                        }
                        FCS_AppData.OnboardSunCosine = Sun;
                        FCS_IngestMagnetometer(&State->Payload);

                        FCS_AppData.HkTlm.Payload.OnboardFramesReceived = FCS_AppData.OnboardFramesReceived;
                        FCS_AppData.HkTlm.Payload.WheelCount            = FCS_AppData.OnboardWheelCount;
                        memcpy(FCS_AppData.HkTlm.Payload.WheelSpeeds, FCS_AppData.OnboardWheelSpeeds,
                               sizeof(FCS_AppData.HkTlm.Payload.WheelSpeeds));
                        FCS_AppData.HkTlm.Payload.SunCosine = Sun;
                    }
                    else
                    {
                        FCS_AppData.OnboardBadLen++;
                    }
                    break;

                case FCS_CMD_MID:
                    FCS_HandleCmd(BufPtr);
                    break;

                case FCS_SET_AUTHORITY_MID:
                    FCS_HandleSetAuthority(BufPtr);
                    break;

                case FCS_SET_CONTROL_MODE_MID:
                    FCS_HandleSetControlMode(BufPtr);
                    break;

                case FCS_SET_POINTING_MID:
                    FCS_HandleSetPointing(BufPtr);
                    break;

                case BSK_LINK_GUIDANCE_STATE_TLM_MID:
                    if (Size == sizeof(BskGuidanceStateTlm_t))
                    {
                        FCS_IngestGuidance(&((const BskGuidanceStateTlm_t *)BufPtr)->Payload);
                    }
                    else
                    {
                        FCS_AppData.GuidanceBadLen++;
                    }
                    break;

                case FCS_CFDP_DOWN_MID:
                    FCS_HandleCfdpDown(BufPtr);
                    break;

                case FCS_BURN_MID:
                    FCS_HandleBurn(BufPtr);
                    break;

                case FCS_SEND_HK_MID:
                    FCS_SendHk();
                    break;

                case GS_TCP_VCC_TLM_MID:
                    if (Size == sizeof(GsTcpVccTlm_t))
                    {
                        FCS_IngestGroundCount((const GsTcpVccTlm_t *)BufPtr);
                    }
                    break;

                default:
                    /* Unsubscribed MsgId: count it, no event. */
                    FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
                    break;
            }
        }
    }

    CFE_ES_WriteToSysLog("FCS exit: frames=%lu torque=%lu acks=%lu resends=%lu onboard=%lu trips=%u burn=%lu/%lu claimed=%.4g mode=%u\n",
                         (unsigned long)FCS_AppData.SensorFramesReceived,
                         (unsigned long)FCS_AppData.TorqueCommandsIssued,
                         (unsigned long)FCS_AppData.StepAcksIssued,
                         (unsigned long)FCS_AppData.StepAckResends, (unsigned long)FCS_AppData.OnboardFramesReceived,
                         (unsigned)FCS_AppData.ModeTrips, (unsigned long)FCS_AppData.HkTlm.Payload.BurnCommandsAccepted,
                         (unsigned long)FCS_AppData.BurnFramesForwarded, FCS_AppData.BurnImpulseReported,
                         (unsigned int)FCS_AppData.Mode);

    CFE_ES_ExitApp(RunStatus);
}
