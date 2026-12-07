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

/** SB receive timeout in ms, i.e. how long an idle bridge waits for a row before it
 *  gives the sockets their turn.
 *
 *  250 ms was the original value and it is the last untested variable in the
 *  2026-12-06 packet-loss investigation. The queue cannot be deepened
 *  (OS_QUEUE_MAX_DEPTH = 50, pinned core) and the reader is measured innocent -
 *  never away, no work, batches of <=24 - so what remains is the interval in
 *  which the app is technically waiting yet has committed itself to a quarter
 *  second of not looking. Halving it to 50 ms costs nothing measurable in CPU and
 *  says, in one flight, whether the drops track the wait at all: fewer drops means
 *  wake latency, same drops means an arrival flood bigger than 50 rows.
 */
#define GS_TCP_SB_TIMEOUT 50

/** SB pipe depth for the beacon's input: 50, which IS the ceiling.
 *
 *  The original comment said "OSAL queues cap at 50" and that was CORRECT - I
 *  called it wrong this morning, raised the depth to 200 and shipped it, and the
 *  next boot answered with the app dead at init:
 *
 *    CFE_SB 2: CreatePipeErr:Bad Input Arg:app=GS_TCP,ptr=...,depth=200,maxdepth=50
 *    GS_TCP 2: pipe create failed, status=CA000003
 *
 *  The ceiling is OS_QUEUE_MAX_DEPTH, from OSAL, printed by the core in that very
 *  line (cfe_sb_api.c passes it as maxdepth). The 256 I quoted is
 *  CFE_PLATFORM_SB_MAX_PIPE_DEPTH in cFS/apps/sbn/examples/cFS/sample_defs -
 *  somebody else's example tree, and not a macro this build resolves: name the
 *  constant you actually link against, not the one you found by grep. And the
 *  value belongs to pinned code, so depth is not a lever GS_TCP owns. The
 *  _Static_assert below is what should have caught me: a depth this app cannot
 *  request must be a build failure, not a 27-second red flight with an app-init
 *  error and six of them in a row.
 *
 *  What that leaves, and why it is still the fix: the real ceiling was never the
 *  number of slots, it was that the app removed ONE row per loop pass and then
 *  went to service eight TCP sockets. So the queue sat near full whenever traffic
 *  pulsed, and a host that stopped scheduling this process for a second or two had
 *  no room left to give - which is how 342 rows went missing on 2026-12-06 while
 *  fleet-fly looked haunted. Draining the pipe on every wake (GS_TCP_DRAIN_MAX)
 *  keeps occupancy near zero between bursts, so the full 50 is headroom instead of
 *  whatever survived the last pulse.
 */
#define GS_TCP_PIPE_DEPTH 50

/* The core's own ceiling, the number it prints when it refuses: CFE_SB's
 * CreatePipeErr reports maxdepth as OS_QUEUE_MAX_DEPTH. */
_Static_assert(GS_TCP_PIPE_DEPTH <= OS_QUEUE_MAX_DEPTH,
               "the beacon's pipe cannot be deeper than OSAL's queue ceiling");

/** Witness, not verdict. Two very different explanations hide behind one dropped
 *  row - the app did not run for a while, or more rows arrived than the 50-slot
 *  queue could hold while it ran normally - and OSAL caps the depth, so telling
 *  them apart is the only way to fix the right one. The loop therefore records
 *  four numbers and prints them on its own exit line:
 *
 *    rows drained overall          -> the arrival rate the beacon really sees
 *    rows drained in the biggest wake (burst)
 *    longest span away from the pipe (between passes) -> time that belonged to
 *                                    bsk_link, ES, or the container's scheduler
 *    longest in-pass span and longest post-read work span -> broadcast plus
 *                                    socket service: what this app controls
 *
 *  The first measurement taught one lesson already: a 250 ms "span" is NOT the app
 *  being late, it is the app sitting in CFE_SB_ReceiveBuffer's idle timeout waiting
 *  for a row, which is what an idle bridge does. The span that matters is the one
 *  OUTSIDE the pass - from the moment this app finished its work to the moment it was
 *  back holding the pipe again - because that interval belongs to the rest of the cFS
 *  process (bsk_link's per-frame work, ES services) and to the container's scheduler.
 *  So the gap threshold now measures that, and away_peak_ms is what the exit line
 *  reports beside the in-pass span.
 *
 *  Both thresholds fire once per boot, so a healthy flight stays quiet and an
 *  overflowing one says which cause it was: a big burst with a small work span is an
 *  arrival flood, a big away span is this app losing the process to something else.
 */
#define GS_TCP_GAP_WRN_MS   1000
#define GS_TCP_BURST_WRN    16

/** Seconds between witness lines. The exit report is unreachable in practice: the
 *  bench archives `docker logs` at cleanup, which is BEFORE the app runs its exit
 *  path, so a bridge that only testifies on the way out testifies to nobody. */
#define GS_TCP_WITNESS_S 30

/** Rows forwarded per loop pass before the sockets get the turn. It is a bound,
 *  not a target, and it is deliberately one deeper than the queue so a single
 *  wake can always empty the pipe. */
#define GS_TCP_DRAIN_MAX (GS_TCP_PIPE_DEPTH + 1)

/** The two MsgIds that carry events. They are the bursty traffic on the bus -
 *  every app in the craft writes to them, and an enable boundary or a table load
 *  puts a dozen of them on the bus in the same microsecond - so they get their
 *  own 50-slot queue instead of spending the telemetry queue's headroom. OSAL
 *  pins any single queue at OS_QUEUE_MAX_DEPTH, so the only way to give the
 *  bridge more room is to give it more queues.
 */
#define GS_TCP_EVT_LONG_MID  0x0808
#define GS_TCP_EVT_SHORT_MID 0x0809

/** Messages of ONE MsgId this pipe may hold at once - a different ceiling than
 *  the depth, and the one that was quietly failing.
 *
 *  The core default (CFE_PLATFORM_SB_DEFAULT_MSG_LIMIT) is 4, and it counts
 *  copies of a SINGLE MsgId, not a share of the queue's 50 slots. Every EVS event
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
 *  32 is one burst plus margin, inside the queue's own 50 slots. The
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

/**
 * The ground command count (COMMAND-COUNT): four bytes the GROUND writes ahead of
 * every uplink frame, stripped here before the packet-boundary loop.
 *
 * The tag lives in the LEADING nibble on purpose. It makes "is a count present"
 * one comparison that cannot be guessed at: a message id in this mission is 14
 * bits, so byte 0 of a real CCSDS frame never exceeds 0x3F and can never wear the
 * tag. An untagged count would leave the peel loop unable to tell a counter from
 * a header, which is not a nuisance but a lost frame boundary for everything
 * behind it. The count is 28 bits (268M frames: a forever-run at one command a
 * second wraps in 8 years), and it belongs to the GROUND - the vehicle's job is
 * to notice a repeat or a gap, not to keep its own opinion of the sequence.
 *
 * ENFORCEMENT (C1, owner ruling 2026-12-07): accept iff gcc == (vcc + 1) mod
 * 2^28; a repeat or a gap is REFUSED with an ERROR quoting both numbers, and a
 * frame with NO count is REFUSED too - no count, no obey. The unnumbered frames
 * this catches today are the station's, and that refusal is load-bearing until
 * C2 stamps the station: a ground that cannot number its commands is a ground
 * whose commands cannot be trusted to fire once. RESYNC (GS_TCP_RESYNC_MID) is
 * the exempt command that re-baselines the window, and it is exempt BY MSGID,
 * at the peel site, before any arithmetic - a counter that cannot be re-baselined
 * is a deadbolt. The door still outranks all of this: out of contact every frame
 * is swallowed untouched, including RESYNC, because you cannot re-baseline a
 * link you cannot reach.
 *
 * TWO GROUNDS, TWO BOOKS. The yard writes numbered frames (sim/gcc_link.py) and
 * the operator's station writes them bare until C2, so a refusal has to say
 * whether it COST anything: GccStation counts refusals that would have been
 * LEGAL by count, GccLost counts frames that would have been lost even with a
 * number (out of window). "The station is unnumbered but orderly" and "the
 * station is disorderly" are different findings with the same surface, and a
 * bare refusal counted once is one finding while a bare refusal counted BOTH
 * ways is two. The operator's move on any refusal is read-only first: SEND_VCC,
 * read Vcc, resync to it, resend.
 */
#define GS_TCP_GCC_PREFIX_BYTES 4
#define GS_TCP_GCC_TAG          0xA0u /* leading nibble, tested under GS_TCP_GCC_TAG_MASK */
#define GS_TCP_GCC_TAG_MASK     0xF0u
#define GS_TCP_GCC_MAX          0x0FFFFFFFu /* 28-bit window; wrap is modular, and
                                             * everything beyond it is resync's job */
#define GS_TCP_GCC_MSGID_MASK   0x3FFFu     /* message id out of the first two bytes */
#define GS_TCP_BARE_SEEN_MAX    8           /* msgids the bare-refusal event names once
                                             * per boot: "who still writes bare" is a
                                             * short list, not a heartbeat            */
#define GS_TCP_VCC_ROW_SECS     5u          /* GS_TCP_VCC_TLM cadence; SEND_VCC and
                                             * every resync add rows outside it       */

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
    CFE_SB_PipeId_t EvtPipe;  /* event messages ride here, not in TlmPipe   */
    CFE_SB_PipeId_t HotPipe;  /* bsk_link's per-step rows ride here          */
    CFE_SB_PipeId_t CmdPipe;  /* COMMAND-COUNT: the bridge's own commands,
                               * GS_TCP_CMD and GS_TCP_RESYNC, dispatched in
                               * the pump. First command channel this app had. */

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

    /* --- ground command count LAW (COMMAND-COUNT C1; see the prefix law
     * above): accept iff gcc == (vcc + 1) mod 2^28, RESYNC exempt by msgid,
     * no count no obey. These are the numbers a reject quotes and a row
     * carries; the operator heals the window by reading them, never by
     * remembering them. ---------------------------------------------------- */
    uint32 Vcc;              /* last count accepted: the vehicle's memory    */
    uint32 GccPrefixed;      /* stamped frames read, whatever they became    */
    uint32 GccAccepted;      /* stamped frames obeyed                        */
    uint32 GccRejected;      /* stamped frames refused: count was not vcc+1  */
    uint32 GccBare;          /* frames refused for carrying no count         */
    uint32 StationNext;      /* the station's count, MODELLED: one per frame  */
                             /* it writes, from the last number the vehicle   */
                             /* took. A bare frame carries no count, so the   */
                             /* vehicle cannot test one - it can only keep a  */
                             /* book of what an orderly station would send.   */
    uint32 GccStation;       /* bare refusals the model calls in-sequence:    */
                             /* only the number was missing (C2's scoreboard) */
    uint32 GccLost;          /* refusals the model calls out-of-sequence - or */
                             /* stamped frames refused, which no stamper      */
                             /* would ever have saved                         */
    uint32 GccLast;          /* newest count read, refused or not            */
    uint32 GccLastBad;       /* offender of the newest refusal               */
    uint16 GccLastBadMsgId;  /* ... and its message id                       */
    uint16 GccResyncs;       /* rebaselines granted                          */
    uint32 GccMetAtBoot;     /* MET when this boot opened the window         */
    uint32 GccRowSecs;       /* MET-seconds of the last VCC_TLM row          */
    bool   GccStampBeat;     /* the "first stamped frame" event is spent     */
    uint8  BareSeenCount;    /* how many msgids the refusal event named      */
    uint16 BareSeenMsgIds[GS_TCP_BARE_SEEN_MAX];

    GS_TCP_Client_t TlmClients[GS_TCP_MAX_CLIENTS];
    GS_TCP_Client_t CmdClients[GS_TCP_MAX_CLIENTS];
} GS_TCP_AppData_t;

extern GS_TCP_AppData_t GS_TCP_AppData;

/**
 * \brief Application entry point (startup table: GS_TCP_AppMain).
 */
void GS_TCP_AppMain(void);

#endif /* GS_TCP_APP_H */
