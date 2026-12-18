/*
 * SBN configuration: the sbn_link protocol and sbn_f_xlink filter modules, and one peer row
 * per vehicle on this vehicle's crosslinks, generated into orrery_tables.h. This vehicle's
 * own row carries the address its net listens on for the link service.
 */
#include "cfe_tbl_filedef.h"
#include "sbn_tbl.h"
#include "orrery_tables.h"

#define ORRERY_SBN_PEER(Processor, Listen)                                                     \
    {                                                                                         \
        .ProcessorID = (Processor), .SpacecraftID = ORRERY_SBN_SPACECRAFT_ID, .NetNum = 0,    \
        .ProtocolName = "LINK", .Filters = {"XLINK"}, .Address = (Listen),                    \
        .TaskFlags = SBN_TASK_POLL                                                            \
    }

_Static_assert(ORRERY_SBN_PEER_COUNT <= SBN_MAX_PEER_CNT, "more crosslink peers than SBN holds");

SBN_ConfTbl_t SBN_ConfTbl = {
    .ProtocolModules = {{.Name        = "LINK",
                         .LibFileName = "/cf/sbn_link.so",
                         .LibSymbol   = "SBN_LINK_Ops",
                         .BaseEID     = 0x0100}},
    .ProtocolCnt     = 1,
    .FilterModules   = {{.Name        = "XLINK",
                         .LibFileName = "/cf/sbn_f_xlink.so",
                         .LibSymbol   = "SBN_F_Xlink",
                         .BaseEID     = 0x1000}},
    .FilterCnt       = 1,
    .Peers           = {ORRERY_SBN_PEERS},
    .PeerCnt         = ORRERY_SBN_PEER_COUNT};

CFE_TBL_FILEDEF(SBN_ConfTbl, SBN.SBN_ConfTbl, SBN Configuration Table, sbn_conf_tbl.tbl)
