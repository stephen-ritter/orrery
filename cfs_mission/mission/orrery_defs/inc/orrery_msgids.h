/*
 * orrery app Software Bus message IDs: the cpu1 MID base plus the topic ID from orrery_topicids.h.
 * Part MIDs are generated from registry/parts.toml into orrery_part_msgids.h.
 */
#ifndef ORRERY_MSGIDS_H
#define ORRERY_MSGIDS_H

#include "cfe_core_api_base_msgids.h"
#include "orrery_topicids.h"
#include "orrery_part_msgids.h"

/** \brief Ingested Basilisk sensor frame (bsk_link -> fcs, downlink) */
#define BSK_LINK_SENSOR_FRAME_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_SENSOR_FRAME_TLM_TOPICID)

/** \brief FCS torque command (fcs -> bsk_link -> sim, downlink) */
#define BSK_LINK_TORQUE_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_TORQUE_COMMAND_TLM_TOPICID)

/** \brief fcs housekeeping telemetry (fcs -> downlink) */
#define FCS_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_FCS_HK_TLM_TOPICID)

/** \brief lockstep step ack (fcs -> bsk_link -> sim; bus-internal, not downlinked) */
#define BSK_LINK_STEP_ACK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_STEP_ACK_TLM_TOPICID)

/** \brief installed-equipment report (bsk_link -> obc_hk; bus-internal, not downlinked) */
#define BSK_LINK_EQUIPMENT_STATE_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_EQUIPMENT_STATE_TLM_TOPICID)

/** \brief fcs ground commands: NOOP / ENABLE / DISABLE / BURNSTOP */
#define FCS_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_CMD_TOPICID)

/** \brief fcs housekeeping request (scheduler) */
#define FCS_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SEND_HK_TOPICID)

/** \brief fcs ENABLE/DISABLE applied from a given frame (ground only) */
#define FCS_SET_AUTHORITY_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_AUTHORITY_TOPICID)

/** \brief fcs control mode handover: who commands one effector (ground only) */
#define FCS_SET_CONTROL_MODE_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_CONTROL_MODE_TOPICID)

/** \brief fcs pointing mode: the reference the onboard controller follows (ground only) */
#define FCS_SET_POINTING_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_SET_POINTING_TOPICID)

/** \brief file downlink request with payload (ground only) */
#define FCS_CFDP_DOWN_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_CFDP_DOWN_TOPICID)

/** \brief fcs burn command with payload (ground only) */
#define FCS_BURN_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_FCS_BURN_TOPICID)

/** \brief gs_tcp bridge commands: NOOP / SEND_VCC (ground only) */
#define GS_TCP_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_GS_TCP_CMD_TOPICID)

/** \brief gs_tcp counter resync; the baseline is the frame's GCC tag (ground only) */
#define GS_TCP_RESYNC_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_GS_TCP_RESYNC_TOPICID)

/** \brief ground command counter telemetry (gs_tcp -> downlink) */
#define GS_TCP_VCC_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_GS_TCP_VCC_TLM_TOPICID)

/** \brief OBC housekeeping telemetry (obc_hk -> downlink) */
#define OBC_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_OBC_HK_TLM_TOPICID)

/** \brief OBC hk ground commands: NOOP */
#define OBC_HK_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_OBC_HK_CMD_TOPICID)

/** \brief OBC housekeeping request (scheduler) */
#define OBC_HK_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_OBC_HK_SEND_HK_TOPICID)

/* Camera (cam app). cam re-sends each accepted SET_CONFIG as BSK_LINK_CAM_CONFIG_TLM. */

/** \brief cam ground commands (COSMOS -> cam) */
#define CAM_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_CMD_TOPICID)

/** \brief cam housekeeping request (scheduler -> cam) */
#define CAM_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_SEND_HK_TOPICID)

/** \brief camera config upload (COSMOS -> cam) */
#define CAM_SET_CONFIG_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_CAM_SET_CONFIG_TOPICID)

/** \brief cam housekeeping telemetry (cam -> downlink) */
#define CAM_HK_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_CAM_HK_TLM_TOPICID)

/** \brief accepted camera config (cam -> bsk_link -> sim) */
#define BSK_LINK_CAM_CONFIG_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_CAM_CONFIG_TLM_TOPICID)
#define BSK_LINK_CAM_STORAGE_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_CAM_STORAGE_TLM_TOPICID)

/** \brief one tick of an accepted burn (fcs -> bsk_link -> sim), applied once */
#define BSK_LINK_BURN_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_BURN_COMMAND_TLM_TOPICID)

/** \brief one control mode handover (fcs -> bsk_link -> sim), applied once */
#define BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID \
    (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_CONTROL_MODE_COMMAND_TLM_TOPICID)

/** \brief one pointing-mode request (fcs -> bsk_link -> sim), applied once */
#define BSK_LINK_POINTING_COMMAND_TLM_MID \
    (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_POINTING_COMMAND_TLM_TOPICID)

/** \brief one tick of magnetorquer dipoles (fcs -> bsk_link -> sim), applied once */
#define BSK_LINK_DIPOLE_COMMAND_TLM_MID \
    (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_DIPOLE_COMMAND_TLM_TOPICID)

/** \brief one PDU switch command (eps -> bsk_link -> sim) */
#define BSK_LINK_PDU_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_PDU_COMMAND_TLM_TOPICID)
#define BSK_LINK_TIME_SET_MID  (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_BSK_LINK_TIME_SET_TOPICID)
#define BSK_LINK_TIME_SYNC_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_BSK_LINK_TIME_SYNC_TOPICID)
#define BSK_LINK_MODULE_COMMAND_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_BSK_LINK_MODULE_COMMAND_TOPICID)

/** \brief cFS TIME service commands (bsk_link sets MET from the simulation time) */
#define ORRERY_TIME_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_TIME_CMD_TOPICID)

/** \brief SC wakeup (bsk_link -> sc, one per sensor frame) */
#define ORRERY_SC_WAKEUP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_SC_WAKEUP_TOPICID)

/** \brief upstream apps' requests tick_sch schedules */
#define ORRERY_LC_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_LC_SEND_HK_TOPICID)
#define ORRERY_SC_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_SC_SEND_HK_TOPICID)
#define ORRERY_CF_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_CF_SEND_HK_TOPICID)
#define ORRERY_CF_WAKE_UP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_CF_WAKE_UP_TOPICID)
#define ORRERY_FM_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_FM_SEND_HK_TOPICID)
#define ORRERY_HK_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_HK_SEND_HK_TOPICID)
#define ORRERY_HK_SEND_COMBINED_PKT_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_HK_SEND_COMBINED_PKT_TOPICID)
#define ORRERY_DS_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_DS_SEND_HK_TOPICID)
#define ORRERY_HS_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_HS_SEND_HK_TOPICID)
#define ORRERY_HS_WAKEUP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_HS_WAKEUP_TOPICID)
#define ORRERY_MM_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_MM_SEND_HK_TOPICID)
#define ORRERY_MD_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_MD_SEND_HK_TOPICID)
#define ORRERY_MD_WAKEUP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_MD_WAKEUP_TOPICID)
#define ORRERY_CS_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_CS_SEND_HK_TOPICID)
#define ORRERY_CS_BACKGROUND_CYCLE_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_CS_BACKGROUND_CYCLE_TOPICID)

/** \brief tick_sch commands and housekeeping */
#define TICK_SCH_CMD_MID     (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_TICK_SCH_CMD_TOPICID)
#define TICK_SCH_SEND_HK_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_TICK_SCH_SEND_HK_TOPICID)
#define TICK_SCH_HK_TLM_MID  (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_TICK_SCH_HK_TLM_TOPICID)

/** \brief the combined summary packet HK builds (OBC/SummaryTlm) */
#define OBC_SUMMARY_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_OBC_SUMMARY_TLM_TOPICID)

/** \brief payload commands, housekeeping and the command it sends the simulation */
#define PAYLOAD_CMD_MID                  (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_PAYLOAD_CMD_TOPICID)
#define PAYLOAD_SEND_HK_MID              (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_PAYLOAD_SEND_HK_TOPICID)
#define PAYLOAD_COLLECT_MID              (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_PAYLOAD_COLLECT_TOPICID)
#define PAYLOAD_HK_TLM_MID               (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_PAYLOAD_HK_TLM_TOPICID)
#define BSK_LINK_PAYLOAD_COMMAND_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_BSK_LINK_PAYLOAD_COMMAND_TLM_TOPICID)

/** \brief eps commands, onboard switch requests and housekeeping */
#define EPS_CMD_MID        (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_EPS_CMD_TOPICID)
#define EPS_SEND_HK_MID    (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_EPS_SEND_HK_TOPICID)
#define EPS_SWITCH_MID     (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_EPS_SWITCH_TOPICID)
#define EPS_SWITCH_REQ_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_EPS_SWITCH_REQ_TOPICID)
#define EPS_HK_TLM_MID     (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_EPS_HK_TLM_TOPICID)

/** \brief thermal commands and housekeeping */
#define THERMAL_CMD_MID         (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_THERMAL_CMD_TOPICID)
#define THERMAL_SEND_HK_MID     (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_THERMAL_SEND_HK_TOPICID)
#define THERMAL_SET_CONTROL_MID (SAMPLE_CPU1_CMD_MID_BASE + CFE_MISSION_THERMAL_SET_CONTROL_TOPICID)
#define THERMAL_HK_TLM_MID      (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_THERMAL_HK_TLM_TOPICID)

/** \brief FCS fault-protection monitor (fcs -> lc, one per sensor frame) */
#define FCS_MON_TLM_MID (SAMPLE_CPU1_TLM_MID_BASE + CFE_MISSION_FCS_MON_TLM_TOPICID)

/** \brief LC actionpoint sample request (fcs -> lc, after each monitor packet) */
#define ORRERY_LC_SAMPLE_AP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_LC_SAMPLE_AP_TOPICID)

/** \brief LC commands (fcs -> lc: SET_AP_STATE when wheel unloading ends) */
#define ORRERY_LC_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_LC_CMD_TOPICID)

#endif /* ORRERY_MSGIDS_H */
