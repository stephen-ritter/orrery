/* SC message IDs, as this mission seats them (2026-11-28 sequence arc).
 *
 * Every seat here is the mission map verbatim (eds/cfe-topicids.xml: CMD
 * TC+169, SEND_HK TC+170, WAKEUP TC+171, HK_TLM TM+170 - the upstream
 * defaults, untouched). What the mission adds is not a number but a SOURCE:
 * upstream sc paced itself on a stock 1 Hz sch tick, a wall-clock heartbeat
 * with no idea what the physics world is doing. This mission's heartbeat is
 * the bsk_link sensor frame - one frame, one sim second, every consumer woken
 * on the same edge with the mission clock just slaved to the frame's timecode
 * (bsk_link.c, scripts/check_clock.sh). A sequencer that evaluates
 * whole-second ATS tags must decide on that edge, not on a timer beside it,
 * so the link sends SC its wakeup once per frame, right after slaving the
 * clock: TC+171 keeps its stock number and gets a new sender.
 *
 * THE WAKE IS ITS OWN 8-BYTE MESSAGE, AND IT HAS TO BE. The first ATS flight
 * measured what happens when the seat is shortcuts: SC_WAKEUP_MID was seated
 * on the sensor frame's MsgId, on the theory that a frame arrival IS a wake.
 * It is a wake - but SC measures its wakeup struct (SC_VerifyCmdLength against
 * sizeof(SC_WakeupCmd_t), 8 bytes), so every one of those 56-byte frames was
 * REFUSED as "Invalid msg length", once per second, each one an error in
 * SC's own ledger, and the ATS never advanced at all. A wake the app refuses
 * is not a wake. The routing seam below therefore stays empty: the pristine
 * app keeps its stock seat, and the link speaks its language.
 *
 * This header is the override seam the build's generated sc_msgid_values.h
 * resolves to (same mechanism that seats CF's channels, cf_topicid_values.h)
 * - the pristine app stays pristine: any routing the mission ever needs is
 * here, not in apps/sc. The dispatch is by token on purpose: if a future sc
 * ever asks for a fifth command MID the concatenation below names nothing and
 * the build refuses loudly.
 */
#ifndef ORRERY_SC_MSGID_VALUES_H
#define ORRERY_SC_MSGID_VALUES_H

#include "cfe_core_api_base_msgids.h"
#include "sc_topicids.h"
#include "orrery_msgids.h"

/* CFE_PLATFORM_SC_CMD_MIDVAL / _TLM_MIDVAL are what sc_msgids.h calls to
 * mint SC_CMD_MID, SC_SEND_HK_MID, SC_WAKEUP_MID and SC_HK_TLM_MID. Both sides
 * keep the generic base+topicid rule - the mission map IS that rule here -
 * and the command side still dispatches on the token, so a fifth MID sc ever
 * asks for names nothing and the build refuses loudly.
 *
 * Nothing is overridden, and the reason is measured (see the header): the
 * mission's claim on the wake is WHO sends it and WHEN, not which number it
 * carries. The link sends sc's stock wakeup, once per frame, after slaving
 * the clock. */
#define CFE_PLATFORM_SC_TLM_MIDVAL(x) CFE_PLATFORM_TLM_TOPICID_TO_MIDV(CFE_MISSION_SC_##x##_TOPICID)

#define CFE_PLATFORM_SC_CMD_MIDVAL(x) SC_ORRERY_CMD_MID_##x

#define SC_ORRERY_CMD_MID_CMD     CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_CMD_TOPICID)
#define SC_ORRERY_CMD_MID_SEND_HK CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_SEND_HK_TOPICID)
#define SC_ORRERY_CMD_MID_WAKEUP  CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_WAKEUP_TOPICID)

#endif /* ORRERY_SC_MSGID_VALUES_H */
