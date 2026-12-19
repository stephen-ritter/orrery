/*
 * bsk_link: Basilisk <-> cFS bridge. Subscribes to the Basilisk sensor feed over
 * ZeroMQ, decodes it with the mission EDS schema, and forwards commands back.
 * The main task services the SB pipe and the reader task the ZMQ feed; both hold
 * BSK_LinkDataMutex around app data, never across a wait. */

#include "bsk_link_internal.h"

#include <string.h>

#include "bsk_link_events.h"
#include "cf_msgids.h"

BSK_LinkAppData_t BSK_LinkAppData;
osal_id_t         BSK_LinkDataMutex;

static int32 BSK_Link_AppInit(void)
{
    CFE_Status_t Status;

    memset(&BSK_LinkAppData, 0, sizeof(BSK_LinkAppData));

    /* Resolve endpoints before any socket or EVS use. */
    BSK_Link_ResolveEndpoints();

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    /* The clock follows the sim until the ground commands FREEZE. */
    BSK_LinkAppData.TimeFollowFrame = true;

    Status = CFE_SB_CreatePipe(&BSK_LinkAppData.CmdPipe, BSK_LINK_PIPE_DEPTH, "BSK_LINK.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08x",
                          (unsigned int)Status);
        return Status;
    }

    /* bsk_link is fcs's only path to the sim; a failed subscribe fails init. */
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_SENSOR_FRAME_TLM_MID), sizeof(BSK_LinkAppData.SensorFrameTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.EquipmentStateTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_EQUIPMENT_STATE_TLM_MID), sizeof(BSK_LinkAppData.EquipmentStateTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_CAM_STORAGE_TLM_MID), sizeof(BSK_LinkAppData.CamStorageTlm));
    /* Create the store directory (EEXIST is fine); errors surface on the first chunk. */
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    OS_mkdir("/cf/img", 0);
    /* The recorder's open and closed files (DS) and the payload's products. */
    OS_mkdir("/cf/rec", 0);
    OS_mkdir("/cf/down", 0);
    OS_mkdir("/cf/products", 0);
    /* CF moves a file it failed to send here (CF.config_table fail_dir). */
    OS_mkdir("/cf/fail", 0);
    for (unsigned RowIndex = 0; RowIndex < BSK_LINK_FRAME_ROWS; ++RowIndex)
    {
        /* One pre-initialized message per registry row: 16 B header plus the declared container size. */
        CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.WorldFrameTlm[RowIndex].TelemetryHeader),
                     CFE_SB_ValueToMsgId(BskLink_WorldFrames[RowIndex].Mid),
                     sizeof(CFE_MSG_TelemetryHeader_t) + BskLink_WorldFrames[RowIndex].Size);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TORQUE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "torque subscribe failed, status=%08x; control egress DEAD", (unsigned int)Status);
    }
    /* A missing ack subscription stalls the sim, so it fails init. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_STEP_ACK_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "step ack subscribe failed, status=%08x; lockstep barrier DEAD", (unsigned int)Status);
    }
    /* Camera config egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_CAM_CONFIG_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cam config subscribe failed, status=%08x; camera command surface DEAD",
                          (unsigned int)Status);
    }
    /* Burn frame egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_BURN_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "burn frame subscribe failed, status=%08x; burn egress DEAD", (unsigned int)Status);
    }
    /* Control mode egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "control-mode handover subscribe failed, status=%08x; control mode command surface DEAD",
                          (unsigned int)Status);
    }
    /* Pointing request egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_POINTING_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pointing request subscribe failed, status=%08x; pointing command surface DEAD",
                          (unsigned int)Status);
    }
    /* Dipole frame egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_DIPOLE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "dipole frame subscribe failed, status=%08x; magnetorquer command surface DEAD",
                          (unsigned int)Status);
    }
    /* PDU switch command egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_PDU_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "PDU command subscribe failed, status=%08x; power switching DEAD", (unsigned int)Status);
    }
    /* Payload command egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_PAYLOAD_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "payload command subscribe failed, status=%08x; payload control DEAD", (unsigned int)Status);
    }
    /* Time authority commands: reported, not fatal; the clock stays in FOLLOW. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SET_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SYNC_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    /* Ground module commands: reported, not fatal; without them no module input is commanded. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_MODULE_COMMAND_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "MODULE COMMAND subscribe failed, status=%08x; module inputs keep the scenario's values",
                          (unsigned int)Status);
    }
    /* CF transfer request and EOT records: reported, not fatal; without them no file is deleted. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_CMD_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cf command monitor subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_EOT_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "eot monitor subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }

    /* Find this vehicle's recorder row, then load the existing store. */
    BSK_Link_StoreResolve();
    BSK_Link_StoreSeed();

    BSK_Link_FrameInit();

    CFE_ES_WaitForStartupSync(true);

    Status = BSK_Link_OpenEgress();
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    /* Start the reader last; it creates the SUB socket in its own task. */
    if (OS_MutSemCreate(&BSK_LinkDataMutex, "BSK_LinkData", 0) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "could not create the lock that keeps the reader and the bus apart");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    Status = BSK_Link_StartReader();
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    CFE_EVS_SendEvent(BSK_LINK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "BSK_LINK initialized, basilisk feed %s -> tlm, %s <- commands, EDS decode %s",
                      BSK_Link_SensorEndpoint(), BSK_Link_CmdEndpoint(),
                      BSK_Link_SensorDecodeReady() ? "ready" : "DISABLED");

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

void BSK_LINK_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = BSK_Link_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            /* Ground commands and fcs torque share one pipe; wait outside the lock. */
            Status = CFE_SB_ReceiveBuffer(&BufPtr, BSK_LinkAppData.CmdPipe, CFE_SB_PEND_FOREVER);
            if (Status == CFE_SUCCESS)
            {
                if (OS_MutSemTake(BSK_LinkDataMutex) != OS_SUCCESS)
                {
                    CFE_ES_WriteToSysLog("BSK_LINK exit: data lock unavailable\n");
                    RunStatus = CFE_ES_RunStatus_APP_ERROR;
                }
                else
                {
                    CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
                    CFE_SB_MsgId_Atom_t MsgIdValue;
                    size_t          MsgSize = 0;

                    CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
                    CFE_MSG_GetSize(&BufPtr->Msg, &MsgSize);
                    MsgIdValue = CFE_SB_MsgIdToValue(MsgId);
                    if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TORQUE_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardTorque(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_STEP_ACK_TLM_MID)
                    {
                        BSK_Link_ForwardStepAck(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_CAM_CONFIG_TLM_MID)
                    {
                        BSK_Link_ForwardCamConfig(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_BURN_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardBurn(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardControlMode(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_POINTING_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardPointing(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_DIPOLE_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardDipole(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_PDU_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardPdu(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_PAYLOAD_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardPayload(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SET_MID)
                    {
                        BSK_Link_HandleTimeSet(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SYNC_MID)
                    {
                        BSK_Link_HandleTimeSync(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_MODULE_COMMAND_MID)
                    {
                        BSK_Link_HandleModuleCommand(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_CMD_MID)
                    {
                        BSK_Link_RecordCfCommand(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_EOT_TLM_MID)
                    {
                        BSK_Link_RecordEot(BufPtr, MsgSize);
                    }
                    /* Other MsgIds are counted in MsgRecvCount only. */

                    OS_MutSemGive(BSK_LinkDataMutex);
                }
            }
            else
            {
                /* Stop on a pipe error rather than spin. */
                CFE_ES_WriteToSysLog("BSK_LINK exit: pipe read failed (%ld)\n", (long)Status);
                RunStatus = CFE_ES_RunStatus_APP_ERROR;
            }
        }
    }

    /* Stop the reader before reading its counters and closing its socket. */
    BSK_Link_StopReader();
    BSK_Link_CloseZmq();

    CFE_ES_WriteToSysLog("BSK_LINK exit: recv=%lu frames=%lu bad=%lu other_topic=%lu torque=%lu/%lu/%lu acks=%lu/%lu/%lu cam=%lu/%lu/%lu burn=%lu/%lu/%lu control mode=%lu/%lu/%lu store=%llu files/%llu B drops=%lu\n",
                         (unsigned long)BSK_LinkAppData.MsgRecvCount,
                         (unsigned long)BSK_LinkAppData.SensorMsgCount,
                         (unsigned long)BSK_LinkAppData.MalformedMsgCount,
                         (unsigned long)BSK_LinkAppData.TopicSkipCount,
                         (unsigned long)BSK_LinkAppData.TorqueRecvCount,
                         (unsigned long)BSK_LinkAppData.TorqueFwdCount,
                         (unsigned long)BSK_LinkAppData.TorqueDropCount,
                         (unsigned long)BSK_LinkAppData.AckRecvCount,
                         (unsigned long)BSK_LinkAppData.AckFwdCount,
                         (unsigned long)BSK_LinkAppData.AckDropCount,
                         (unsigned long)BSK_LinkAppData.CamRecvCount,
                         (unsigned long)BSK_LinkAppData.CamFwdCount,
                         (unsigned long)BSK_LinkAppData.CamDropCount,
                         (unsigned long)BSK_LinkAppData.BurnRecvCount,
                         (unsigned long)BSK_LinkAppData.BurnFwdCount,
                         (unsigned long)BSK_LinkAppData.BurnDropCount,
                         (unsigned long)BSK_LinkAppData.ControlModeRecvCount,
                         (unsigned long)BSK_LinkAppData.ControlModeFwdCount,
                         (unsigned long)BSK_LinkAppData.ControlModeDropCount,
                         (unsigned long long)BSK_LinkAppData.FilesStored,
                         (unsigned long long)BSK_LinkAppData.BytesStored,
                         (unsigned long)BSK_LinkAppData.ImgDropCount);

    CFE_ES_ExitApp(RunStatus);
}
