/*
 * gs_tcp: generic groundstation TCP gateway (COSMOS <-> software bus).
 *
 * One gateway for ALL of cFS: subscribes to every MsgId in the EDS-generated
 * table (rs_mid_table.h), streams complete CCSDS packets out over TCP as soon
 * as they hit the bus, and injects complete CCSDS command packets received
 * from the ground straight onto the SB. No per-message code lives here; new
 * messages appear in COSMOS by regenerating the table, not by editing this
 * app, replacing the TO_LAB-UDP + separate ingest-app pattern.
 *
 * Uplink and downlink are SEPARATE ports, the way a real bird separates its
 * command receiver from its telemetry beacon: :5050 streams packets out and
 * accepts nothing in, :5051 accepts command frames and never answers. A
 * ground station wired to the wrong port therefore cannot inject (bytes on
 * the beacon port are counted and discarded), which makes the command path a
 * property of the interface, not of client politeness.
 *
 * Framing on the wire is plain CCSDS: the primary header's data-field length
 * octet gives packet extent, so OpenC3 rides a length protocol. Clients may
 * come and go at any time; telemetry with no downlink peer is counted and
 * dropped.
 *
 * ONE message-aware exception lives here: the contact gate reads the VERDICT
 * FIELD of BSK_LINK/ContactState (never any other packet's payload, and the
 * relay stays byte-for-byte opaque) because a gate that could not see the
 * horizon could not enforce it. The mirror in orrery_bus_msg.h is generated
 * against the same EDS XML and pinned by _Static_assert, so the field this
 * app reads cannot silently drift from what the ground defs decode.
 */

#include "gs_tcp_app.h"

#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "cfe.h"
#include "gs_tcp_events.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "cfe_time.h"
#include "orrery_part_msgids.h"

#include <stdio.h>

GS_TCP_AppData_t GS_TCP_AppData;

/* scratch copy of one injected command (never bigger than the SB max) */
static union
{
    CFE_SB_Buffer_t Buf;
    uint8           Bytes[CFE_MISSION_SB_MAX_SB_MSG_SIZE];
} GS_TCP_TxScratch;

/* -------------------------------------------------------------------------- */
/*
 * The contact gate (GROUND-LINK b): the airgap becomes one only if the bus
 * ever says so.
 *
 * The WORLD computes the horizon (groundLocation), MEASURES the link
 * (LinkBudget), and samples the verdict onto the bus as CONTACTSTATE; this
 * app ENFORCES the world's why-dark: below the horizon OR below the margin
 * the link was declared to need, the beacon stops flowing and uplink frames
 * are refused, exactly like a radio out of range - silently, onboard. The
 * floor itself rides no wire: this door decides on the world's derived
 * DarkCode, never on arithmetic it is not allowed to own. The craft's FSW never learns: nothing
 * here touches the SB side, the mission keeps being told the verdict while
 * the ground stops being able to hear or speak.
 *
 * Absence law: a vehicle that references no station never streams a verdict
 * row, the gate never arms, and both sockets stay the always-on wire they
 * have always been - the frozen yard is untouched by configuration absence.
 *
 * Bypass law (bench debugging, NEVER onboard): a plant-side flag file,
 * re-read once per second, overrides the verdict - force-link keeps the
 * packets flowing while the world's rows keep honestly saying LOS, which is
 * exactly the picture debugging wants. Precedence is the most recent, most
 * specific statement: flag file (when a path is configured and readable) >
 * boot env ORRERY_LINK_GATE > enforce. A missing file falls through to the
 * env; garbage in a present file is enforce - forgetting can only ever make
 * the bench MORE honest.
 *
 * This file carries TWO message-aware exceptions, and both are deliberate. The
 * door above decides on the world's verdict without asking the mission; the
 * ground command count below (COMMAND-COUNT) decides, from the bytes themselves,
 * whether a frame identifies itself as the ground's next frame. Neither is the
 * SB side's business: the craft's FSW sees the same injected packets either way,
 * and what changes is whether the bridge obeys a frame and what it says when it
 * does not. A third exception here would want a very good reason.
 */

/* Door law (GROUND-LINK c): the world's why-dark is the one authority.
 * A tie-less reference keeps the tail's zero sentinel - dark reads 0 while
 * visible - so this degenerates EXACTLY into rung (b)'s law: same
 * crossings, same swallow-by-ordering, no new door any old yard walks
 * into. The floor rides no wire and this door cannot even know the
 * threshold; it obeys the verdict, never the arithmetic. An unknown code
 * shuts (only LINK opens): obey the number, translate it on the console.
 *
 * Fail-open before the first row is the ABSENCE law, kept deliberately:
 * a vehicle that references no station ships no rows by design, and a
 * door that shut without a verdict would cut every station-less truth
 * stream (the fleet twins and every digest anchor fly that law). A dead
 * world is a bench question - plant liveness - not a door that guesses. */
static bool GS_TCP_GateOpen(void)
{
    return !GS_TCP_AppData.ContactSeen || GS_TCP_AppData.VerdictDark == 0 ||
           GS_TCP_AppData.Bypass;
}

/* The why-dark word, same dictionary the defs' <States> and the screen
 * read; an unknown code speaks as itself rather than being mistranslated
 * into yesterday's taxonomy. */
static const char *GS_TCP_DarkWord(uint64 Code)
{
    switch (Code) {
        case 0:
            return "LINK";
        case 1:
            return "BELOW HORIZON";
        case 2:
            return "BELOW MARGIN";
        default:
            return "UNKNOWN DARK";
    }
}

/*
 * Read the bypass flag: 1 = force-link, 0 = enforce, and \p Absent is set
 * when there is nothing to say (no path configured, or the file is gone) -
 * the caller then falls back to the boot env. A present-but-unparsable file
 * is NOT absence: it speaks, and it says enforce.
 */
static bool GS_TCP_ReadFlag(bool *Absent)
{
    FILE *File;
    char  Line[96];
    char  Token[32];

    *Absent = true;
    if (GS_TCP_AppData.FlagPath[0] == '\0')
    {
        return false;
    }
    File = fopen(GS_TCP_AppData.FlagPath, "r");
    if (File == NULL)
    {
        return false; /* absent: the env gets its turn */
    }
    *Absent = false;
    Token[0] = '\0';
    if (fgets(Line, sizeof(Line), File) != NULL)
    {
        sscanf(Line, "%31s", Token);
    }
    fclose(File);
    return (strcmp(Token, "force-link") == 0);
}

static void GS_TCP_SetBypass(bool Bypass, uint8 Source, const char *Why)
{
    if (Bypass == GS_TCP_AppData.Bypass)
    {
        /* No edge: silence is the normal reading. The speaker is still
         * recorded - a file that AGREES with the boot env is nonetheless the
         * live law, and the gate-state row should say so - but a file re-read
         * every second must not re-announce a state that has not changed. */
        if (Source != 0)
        {
            GS_TCP_AppData.BypassSource = Source;
        }
        return;
    }
    GS_TCP_AppData.Bypass       = Bypass;
    GS_TCP_AppData.BypassSource = (Source != 0) ? Source : GS_TCP_AppData.BypassSource;
    if (!GS_TCP_GateOpen())
    {
        GS_TCP_AppData.LastBlackout = 0; /* released into dark: the cut re-forms */
    }
    CFE_EVS_SendEvent(GS_TCP_GATE_FLAG_EID, CFE_EVS_EventType_INFORMATION,
                      "LINK GATE bypass %s (%s): %s", Bypass ? "ENGAGED" : "released",
                      GS_TCP_AppData.BypassSource == 2 ? "flag file" : "boot env", Why);
}

/* Re-read the flag file, throttled to ~1 Hz (the flag is a human act; a
 * per-packet stat() over ~30 pkts/s telemetry would buy nothing). */
static void GS_TCP_ServiceGateFlag(void)
{
    time_t Now    = time(NULL);
    bool   Absent = true;
    bool   Force;

    if (Now == GS_TCP_AppData.LastFlagCheck)
    {
        return;
    }
    GS_TCP_AppData.LastFlagCheck = Now;
    Force                        = GS_TCP_ReadFlag(&Absent);
    if (Absent)
    {
        return; /* file says nothing (or nothing is configured): whatever the */
                /* boot env decided at init stands                              */
    }
    GS_TCP_SetBypass(Force, 2, Force ? "comms forced while the horizon may disagree"
                                     : "back to the verdict");
}

/* Defined with the downlink transport below; the contact law here has to be able
 * to silence a beacon that already has rows queued. */
static void GS_TCP_ClearAllTxFifos(void);

/*
 * Read one SB packet's verdict BEFORE deciding whether this packet (or any
 * other) may cross to the ground. Ordering is the law: the row that announces
 * the dark - horizon OR margin - is itself swallowed - a real radio does not deliver the telegram saying
 * "we just fell out of range", the ground learns by going quiet - while the
 * row that announces AOS crosses first, because reacquisition announcing
 * itself is exactly how reacquisition looks.
 */
static void GS_TCP_ServiceGateVerdict(const CFE_SB_Buffer_t *BufPtr, CFE_MSG_Size_t Size)
{
    const BskContactStateTlm_t *Row;
    CFE_SB_MsgId_t              MsgId;
    bool                        WasOpen;
    bool                        NowOpen;

    if (CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId) != CFE_SUCCESS ||
        !CFE_SB_MsgId_Equal(MsgId, CFE_SB_ValueToMsgId(BSK_LINK_CONTACT_STATE_TLM_MID)))
    {
        return;
    }
    if (Size < sizeof(BskContactStateTlm_t))
    {
        return; /* a short row is a contract break, not a verdict */
    }
    Row = (const BskContactStateTlm_t *)BufPtr;

    WasOpen            = GS_TCP_GateOpen();
    GS_TCP_AppData.ContactRows++;
    if (GS_TCP_AppData.ContactSeen && (GS_TCP_AppData.VerdictDark != 0) &&
        (Row->Payload.DarkCode != 0) &&
        (GS_TCP_AppData.VerdictDark != Row->Payload.DarkCode))
    {
        /* Dark-to-dark: the door stays shut either way, but the REASON
         * moved, and the reason is the operator's whole conversation -
         * "the trees" and "the noise floor" are different crews. This is
         * a note, not an edge: no swallow law engages, nothing crosses
         * the wire differently, the counts do not move. */
        CFE_EVS_SendEvent(GS_TCP_DARK_NOTE_EID, CFE_EVS_EventType_INFORMATION,
                          "LINK GATE dark REASON %s -> %s (cnr=%.1f dB, margin=%.1f dB)",
                          GS_TCP_DarkWord(GS_TCP_AppData.VerdictDark),
                          GS_TCP_DarkWord(Row->Payload.DarkCode), Row->Payload.CnrDb,
                          Row->Payload.MarginDb);
    }
    GS_TCP_AppData.VerdictVisible = (Row->Payload.Visible != 0);
    GS_TCP_AppData.VerdictDark    = Row->Payload.DarkCode;
    if (!GS_TCP_AppData.ContactSeen)
    {
        GS_TCP_AppData.ContactSeen = true;
        CFE_EVS_SendEvent(GS_TCP_GATE_OPEN_EID, CFE_EVS_EventType_INFORMATION,
                          "LINK GATE armed: the bus now speaks of the horizon");
    }
    NowOpen = GS_TCP_GateOpen();
    if (WasOpen && !NowOpen)
    {
        GS_TCP_AppData.BlackoutCount++;
        GS_TCP_AppData.LastBlackout = 0; /* new blackout: re-arm the loud refusal */
        GS_TCP_ClearAllTxFifos();        /* dark means dark, including what is queued */
        CFE_EVS_SendEvent(GS_TCP_GATE_CUT_EID, CFE_EVS_EventType_INFORMATION,
                          "LINK GATE OUT OF CONTACT (%s): beacon silenced, uplink refused "
                          "(cnr=%.1f dB, margin=%.1f dB, el=%.2f deg, range=%.0f km, "
                          "row=%lu)",
                          GS_TCP_DarkWord(Row->Payload.DarkCode), Row->Payload.CnrDb,
                          Row->Payload.MarginDb, Row->Payload.BestElevationDeg,
                          Row->Payload.SlantRangeKm,
                          (unsigned long)GS_TCP_AppData.ContactRows);
    }
    else if (!WasOpen && NowOpen)
    {
        CFE_EVS_SendEvent(GS_TCP_GATE_OPEN_EID, CFE_EVS_EventType_INFORMATION,
                          "LINK GATE IN CONTACT: beacon and uplink restored (cnr=%.1f dB, "
                          "el=%.2f deg, blackouts=%lu)",
                          Row->Payload.CnrDb, Row->Payload.BestElevationDeg,
                          (unsigned long)GS_TCP_AppData.BlackoutCount);
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Queue one telemetry row for one beacon client. Whole row or nothing.
 */
static void GS_TCP_TxEnqueue(GS_TCP_Client_t *Client, const uint8 *Packet, size_t Len)
{
    uint16 Next = (uint16)((Client->TxTail + 1) % GS_TCP_TX_SLOTS);
    uint16 Depth;

    if (Len == 0 || Len > sizeof(((GS_TCP_TxSlot_t *)0)->Data))
    {
        return; /* the caller bounds by the same macro; belt and braces */
    }
    if (Next == Client->TxHead)
    {
        /* Backlog full: this reader has been behind for GS_TCP_TX_SLOTS rows,
         * which is a dead peer rather than a stall, and the honest response is
         * to shed load and say so once - not to grow without bound. Still a
         * WHOLE row dropped: the stream stays framed either way. */
        Client->TxQueueDrops++;
        if (Client->TxQueueDrops == 1)
        {
            CFE_EVS_SendEvent(GS_TCP_TX_STALL_ERR_EID, CFE_EVS_EventType_ERROR,
                              "downlink backlog full at %u rows (peak %u): shedding whole "
                              "rows, reader is behind",
                              (unsigned int)GS_TCP_TX_SLOTS, (unsigned int)Client->TxQueueHigh);
        }
        return;
    }
    memcpy(Client->TxQ[Client->TxTail].Data, Packet, Len);
    Client->TxQ[Client->TxTail].Len  = (uint16)Len;
    Client->TxQ[Client->TxTail].Sent = 0;
    Client->TxTail                   = Next;

    Depth = (uint16)((Client->TxTail + GS_TCP_TX_SLOTS - Client->TxHead) % GS_TCP_TX_SLOTS);
    if (Depth > Client->TxQueueHigh)
    {
        Client->TxQueueHigh = Depth;
    }
}

/**
 * Hand this client's backlog to the socket, as far as it will take.
 *
 * One row at a time, and a row leaves the ring only when its LAST byte has been
 * written. A partial write is normal on a nonblocking socket and is simply
 * resumed at its offset on the next pass; abandoning it is what put truncated
 * frames on the wire before, see GS_TCP_TX_SLOTS.
 */
static void GS_TCP_TxDrain(GS_TCP_Client_t *Client)
{
    while (Client->TxHead != Client->TxTail)
    {
        GS_TCP_TxSlot_t *Slot   = &Client->TxQ[Client->TxHead];
        size_t           Remain = (size_t)(Slot->Len - Slot->Sent);
        ssize_t          Sent   = send(Client->Fd, Slot->Data + Slot->Sent, Remain, MSG_NOSIGNAL);

        if (Sent > 0)
        {
            Slot->Sent += (uint16)Sent;
            if ((size_t)Slot->Sent >= Slot->Len)
            {
                Client->TxPackets++;
                Slot->Len  = 0;
                Slot->Sent = 0;
                Client->TxHead = (uint16)((Client->TxHead + 1) % GS_TCP_TX_SLOTS);
            }
            continue; /* keep pumping while the socket accepts */
        }
        if (Sent < 0 && errno == EINTR)
        {
            continue;
        }
        if (Sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
        {
            return; /* peer busy: the next service pass resumes mid-row */
        }
        /* Hard error: the peer is gone. ServiceTcp reaps the socket; a backlog
         * for a dead fd is only memory meanwhile. */
        Client->TxHead = 0;
        Client->TxTail = 0;
        return;
    }
}

/** Abandon everything queued for one client (peer closed). */
static void GS_TCP_TxClear(GS_TCP_Client_t *Client)
{
    Client->TxHead = 0;
    Client->TxTail = 0;
}

/**
 * Abandon every downlink backlog. Used when the contact gate closes: rows
 * buffered before loss-of-signal must not reach the ground after the beacon has
 * gone dark, or "out of contact the beacon is silent" becomes a statement about
 * the average rather than about any given packet.
 */
static void GS_TCP_ClearAllTxFifos(void)
{
    size_t Slot;

    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        GS_TCP_TxClear(&GS_TCP_AppData.TlmClients[Slot]);
    }
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_Broadcast(const uint8 *Packet, size_t Len)
{
    bool   HadPeer = false;
    size_t Slot;

    /* Downlink pool only, by construction: an uplink socket never sees a
     * byte of telemetry. */
    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        GS_TCP_Client_t *Client = &GS_TCP_AppData.TlmClients[Slot];
        if (Client->Fd >= 0)
        {
            HadPeer = true;
            GS_TCP_TxEnqueue(Client, Packet, Len);
            GS_TCP_TxDrain(Client); /* the common case still leaves immediately */
        }
    }

    if (!HadPeer)
    {
        GS_TCP_AppData.DropNoClientCount++;
        if (GS_TCP_AppData.DropNoClientCount == 1)
        {
            CFE_EVS_SendEvent(GS_TCP_NO_CLIENT_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "telemetry pending but no downlink client connected");
        }
    }
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_InjectCommand(GS_TCP_Client_t *Client, const uint8 *Packet, size_t Len)
{
    CFE_Status_t Status;

    memcpy(GS_TCP_TxScratch.Bytes, Packet, Len);
    Status = CFE_SB_TransmitMsg(&GS_TCP_TxScratch.Buf.Msg, true);
    if (Status == CFE_SUCCESS)
    {
        Client->RxPackets++;
        GS_TCP_AppData.RxTotalCount++;
    }
    else
    {
        Client->RxBadCount++;
        GS_TCP_AppData.RxBadTotal++;
        CFE_EVS_SendEvent(GS_TCP_CMD_INJECT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "command inject failed, status=%08X msgid=%04X len=%u",
                          (unsigned int)Status,
                          (unsigned int)((Packet[0] << 8) | Packet[1]), (unsigned int)Len);
    }
}

/* CCSDS length field: octets in the packet AFTER the primary header. */
static size_t GS_TCP_PacketLength(const uint8 *Header)
{
    return (((size_t)Header[4] << 8) | (size_t)Header[5]) + GS_TCP_PRIMARY_HDR + 1;
}

/* -------------------------------------------------------------------------- */

/**
 * Drop one client and free its slot.
 *
 * \p Role labels the pool in the EVS text so an operator can tell which half
 * of the ground link went away.
 */
static void GS_TCP_CloseClient(GS_TCP_Client_t *Client, const char *Role, const char *Why,
                               uint32 *PoolCount)
{
    CFE_EVS_SendEvent(GS_TCP_CLIENT_DISCONNECT, CFE_EVS_EventType_INFORMATION,
                      "%s client closed (%s, rx=%lu)", Role, Why, (unsigned long)Client->RxPackets);
    close(Client->Fd);
    Client->Fd      = -1;
    Client->Backlog = 0;
    GS_TCP_TxClear(Client);
    (*PoolCount)--;
}

/* -------------------------------------------------------------------------- */

/**
 * Service one DOWNLINK client's receive side - which is to say: refuse it.
 *
 * Bytes written to the beacon port cannot be commands by policy, so they are
 * counted and discarded (the connection stays up: the peer is almost
 * certainly still listening for telemetry, and dropping it would blind COSMOS
 * over a typo in an interface file).
 */
static void GS_TCP_ServiceDownlinkRx(GS_TCP_Client_t *Client)
{
    uint8   Chunk[GS_TCP_RX_CHUNK];
    ssize_t Got = recv(Client->Fd, Chunk, sizeof(Chunk), 0);

    if (Got > 0)
    {
        GS_TCP_AppData.StrayDownlinkRxBytes += (uint32)Got;
        if (GS_TCP_AppData.StrayDownlinkRxBytes == (uint32)Got)
        {
            CFE_EVS_SendEvent(GS_TCP_STRAY_RX_ERR_EID, CFE_EVS_EventType_ERROR,
                              "command bytes on the beacon port :%u are ignored; uplink is :%u",
                              (unsigned int)GS_TCP_AppData.TlmPort, (unsigned int)GS_TCP_AppData.CmdPort);
        }
        return;
    }
    if (Got == 0)
    {
        GS_TCP_CloseClient(Client, "downlink", "peer closed", &GS_TCP_AppData.TlmClientCount);
    }
    else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
    {
        GS_TCP_CloseClient(Client, "downlink", strerror(errno), &GS_TCP_AppData.TlmClientCount);
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Has the no-count refusal event already named this message id this boot?
 * The ring is small on purpose: "who is still writing bare" is a short list,
 * and an ERROR is not a heartbeat. Repeats count forever in GccBare and in
 * GS_TCP_VCC_TLM - the tally keeps the truth even when the console stays quiet.
 */
static bool GS_TCP_BareNamed(uint16 MsgId)
{
    uint8 I;
    for (I = 0; I < GS_TCP_AppData.BareSeenCount; I++)
    {
        if (GS_TCP_AppData.BareSeenMsgIds[I] == MsgId)
        {
            return true;
        }
    }
    if (GS_TCP_AppData.BareSeenCount < GS_TCP_BARE_SEEN_MAX)
    {
        GS_TCP_AppData.BareSeenMsgIds[GS_TCP_AppData.BareSeenCount++] = MsgId;
    }
    return false;
}

/* -------------------------------------------------------------------------- */

/**
 * Emit one GS_TCP_VCC_TLM row: the bridge's first telemetry, and the operator's
 * only window into the count. Emitted at boot, on every resync, on SEND_VCC,
 * and every GS_TCP_VCC_ROW_SECS - the periodic row is what makes "read VCC
 * before resyncing" possible without asking, and the boot marker is what makes
 * a stale ground counter read as A BOOT instead of an eternal mystery mismatch.
 * The row rides its own EDS entry into rs_mid_table and the beacon, so no
 * hand-written forwarding line exists to forget.
 */
static void GS_TCP_EmitVccTlm(void)
{
    GsTcpVccTlm_t Row;

    memset(&Row, 0, sizeof(Row));
    CFE_MSG_Init(CFE_MSG_PTR(Row.TelemetryHeader),
                 CFE_SB_ValueToMsgId(GS_TCP_VCC_TLM_MID), sizeof(Row));
    Row.Payload.Vcc            = GS_TCP_AppData.Vcc;
    Row.Payload.Accepted       = GS_TCP_AppData.GccAccepted;
    Row.Payload.RejectedTagged = GS_TCP_AppData.GccRejected;
    Row.Payload.RejectedBare   = GS_TCP_AppData.GccBare;
    Row.Payload.StationNext    = GS_TCP_AppData.StationNext;
    Row.Payload.GccStation     = GS_TCP_AppData.GccStation;
    Row.Payload.GccLost        = GS_TCP_AppData.GccLost;
    Row.Payload.LastBadGcc     = GS_TCP_AppData.GccLastBad;
    Row.Payload.LastBadMsgId   = GS_TCP_AppData.GccLastBadMsgId;
    Row.Payload.Resyncs        = GS_TCP_AppData.GccResyncs;
    Row.Payload.MetSecsAtBoot  = GS_TCP_AppData.GccMetAtBoot;
    Row.Payload.Enforcement    = 1; /* strict; a declaration, not a knob */

    GS_TCP_AppData.GccRowSecs = CFE_TIME_GetMETseconds();
    CFE_SB_TransmitMsg(CFE_MSG_PTR(Row.TelemetryHeader), true);
}

/* -------------------------------------------------------------------------- */

/**
 * Dispatch the bridge's own commands. First command channel gs_tcp ever had:
 * a wire that enforces a law has to be able to be TOLD things (resync) and to
 * ANSWER (SEND_VCC). The baseline itself was already applied at the peel site
 * - resync cannot wait on a pipe read, or the next frame would race the
 * healing - so what dispatch adds is the audible receipt: the row.
 */
static void GS_TCP_ServiceCommands(void)
{
    CFE_SB_Buffer_t       *BufPtr;
    CFE_SB_MsgId_t         Id;
    CFE_SB_MsgId_Atom_t    IdValue;
    CFE_MSG_FcnCode_t      FcnCode = 0;

    while (CFE_SB_ReceiveBuffer(&BufPtr, GS_TCP_AppData.CmdPipe, CFE_SB_POLL) == CFE_SUCCESS)
    {
        CFE_MSG_GetMsgId(&BufPtr->Msg, &Id);
        IdValue = CFE_SB_MsgIdToValue(Id);
        switch (IdValue)
        {
            case GS_TCP_RESYNC_MID:
                /* the baseline itself was applied at the peel site; this is
                 * the audible receipt of it */
                GS_TCP_EmitVccTlm();
                break;

            case GS_TCP_CMD_MID:
                CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
                if (FcnCode == 1) /* SEND_VCC: the answer cannot predate the ask */
                {
                    GS_TCP_EmitVccTlm();
                }
                else
                {
                    CFE_EVS_SendEvent(GS_TCP_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "GS_TCP No-op: vcc=%lu accepted=%lu rejected=%lu bare=%lu"
                                      " resyncs=%lu",
                                      (unsigned long)GS_TCP_AppData.Vcc,
                                      (unsigned long)GS_TCP_AppData.GccAccepted,
                                      (unsigned long)GS_TCP_AppData.GccRejected,
                                      (unsigned long)GS_TCP_AppData.GccBare,
                                      (unsigned long)GS_TCP_AppData.GccResyncs);
                }
                break;

            default:
                /* Nothing else is subscribed on this pipe; a wrong MsgId here
                 * is a routing defect, not an event storm (the fcs idiom). */
                break;
        }
    }
}

/* -------------------------------------------------------------------------- */

/*
 * Service one UPLINK client: accumulate frames, inject every whole one.
 */
static void GS_TCP_ServiceUplinkRx(GS_TCP_Client_t *Client)
{
    uint8   Chunk[GS_TCP_RX_CHUNK];
    ssize_t Got;
    size_t  Need;
    size_t  Total;

    Got = recv(Client->Fd, Chunk, sizeof(Chunk), 0);
    if (Got > 0)
    {
        if ((size_t)Got + (size_t)Client->Backlog > sizeof(Client->Partial))
        {
            Client->RxBadCount++; /* garbage length or peer flood: reset */
            Client->Backlog = 0;
            return;
        }
        memcpy(&Client->Partial[Client->Backlog], Chunk, (size_t)Got);
        Client->Backlog += (size_t)Got;
    }
    else if (Got == 0)
    {
        GS_TCP_CloseClient(Client, "uplink", "peer closed", &GS_TCP_AppData.CmdClientCount);
        return;
    }
    else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
    {
        GS_TCP_CloseClient(Client, "uplink", strerror(errno), &GS_TCP_AppData.CmdClientCount);
        return;
    }

    /* peel every complete packet off the accumulation buffer */
    while ((size_t)Client->Backlog >= GS_TCP_PRIMARY_HDR)
    {
        bool   Stamped  = false; /* did this frame arrive numbered? */
        bool   Obey     = true;  /* may it reach the Software Bus?  */
        uint32 Gcc      = 0;
        uint32 Expected;         /* what an orderly station would be on */
        uint16 LawMsgId;

        /*
         * Ground command count (COMMAND-COUNT). The tag is the
         * leading nibble of the first byte, so ONE comparison says whether a
         * count is present - and it cannot be a false positive from a real
         * frame, whose first byte is a 14-bit message id and so never exceeds
         * 0x3F. Strip the four bytes BEFORE the boundary is computed: length
         * belongs to the CCSDS frame, and the count rides outside the counted
         * region, so no length anywhere in the system changes.
         */
        if (((Client->Partial[0] & GS_TCP_GCC_TAG_MASK) == GS_TCP_GCC_TAG) &&
            ((size_t)Client->Backlog >= GS_TCP_GCC_PREFIX_BYTES))
        {
            GS_TCP_AppData.GccLast = ((uint32)(Client->Partial[0] & 0x0Fu) << 24) |
                                      ((uint32)Client->Partial[1] << 16) |
                                      ((uint32)Client->Partial[2] << 8) | (uint32)Client->Partial[3];
            GS_TCP_AppData.GccPrefixed++;
            Stamped = true;
            Gcc     = GS_TCP_AppData.GccLast;
            memmove(Client->Partial, &Client->Partial[GS_TCP_GCC_PREFIX_BYTES],
                    (size_t)Client->Backlog - GS_TCP_GCC_PREFIX_BYTES);
            Client->Backlog -= GS_TCP_GCC_PREFIX_BYTES;
            if (!GS_TCP_AppData.GccStampBeat)
            {
                /* First stamped frame of the boot: the byte law crossing the airgap.
                 * The value is quoted so the ground can compare what it stamped with
                 * what the vehicle read - endianness has no other witness. READ, not
                 * accepted: whether this frame obeys is decided below, and under the
                 * law a first frame can absolutely be refused. */
                GS_TCP_AppData.GccStampBeat = true;
                CFE_EVS_SendEvent(GS_TCP_GCC_STAMP_EID, CFE_EVS_EventType_INFORMATION,
                                  "ground command count: first stamped uplink frame read "
                                  "(gcc=%lu, stamped so far=%lu)",
                                  (unsigned long)GS_TCP_AppData.GccLast,
                                  (unsigned long)GS_TCP_AppData.GccPrefixed);
            }
            if ((size_t)Client->Backlog < GS_TCP_PRIMARY_HDR)
            {
                return; /* the count landed a moment before its frame */
            }
        }

        Total = GS_TCP_PacketLength(Client->Partial);
        if (Total > sizeof(Client->Partial))
        {
            Client->RxBadCount++;
            Client->Backlog = 0; /* cannot be a real packet: discard */
            return;
        }
        if ((size_t)Client->Backlog < Total)
        {
            return; /* wait for the rest */
        }
        LawMsgId = (uint16)(((uint16)Client->Partial[0] << 8 | Client->Partial[1]) &
                            GS_TCP_GCC_MSGID_MASK);

        if (!GS_TCP_GateOpen())
        {
            /* Out of contact, commands do not arrive - and nothing says why:
             * a real radio refuses no explanations, it just stops answering.
             * The frame is consumed (the bytes did reach the ground station);
             * the peer's own timeout is the news. The first refusal of each
             * blackout is said LOUD on the console, where the yard reads it.
             *
             * The door outranks the count law ON PURPOSE, and RESYNC included:
             * a swallowed frame advances nothing and refuses nothing, because
             * you cannot re-baseline a link you cannot reach. The ground-side
             * sequence - wait for AOS, read VCC, resync, resend - starts here,
             * with the silence. */
            GS_TCP_AppData.UplinkRefused++;
            if (GS_TCP_AppData.LastBlackout == 0)
            {
                GS_TCP_AppData.LastBlackout = time(NULL);
                CFE_EVS_SendEvent(GS_TCP_UPLINK_REFUSED_EID, CFE_EVS_EventType_INFORMATION,
                                  "LINK GATE refused an uplink frame (msgid=%04X): out of "
                                  "contact, %s (refused=%lu)",
                                  (unsigned int)((Client->Partial[0] << 8) | Client->Partial[1]),
                                  GS_TCP_DarkWord(GS_TCP_AppData.VerdictDark),
                                  (unsigned long)GS_TCP_AppData.UplinkRefused);
            }
        }
        else if (!Stamped)
        {
            /* No count, no obey (owner ruling 2026-12-07). Until C2 stamps the
             * station, the frames this catches are the station's - the refusal
             * is not an oversight of C1, it IS C1, and the bare tally is C2's
             * scoreboard. Counted every frame; the ERROR names each msgid once
             * per boot, because a CF burst is a storm and an event queue is not
             * a log file. */
            GS_TCP_AppData.GccBare++;
            /* What this refusal COST, while the station writes bare. A bare
             * frame carries no number, so the vehicle cannot test one; it can
             * model the writer instead. An orderly station - one command, one
             * count, no retransmission - sends one number per frame it writes,
             * so its next count is the last one the vehicle took plus however
             * many of its frames the door has refused since. On that model this
             * frame IS in sequence: the refusal is about the missing number and
             * nothing else, which is C2's scoreboard and the answer to "did
             * enforcement eat a command?". If the shadow disagrees, the model
             * is broken - the station restarted under this boot, or skipped
             * numbers - and the frame goes to the cost column. A model is not a
             * proof: this ledger says what enforcement COST *under the orderly-
             * station assumption*, and the assumption belongs to the row, not
             * to the operator's memory.
             * (The door outranks this branch already: an out-of-contact frame
             * never reaches it, so a swallow is never counted as a cost.) */
            Expected = (GS_TCP_AppData.Vcc + GS_TCP_AppData.GccStation + 1u) &
                       GS_TCP_GCC_MAX;
            if (GS_TCP_AppData.StationNext != Expected)
            {
                /* behind: the station restarted under this boot and frames this
                 * boot never saw are gone; ahead: it skipped numbers. Either
                 * way this frame was not the next legal one, number or no
                 * number, so it goes to the cost column. */
                GS_TCP_AppData.GccLost++;
            }
            else
            {
                GS_TCP_AppData.GccStation++;
            }
            if (!GS_TCP_BareNamed(LawMsgId))
            {
                CFE_EVS_SendEvent(GS_TCP_GCC_BARE_INF_EID, CFE_EVS_EventType_ERROR,
                                  "uplink frame carried no ground command count (msgid=%04X):"
                                  " refused, no count no obey (bare=%lu stamped=%lu)",
                                  (unsigned int)LawMsgId,
                                  (unsigned long)GS_TCP_AppData.GccBare,
                                  (unsigned long)GS_TCP_AppData.GccPrefixed);
            }
            Obey = false;
        }
        else if (LawMsgId == (GS_TCP_RESYNC_MID & GS_TCP_GCC_MSGID_MASK))
        {
            /* The exempt command, exempt BY MSGID at the peel site: it re-baselines
             * the window FROM ITS OWN TAG (the packet is payloadless by law, so the
             * tag cannot be contradicted), and still rides on to the bridge's own
             * pipe, whose dispatch emits the row that proves the new window. Loud
             * by design: the most guarded command on the bus is the one that
             * silences every guard. */
            uint32 Old = GS_TCP_AppData.Vcc;
            GS_TCP_AppData.Vcc = Gcc;
            GS_TCP_AppData.GccResyncs++;
            /* The station's shadow is anchored by the announcement, not by the
             * last accepted frame: a station restarts its counter when its
             * session restarts and says so with RESYNC, so the count after the
             * announcement is this one plus one - whatever was refused before
             * it belongs to a window that no longer exists. Without this line
             * the model reads an honest resync as three losses, which the
             * first enforcement flight promptly did. */
            GS_TCP_AppData.StationNext = (Gcc + 1u) & GS_TCP_GCC_MAX;
            CFE_EVS_SendEvent(GS_TCP_GCC_RESYNC_ERR_EID, CFE_EVS_EventType_ERROR,
                              "ground command count re-baselined: vcc=%lu -> %lu (resync=%lu),"
                              " next frame must carry %lu",
                              (unsigned long)Old, (unsigned long)Gcc,
                              (unsigned long)GS_TCP_AppData.GccResyncs,
                              (unsigned long)((Gcc + 1u) & GS_TCP_GCC_MAX));
        }
        else if (Gcc != ((GS_TCP_AppData.Vcc + 1u) & GS_TCP_GCC_MAX))
        {
            /* The rung's whole purpose in five lines: a duplicate would fire a
             * second time, a gap would slip past a command nobody received, and
             * for a burn either one is not a nuisance but the accident. ERROR
             * EVERY refusal - the design says a reject is loud because the craft
             * is refusing to obey, and the two quoted numbers are what the
             * operator reads before healing the window. */
            GS_TCP_AppData.GccRejected++;
            /* numbered but out of window: a stamper would not have saved this
             * one, so the cost book calls it lost whatever the writer is */
            GS_TCP_AppData.GccLost++;
            GS_TCP_AppData.GccLastBad    = Gcc;
            GS_TCP_AppData.GccLastBadMsgId = LawMsgId;
            CFE_EVS_SendEvent(GS_TCP_GCC_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                              "CMD REJECTED gcc=%lu vcc=%lu (msgid=%04X): expected %lu (rejected=%lu)",
                              (unsigned long)Gcc, (unsigned long)GS_TCP_AppData.Vcc,
                              (unsigned int)LawMsgId,
                              (unsigned long)((GS_TCP_AppData.Vcc + 1u) & GS_TCP_GCC_MAX),
                              (unsigned long)GS_TCP_AppData.GccRejected);
            Obey = false;
        }
        else
        {
            GS_TCP_AppData.Vcc = Gcc;
            GS_TCP_AppData.GccAccepted++;
        }

        /* The shadow advances once per frame the door READ, tagged or bare,
         * accepted or refused: a station consumes a count whenever it WRITES,
         * and a refused command still cost it a number. Anchored at RESYNC.
         * One line, one place - the recurrence is the model, so it must not be
         * spelled out per branch (the first two flights each missed a branch). */
        GS_TCP_AppData.StationNext = (GS_TCP_AppData.StationNext + 1u) & GS_TCP_GCC_MAX;

        if (Obey)
        {
            GS_TCP_InjectCommand(Client, Client->Partial, Total);
        }
        Need = (size_t)Client->Backlog - Total;
        if (Need > 0)
        {
            memmove(Client->Partial, &Client->Partial[Total], Need);
        }
        Client->Backlog = (int)Need;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Drain one listener's accept backlog into a client pool.
 */
static void GS_TCP_AcquireClients(int ListenFd, GS_TCP_Client_t *Pool, const char *Role,
                                  uint32 *PoolCount)
{
    int ClientFd;

    /* accept is nonblocking: loop drains the backlog */
    while ((ClientFd = accept(ListenFd, NULL, NULL)) >= 0)
    {
        size_t Slot;
        int    Flags = fcntl(ClientFd, F_GETFL, 0);
        int    One   = 1;

        if (Flags >= 0)
        {
            fcntl(ClientFd, F_SETFL, Flags | O_NONBLOCK);
        }
        setsockopt(ClientFd, IPPROTO_TCP, TCP_NODELAY, &One, sizeof(One));

        for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
        {
            if (Pool[Slot].Fd < 0)
            {
                Pool[Slot].Fd      = ClientFd;
                Pool[Slot].Backlog = 0;
                (*PoolCount)++;
                GS_TCP_AppData.ConnectCount++;
                CFE_EVS_SendEvent(GS_TCP_CLIENT_CONNECT_INF, CFE_EVS_EventType_INFORMATION,
                                  "%s client connected on slot %u (total %lu)", Role,
                                  (unsigned int)Slot, (unsigned long)GS_TCP_AppData.ConnectCount);
                break;
            }
        }
        if (Slot == GS_TCP_MAX_CLIENTS)
        {
            close(ClientFd); /* full house */
        }
    }
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_ServiceTcp(void)
{
    size_t Slot;

    GS_TCP_ServiceGateFlag(); /* the bypass is a human act; ~1 Hz is plenty */

    GS_TCP_AcquireClients(GS_TCP_AppData.TlmListenFd, GS_TCP_AppData.TlmClients, "downlink",
                          &GS_TCP_AppData.TlmClientCount);
    GS_TCP_AcquireClients(GS_TCP_AppData.CmdListenFd, GS_TCP_AppData.CmdClients, "uplink",
                          &GS_TCP_AppData.CmdClientCount);

    /* Drain the beacons whether or not a new row arrived this pass: a peer that
     * was busy at the last row still owes everything queued before it. The loop
     * wakes at least 4x/s on the SB timeout, so a descheduled reader catches up
     * within a quarter second. */
    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        if (GS_TCP_AppData.TlmClients[Slot].Fd >= 0)
        {
            GS_TCP_TxDrain(&GS_TCP_AppData.TlmClients[Slot]);
        }
    }

    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        if (GS_TCP_AppData.TlmClients[Slot].Fd >= 0)
        {
            GS_TCP_ServiceDownlinkRx(&GS_TCP_AppData.TlmClients[Slot]);
        }
        if (GS_TCP_AppData.CmdClients[Slot].Fd >= 0)
        {
            GS_TCP_ServiceUplinkRx(&GS_TCP_AppData.CmdClients[Slot]);
        }
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Bind one of the two listeners. Returns the fd, or -1 after an EVS error.
 */
/* Fleet addressing: a real unit compiles its ports in and never has an
 * environment; the host override exists so N mission containers can fly on
 * one box. Compiled default unless the env names a sane port - a garbage
 * env must degrade to the default, never to a silent wrong port. */
static uint16 GS_TCP_ResolvePort(const char *EnvName, uint16 CompiledDefault)
{
    const char *Env   = getenv(EnvName);
    long        Value;

    if (Env == NULL || Env[0] == '\0')
    {
        return CompiledDefault;
    }
    Value = strtol(Env, NULL, 10);
    if (Value <= 0 || Value > 65535)
    {
        return CompiledDefault;
    }
    return (uint16)Value;
}

static int GS_TCP_BindListener(uint16 Port)
{
    int                Fd;
    int                One = 1;
    int                Flags;
    struct sockaddr_in Addr;

    Fd = socket(AF_INET, SOCK_STREAM, 0);
    if (Fd < 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "socket failed: %s",
                          strerror(errno));
        return -1;
    }
    setsockopt(Fd, SOL_SOCKET, SO_REUSEADDR, &One, sizeof(One));

    memset(&Addr, 0, sizeof(Addr));
    Addr.sin_family      = AF_INET;
    Addr.sin_addr.s_addr = htonl(INADDR_ANY);
    Addr.sin_port        = htons(Port);
    if (bind(Fd, (struct sockaddr *)&Addr, sizeof(Addr)) != 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "bind :%u failed: %s",
                          (unsigned int)Port, strerror(errno));
        close(Fd);
        return -1;
    }
    if (listen(Fd, GS_TCP_MAX_CLIENTS) != 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "listen :%u failed: %s",
                          (unsigned int)Port, strerror(errno));
        close(Fd);
        return -1;
    }
    Flags = fcntl(Fd, F_GETFL, 0);
    if (Flags >= 0)
    {
        fcntl(Fd, F_SETFL, Flags | O_NONBLOCK);
    }
    return Fd;
}

/* -------------------------------------------------------------------------- */

static int32 GS_TCP_AppInit(void)
{
    CFE_Status_t Status;
    size_t       i;
    uint32       Subscribed = 0;
    CFE_SB_PipeId_t Sink;

    memset(&GS_TCP_AppData, 0, sizeof(GS_TCP_AppData));
    GS_TCP_AppData.TlmListenFd = -1;
    GS_TCP_AppData.CmdListenFd = -1;
    for (i = 0; i < GS_TCP_MAX_CLIENTS; i++)
    {
        GS_TCP_AppData.TlmClients[i].Fd = -1;
        GS_TCP_AppData.CmdClients[i].Fd = -1;
    }

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.TlmPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.TlmPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    /* Events get their own queue (see GS_TCP_EVT_LONG_MID): one 50-slot pipe
     * cannot be deepened, so a burst of event messages and a burst of telemetry
     * used to compete for the same slots, and the core drops from whichever one
     * arrived into a full queue. Two queues double the room and, far more
     * usefully, name the culprit: a drop now says which pipe overflowed. */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.EvtPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.EvtPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "event pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    /* Third queue: bsk_link's own per-step rows (torque, power, sensor). After the
     * split by class, every residual drop of 2026-12-06 named one of exactly two
     * MsgIds - BSK_LINK_TORQUE_COMMAND_TLM (0x08C9) and BSK_LINK_POWER_STATE_TLM
     * (0x08DC) - so the overflow was never the bus as a whole: it was one queue
     * shared between a per-step producer and everything else. Class routing means a
     * per-step pulse can only spend its own slots. The class is taken from the
     * generated table's own name prefix, so it follows the table instead of drifting
     * from it. */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.HotPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.HotPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "hot pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    for (i = 0; i < ORRERY_MID_COUNT; i++)
    {
        /* SubscribeEx, not Subscribe: the plain form takes the core's per-MsgId
         * limit of 4, and EVS bursts arrive six at a time on one MsgId - see
         * GS_TCP_MSG_LIMIT_PER_ID for the failures that bought this number. */
        if (ORRERY_MID_TABLE[i].MsgId == GS_TCP_EVT_LONG_MID ||
            ORRERY_MID_TABLE[i].MsgId == GS_TCP_EVT_SHORT_MID)
        {
            Sink = GS_TCP_AppData.EvtPipe;
        }
        else if (strncmp(ORRERY_MID_TABLE[i].Name, "BSK_LINK_", 9) == 0)
        {
            Sink = GS_TCP_AppData.HotPipe;
        }
        else
        {
            Sink = GS_TCP_AppData.TlmPipe;
        }
        Status = CFE_SB_SubscribeEx(CFE_SB_ValueToMsgId(ORRERY_MID_TABLE[i].MsgId), Sink,
                                    CFE_SB_DEFAULT_QOS, GS_TCP_MSG_LIMIT_PER_ID);
        if (Status == CFE_SUCCESS)
        {
            Subscribed++;
        }
        else
        {
            CFE_EVS_SendEvent(GS_TCP_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "subscribe 0x%04X (%s) failed, status=%08X",
                              (unsigned int)ORRERY_MID_TABLE[i].MsgId,
                              ORRERY_MID_TABLE[i].Name, (unsigned int)Status);
        }
    }

    /* COMMAND-COUNT: the bridge's own commands ride their own pipe. The two
     * subscriptions are hand-written because the generated table carries
     * TELEMETRY only (commands are not forwarded to the beacon - there is
     * nowhere to forward a frame the ground just wrote). */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.CmdPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.CmdPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "command pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }
    for (i = 0; i < 2; i++)
    {
        CFE_SB_MsgId_t CmdId = CFE_SB_ValueToMsgId(i == 0 ? GS_TCP_CMD_MID : GS_TCP_RESYNC_MID);
        Status = CFE_SB_SubscribeEx(CmdId, GS_TCP_AppData.CmdPipe, CFE_SB_DEFAULT_QOS,
                                    GS_TCP_MSG_LIMIT_PER_ID);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(GS_TCP_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "command subscribe 0x%04X failed, status=%08X",
                              (unsigned int)(i == 0 ? GS_TCP_CMD_MID : GS_TCP_RESYNC_MID),
                              (unsigned int)Status);
        }
    }

    /* The window opens empty and the boot marker rides every row: a ground
     * that disagrees with vcc reads the MET and learns it is arguing with a
     * BOOT, not with a lost frame. */
    GS_TCP_AppData.GccMetAtBoot = CFE_TIME_GetMETseconds();
    GS_TCP_EmitVccTlm();

    GS_TCP_AppData.TlmPort = GS_TCP_ResolvePort("ORRERY_TLM_PORT", GS_TCP_TLM_PORT);
    GS_TCP_AppData.CmdPort = GS_TCP_ResolvePort("ORRERY_CMD_PORT", GS_TCP_CMD_PORT);

    /* Gate boot law: the env is the blunt door for a whole run; the flag
     * file (if a path is configured) is live law from the next read on.
     * Nothing here is scenario config: digests and baselines never see it. */
    GS_TCP_AppData.Bypass = (getenv("ORRERY_LINK_GATE") != NULL &&
                             strcmp(getenv("ORRERY_LINK_GATE"), "force-link") == 0);
    GS_TCP_AppData.BypassSource = GS_TCP_AppData.Bypass ? 1 : 0;
    {
        const char *Flag = getenv("ORRERY_LINK_GATE_FILE");
        if (Flag != NULL && Flag[0] != '\0')
        {
            strncpy(GS_TCP_AppData.FlagPath, Flag, sizeof(GS_TCP_AppData.FlagPath) - 1);
        }
    }

    GS_TCP_AppData.TlmListenFd = GS_TCP_BindListener(GS_TCP_AppData.TlmPort);
    GS_TCP_AppData.CmdListenFd = GS_TCP_BindListener(GS_TCP_AppData.CmdPort);
    if (GS_TCP_AppData.TlmListenFd < 0 || GS_TCP_AppData.CmdListenFd < 0)
    {
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    CFE_ES_WaitForStartupSync(true);

    CFE_EVS_SendEvent(GS_TCP_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "gs_tcp downlink :%u uplink :%u, subscribed %lu/%u MsgIds from EDS table",
                      (unsigned int)GS_TCP_AppData.TlmPort, (unsigned int)GS_TCP_AppData.CmdPort,
                      (unsigned long)Subscribed, (unsigned int)ORRERY_MID_COUNT);

    /* The gate says its own sentence, on its own EID: EVS truncates event text
     * (CFE_EVS_MAX_EVENT_TEXT_LEN), and a flag path squeezed onto the end of a
     * long INIT line is exactly the part that gets cut. Short here means the
     * law survives to the console. Arms only on a verdict row - the absence
     * law - and the armed event says so when it happens. */
    CFE_EVS_SendEvent(GS_TCP_GATE_BOOT_EID, CFE_EVS_EventType_INFORMATION,
                      "LINK GATE boot: %s; flag %s", GS_TCP_AppData.Bypass ? "FORCE-LINK" : "enforce",
                      GS_TCP_AppData.FlagPath[0] != '\0' ? GS_TCP_AppData.FlagPath : "unset");

    return CFE_SUCCESS;
}

/* -------------------------------------------------------------------------- */

/**
 * Take everything one pipe is holding and forward it. Returns the rows handled.
 *
 * The exit is measured as carefully as the work: CFE_SB_TIME_OUT means the
 * queue was empty, which is the normal way out, while any other status means the
 * loop stopped with rows possibly still queued - the one exit that can overflow a
 * pipe next to an app that looks perfectly healthy.
 */
/** Forward everything the event queue holds, right now. Returns the rows sent.
 *
 * The two queues exist for room, and room is worthless if the split quietly costs an
 * ordering law. One such law exists: FCS's "staged authority in force" event must reach
 * the ground no later than the torque row it authorises, because the bench reads that
 * order as proof that authority entered on the stamp and not on some other clock. One
 * FIFO gave that for free - the craft emits the event before it publishes the torque,
 * so arrival order WAS emission order. Two queues do not.
 *
 * What they can still do is this: FCS emits the event, EVS queues it synchronously,
 * and only then does FCS publish the torque. So whenever a telemetry row is about to
 * cross, every event emitted before it is ALREADY in the event queue - and draining
 * that queue first restores the guarantee exactly, not probabilistically. */
static int GS_TCP_ForwardEvents(int Timeout, uint64 *Empty, uint64 *Odd);

static int GS_TCP_ServicePipe(CFE_SB_PipeId_t Pipe, int Timeout, uint64 *Empty, uint64 *Odd,
                              bool PrecedeEvents)
{
    CFE_SB_Buffer_t *BufPtr;
    CFE_MSG_Size_t   PacketSize;
    CFE_Status_t     Status;
    int              Rows = 0;

    while (Rows < GS_TCP_DRAIN_MAX)
    {
        Status = CFE_SB_ReceiveBuffer(&BufPtr, Pipe, Rows == 0 ? Timeout : CFE_SB_POLL);
        if (Status != CFE_SUCCESS)
        {
            /* Two ordinary ways to find a queue empty, and this instrument once
             * mistook one of them for a fault: CFE_SB_TIME_OUT ends a blocking
             * read, CFE_SB_NO_MESSAGE (0xCA000002) ends a poll. Only a third
             * status means rows may have been left behind. */
            if (Status == CFE_SB_TIME_OUT || Status == CFE_SB_NO_MESSAGE)
            {
                (*Empty)++;
            }
            else
            {
                (*Odd)++;
                if (*Odd == 1)
                {
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_ERROR,
                                      "beacon drain stopped on status %08X after %d rows: neither a "
                                      "wait timeout nor an empty poll, so the queue may still hold "
                                      "rows, and a full queue drops them without asking",
                                      (unsigned int)Status, Rows);
                }
            }
            break;
        }

        CFE_MSG_GetSize(&BufPtr->Msg, &PacketSize);
        if (PacketSize >= GS_TCP_PRIMARY_HDR && PacketSize <= CFE_MISSION_SB_MAX_SB_MSG_SIZE)
        {
            /* A telemetry row never overtakes an event that was emitted before
             * it: see GS_TCP_ForwardEvents. Harmless for the event drain itself,
             * which passes false. */
            if (PrecedeEvents)
            {
                GS_TCP_ForwardEvents(CFE_SB_POLL, Empty, Odd);
            }

            /* verdict first (this row may decide its own fate), then the gate:
             * out of contact the beacon is simply dark. */
            GS_TCP_ServiceGateVerdict(BufPtr, PacketSize);
            if (GS_TCP_GateOpen())
            {
                GS_TCP_Broadcast((const uint8 *)&BufPtr->Msg, (size_t)PacketSize);
            }
            else
            {
                GS_TCP_AppData.GateDrops++;
            }
        }
        Rows++;
    }

    return Rows;
}

static int GS_TCP_ForwardEvents(int Timeout, uint64 *Empty, uint64 *Odd)
{
    return GS_TCP_ServicePipe(GS_TCP_AppData.EvtPipe, Timeout, Empty, Odd, false);
}

void GS_TCP_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_Status_t     Status;
    int              Rows;
    int              EvtRows;
    int              TlmRows;
    int              WaitIdx   = 0;    /* which queue takes this pass's blocking read */
    int              HotRows;
    uint32           GapPeekMs   = 0;  /* longest in-pass span, idle wait included  */
    uint32           AwayPeakMs  = 0;  /* longest span with the pipe NOT in hand    */
    uint32           WorkPeakMs  = 0;  /* longest post-read work span              */
    uint64           RowsDrained = 0;  /* rows taken from both queues overall      */
    uint64           EvtTotal    = 0;  /* ... of which were event messages         */
    uint64           TlmTotal    = 0;  /* ... and telemetry rows                   */
    uint64           Empties     = 0;  /* drains that ended on an empty queue      */
    uint64           OddStops    = 0;  /* drains that ended for any other reason   */
    uint32           BurstPeak   = 0;  /* most rows taken from one queue at once   */
    uint32           GapWarned   = 0;  /* which thresholds have already spoken     */
    uint32           BurstWarned = 0;
    time_t           WitnessAt   = 0;  /* next witness line                        */
    uint64           WitnessBase = 0;  /* rows drained when the last line went out   */
    struct timespec  Tdone;            /* when the previous pass finished            */
    bool             First       = true;
    struct timespec  T0;
    struct timespec  Tread;
    struct timespec  T1;

    Status = GS_TCP_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            clock_gettime(CLOCK_MONOTONIC, &T0);
            if (!First)
            {
                uint32 Away = (uint32)((T0.tv_sec - Tdone.tv_sec) * 1000 +
                                       (T0.tv_nsec - Tdone.tv_nsec) / 1000000);
                if (Away > AwayPeakMs)
                {
                    AwayPeakMs = Away;
                }
                if (Away >= GS_TCP_GAP_WRN_MS && GapWarned == 0)
                {
                    GapWarned = 1;
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "beacon was away from its pipe for %u ms (threshold %u, burst "
                                      "peak %u rows): rows piled up while something else held the "
                                      "process, not while this app worked",
                                      (unsigned int)Away, (unsigned int)GS_TCP_GAP_WRN_MS,
                                      (unsigned int)BurstPeak);
                }
            }
            First = false;

            /* Drain both queues, then give the sockets their turn. The blocking
             * read alternates between them so neither can hold a delivered row
             * back for more than one timeout (GS_TCP_SB_TIMEOUT, 50 ms); the
             * other queue is polled on the same pass.
             *
             * Two queues because one queue cannot be deepened - OS_QUEUE_MAX_DEPTH
             * is pinned with the core at 50 - and every residual drop of
             * 2026-12-06 landed where bursts arrive: the enable boundary, and
             * boot. Separating events from telemetry doubles the room and, more
             * usefully, names the traffic that overflows: the core's notice
             * carries the pipe name, so the next drop says which class did it. */
            int Wait = WaitIdx; /* which queue carries this pass's blocking read */
            WaitIdx = (WaitIdx + 1) % 3;

            EvtRows = GS_TCP_ServicePipe(GS_TCP_AppData.EvtPipe,
                                         Wait == 0 ? GS_TCP_SB_TIMEOUT : CFE_SB_POLL, &Empties,
                                         &OddStops, false);
            HotRows = GS_TCP_ServicePipe(GS_TCP_AppData.HotPipe,
                                         Wait == 1 ? GS_TCP_SB_TIMEOUT : CFE_SB_POLL, &Empties,
                                         &OddStops, true);
            TlmRows = GS_TCP_ServicePipe(GS_TCP_AppData.TlmPipe,
                                         Wait == 2 ? GS_TCP_SB_TIMEOUT : CFE_SB_POLL, &Empties,
                                         &OddStops, true);

            Rows = EvtRows;
            if (HotRows > Rows)
            {
                Rows = HotRows;
            }
            if (TlmRows > Rows)
            {
                Rows = TlmRows;
            }
            EvtTotal += (uint64)EvtRows;
            TlmTotal += (uint64)(HotRows + TlmRows);

            clock_gettime(CLOCK_MONOTONIC, &Tread);

            GS_TCP_ServiceTcp();
            GS_TCP_ServiceCommands();

            /* the ledger row, so the console is never stale when an operator
             * needs VCC before healing the window (the MET may sit at 0 until
             * the world sets it; the cadence simply starts with it) */
            if ((uint32)(CFE_TIME_GetMETseconds() - GS_TCP_AppData.GccRowSecs) >=
                GS_TCP_VCC_ROW_SECS)
            {
                GS_TCP_EmitVccTlm();
            }

            /* Witness, not verdict: this app's queue cannot go deeper than
             * OS_QUEUE_MAX_DEPTH, so "the ground dropped a row" has exactly two
             * causes and the fix differs. Report each threshold once per boot:
             * the loop failed to come back, or the arrivals outran the queue. */
            clock_gettime(CLOCK_MONOTONIC, &T1);
            {
                uint32 Ms = (uint32)((T1.tv_sec - T0.tv_sec) * 1000 +
                                     (T1.tv_nsec - T0.tv_nsec) / 1000000);
                uint32 WorkMs = (uint32)((T1.tv_sec - Tread.tv_sec) * 1000 +
                                         (T1.tv_nsec - Tread.tv_nsec) / 1000000);

                RowsDrained += (uint64)(EvtRows + TlmRows);
                if (WorkMs > WorkPeakMs)
                {
                    WorkPeakMs = WorkMs;
                }

                if (Ms > GapPeekMs)
                {
                    GapPeekMs = Ms;
                }
                if ((uint32)Rows > BurstPeak)
                {
                    BurstPeak = Rows;
                }
                if (Rows >= GS_TCP_BURST_WRN && BurstWarned == 0)
                {
                    BurstWarned = 1;
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "beacon took %u rows from one queue in one wake (threshold %u, "
                                      "work peak %u ms): arrivals outran that queue's %u slots while "
                                      "the loop was healthy",
                                      (unsigned int)Rows, (unsigned int)GS_TCP_BURST_WRN,
                                      (unsigned int)WorkPeakMs, (unsigned int)GS_TCP_PIPE_DEPTH);
                }
            }

            clock_gettime(CLOCK_MONOTONIC, &Tdone);

            /* Periodic, because the archived console is snapshotted before any
             * exit path runs. One line per GS_TCP_WITNESS_S, INFORMATION level:
             * drained counts rows since the last line (the arrival rate), and the
             * three peaks are cumulative over the flight. */
            {
                time_t Now = time(NULL);
                if (WitnessAt == 0)
                {
                    WitnessAt = Now + GS_TCP_WITNESS_S;
                }
                else if (Now >= WitnessAt)
                {
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "beacon witness: +%llu rows in %us (evt %llu, tlm %llu, burst %u, "
                                      "away peak %u ms, span peak %u ms, work peak %u ms, room %u, "
                                      "drains empty=%llu "
                                      "odd=%llu)",
                                      (unsigned long long)(RowsDrained - WitnessBase),
                                      (unsigned)GS_TCP_WITNESS_S, (unsigned long long)EvtTotal,
                                      (unsigned long long)TlmTotal, (unsigned int)BurstPeak,
                                      (unsigned int)AwayPeakMs, (unsigned int)GapPeekMs,
                                      (unsigned int)WorkPeakMs,
                                      (unsigned int)(GS_TCP_PIPE_DEPTH * 3),
                                      (unsigned long long)Empties, (unsigned long long)OddStops);
                    WitnessBase = RowsDrained;
                    WitnessAt   = Now + GS_TCP_WITNESS_S;
                }
            }
        }
    }

    CFE_ES_WriteToSysLog("GS_TCP exit: connects=%lu injected=%lu bad=%lu stray_beacon=%lu "
                         "gate[rows=%lu drops=%lu refused=%lu blackouts=%lu] "
                         "loop[drained=%llu burst=%u away_peak_ms=%u span_peak_ms=%u "
                         "work_peak_ms=%u]\n",
                         (unsigned long)GS_TCP_AppData.ConnectCount,
                         (unsigned long)GS_TCP_AppData.RxTotalCount,
                         (unsigned long)GS_TCP_AppData.RxBadTotal,
                         (unsigned long)GS_TCP_AppData.StrayDownlinkRxBytes,
                         (unsigned long)GS_TCP_AppData.ContactRows,
                         (unsigned long)GS_TCP_AppData.GateDrops,
                         (unsigned long)GS_TCP_AppData.UplinkRefused,
                         (unsigned long)GS_TCP_AppData.BlackoutCount,
                         (unsigned long long)RowsDrained, (unsigned int)BurstPeak,
                         (unsigned int)AwayPeakMs, (unsigned int)GapPeekMs,
                         (unsigned int)WorkPeakMs);

    CFE_ES_ExitApp(RunStatus);
}
