/*
 * SBN filter for crosslink relays: only the packets a scenario relays cross a link.
 *
 * Rows come from orrery_tables.h. A send row lets this vehicle's FromMID go to the peer,
 * which republishes it as ToMID; a peer's subscription to ToMID subscribes here to FromMID,
 * and every other subscription from the peer is ignored. A receive row republishes the
 * peer's FromMID here as ToMID; anything else from the peer is dropped. Sent messages are
 * the software bus's shared buffers, so the receiving end changes the message id.
 */
#include "cfe.h"
#include "sbn_interfaces.h"
#include "orrery_tables.h"

typedef struct
{
    CFE_ProcessorID_t Peer;
    uint16            FromMID;
    uint16            ToMID;
    bool              Send;
} SBN_F_Xlink_Row_t;

static const SBN_F_Xlink_Row_t Rows[] = {ORRERY_XLINK_ROWS};

static const SBN_F_Xlink_Row_t *Find(CFE_ProcessorID_t Peer, bool Send, CFE_SB_MsgId_t MsgId, bool ByTo)
{
    CFE_SB_MsgId_Atom_t Value = CFE_SB_MsgIdToValue(MsgId);
    size_t              Idx;

    for (Idx = 0; Idx < ORRERY_XLINK_ROWS_COUNT; Idx++)
    {
        const SBN_F_Xlink_Row_t *Row = &Rows[Idx];
        if (Row->Peer == Peer && Row->Send == Send && (ByTo ? Row->ToMID : Row->FromMID) == Value)
        {
            return Row;
        }
    }
    return NULL;
}

static SBN_Status_t Init(int Version, CFE_EVS_EventID_t BaseEID)
{
    (void)BaseEID;
    return Version == 2 ? SBN_SUCCESS : SBN_ERROR;
}

static SBN_Status_t FilterSend(void *Msg, SBN_Filter_Ctx_t *Context)
{
    CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;

    if (CFE_MSG_GetMsgId(Msg, &MsgId) != CFE_SUCCESS)
    {
        return SBN_ERROR;
    }
    return Find(Context->PeerProcessorID, true, MsgId, false) != NULL ? SBN_SUCCESS : SBN_IF_EMPTY;
}

static SBN_Status_t FilterRecv(void *Msg, SBN_Filter_Ctx_t *Context)
{
    CFE_SB_MsgId_t           MsgId = CFE_SB_INVALID_MSG_ID;
    const SBN_F_Xlink_Row_t *Row;

    if (CFE_MSG_GetMsgId(Msg, &MsgId) != CFE_SUCCESS)
    {
        return SBN_ERROR;
    }
    Row = Find(Context->PeerProcessorID, false, MsgId, false);
    if (Row == NULL)
    {
        return SBN_IF_EMPTY;
    }
    return CFE_MSG_SetMsgId(Msg, CFE_SB_ValueToMsgId(Row->ToMID)) == CFE_SUCCESS ? SBN_SUCCESS : SBN_ERROR;
}

static SBN_Status_t RemapMID(CFE_SB_MsgId_t *MsgIdPtr, SBN_Filter_Ctx_t *Context)
{
    const SBN_F_Xlink_Row_t *Row = Find(Context->PeerProcessorID, true, *MsgIdPtr, true);

    /* SBN drops the rest of a peer's subscriptions after a non-success, so an unrelayed
     * subscription maps to the sink id, which nothing publishes. */
    *MsgIdPtr = CFE_SB_ValueToMsgId(Row != NULL ? Row->FromMID : ORRERY_XLINK_SINK_MID);
    return SBN_SUCCESS;
}

SBN_FilterInterface_t SBN_F_Xlink = {Init, FilterRecv, FilterSend, RemapMID};
