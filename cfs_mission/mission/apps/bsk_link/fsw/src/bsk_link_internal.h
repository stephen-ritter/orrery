/* bsk_link declarations shared between its translation units; not part of any public interface. */

#ifndef BSK_LINK_INTERNAL_H
#define BSK_LINK_INTERNAL_H

#include <stdbool.h>
#include <stddef.h>

#include "cfe.h"
#include "bsk_link_app.h"

/**
 * Guards BSK_LinkAppData between the main task and the reader task; never held across a wait. */
extern osal_id_t BSK_LinkDataMutex;

/**
 * \name Frame decode (bsk_link_frames.c) \{ */
void BSK_Link_FrameInit(void);
bool BSK_Link_SensorDecodeReady(void);
bool BSK_Link_DecodeSensorFrame(const void *Payload, size_t Size);
void BSK_Link_PublishSensorFrame(void);
bool BSK_Link_WorldFrame(unsigned RowIndex, const void *Payload, size_t Size);
int  BSK_Link_WorldFrameLookup(const char *Topic);
bool BSK_Link_DecodeEquipmentFrame(const void *Payload, size_t Size);
/** \} */

/**
 * \name Equipment check (bsk_link_equipment.c) \{ */
void BSK_Link_EvaluateEquipment(void);
void BSK_Link_AnnounceEquipmentState(void);
/** \} */

/**
 * \name Mission time and sequencer wake (bsk_link_time.c) \{ */
void BSK_Link_SyncMissionTime(void);
void BSK_Link_HandleTimeSet(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize);
void BSK_Link_HandleTimeSync(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize);
void BSK_Link_WakeSequencer(void);
/** \} */

/**
 * \name Command forwarding to the sim (bsk_link_forward.c) \{ */
void BSK_Link_ForwardTorque(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardStepAck(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardCamConfig(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardControlMode(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardPointing(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardDipole(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardPdu(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_ForwardPayload(const CFE_SB_Buffer_t *BufPtr);
void BSK_Link_HandleModuleCommand(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize);
void BSK_Link_ForwardBurn(const CFE_SB_Buffer_t *BufPtr);
/** \} */

/**
 * \name Image store (bsk_link_store.c) \{ */
void BSK_Link_StoreResolve(void);
void BSK_Link_StoreSeed(void);
void BSK_Link_RecordCfCommand(const CFE_SB_Buffer_t *BufPtr, size_t Size);
void BSK_Link_RecordEot(const CFE_SB_Buffer_t *BufPtr, size_t Size);
void BSK_Link_IngestImageChunk(const void *Data, size_t Size);
/** \} */

/**
 * \name Sockets and reader task (bsk_link_reader.c) \{ */
void        BSK_Link_ResolveEndpoints(void);
const char *BSK_Link_SensorEndpoint(void);
const char *BSK_Link_CmdEndpoint(void);
int32       BSK_Link_OpenEgress(void);
int32       BSK_Link_StartReader(void);
void        BSK_Link_StopReader(void);
void        BSK_Link_CloseZmq(void);
bool        BSK_Link_EgressFrame(const void *Payload, size_t Size, const char *TopicText);
/** \} */

#endif /* BSK_LINK_INTERNAL_H */
