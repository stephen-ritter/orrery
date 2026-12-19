/*
 * bsk_link command forwarding: torque, step acks and the watchdog state, camera configs,
 * control modes, burns and ground module commands leave the bus for the sim on the egress
 * PUSH socket. */

#include "bsk_link_internal.h"

#include <math.h>
#include <string.h>

#include "bsk_link_events.h"
#include "orrery_watchdog.h"

/* --------------------------------------------------------------------------
 */

/**
 * Forward one torque command from the bus to the sim. */
void BSK_Link_ForwardTorque(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskTorqueCmd_Payload_t   Body;

    BSK_LinkAppData.TorqueRecvCount++;

    /* Copy out of the bus buffer: it is valid only during this callback. */
    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskTorqueCmdTlm_t))
    {
        /* A wrong length means struct/schema drift; count it here. */
        BSK_LinkAppData.TorqueDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CMD_TOPIC))
    {
        BSK_LinkAppData.TorqueFwdCount++;
        if ((BSK_LinkAppData.TorqueFwdCount == 1) ||
            ((BSK_LinkAppData.TorqueFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "torque forwarded t=%.1fs tx=%+.5f %+.5f %+.5f total=%lu", Body.SimTimeS,
                              Body.TorqueSumB[0], Body.TorqueSumB[1], Body.TorqueSumB[2],
                              (unsigned long)BSK_LinkAppData.TorqueFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.TorqueDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "torque dropped: no egress capacity (%s)", BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.TorqueDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one lockstep step ack to the sim, after the watchdog state the world times; a lost
 * ack stalls the simulation. */
void BSK_Link_ForwardStepAck(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskStepAck_Payload_t     Body;
    ORRERY_WatchdogState_t   Watchdog;

    BSK_LinkAppData.AckRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskStepAckTlm_t))
    {
        BSK_LinkAppData.AckDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    ORRERY_Watchdog_Read(&Watchdog);
    BSK_Link_EgressFrame(&Watchdog, sizeof(Watchdog), BSK_LINK_WATCHDOG_TOPIC);

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_ACK_TOPIC))
    {
        BSK_LinkAppData.AckFwdCount++;
        if ((BSK_LinkAppData.AckFwdCount == 1) ||
            ((BSK_LinkAppData.AckFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "step ack forwarded t=%.1fs frame=%llu mode=%u total=%lu", Body.SimTimeS,
                              (unsigned long long)Body.Frame, (unsigned int)Body.Mode,
                              (unsigned long)BSK_LinkAppData.AckFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.AckDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_ACK_ERR_EID, CFE_EVS_EventType_ERROR,
                              "step ack dropped: no egress capacity (%s); sim will stall at its barrier",
                              BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.AckDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one camera config to the sim, applied at the next frame boundary. */
void BSK_Link_ForwardCamConfig(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskCamConfig_Payload_t   Body;

    BSK_LinkAppData.CamRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskCamConfigTlm_t))
    {
        BSK_LinkAppData.CamDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CAM_TOPIC))
    {
        BSK_LinkAppData.CamFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_CAM_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam config forwarded t=%.1fs camera=%llu shutter=%llu rate=%.3fs total=%lu",
                          Body.SimTimeS, (unsigned long long)Body.CameraId, (unsigned long long)Body.Shutter,
                          Body.RenderRateS, (unsigned long)BSK_LinkAppData.CamFwdCount);
    }
    else
    {
        if (BSK_LinkAppData.CamDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam config dropped: no egress capacity (%s)", BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.CamDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one control mode change to the sim; it is applied once and never re-sent. */
void BSK_Link_ForwardControlMode(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskControlModeCmd_Payload_t      Body;

    BSK_LinkAppData.ControlModeRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskControlModeCmdTlm_t))
    {
        BSK_LinkAppData.ControlModeDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CONTROL_MODE_TOPIC))
    {
        BSK_LinkAppData.ControlModeFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_CONTROL_MODE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "control-mode handover forwarded t=%.1fs control mode=%llu owner=%llu frame=%llu total=%lu",
                          Body.SimTimeS, (unsigned long long)Body.ControlMode,
                          (unsigned long long)Body.Owner, (unsigned long long)Body.Frame,
                          (unsigned long)BSK_LinkAppData.ControlModeFwdCount);
    }
    else
    {
        if (BSK_LinkAppData.ControlModeDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "control-mode handover dropped: no egress capacity (%s)", BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.ControlModeDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one pointing-mode request to the sim; it is applied once and never re-sent. */
void BSK_Link_ForwardPointing(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t  *Msg    = &BufPtr->Msg;
    size_t                    MsgLen = 0;
    BskPointingCmd_Payload_t  Body;

    BSK_LinkAppData.PointingRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskPointingCmdTlm_t))
    {
        BSK_LinkAppData.PointingDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_POINTING_TOPIC))
    {
        BSK_LinkAppData.PointingFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_POINTING_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "pointing request forwarded t=%.1fs seq=%llu mode=%llu params=%llu frame=%llu",
                          Body.SimTimeS, (unsigned long long)Body.Seq, (unsigned long long)Body.ModeId,
                          (unsigned long long)Body.ParamCount, (unsigned long long)Body.Frame);
    }
    else
    {
        if (BSK_LinkAppData.PointingDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "pointing request dropped: no egress capacity (%s)", BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.PointingDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one PDU switch command to the sim; the sim applies it once, at the tick boundary its
 * frame stamp names. */
void BSK_Link_ForwardPdu(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskPduCmd_Payload_t      Body;

    BSK_LinkAppData.PduRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskPduCmdTlm_t))
    {
        BSK_LinkAppData.PduDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_PDU_TOPIC))
    {
        BSK_LinkAppData.PduFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_PDU_COMMAND_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "PDU command forwarded: switch %llu %s, frame %llu, source %llu",
                          (unsigned long long)Body.Switch, Body.State ? "ON" : "OFF",
                          (unsigned long long)Body.Frame, (unsigned long long)Body.Source);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                          "PDU command dropped: no egress capacity (%s); switch %llu not switched",
                          BSK_Link_CmdEndpoint(), (unsigned long long)Body.Switch);
        BSK_LinkAppData.PduDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one per-tick dipole frame to the sim; each frame drives the rods for one tick. */
void BSK_Link_ForwardDipole(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskDipoleCmd_Payload_t   Body;

    BSK_LinkAppData.DipoleRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskDipoleCmdTlm_t))
    {
        BSK_LinkAppData.DipoleDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_DIPOLE_TOPIC))
    {
        BSK_LinkAppData.DipoleFwdCount++;
        if ((BSK_LinkAppData.DipoleFwdCount == 1) ||
            ((BSK_LinkAppData.DipoleFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_DIPOLE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "dipole frame forwarded t=%.1fs rods=%llu total=%lu", Body.SimTimeS,
                              (unsigned long long)Body.RodCount, (unsigned long)BSK_LinkAppData.DipoleFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.DipoleDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "dipole frame dropped: no egress capacity (%s); one tick of torquing lost",
                              BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.DipoleDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one per-tick burn frame to the sim; each frame applies one tick of thrust. */
void BSK_Link_ForwardBurn(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskBurnCmd_Payload_t     Body;

    BSK_LinkAppData.BurnRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskBurnCmdTlm_t))
    {
        BSK_LinkAppData.BurnDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_BURN_TOPIC))
    {
        BSK_LinkAppData.BurnFwdCount++;
        if ((BSK_LinkAppData.BurnFwdCount == 1) ||
            ((BSK_LinkAppData.BurnFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_BURN_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "burn frame forwarded t=%.1fs F=%.3g N burn=%llu total=%lu", Body.SimTimeS, Body.ForceN,
                              (unsigned long long)Body.BurnId, (unsigned long)BSK_LinkAppData.BurnFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.BurnDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "burn frame dropped: no egress capacity (%s); one tick of thrust lost",
                              BSK_Link_CmdEndpoint());
        }
        BSK_LinkAppData.BurnDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/** Forward one payload command to the sim; the sim applies it once, at the tick boundary its frame
 * stamp names. */
void BSK_Link_ForwardPayload(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskPayloadCmd_Payload_t  Body;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskPayloadCmdTlm_t))
    {
        BSK_LinkAppData.PayloadDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_PAYLOAD_TOPIC))
    {
        BSK_LinkAppData.PayloadFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_PAYLOAD_COMMAND_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "payload command forwarded: action %llu, target %llu, frame %llu",
                          (unsigned long long)Body.Action, (unsigned long long)Body.Target,
                          (unsigned long long)Body.Frame);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                          "payload command dropped: no egress capacity (%s); action %llu not applied",
                          BSK_Link_CmdEndpoint(), (unsigned long long)Body.Action);
        BSK_LinkAppData.PayloadDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * MODULE COMMAND (ground): check one set's values and forward them, stamped with the newest
 * sensor frame. The simulation knows what each set id names; bsk_link checks only the shape. */
void BSK_Link_HandleModuleCommand(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
{
    const BskModuleCommandCmd_t *Cmd     = (const BskModuleCommandCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t            FcnCode = 0;
    BskModuleCommand_Payload_t   Body;
    uint32                       i;

    if (MsgSize != sizeof(BskModuleCommandCmd_t))
    {
        BSK_LinkAppData.ModuleCmdRejectCount++;
        CFE_EVS_SendEvent(BSK_LINK_MODULE_COMMAND_ERR_EID, CFE_EVS_EventType_ERROR,
                          "MODULE COMMAND bad length %u, expected %u: refused", (unsigned int)MsgSize,
                          (unsigned int)sizeof(BskModuleCommandCmd_t));
        return;
    }
    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (FcnCode != 0 || Cmd->Payload.SetId < 1 || Cmd->Payload.SetId > BSK_LINK_MODULE_COMMAND_SETS ||
        Cmd->Payload.ValueCount < 1 || Cmd->Payload.ValueCount > CFE_MISSION_BSK_LINK_MAX_MODULE_VALUES)
    {
        BSK_LinkAppData.ModuleCmdRejectCount++;
        CFE_EVS_SendEvent(BSK_LINK_MODULE_COMMAND_ERR_EID, CFE_EVS_EventType_ERROR,
                          "MODULE COMMAND fc=%u set %u with %u values: refused (sets 1-%u, values 1-%u)",
                          (unsigned int)FcnCode, (unsigned int)Cmd->Payload.SetId,
                          (unsigned int)Cmd->Payload.ValueCount, (unsigned int)BSK_LINK_MODULE_COMMAND_SETS,
                          (unsigned int)CFE_MISSION_BSK_LINK_MAX_MODULE_VALUES);
        return;
    }

    memset(&Body, 0, sizeof(Body));
    for (i = 0; i < Cmd->Payload.ValueCount; i++)
    {
        if (!isfinite(Cmd->Payload.Values[i]))
        {
            BSK_LinkAppData.ModuleCmdRejectCount++;
            CFE_EVS_SendEvent(BSK_LINK_MODULE_COMMAND_ERR_EID, CFE_EVS_EventType_ERROR,
                              "MODULE COMMAND set %u value %u is not finite: refused",
                              (unsigned int)Cmd->Payload.SetId, (unsigned int)(i + 1));
            return;
        }
        Body.Values[i] = Cmd->Payload.Values[i];
    }
    Body.SimTimeS   = BSK_LinkAppData.LastSimTimeS;
    Body.Frame      = BSK_LinkAppData.LastFrame;
    Body.SetId      = Cmd->Payload.SetId;
    Body.ValueCount = Cmd->Payload.ValueCount;

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_MODULE_COMMAND_TOPIC))
    {
        BSK_LinkAppData.ModuleCmdFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_MODULE_COMMAND_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "module command forwarded: set %u, %u values, frame %llu", (unsigned int)Body.SetId,
                          (unsigned int)Body.ValueCount, (unsigned long long)Body.Frame);
    }
    else
    {
        BSK_LinkAppData.ModuleCmdRejectCount++;
        CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                          "module command dropped: no egress capacity (%s); set %u not applied",
                          BSK_Link_CmdEndpoint(), (unsigned int)Body.SetId);
    }
}
