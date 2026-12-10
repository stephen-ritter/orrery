/* SC message IDs, exactly the mission map numbers (eds/cfe-topicids.xml),
 * which are upstream's own. This header is the override seam the build's
 * generated sc_msgid_values.h resolves to, so mission routing changes stay
 * here and apps/sc is left pristine.
 *
 * bsk_link sends SC's stock wakeup once per sensor frame, right after
 * slaving the mission clock to the frame's timecode.
 */
#ifndef ORRERY_SC_MSGID_VALUES_H
#define ORRERY_SC_MSGID_VALUES_H

#include "cfe_core_api_base_msgids.h"
#include "sc_topicids.h"
#include "orrery_msgids.h"

/* CFE_PLATFORM_SC_CMD_MIDVAL / _TLM_MIDVAL are what sc_msgids.h calls to
 * mint SC_CMD_MID, SC_SEND_HK_MID, SC_WAKEUP_MID and SC_HK_TLM_MID. Both
 * sides keep the base+topicid rule. The command side dispatches on the
 * token, so an unlisted fifth MID names nothing and the build fails.
 *
 * Nothing is overridden. SC checks the wakeup command length
 * (SC_VerifyCmdLength against SC_WakeupCmd_t), so the wake must be its own
 * message and never another message's MsgId. */
#define CFE_PLATFORM_SC_TLM_MIDVAL(x) CFE_PLATFORM_TLM_TOPICID_TO_MIDV(CFE_MISSION_SC_##x##_TOPICID)

#define CFE_PLATFORM_SC_CMD_MIDVAL(x) SC_ORRERY_CMD_MID_##x

#define SC_ORRERY_CMD_MID_CMD     CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_CMD_TOPICID)
#define SC_ORRERY_CMD_MID_SEND_HK CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_SEND_HK_TOPICID)
#define SC_ORRERY_CMD_MID_WAKEUP  CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_WAKEUP_TOPICID)

#endif /* ORRERY_SC_MSGID_VALUES_H */
