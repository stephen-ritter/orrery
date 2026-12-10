/* CF topic IDs, matching the mission map (eds/cfe-topicids.xml), which the
 * ground defs also read. CF's stock RX channel topicids (TC 200/201) are
 * this mission's FCS command topics, so the channels sit at TX TM+180/181
 * and RX TC+182/183 here.
 */
#ifndef ORRERY_CF_TOPICID_VALUES_H
#define ORRERY_CF_TOPICID_VALUES_H

/* Telecommand side: entity interface. */
#define CFE_MISSION_CF_TIDVAL_CMD      179
#define CFE_MISSION_CF_TIDVAL_SEND_HK  180
#define CFE_MISSION_CF_TIDVAL_WAKE_UP  181

/* Telemetry side: housekeeping and end-of-transaction. */
#define CFE_MISSION_CF_TIDVAL_HK_TLM  176
#define CFE_MISSION_CF_TIDVAL_EOT_TLM 179

/* File transfer pipe: PDUs out on telemetry topics, in on command topics,
 * clear of fcs (TC 200/201) and bsk_link (TM 200/201). */
#define CFE_MISSION_CF_TIDVAL_CH0_TX 180
#define CFE_MISSION_CF_TIDVAL_CH1_TX 181
#define CFE_MISSION_CF_TIDVAL_CH0_RX 182
#define CFE_MISSION_CF_TIDVAL_CH1_RX 183

#define CFE_MISSION_CF_TIDVAL(x) CFE_MISSION_CF_TIDVAL_##x

#endif /* ORRERY_CF_TOPICID_VALUES_H */
