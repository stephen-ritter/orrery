/*
 * gs_tcp application global data and constants.
 */

#ifndef GS_TCP_APP_H
#define GS_TCP_APP_H

#include <stdbool.h>
#include <time.h>

#include "cfe.h"
#include "rs_mid_table.h"

/**
 * \name Configuration
 * \{
 */

/** Downlink (telemetry beacon) TCP endpoint; app binds and accepts multiple */
#define GS_TCP_TLM_PORT 5050

/** Uplink (command receiver) TCP endpoint; commands are accepted ONLY here */
#define GS_TCP_CMD_PORT 5051

/** Max simultaneously served clients per direction */
#define GS_TCP_MAX_CLIENTS 4

/** SB receive timeout in ms (bounds TCP service latency) */
#define GS_TCP_SB_TIMEOUT 250

/** SB pipe depth for the beacon's input.
 *
 *  The comment here used to read "OSAL queues cap at 50, which comfortably
 *  covers the 1 Hz-class traffic plus EVS bursts (pipe drains every loop
 *  pass)". Both halves were wrong in the direction that lost data. The core's
 *  ceiling is CFE_PLATFORM_SB_MAX_PIPE_DEPTH = 256, not 50; and "drains every
 *  loop pass" meant ONE message per pass, so the drain rate was the app's wake
 *  rate and nothing more. Whenever the host stopped scheduling this process for
 *  a few seconds - llvmpipe rendering in the camera container, another gate
 *  finishing under the ladder - the queue filled and the core began dropping:
 *
 *    CFE_SB 25: Pipe Overflow,MsgId 0x808,pipe GS_TCP.TlmPipe,sender FCS
 *
 *  342 such notices across the runs of 2026-12-06, in EVERY fleet flight (21 to
 *  32 rows each, of which 10 to 17 were event messages). Most gates never
 *  noticed because their readers tolerate gaps; fleet-fly's law does not, so
 *  fleet-fly became the gate that looked flaky: a dropped FCS 27 at the enable
 *  boundary reads exactly like a control loop that entered authority by some
 *  clock other than the stamp.
 *
 *  200 of the core's 256, paired with the drain below: the drain is what keeps
 *  occupancy near zero, and the depth is what survives a starvation gap longer
 *  than one wake.
 */
#define GS_TCP_PIPE_DEPTH 200

/** Rows forwarded per loop pass before TCP gets the turn. It is a bound, not a
 *  target: 200 equals the queue's own depth, so one wake can empty the pipe and
 *  the socket service can never be starved by a flood. */
#define GS_TCP_DRAIN_MAX 200

/** Messages of ONE MsgId this pipe may hold at once - a different ceiling than
 *  the depth, and the one that was quietly failing.
 *
 *  The core default (CFE_PLATFORM_SB_DEFAULT_MSG_LIMIT) is 4, and it counts
 *  copies of a SINGLE MsgId, not a share of the 50-deep queue. Every EVS event
 *  shares MsgId 0x808, and bsk_link's every-hundredth-frame set (onboard state,
 *  GNSS fix, ST attitude, fuel ledger, sun aspect) publishes six informational
 *  events in one pass. So a burst of six against a per-id ceiling of four drops
 *  two, and it drops whichever two the TCP drain had not reached: intermittent,
 *  load-sensitive, and invisible to the world's own ledger.
 *
 *  This is how fleet-fly started failing about one run in three while the craft
 *  testified to the opposite. The deputy's console for the 06:48Z run carries
 *  "FCS 27: staged authority in force from frame 130: ENABLED" - sent - while
 *  the ground's probe waited on that very event and gave up, and the same
 *  console logs "Msg Limit Err,MsgId 0x808,pipe GS_TCP.TlmPipe,sender BSK_LINK"
 *  mid-flight.
 *
 *  32 is one burst plus margin and still sits inside the queue's own depth. The
 *  fix is capacity, deliberately: the acceptance laws on the ground stay exactly
 *  as strict, because a row lost to a queue depth is not a row the satellite
 *  failed to send, and loosening the ground's law to match the plumbing would
 *  have hidden every future real frame-skip behind today's bug.
 */
#define GS_TCP_MSG_LIMIT_PER_ID 32

/** Read chunk for one non-blocking recv() per client per cycle */
#define GS_TCP_RX_CHUNK 4096

/** CCSDS primary header length */
#define GS_TCP_PRIMARY_HDR 6

/** Max flag-file path length (env ORRERY_LINK_GATE_FILE; container-visible
 *  path, e.g. /work/state/plants/<scenario>/<vehicle>/link_gate) */
#define GS_TCP_FLAG_PATH_MAX 256

/** \} */

/* -------------------------------------------------------------------------- */

/**
 * Downlink backlog: whole packets, bounded, FIFO, one ring per beacon client.
 *
 * The beacon used to hand each row straight to send() on a nonblocking socket
 * and, on EAGAIN, abandon it - which does two different things depending on
 * where the kernel's buffer was:
 *
 *   - nothing written: one row lost, stream still framed;
 *   - PARTIAL write: a truncated CCSDS frame on a stream the reader parses by
 *     length, so the reader is misaligned from there until it resynchronizes
 *     and every row in between is lost too.
 *
 * The second is what made fleet-fly fail about one run in three with a missing
 * torque row here and a missing staged-authority event there, on a world whose
 * own ledger was clean, and the craft's console proved the row was sent. The
 * old comment called this tolerable because "COSMOS resynchronizes on the next
 * packet boundary" - true of a tuner with a resync loop, and this bench's
 * readers do resync; they simply lose the rows in between, which several gates
 * read as the satellite failing to answer.
 *
 * So a row now goes into the ring and leaves the ring only when every byte of
 * it has been written. A partial send resumes at its own offset instead of
 * being abandoned mid-frame, and the backlog is drained on every pass of the
 * TCP service (the loop wakes at least 4x/s on the SB timeout), so a peer that
 * was descheduled for a few hundred ms loses nothing.
 *
 * GS_TCP_TX_SLOTS of 8 is ~8 s of 1 Hz beacon traffic: a transient stall is
 * absorbed and a genuinely dead reader is distinguished from one, which is what
 * a bound is for. Memory is 8 x CFE_MISSION_SB_MAX_SB_MSG_SIZE per beacon slot,
 * demand-paged, and only the rows actually queued touch it.
 */
#define GS_TCP_TX_SLOTS 8

typedef struct
{
    uint16 Len;  /* bytes queued in Data; 0 = slot free                     */
    uint16 Sent; /* bytes already handed to the socket (frame resumes here) */
    uint8  Data[CFE_MISSION_SB_MAX_SB_MSG_SIZE];
} GS_TCP_TxSlot_t;

typedef struct
{
    int  Fd;      /* -1 = slot free                                        */
    int  Backlog; /* bytes of a partially received packet (uplink only)    */
    uint8 Partial[CFE_MISSION_SB_MAX_SB_MSG_SIZE];

    /* Beacon pool only: see GS_TCP_TX_SLOTS. Unused by the uplink pool, where
     * a half-received frame is already handled by Partial/Backlog. */
    GS_TCP_TxSlot_t TxQ[GS_TCP_TX_SLOTS];
    uint16          TxHead;       /* next slot to drain                      */
    uint16          TxTail;       /* next slot to fill                       */
    uint32          TxQueueHigh;  /* deepest backlog seen, in packets        */
    uint32          TxQueueDrops; /* whole rows dropped because it was full  */

    uint32 TxPackets; /* CCSDS packets streamed to this client (downlink)  */
    uint32 RxPackets; /* CCSDS packets injected from this client (uplink)  */
    uint32 RxBadCount;
} GS_TCP_Client_t;

typedef struct
{
    CFE_SB_PipeId_t TlmPipe;

    /* Fleet-resolved ports: compiled defaults unless the host env
     * names another block; every print and bind uses THESE, not the
     * defines, so the log always tells the truth about this instance. */
    uint16   TlmPort;     /* from ORRERY_TLM_PORT or default */
    uint16   CmdPort;     /* from ORRERY_CMD_PORT or default */

    int      TlmListenFd; /* GS_TCP_TLM_PORT: writes only   */
    int      CmdListenFd; /* GS_TCP_CMD_PORT: reads only    */
    uint32   TlmClientCount;
    uint32   CmdClientCount;
    uint32   ConnectCount;
    uint32   RxTotalCount;      /* commands injected onto the SB (all peers) */
    uint32   RxBadTotal;
    uint32   StrayDownlinkRxBytes; /* bytes written to the beacon port: ignored */
    uint32   DropNoClientCount;    /* telemetry dropped with no downlink peer  */

    /* --- contact gate (GROUND-LINK b): the airgap becomes one only if the
     * bus ever says so. A vehicle with no referenced station never publishes
     * a CONTACTSTATE row, this state never arms, and both sockets stay the
     * always-on wire they have always been - byte-identical absence. ------ */
    bool     ContactSeen;    /* first verdict row armed the gate            */
    bool     VerdictVisible; /* verdict of the latest row (meaningless pre-arm) */
    uint64   VerdictDark;    /* latest row's why-dark (0 LINK / 1 horizon / 2 margin) */
    bool     Bypass;         /* force-link: the debug door, see the flag law */
    uint8    BypassSource;   /* 0=enforce default 1=boot env 2=flag file     */
    char     FlagPath[GS_TCP_FLAG_PATH_MAX]; /* env ORRERY_LINK_GATE_FILE    */
    time_t   LastFlagCheck;  /* throttle: the flag re-read runs at ~1 Hz     */
    time_t   LastBlackout;   /* for the refused-uplink beat (one per window) */
    uint32   ContactRows;    /* verdict rows read off the bus                 */
    uint32   GateDrops;      /* telemetry packets silenced out of contact     */
    uint32   UplinkRefused;  /* command frames refused out of contact         */
    uint32   BlackoutCount;  /* edges into silence, this boot                 */

    GS_TCP_Client_t TlmClients[GS_TCP_MAX_CLIENTS];
    GS_TCP_Client_t CmdClients[GS_TCP_MAX_CLIENTS];
} GS_TCP_AppData_t;

extern GS_TCP_AppData_t GS_TCP_AppData;

/**
 * \brief Application entry point (startup table: GS_TCP_AppMain).
 */
void GS_TCP_AppMain(void);

#endif /* GS_TCP_APP_H */
