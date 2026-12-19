/* bsk_link event identifiers. */

#ifndef BSK_LINK_EVENTS_H
#define BSK_LINK_EVENTS_H

#define BSK_LINK_INIT_INF_EID         1 /* app initialized                   */
#define BSK_LINK_INIT_ERR_EID         2 /* init failure                      */
#define BSK_LINK_ZMQ_ERR_EID          3 /* zmq resource failure              */
#define BSK_LINK_ZMQ_CONNECT_INF_EID  4 /* feed connected                    */
#define BSK_LINK_SENSOR_INF_EID       5 /* basilisk sensor frame (throttled) */
#define BSK_LINK_DECODE_ERR_EID       6 /* EDS decode failure (reported once)*/
#define BSK_LINK_TOPIC_ERR_EID        7 /* link frame on an unknown topic    */
#define BSK_LINK_TORQUE_INF_EID       8 /* torque forwarded to sim (throttled)*/
#define BSK_LINK_SUBSCRIBE_ERR_EID    9 /* SB subscribe rejected at init     */
#define BSK_LINK_PUBLISH_ERR_EID     10 /* SB publish rejected (reported once)*/
#define BSK_LINK_EGRESS_ERR_EID      11 /* torque egress send failed (once)  */
#define BSK_LINK_ACK_ERR_EID         12 /* step ack egress failed (sim hangs)*/
#define BSK_LINK_TIME_INF_EID        13 /* MET follows the simulation clock     */
#define BSK_LINK_ONBOARD_INF_EID     14 /* basilisk onboard state (throttled)*/
#define BSK_LINK_NAV_INF_EID         15 /* basilisk GNSS fix (throttled)      */
#define BSK_LINK_ATTSTATE_INF_EID    16 /* basilisk ST attitude (throttled)      */
#define BSK_LINK_EQUIPMENT_INF_EID           17 /* equipment check result (on change) */
#define BSK_LINK_EQUIPMENT_ERR_EID           18 /* firmware/manifest mismatch: aborts */
#define BSK_LINK_EQUIPMENT_REPORT_EID        19 /* installed and missing rows, named  */
#define BSK_LINK_OPNAV_INF_EID         20 /* basilisk OpNav knowledge (CAM)     */
#define BSK_LINK_CAM_STATE_INF_EID     21 /* basilisk CamState row               */
#define BSK_LINK_FUEL_INF_EID          22 /* basilisk fuel state (throttled)     */
#define BSK_LINK_CAM_INF_EID             44 /* cam config forwarded to sim          */
#define BSK_LINK_STORE_INF_EID         23 /* image file completed under /cf/img  */
#define BSK_LINK_STORE_ERR_EID         24 /* store open/write/rename refused     */
#define BSK_LINK_STORE_WATERMARK_INF_EID 25 /* recorder crossed the warn line    */
#define BSK_LINK_STORE_FULL_ERR_EID      26 /* capture refused: store at its bound */
#define BSK_LINK_STORE_EVICT_INF_EID     27 /* ground-acknowledged file deleted    */
#define BSK_LINK_STORE_ACKWRN_INF_EID    28 /* ack-pending table overflow          */
#define BSK_LINK_BURN_INF_EID            29 /* burn frame forwarded to the sim     */
#define BSK_LINK_WAKE_INF_EID            30 /* sequencer woken on the frame edge    */
#define BSK_LINK_WAKE_ERR_EID            31 /* sequencer wake refused by the bus     */
#define BSK_LINK_TRANSPONDER_INF_EID     32 /* transponder receiver state            */
#define BSK_LINK_POWER_STATE_INF_EID     34 /* basilisk electrical budget (power)    */
#define BSK_LINK_TIME_SET_INF_EID        35 /* clock set accepted, agrees with frame */
#define BSK_LINK_TIME_SET_ERR_EID        36 /* clock cmd refused (mode/dir/schema)   */
#define BSK_LINK_TIME_SET_OFF_INF_EID    37 /* set accepted but OFF the frame time   */
#define BSK_LINK_TIME_SYNC_INF_EID       38 /* time authority changed by the ground  */
#define BSK_LINK_THERMAL_STATE_INF_EID   39 /* basilisk temperature gauge (thermal)  */
#define BSK_LINK_HINGE_STATE_INF_EID     40 /* basilisk hinged appendage (structure) */
#define BSK_LINK_DOWNLINK_STATE_INF_EID  41 /* basilisk downlink counters (traffic)  */
#define BSK_LINK_CONTROL_MODE_INF_EID               42 /* control mode change forwarded      */
#define BSK_LINK_AUTHORITY_STATE_INF_EID  43 /* basilisk effector authority table   */
#define BSK_LINK_SUN_ASPECT_INF_EID      33 /* basilisk sun aspect                  */
#define BSK_LINK_SIM_FAULT_EID           45 /* instructor fault deleted an app      */
#define BSK_LINK_GUIDANCE_STATE_INF_EID  46 /* basilisk pointing mode and error     */
#define BSK_LINK_POINTING_INF_EID        47 /* pointing request forwarded           */
#define BSK_LINK_TORQUER_STATE_INF_EID   48 /* basilisk magnetorquer state          */
#define BSK_LINK_DIPOLE_INF_EID          49 /* dipole frame forwarded to the sim    */
#define BSK_LINK_PDU_STATE_INF_EID       50 /* basilisk power distribution state    */
#define BSK_LINK_PDU_COMMAND_INF_EID     51 /* PDU switch command forwarded         */
#define BSK_LINK_PAYLOAD_STATE_INF_EID   52 /* basilisk payload and storage state   */
#define BSK_LINK_PAYLOAD_COMMAND_INF_EID 53 /* payload command forwarded            */
#define BSK_LINK_MODULE_TELEMETRY_INF_EID 54 /* basilisk [[modules]] output values */
#define BSK_LINK_SIM_UPSET_EID           55 /* instructor memory upset in a table    */
#define BSK_LINK_MODULE_COMMAND_INF_EID  56 /* module command set forwarded to sim   */
#define BSK_LINK_MODULE_COMMAND_ERR_EID  57 /* module command refused or not sent    */

#endif /* BSK_LINK_EVENTS_H */
