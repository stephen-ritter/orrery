/*
 * orrery app topic IDs, mirroring the <Define> entries in orrery_defs/eds/cfe-topicids.xml.
 * tests/test_eds2cosmos.py fails on any mismatch. Part topics are generated into
 * orrery_part_topicids.h from registry/parts.toml.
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
#define CFE_MISSION_FCS_SET_AUTHORITY_TOPICID 216
#define CFE_MISSION_OBC_HK_CMD_TOPICID 204
#define CFE_MISSION_OBC_HK_SEND_HK_TOPICID 205

/* IDs TLM 206 and CMD 206-208 are reserved; never reuse them. */

/* Camera (cam app). The CamState telemetry topic is a generated part topic. */
#define CFE_MISSION_CAM_HK_TLM_TOPICID 210
#define CFE_MISSION_BSK_LINK_CAM_CONFIG_TLM_TOPICID 212
#define CFE_MISSION_BSK_LINK_CAM_STORAGE_TLM_TOPICID 213
#define CFE_MISSION_CAM_CMD_TOPICID 210
#define CFE_MISSION_CAM_SEND_HK_TOPICID 211
#define CFE_MISSION_CAM_SET_CONFIG_TOPICID 212

/* File downlink request; FCS relays it to CF as a TX_FILE command. */
#define CFE_MISSION_FCS_CFDP_DOWN_TOPICID 214

/* Burns: the ground BURN command and the per-tick burn frame fcs sends. BURNSTOP is FCS_CMD FC 3. */
#define CFE_MISSION_FCS_BURN_TOPICID 215
#define CFE_MISSION_BSK_LINK_BURN_COMMAND_TLM_TOPICID 215
#define CFE_MISSION_BSK_LINK_TIME_SET_TOPICID 217 /* ground sets MET in FREEZE */
#define CFE_MISSION_BSK_LINK_TIME_SYNC_TOPICID 218 /* FOLLOW the frame or FREEZE */
#define CFE_MISSION_BSK_LINK_MODULE_COMMAND_TOPICID 235 /* values for a module input set */

/* Installed-equipment report from bsk_link for obc_hk to mirror; bus-internal, not downlinked. */
#define CFE_MISSION_BSK_LINK_EQUIPMENT_STATE_TLM_TOPICID 217

/* gs_tcp commands and ground command counter telemetry. */
#define CFE_MISSION_GS_TCP_CMD_TOPICID 219
#define CFE_MISSION_GS_TCP_RESYNC_TOPICID 220
#define CFE_MISSION_GS_TCP_VCC_TLM_TOPICID 221

/* Control mode handover: the ground command and the frame fcs sends to the simulation. */
#define CFE_MISSION_FCS_SET_CONTROL_MODE_TOPICID 221
#define CFE_MISSION_BSK_LINK_CONTROL_MODE_COMMAND_TLM_TOPICID 225

/* Pointing mode: the ground command and the frame fcs sends to the simulation. */
#define CFE_MISSION_FCS_SET_POINTING_TOPICID 222
#define CFE_MISSION_BSK_LINK_POINTING_COMMAND_TLM_TOPICID 228

/* Magnetorquers: the per-tick dipole frame fcs sends to the simulation. */
#define CFE_MISSION_BSK_LINK_DIPOLE_COMMAND_TLM_TOPICID 231

/* Power distribution: the switch command eps sends to the simulation. */
#define CFE_MISSION_BSK_LINK_PDU_COMMAND_TLM_TOPICID 234

/* eps: load switching and shedding; thermal: heater thermostats. */
#define CFE_MISSION_EPS_CMD_TOPICID 225
#define CFE_MISSION_EPS_SEND_HK_TOPICID 226
#define CFE_MISSION_EPS_SWITCH_TOPICID 227
#define CFE_MISSION_EPS_SWITCH_REQ_TOPICID 230
#define CFE_MISSION_EPS_HK_TLM_TOPICID 235
#define CFE_MISSION_THERMAL_CMD_TOPICID 228
#define CFE_MISSION_THERMAL_SEND_HK_TOPICID 229
#define CFE_MISSION_THERMAL_SET_CONTROL_TOPICID 231
#define CFE_MISSION_THERMAL_HK_TLM_TOPICID 236

/* OBC summary: the combined packet HK builds from other apps' housekeeping. */
#define CFE_MISSION_OBC_SUMMARY_TLM_TOPICID 237

/* payload: the imaging instrument, and the command it sends the simulation. */
#define CFE_MISSION_PAYLOAD_CMD_TOPICID 232
#define CFE_MISSION_PAYLOAD_SEND_HK_TOPICID 233
#define CFE_MISSION_PAYLOAD_COLLECT_TOPICID 234
#define CFE_MISSION_PAYLOAD_HK_TLM_TOPICID 238
#define CFE_MISSION_BSK_LINK_PAYLOAD_COMMAND_TLM_TOPICID 240

/* cFS TIME command topic (TELECOMMAND_BASE_TOPICID + 5); bsk_link sets MET through it. */
#define ORRERY_TIME_CMD_TOPICID 5

/* SC wakeup topic (TELECOMMAND_BASE_TOPICID + 171, sc's upstream number), sent by bsk_link.
 * A wrong value means the ATS never runs. */
#define ORRERY_SC_WAKEUP_TOPICID 171

/* Requests tick_sch schedules for upstream apps (TELECOMMAND_BASE_TOPICID + their
 * upstream numbers). SC starts its boot RTS on the first housekeeping request. */
#define ORRERY_LC_SEND_HK_TOPICID 165
#define ORRERY_SC_SEND_HK_TOPICID 170
#define ORRERY_CF_SEND_HK_TOPICID 180
#define ORRERY_CF_WAKE_UP_TOPICID 181
#define ORRERY_FM_SEND_HK_TOPICID 141
#define ORRERY_HK_SEND_HK_TOPICID 155
#define ORRERY_HK_SEND_COMBINED_PKT_TOPICID 156
#define ORRERY_DS_SEND_HK_TOPICID 188
#define ORRERY_HS_SEND_HK_TOPICID 175
#define ORRERY_HS_WAKEUP_TOPICID 176
#define ORRERY_MM_SEND_HK_TOPICID 137
#define ORRERY_MD_SEND_HK_TOPICID 145
#define ORRERY_MD_WAKEUP_TOPICID 146
#define ORRERY_CS_SEND_HK_TOPICID 160
#define ORRERY_CS_BACKGROUND_CYCLE_TOPICID 161

/* tick_sch: the frame-driven scheduler. */
#define CFE_MISSION_TICK_SCH_CMD_TOPICID 223
#define CFE_MISSION_TICK_SCH_SEND_HK_TOPICID 224
#define CFE_MISSION_TICK_SCH_HK_TLM_TOPICID 230

/* FCS fault-protection monitor, one per frame on a vehicle with fault protection. */
#define CFE_MISSION_FCS_MON_TLM_TOPICID 229

/* LC's actionpoint sample request (lc's upstream topic): fcs sends it after each
 * monitor packet. LC housekeeping is ground-polled. */
#define ORRERY_LC_SAMPLE_AP_TOPICID 166

/* LC ground commands (lc's upstream topic): fcs re-arms the unloading actionpoint. */
#define ORRERY_LC_CMD_TOPICID 164

#endif /* ORRERY_TOPICIDS_H */
