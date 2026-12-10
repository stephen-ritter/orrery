/*
 * gs_tcp event identifiers. / */

#ifndef GS_TCP_EVENTS_H
#define GS_TCP_EVENTS_H

#define GS_TCP_INIT_INF_EID        1 /* app initialized, port listening      */
#define GS_TCP_INIT_ERR_EID        2 /* init failure (socket/bind/pipe)      */
#define GS_TCP_SUBSCRIBE_ERR_EID   3 /* a table MsgId failed to subscribe    */
#define GS_TCP_CLIENT_CONNECT_INF  4 /* ground client accepted               */
#define GS_TCP_CLIENT_DISCONNECT   5 /* ground client gone                  */
#define GS_TCP_CMD_INJECT_ERR_EID  6 /* received frame failed SB inject      */
#define GS_TCP_NO_CLIENT_INF_EID   7 /* first telemetry byte with no peer    */
#define GS_TCP_STRAY_RX_ERR_EID    8 /* command bytes seen on the beacon port*/
#define GS_TCP_GATE_CUT_EID        9 /* verdict says LOS: the wire goes dark  */
#define GS_TCP_GATE_OPEN_EID      10 /* verdict says AOS: the wire resumes    */
#define GS_TCP_GATE_FLAG_EID      11 /* force-link bypass state changed       */
#define GS_TCP_UPLINK_REFUSED_EID 12 /* command frame refused out of contact  */
#define GS_TCP_GATE_BOOT_EID      13 /* gate boot rule: enforce/forced + flag  */
#define GS_TCP_DARK_NOTE_EID      14 /* dark reason shifted while still dark  */
#define GS_TCP_TX_STALL_ERR_EID   15 /* downlink backlog full: reader behind  */
#define GS_TCP_PACE_INF_EID       16 /* beacon loop: longest gap and biggest burst */
#define GS_TCP_GCC_STAMP_EID      17 /* first uplink frame carrying a ground count  */
#define GS_TCP_GCC_BARE_INF_EID   18 /* no ground count: REFUSED, once per msgid    */
#define GS_TCP_GCC_REJ_ERR_EID    19 /* stamped frame refused: gcc was not vcc + 1  */
#define GS_TCP_GCC_RESYNC_ERR_EID 20 /* window re-baselined: the design's WARNING.
                                     * cFE has no WARNING level, and the rung says
                                     * this one must be loud, so ERROR carries it -
                                     * loudness is the guard for the command that
                                     * silences the guards.                         */
#define GS_TCP_NOOP_INF_EID       21 /* gs_tcp NOOP: the bridge states its vcc      */

#endif /* GS_TCP_EVENTS_H */
