/*
 * orrery custom-app Software Bus message IDs.
 *
 * Same construction as the mission's sbn_msgids.h: target MID base (from
 * global_core_api_base_msgid_values.h: cpu1 cmd 0x1800, tlm 0x0800) plus the
 * topic ID mirrored from the mission EDS XML. Ground definitions generated
 * by codegen/eds2cosmos carry the identical numbers, pinned by golden tests.
 * Registered part MsgIds are generated from registry/parts.toml into
 * orrery_part_msgids.h and included below - landing a part edits no C.
 */
#ifndef ORRERY_MSGIDS_H
#define ORRERY_MSGIDS_H

#include "cfe_core_api_base_msgids.h"
#include "orrery_topicids.h"
#include "orrery_part_msgids.h"

/** \brief Ingested Basilisk sensor frame (bsk_link -> fcs, beacon) */
#define BSK_LINK_SENSOR_FRAME_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_SENSOR_FRAME_TLM_TOPICID)

/** \brief FCS torque command (fcs -> bsk_link -> sim, beacon) */
#define BSK_LINK_TORQUE_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_TORQUE_COMMAND_TLM_TOPICID)

/** \brief fcs housekeeping telemetry (fcs -> beacon) */
#define FCS_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_FCS_HK_TLM_TOPICID)

/** \brief lockstep step ack (fcs -> bsk_link -> sim; bus-internal, never beacon) */
#define BSK_LINK_STEP_ACK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_STEP_ACK_TLM_TOPICID)

/** \brief fit report (bsk_link -> obc_hk; bus-internal, never beacon) */
#define BSK_LINK_FIT_STATE_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_FIT_STATE_TLM_TOPICID)

/** \brief fcs ground commands: NOOP / ENABLE / DISABLE / BURNSTOP */
#define FCS_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_CMD_TOPICID)

/** \brief fcs housekeeping request (scheduler) */
#define FCS_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SEND_HK_TOPICID)

/** \brief fcs gain upload with payload (ground only) */
#define FCS_SET_GAIN_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_GAIN_TOPICID)

/** \brief fcs wheel supervisor threshold with payload (ground only) */
#define FCS_SET_WHEEL_LIMIT_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_WHEEL_LIMIT_TOPICID)

/** \brief fcs authority law: ENABLE/DISABLE stamped to a frame (ground only) */
#define FCS_SET_AUTHORITY_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_AUTHORITY_TOPICID)

/** \brief file downlink request with payload (ground only) */
#define FCS_CFDP_DOWN_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_CFDP_DOWN_TOPICID)

/** \brief fcs burn command with payload (ground only; own packet per the
 * SetGain law - an argument-bearing command is its own interface) */
#define FCS_BURN_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_BURN_TOPICID)

/** \brief gs_tcp bridge commands: NOOP / SEND_VCC (ground only;
 * COMMAND-COUNT - the bridge's first command channel) */
#define GS_TCP_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_GS_TCP_CMD_TOPICID)

/** \brief gs_tcp window rebaseline (ground only; payloadless - the new
 * baseline rides the frame's GCC tag, see gs_tcp.xml) */
#define GS_TCP_RESYNC_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_GS_TCP_RESYNC_TOPICID)

/** \brief ground command count ledger (gs_tcp -> beacon; the bridge's first
 * telemetry row - the EDS carries it into rs_mid_table and the beacon without
 * a hand-written subscription line anywhere) */
#define GS_TCP_VCC_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_GS_TCP_VCC_TLM_TOPICID)

/** \brief OBC housekeeping telemetry (hk_app -> beacon) */
#define OBC_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_OBC_HK_TLM_TOPICID)

/** \brief OBC hk ground commands: NOOP */
#define OBC_HK_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_OBC_HK_CMD_TOPICID)

/** \brief OBC housekeeping request (scheduler) */
#define OBC_HK_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_OBC_HK_SEND_HK_TOPICID)

/* Camera payload (cam app): the command surface. SET_CONFIG is a
 * ground-only upload (its payload never reaches the sim by this MID; the app
 * re-emits the accepted command as BSK_LINK_CAM_CONFIG_TLM, the same relay
 * shape as fcs torque). */

/** \brief cam ground commands (COSMOS -> cam) */
#define CAM_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_CMD_TOPICID)

/** \brief cam housekeeping request (scheduler -> cam) */
#define CAM_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_SEND_HK_TOPICID)

/** \brief camera config upload (COSMOS -> cam, own packet per SetGain law) */
#define CAM_SET_CONFIG_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_SET_CONFIG_TOPICID)

/** \brief cam housekeeping telemetry (cam -> beacon) */
#define CAM_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_CAM_HK_TLM_TOPICID)

/** \brief accepted camera config (cam -> bsk_link -> sim, never gates) */
#define BSK_LINK_CAM_CONFIG_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_CAM_CONFIG_TLM_TOPICID)
#define BSK_LINK_CAM_STORAGE_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_CAM_STORAGE_TLM_TOPICID)

/** \brief one tick of an accepted burn (fcs -> bsk_link -> sim, never gates;
 * apply-once, so a silent craft stops thrusting - see bsk_link.xml) */
#define BSK_LINK_BURN_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_BURN_COMMAND_TLM_TOPICID)
#define BSK_LINK_TIME_SET_MID  (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_BSK_LINK_TIME_SET_TOPICID)
#define BSK_LINK_TIME_SYNC_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_BSK_LINK_TIME_SYNC_TOPICID)

/** \brief cFS TIME service commands (link uses SET_MET to slave MET to the
 * sim timecode) */
#define ORRERY_TIME_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_TIME_CMD_TOPICID)

/** \brief sequencer wake strobe (bsk_link -> sc, one per sensor frame)
 *
 * sc's own seat, upstream's number, sent by the link: see the wake law in
 * orrery_topicids.h and BSK_Link_WakeSequencer. */
#define ORRERY_SC_WAKEUP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_SC_WAKEUP_TOPICID)

#endif /* ORRERY_MSGIDS_H */
