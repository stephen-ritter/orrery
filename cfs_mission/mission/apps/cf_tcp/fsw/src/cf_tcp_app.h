/* cf_tcp: the CFDP transport bridge - CF's channel bytes to one ground socket.

   CF 4.0 has no sockets: every CFDP PDU it emits is one SB message on the
   channel's TX MID, and every PDU it must send on arrives as one SB message
   on the channel's RX MID. This app is the other half of that contract: a
   listener the ground CFDP engine dials into, writing each outbound PDU as
   one length-framed segment and turning each inbound segment into one SB
   message. Nothing here speaks CFDP: no acks, no retries, no file
   knowledge - reliability belongs to CF (class 2), and a pipe that
   invents its own reliability would be the second, lying one.

   The framing law is the mission's: delimitation is all CCSDS 727.0-B-5
   (2.2.5) asks of the bearer, and it names no shape, so the mission's is
   a 4-byte big-endian length covering the 4-byte stream id and the PDU,
   that id (value 1), then the raw CFDP PDU. The length math is
   the entire interop risk, so every byte count that disagrees is a counter,
   an EVS line, and a refused frame - never a partial read.
*/
#ifndef CF_TCP_APP_H
#define CF_TCP_APP_H

#include "cfe.h"

/* One ground conversation at a time: a real file pipe has one peer, and a
 * second dialer displacing the first is its own EVS story, not a queue. */
#define CF_TCP_MAX_CLIENTS      1

/* SB receive timeout (ms). The app must service the socket even when the
 * bus is silent: the link's connect/disconnect testimony cannot wait for
 * CF to have something to say. */
#define CF_TCP_SB_TIMEOUT       500

/* Flow control, measured 2026-11-28 on the PUT flights. CF does not read its
 * channel pipe when a PDU arrives: the pipe (CF_CHAN_0 in the bus's own words)
 * is polled, up to rx_max_messages_per_wakeup = 5 PDUs, once per pass of
 * CF_AppMain, and that pass blocks on the command pipe for CF_RCVMSG_TIMEOUT =
 * 100 ms. So CF's ingest is ~50 PDUs/s and its queue is 16 deep (both numbers
 * from apps/cf/fsw/tables/cf_def_config.c, which this mission ships unchanged).
 * A file upload is a wire-speed burst: 84 file-data PDUs for a 40 KB file, all
 * of them inside a few milliseconds. The bus answers a burst deeper than the
 * pipe with "CFE_SB 25: Pipe Overflow, MsgId 0x18b6, pipe CF_CHAN_0, sender
 * CF_TCP" and drops the PDU - and CF, missing segments it has no way to name,
 * sits on a half-written temp file until its 30 s inactivity timer discards the
 * transaction. The app that lost the bytes says nothing; the only witness is an
 * SB event blaming the bearer. So the bearer paces itself to its consumer: this
 * many segments per tick, then a wait as long as CF's own poll period, which is
 * deliberately a little slower than CF drains (4 delivered per 100 ms against
 * 5 drained) so a delayed wakeup is absorbed by the pipe instead of overflowing
 * it, and a quiet one is recovered. The bytes that cannot go yet stay in the
 * kernel's socket buffer, where TCP's window - not a drop - is what tells the
 * ground engine to wait. At 4 per 100 ms a 40 KB file still lands in ~2 s and a
 * 16 KB table image in under a second, which is the only payload this mission
 * uploads.
 * FOUR is a quarter of the pipe on purpose: it takes four consecutive ticks in
 * which CF is given no CPU at all to fill CF's queue from empty, and a bearer
 * that only works when its consumer was scheduled first is not flow control.
 * (Two earlier attempts at this law are worth recording. The first counted the
 * budget inside the parse helper, where it reset on every read and so never
 * reached it at all: 16 Pipe Overflow events, not one pacing line. The second
 * paced to 8 segments per 20 ms - 400 PDUs/s, eight times CF's ingest - and
 * overflowed the pipe anyway, at which point the depth and the drain rate were
 * finally read out of the table instead of guessed at.) */
#define CF_TCP_INJECT_BUDGET    4
#define CF_TCP_SB_BUSY_TIMEOUT  100 /* ms: CF's own CF_RCVMSG_TIMEOUT poll period */

/* The listener's compiled default (fleet law: a unit compiles its ports;
 * the env override exists so the yard can fly N birds on one box). */
#define CF_TCP_DEFAULT_PORT     5060
#define CF_TCP_PORT_ENV         "ORRERY_CF_PORT"

/* Mission framing law: 4-byte length, 4-byte stream id, then the PDU. */
#define CF_TCP_LEN_BYTES        4
#define CF_TCP_ID_BYTES         4
#define CF_TCP_STREAM_ID        1u
#define CF_TCP_PDU_MAX          1024 /* CF_MAX_PDU_SIZE is 512; headroom, not hope */

/* One accepted ground connection and its read fragment ledger. */
typedef struct
{
    int      Fd;
    uint32   RxPdus;         /* well-framed segments handed to the bus        */
    uint32   RxDropCount;    /* malformed or oversized segments refused       */
    uint64   RxPartial;      /* bytes buffered mid-segment (framing witness)  */
    uint32   RxThrottle;     /* ticks that held segments back: pipe pacing    */
    uint32   RxInjected;     /* segments handed to the bus since this tick began */
    bool     RxThrottled;    /* the last tick ran out of pipe budget          */
    uint8    Rx[CF_TCP_LEN_BYTES + CF_TCP_ID_BYTES + CF_TCP_PDU_MAX];
    uint32   RxLen;          /* bytes currently held in Rx                    */
    uint32   RxWant;         /* total bytes the open segment needs            */
    bool     Used;
} CF_TCP_Client_t;

typedef struct
{
    CFE_SB_PipeId_t Pipe;
    int             ListenFd;
    CF_TCP_Client_t Client[CF_TCP_MAX_CLIENTS];

    uint32 TxPdus;           /* CF PDUs written to the socket                 */
    uint32 TxLinkDownDrops;  /* PDUs dropped because nobody was connected     */
    uint32 TxErrCount;       /* socket writes that failed after connect       */
    uint32 ConnectCount;     /* ground peers accepted since boot              */
    uint32 LinkEvents;       /* up/down transitions, for the throttled witness */
} CF_TCP_AppData_t;

extern CF_TCP_AppData_t CF_TCP_AppData;

#endif /* CF_TCP_APP_H */
