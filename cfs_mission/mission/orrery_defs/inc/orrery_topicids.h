/*
 * orrery custom-app topic IDs (mission-defined block).
 *
 * The authoritative numbers are the <Define> entries in
 * orrery_defs/eds/cfe-topicids.xml - those drive the COSMOS defs and the
 * EdsLib database. This header is the flight-C mirror of the same numbers,
 * following the mission's existing global_sbn_topicids.h pattern. They cannot
 * drift silently: tests/test_eds2cosmos.py parses the XML and this header and
 * fails the build on any mismatch.
 *
 * Registered PART topics are no longer hand-written lines here: the
 * generated mirror below renders them from registry/parts.toml, so landing a
 * part never edits this file. App topics stay - apps are not parts.
 */
#ifndef ORRERY_TOPICIDS_H
#define ORRERY_TOPICIDS_H

#include "orrery_part_topicids.h"

/* Telemetry topics (CFE_MISSION/TELEMETRY_BASE_TOPICID-relative values). */
#define CFE_MISSION_BSK_LINK_SENSOR_FRAME_TLM_TOPICID 200
#define CFE_MISSION_BSK_LINK_TORQUE_COMMAND_TLM_TOPICID 201
#define CFE_MISSION_FCS_HK_TLM_TOPICID 202
#define CFE_MISSION_BSK_LINK_STEP_ACK_TLM_TOPICID 203
#define CFE_MISSION_OBC_HK_TLM_TOPICID 205

/* Command topics (CFE_MISSION/TELECOMMAND_BASE_TOPICID-relative values). */
#define CFE_MISSION_FCS_CMD_TOPICID 200
#define CFE_MISSION_FCS_SEND_HK_TOPICID 201
#define CFE_MISSION_FCS_SET_GAIN_TOPICID 202
#define CFE_MISSION_FCS_SET_WHEEL_LIMIT_TOPICID 203
#define CFE_MISSION_FCS_SET_AUTHORITY_TOPICID 216 /* fresh above the CMD block's old top */
#define CFE_MISSION_OBC_HK_CMD_TOPICID 204
#define CFE_MISSION_OBC_HK_SEND_HK_TOPICID 205

/* Time-tagged command execution moved to the pristine cFS SC (ATS tables,
 * Phase 4). SPS's four IDs (TLM 206; CMD 206/207/208) are RETIRED, not
 * recycled: a retired ID stays retired so a stale log or an old ground def
 * can never be mistaken for live traffic. */

/* Camera payload (cam app). SET_CONFIG rides its own topic on the
 * SetGainPkt law (payload-bearing commands lose arguments in the FC-subtype
 * pattern); the CAMSTATE telemetry topic is the registry row, not a line
 * here - apps are hand-written, parts are generated. */
#define CFE_MISSION_CAM_HK_TLM_TOPICID 210
#define CFE_MISSION_BSK_LINK_CAM_CONFIG_TLM_TOPICID 212
#define CFE_MISSION_BSK_LINK_CAM_STORAGE_TLM_TOPICID 213
#define CFE_MISSION_CAM_CMD_TOPICID 210
#define CFE_MISSION_CAM_SEND_HK_TOPICID 211
#define CFE_MISSION_CAM_SET_CONFIG_TOPICID 212

/* File downlink request: own topic per the SetGainPkt law - the
 * argument is the file. FCS relays it to CF's own TX_FILE command; the CFDP
 * transport is CF's, never the mission's. */
#define CFE_MISSION_FCS_CFDP_DOWN_TOPICID 214

/* Rung 1 burns: the ground's BURN ask rides its own topic per the same
 * SetGainPkt law (BURNSTOP is argumentless and rides FCS_CMD FC 3), and the
 * per-tick burn frame fcs egresses gets the mirror topic on the telemetry
 * base. BURNSTOP is NOT here: an FC is not a topic. */
#define CFE_MISSION_FCS_BURN_TOPICID 215
#define CFE_MISSION_BSK_LINK_BURN_COMMAND_TLM_TOPICID 215
#define CFE_MISSION_BSK_LINK_TIME_SET_TOPICID 217 /* ground sets MET in FREEZE */
#define CFE_MISSION_BSK_LINK_TIME_SYNC_TOPICID 218 /* FOLLOW the frame or FREEZE */

/* The fit report: bsk_link's standing verdict/presence state, published
 * for obc_hk to mirror. Bus-internal like the step ack (beacon- and
 * defs-excluded by codegen); the operator's surface is OBC_HK, never a
 * second ground copy of the handshake (TM+217, see cfe-topicids.xml). */
#define CFE_MISSION_BSK_LINK_FIT_STATE_TLM_TOPICID 217

/* COMMAND-COUNT (gs_tcp): the bridge's first command ports and its first
 * telemetry row. RESYNC is payloadless by law: the new baseline rides the
 * frame's own GCC tag (gs_tcp.xml says why). Fresh tops: CMD space was 218,
 * TLM space 217 - retired IDs stay retired, these are new ground. */
#define CFE_MISSION_GS_TCP_CMD_TOPICID 219
#define CFE_MISSION_GS_TCP_RESYNC_TOPICID 220
#define CFE_MISSION_GS_TCP_VCC_TLM_TOPICID 221

/* cFS TIME service command port, block-relative (cfe-topicids.xml:
 * TIME_CMD = TELECOMMAND_BASE_TOPICID + 5). The link slaves mission MET to
 * the sim timecode over this port. */
#define ORRERY_TIME_CMD_TOPICID 5

/* sc's wakeup port, block-relative (cfe-topicids.xml: SC_WAKEUP =
 * TELECOMMAND_BASE_TOPICID + 171, upstream's own number). Mirrored here
 * because the sender is the link, not sc: an app does not reach into another
 * app's headers, so the published number is mirrored the same way the TIME
 * port above is, and the ATS flight measures the pair agree (a wrong mirror
 * wakes nothing and the sequence never fires).
 *
 * The wake is a real message, not a borrowed one. An earlier revision seated
 * SC's wakeup on the sensor frame's MsgId; sc measures its wakeup struct at 8
 * bytes and refused every 56-byte frame it was handed, once per second, so
 * the ATS never advanced. The frame's contribution is the STROBE, sent after
 * the clock is slaved - see bsk_link.c BSK_Link_WakeSequencer. */
#define ORRERY_SC_WAKEUP_TOPICID 171

#endif /* ORRERY_TOPICIDS_H */
