/*
 * orrery bus structs for the Basilisk link frames and fcs telemetry.
 *
 * Byte layout is owned by the EDS packages (orrery_defs/eds/bsk_link.xml,
 * fcs.xml): COSMOS defs and the EdsLib database are generated from them, and
 * bsk_link moves these exact payload bytes across the ZMQ link. That makes
 * sizeof() a wire contract, so every payload here is packed and pinned:
 * an edit that introduces implicit padding fails this header, not the
 * spacecraft, and the size asserts below tie each payload to the byte
 * count its published decoder expects.
 */
#ifndef ORRERY_BUS_MSG_H
#define ORRERY_BUS_MSG_H

#include <string.h>

#include "cfe_msg_hdr.h"

/* BSK_LINK/SensorFrame: what the satellite's instruments report. */
typedef struct
{
    double   SimTimeS;   /* sim time [s]                        */
    double   OmegaBnB[3]; /* body rate [rad/s]                  */
    uint64   Frame;      /* sim frame counter                   */
} __attribute__((packed)) BskSensorFrame_Payload_t;

/* BSK_LINK/OnboardState: everything else the OBC reads off its buses.
 * Wheel axes fixed at three, CSS at four - the schema, this struct and the
 * sim's provider all state the same mission hardware. */
typedef struct
{
    double   SimTimeS;     /* sim time [s]                           */
    uint64   Frame;        /* sim frame counter                      */
    double   WheelSpeeds[3]; /* wheel speeds, body-axis set [rad/s]  */
    double   StQuatBn[4];  /* ST quaternion, scalar-first            */
    double   CssCos[4];    /* CSS cosine outputs [-]                 */
    double   MagB[3];      /* measured field, body frame [T]         */
} __attribute__((packed)) BskOnboardState_Payload_t;

/* BSK_LINK/NavState: the satellite's OPINION of its orbit — a modelled
 * GNSS receiver's fix produced world-side with a seeded error model, the
 * honest sibling of TruthState: the pair must differ (receiver scale) and
 * agree (one world), and only this one may ever touch the flight bus. */
typedef struct
{
    double   SimTimeS;        /* sim time [s]                        */
    uint64   Frame;           /* sim frame counter                   */
    double   RBnN[3];         /* receiver position fix, inertial [m] */
    double   VBnN[3];         /* receiver velocity fix, inertial [m] */
} __attribute__((packed)) BskNavState_Payload_t;

/* BSK_LINK/FuelState: the tank's thermodynamic ledger, sampled onto the bus
 * by the world. No onboard app reads it - the craft stays fuel-blind by owner
 * decision; this row exists so the operator can watch the books from
 * downlink bytes. Counts ride as double: the whole frame is LE doubles. */
typedef struct
{
    double   SimTimeS;        /* sim time [s]                        */
    uint64   Frame;           /* sim frame counter                   */
    double   FuelRemainingKg; /* tank mass now; NaN = books not open */
    double   FuelSpentKg;     /* declared load minus remaining [kg]  */
    double   TicksStarved;    /* world ticks withheld for a dry tank */
    double   TicksThrottled;  /* world ticks squeezed to fit the tank*/
} __attribute__((packed)) BskFuelState_Payload_t;

/* BSK_LINK/TorqueCommand: what the flight software commands. */
typedef struct
{
    double   SimTimeS;      /* sim time of the source frame [s] */
    double   TorqueSumB[3]; /* commanded body torque [N m]      */
    uint64   Frame;         /* source frame counter             */
} __attribute__((packed)) BskTorqueCmd_Payload_t;

/* BSK_LINK/StepAck: lockstep barrier ack. fcs answers every
 * sensor frame it processes; the sim holds the next Basilisk step until the
 * ack for the frame it just published arrives. */
typedef struct
{
    double   SimTimeS;   /* sim time of the acked frame [s]      */
    uint64   Frame;      /* acked sim frame counter              */
    uint8    Mode;       /* fcs mode when acking (0/1/2; 2 is SAFE)        */
    uint8    AlignPad[3]; /* explicit EDS pad, not a compiler pad */
    uint32   TorquesIssued; /* issued-so-far counter (debug)      */
} __attribute__((packed)) BskStepAck_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskStepAck_Payload_t      Payload;
} BskStepAckTlm_t;

/* BSK_LINK/FitState: the craft's standing fit report. bsk_link announces
 * its handshake state when the fit KNOWLEDGE changes - boot handshake and
 * session events, then silence for a healthy session (measured: any
 * cadence beside the physics eventually lands in the window the
 * trajectory is assembled in) - so obc_hk, which may only mirror the bus,
 * can carry the fit to the beacon on its own 1 Hz wake. A restatement,
 * never a re-judgement: the bytes are the state the last manifest
 * produced, and the frame never gates, never acks, touches no law. */
typedef struct
{
    double   SimTimeS;      /* sim time of the tick that carried it [s]   */
    uint64   Frame;         /* sim frame counter (ages measure in these)  */
    uint8    Verdict;       /* BSK_Link_FitVerdict_t (0..4)               */
    uint8    AlignPad[3];   /* explicit EDS pad, not a compiler pad       */
    uint32   DeclaredBits;  /* frame rows the world declares              */
    uint32   StreamedBits;  /* frame rows the bus actually streamed       */
    uint32   SilentBits;    /* claimed and never streamed (absence)       */
    uint32   DeniedBits;    /* streamed and denied (alarm)                */
    uint32   BuiltHash;     /* registry digest this firmware was BUILT with */
    uint32   WorldHash;     /* registry digest the WORLD started with     */
    uint64   DeclaredTypes; /* hardware presence mask (fit_type_list order) */
} __attribute__((packed)) BskFitState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskFitState_Payload_t     Payload;
} BskFitStateTlm_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskSensorFrame_Payload_t  Payload;
} BskSensorFrameTlm_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t    TelemetryHeader;
    BskOnboardState_Payload_t    Payload;
} BskOnboardStateTlm_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t    TelemetryHeader;
    BskNavState_Payload_t        Payload;
} BskNavStateTlm_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t    TelemetryHeader;
    BskFuelState_Payload_t       Payload;
} BskFuelStateTlm_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskTorqueCmd_Payload_t    Payload;
} BskTorqueCmdTlm_t;

/* FCS ground commands (FC in FCS_CMD_MID, payload in the separate
 * FCS_SET_GAIN_MID - see fcs.xml for why gain upload is its own packet). */
typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} FcsNoopCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} FcsEnableCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} FcsDisableCmd_t;

typedef struct
{
    double   Kp[3];       /* per-axis proportional gain [N m per rad/s]   */
    uint64   ApplyFrame;  /* apply from sensor frames >= this; 0 = on arrival */
} __attribute__((packed)) FcsSetGain_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    FcsSetGain_Payload_t    Payload;
} FcsSetGainCmd_t;

/* FCS_SET_WHEEL_LIMIT: the supervisor threshold, own packet for the
 * same schema-honest reason as SetGain - an argument needs a real payload. */
typedef struct
{
    double WheelLimit; /* per-wheel |speed| trip threshold [rad/s] */
} __attribute__((packed)) FcsSetWheelLimit_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t    CommandHeader;
    FcsSetWheelLimit_Payload_t Payload;
} FcsSetWheelLimitCmd_t;

/* FCS_SET_AUTHORITY: "enter mode M from sensor frame >= ApplyFrame". The
 * stamped sibling of the payloadless FC-dispatch ENABLE/DISABLE, and it
 * exists for the same measured reason as SetGain: arrival order decided
 * which frame's torque first carried authority - a coin binary layout
 * biases (the frame, not the arrival, names when a law starts). Mode speaks
 * the FCS_CMD vocabulary so ground has
 * ONE name for the state; the legacy pair stays legal, on-arrival, for
 * stored ceremonies written before the stamp. Packed with an explicit pad -
 * this struct, not compiler padding, defines the wire. */
typedef struct
{
    uint8  Mode;        /* 1 = ENABLE, 2 = DISABLE (FCS_CMD numbering)      */
    uint8  Pad[7];      /* explicit filler, the EDS declares it too          */
    uint64 ApplyFrame;  /* apply from sensor frames >= this; 0 = on arrival  */
} __attribute__((packed)) FcsSetAuthority_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t   CommandHeader;
    FcsSetAuthority_Payload_t Payload;
} FcsSetAuthorityCmd_t;

/* FCS_CFDP_DOWN: the ground's request to hand one file to CF for
 * downlink; CF speaks CFDP, FCS only relays. Packed with an explicit pad -
 * an argument-bearing command's wire is defined by this struct, never by
 * compiler padding. Class numbering is CF's own (0 = class 1, 1 = class 2);
 * "keep" is not an argument, because deleting a craft file is not something
 * a request may smuggle in. */
typedef struct
{
    uint32 DestEntityId; /* ground CFDP entity to hand the file to   */
    uint8  CfdpClass;    /* CF numbering: 0 = class 1, 1 = class 2   */
    uint8  Pad[3];       /* explicit filler, the EDS declares it too */
    char   SrcPath[64];  /* onboard path, e.g. /cf/img/img_0007.png  */
    char   DstName[64];  /* the name the ground receives it under    */
} __attribute__((packed)) FcsCfdpDown_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    FcsCfdpDown_Payload_t   Payload;
} FcsCfdpDownCmd_t;

/* ---- CFDP wire mirrors --------------------------------------
 * CF keeps its message structs in its private tree, and the mission does
 * not reach into another app's headers; what crosses between apps is the
 * published format, mirrored here the same law as orrery_topicids.h
 * mirrors topic numbers. The mirrors are measured, not copied: the bench
 * flights decode every byte below off live frames. */

/* CF accepts its TX_FILE command with the payload in TARGET-NATIVE order
 * (measured: a big-endian dest_id arrives byte-swapped and CF happily
 * "starts" a transfer to entity 385875968). */
#define CF_TX_FILE_CC 2 /* pinned by cf.xml's TxFileCmd subtype (cFS/apps/cf/eds) */

typedef struct
{
    uint8  CfdpClass;   /* CF numbering: 0 = class 1, 1 = class 2      */
    uint8  Keep;        /* 1 keeps the craft's own file; requests never delete */
    uint8  ChanNum;
    uint8  Priority;
    uint32 DestId;
    char   SrcFilename[64];
    char   DstFilename[64];
} __attribute__((packed)) CfTxFile_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    CfTxFile_Payload_t      Payload;
} CfTxFileCmd_t;

/* CF's end-of-transaction telemetry: nine native u32s, then the two
 * 64-byte names - CF_EotPacket_t's published shape. The mirror's total
 * (180 B) is compiler-verified against CF's own headers and measured true
 * off the beacon; a first capture once read its words byte-reversed
 * because the frame was sliced at a 13-byte header while the telemetry
 * header here is 16 (the compiler probe settled it: tlm header 16 B,
 * command header 8). CF fills these from its private transaction record;
 * only the wire values of Direction and TxnStat carry meaning for the
 * mission (1 = TX, 0 = NO_ERROR). */
typedef struct
{
    uint32 SeqNum;
    uint32 Channel;
    uint32 Direction; /* CF wire value: 1 = TX (toward the ground) */
    uint32 State;
    uint32 TxnStat; /* CF wire value: 0 = NO_ERROR               */
    uint32 SrcEid;
    uint32 PeerEid;
    uint32 Fsize;
    uint32 CrcResult;
    char   SrcFile[64];
    char   DstFile[64];
} __attribute__((packed)) CfEot_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    CfEot_Payload_t           Payload;
} CfEotTlm_t;

_Static_assert(sizeof(CfEotTlm_t) == 180, "EOT mirror drifted from CF's published 180-byte frame");
_Static_assert(sizeof(CfTxFileCmd_t) == 144, "TX_FILE mirror drifted from CF's published 144-byte command");

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} FcsSendHkCmd_t;

/* FCS housekeeping. Field order and padding mirror FCS/HkTlm_Payload,
 * including the explicit alignment pad the EDS declares (the hk.xml idiom):
 * the wire is sequential, so the pad is a field, not a compiler decision. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  Mode; /* 0 disabled, 1 enabled, 2 safe (supervisor latch)   */
    uint8  Unused;
    uint32 SensorFramesReceived;
    uint32 TorqueCommandsIssued;
    uint8  AlignPad[4];
    double LastSimTimeS;
    double LastTorqueB[3];
    double Kp[3];
    uint32 OnboardFramesReceived; /* knowledge frames ingested         */
    uint8  AlignPad2[4];          /* explicit EDS pad before the doubles */
    double WheelLimit;            /* supervisor trip threshold [rad/s]   */
    double WheelSpeeds[3];        /* latest wheel feedback [rad/s]       */
    double SunCosine;             /* max CSS cosine seen [-]             */
    /* Burn claim ledger (Rung 1): fcs' own counters, never a measurement.
     * The world's applied impulse lives truth-side; only the bench reads
     * both ledgers, so no pad is needed after SunCosine (offset 120 is
     * already 8-aligned for nothing here - the byte run continues). */
    uint8  BurnState;             /* 0 idle, 1 burning                   */
    uint8  BurnPad[3];            /* explicit EDS pad before the counters */
    uint32 BurnCommandsAccepted;
    uint32 BurnCommandsRefused;   /* BURN and BURNSTOP refusals          */
    uint32 BurnFramesForwarded;
    double BurnImpulseClaimed;    /* sum of forwarded force x tick [N s] */
    double LastBurnForceN;
    uint64 LastBurnId;
    double LastBurnAxisB[3];
} __attribute__((packed)) FcsHkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    FcsHkTlm_Payload_t        Payload;
} FcsHkTlm_t;

/* CAM ground commands (cam_app). SET_CONFIG is its own packet on
 * the SetGain law; RenderRateS arrives in the GROUND's seconds and must be
 * > 0 - the app refuses otherwise, because vizInterface's image-request
 * modulo divides by it (zero is a hardware fault, not a config). */
typedef struct
{
    uint8  Shutter;    /* 1 open (request images), 0 closed       */
    uint8  CameraId;   /* the [[camera]] to configure (>= 1)      */
    uint8  AlignPad[6]; /* explicit EDS pad before the double     */
    double RenderRateS; /* image interval [s]; must be > 0         */
} __attribute__((packed)) CamSetConfig_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t  CommandHeader;
    CamSetConfig_Payload_t   Payload;
} CamSetConfigCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} CamNoopCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} CamSendHkCmd_t;

/* CAM housekeeping: the COMMANDED view only - the sim's confirmed state
 * rides the CamState row, and the ground screens the pair. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  Shutter;             /* last commanded (1 open)              */
    uint8  CameraId;            /* 0 until the first accepted command   */
    uint32 ConfigFramesForwarded;
    uint8  AlignPad[4];         /* explicit EDS pad before the doubles  */
    double LastConfigSimTimeS;  /* sim time of the last frame forwarded */
    double RenderRateCmd;       /* last commanded image interval [s]    */
    uint32 FramesRecorded;      /* sim store outlet sent (CamState)     */
    uint32 FramesStored;        /* bsk_link completed /cf/img files     */
    uint32 FramesTransferred;   /* CF EOT count: files CF closed clean, TX */
    uint32 SnapshotCmds;        /* SNAP pulses accepted: asks for the shutter
                                 * pulse, paired against CamState.Snapshots */
    uint8  TailPad[4];          /* explicit EDS pad keeps the payload 8-aligned */
} __attribute__((packed)) CamHkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    CamHkTlm_Payload_t        Payload;
} CamHkTlm_t;

/* BSK_LINK/CamConfig: one accepted camera command, egressed by bsk_link to
 * the sim on the cmd channel under its own topic - never a barrier frame.
 * Pulse is the shutter-pulse edge (CAM_CMD FC 2): it rides ONE frame and
 * asks the sim to deliver the next capture to the store outside the record
 * cadence; steady config frames carry 0, so an old or re-sent frame can
 * never buy a second snapshot. */
typedef struct
{
    double   SimTimeS;   /* sim time at the command [s]       */
    uint64   Frame;      /* sim frame the command rode         */
    uint64   CameraId;   /* the [[camera]] to configure        */
    uint64   Shutter;    /* 1 open, 0 closed                   */
    double   RenderRateS;/* image interval [s], ground unit    */
    uint64   Pulse;      /* 1: shutter pulse rides THIS frame  */
} __attribute__((packed)) BskCamConfig_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskCamConfig_Payload_t    Payload;
} BskCamConfigTlm_t;

/* BSK_LINK/BurnCommand: one tick of an accepted burn, egressed by bsk_link
 * to the sim on the cmd channel under its own topic - never a barrier
 * frame, and apply-ONCE: each frame buys exactly one tick of thrust, so a
 * silent craft never thrusts. See the container's EDS comment for the law. */
typedef struct
{
    double   SimTimeS;   /* sim time at the command [s]        */
    double   ForceN;     /* thrust magnitude this tick [N]      */
    double   AxisB[3];   /* unit thrust axis, body frame        */
    uint64   Frame;      /* sim frame the command rode          */
    uint64   BurnId;     /* burn ordinal, matches fcs HK        */
} __attribute__((packed)) BskBurnCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskBurnCmd_Payload_t      Payload;
} BskBurnCmdTlm_t;

/* TIME AUTHORITY ground commands (bsk_link). The law is written once, in
 * bsk_link.c: while FOLLOW the sensor frame re-slaves MET every tick, and
 * a TIME SET is REFUSED - one authority at a time, so a ground set never
 * quietly races the next frame. In FREEZE the frame stops touching the
 * clock and TIME SET is obeyed, forward-only and EVS-witnessed against
 * the last frame time: the craft compares the ground's claim to physics
 * and says in the event line which one it just believed. */
typedef struct
{
    uint32 Seconds;      /* MET to set [s]                     */
    uint32 MicroSeconds; /* subsecond part [us]                */
} __attribute__((packed)) BskTimeSet_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t  CommandHeader;
    BskTimeSet_Payload_t     Payload;
} BskTimeSetCmd_t;

_Static_assert(sizeof(BskTimeSet_Payload_t) == 8, "TimeSet payload drift vs bsk_link.xml");

typedef struct
{
    uint8 Mode;          /* 0 FOLLOW (frame re-slaves), 1 FREEZE (ground sets) */
} __attribute__((packed)) BskTimeSync_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t   CommandHeader;
    BskTimeSync_Payload_t     Payload;
} BskTimeSyncCmd_t;

_Static_assert(sizeof(BskTimeSync_Payload_t) == 1, "TimeSync payload drift vs bsk_link.xml");

/* SC sequencer wake (bsk_link -> sc, internal; the ground never sends it -
 * the wake law test pins the seat and the sender). The wake IS the frame
 * edge, and since the frame-exact cure it carries the waking frame's
 * physics time: the same LastSimTimeS the sensor frame reports and the MET
 * was slaved to. sc's ATS decides on THAT, not on the free-running CFE
 * clock - between frames that clock runs on the wall, and at sub-second
 * frame rates the slop swamps the tag fraction (the sub-second bench
 * measured a 3-frame tag spacing stretched to 5 by exactly that). The wire
 * shape is sc's published SC_WakeupCmd_t: the 8-byte command header, then
 * the timecode as CFE_TIME_SysTime_t's pair - u32 seconds, u32 subseconds
 * at 2^-32 s - spelled out here so the mirror states its own wire law.
 * sc's msgstruct pins sizeof(SC_WakeupCmd_t) == 16; this pin keeps the
 * mirror honest the same way the CF mirrors above are. */
typedef struct
{
    uint32 Seconds;    /* whole seconds of the waking frame's physics time   */
    uint32 Subseconds; /* fractional part [2^-32 s] of the same physics time */
} __attribute__((packed)) ScWakeup_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    ScWakeup_Payload_t      Payload;
} ScWakeupCmd_t;

_Static_assert(sizeof(ScWakeupCmd_t) == 16, "SC wake mirror drifted from sc's published 16-byte command");

/* FCS/BurnPayload: the ground's burn ask. Units are the ground's (Newtons,
 * seconds); the firmware knows only the doors (finite, positive, capped
 * duration), never the plant's rating. Axis is normalized onboard. */
typedef struct
{
    double ForceN;
    double DurationS;
    double AxisB[3];
} __attribute__((packed)) FcsBurn_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    FcsBurn_Payload_t       Payload;
} FcsBurnCmd_t;

/* BSK_LINK/CamStorage: the onboard image ledger. bsk_link owns
 * this truth - it is the one that reassembles bytes into /cf/img files -
 * and cam app merely reports it. Divergence from CamState.FramesRecorded
 * (what the sim's outlet sent) is the airgap eating a frame.
 *
 * The recorder half (capacity down) is the flying scenario's [[store]] row
 * compiled in (codegen/emit_store): what the store holds now, what it may
 * hold, and what the vehicle has done about the difference - recycled
 * (FilesEvicted), refused (CapturesLost), proven received (TransfersAcked).
 * State: 0 nominal, 1 past the watermark, 2 at the bound, 3 no recorder
 * declared. Generation counts store mutations, so a reader can tell two
 * identical-looking snapshots apart. The Pad is a field, not a compiler
 * decision: the wire is sequential (the hk.xml idiom). */
typedef struct
{
    double  SimTimeS;        /* sim time of the newest sensor frame [s]  */
    uint64  Frame;           /* sim frame at that stamp                  */
    uint64  FilesStored;     /* complete files under /cf/img since boot   */
    uint64  BytesStored;     /* payload bytes across those files          */
    uint64  CapacityBytes;   /* the recorder's volume bound               */
    uint32  CapacityFiles;   /* the recorder's file-count bound           */
    uint32  FilesNow;        /* files occupying the store right now       */
    uint64  UsedBytes;       /* bytes occupying the store right now       */
    uint64  Generation;      /* store mutations: landed or recycled       */
    uint64  FilesEvicted;    /* proven-received files recycled - at receipt
                              * under the queue law, at admission as fallback */
    uint64  CapturesLost;    /* captures refused at a full recorder       */
    uint64  TransfersAcked;  /* files an acknowledged transfer proved     */
    uint8   State;           /* BSK_LINK_STORE_{NOMINAL,NEAR,FULL,UNCL}   */
    uint8   Pad[7];          /* explicit filler, the EDS declares it too  */
} __attribute__((packed)) BskCamStorage_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t  TelemetryHeader;
    BskCamStorage_Payload_t    Payload;
} BskCamStorageTlm_t;

/* BSK_LINK/CamState as C reads it: the registry row is decoded by
 * EdsLib on the generic path, but cam app wants the store tally on the bus,
 * and a hand-written twin with a size pin beats linking the whole DB for
 * one field. Drift vs bsk_link.xml is a compile error, not a screen lie. */
typedef struct
{
    double  SimTimeS;
    uint64  Frame;
    uint64  CameraId;
    uint64  Shutter;
    double  RenderRateS;
    uint64  Captured;
    uint64  FramesRecorded; /* store outlet sends */
    uint64  Snapshots;      /* shutter-pulse frames delivered (CAM_CMD FC 2) */
} __attribute__((packed)) BskCamState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskCamState_Payload_t     Payload;
} BskCamStateTlm_t;

/* IMG chunk header: orrery's OWN framing for the image byte
 * stream, deliberately outside the EDS telemetry model (the STEP_ACK
 * precedent for non-ground frames) - packed 24 B header, then the binary
 * slice. The sim's struct.pack("<QQII") mirror lives in sim/forge_scenario;
 * this assert is where the two agree or the build fails. */
typedef struct
{
    uint64 CamId;    /* the [[camera]] that captured it          */
    uint64 Capture;  /* capture ordinal since boot (1-based)     */
    uint32 Part;     /* 0-based index within this capture        */
    uint32 Total;    /* parts in this capture                    */
} __attribute__((packed)) BskImageChunkHeader_t;

/* OBC housekeeping (hk_app). Field order mirrors OBC/HkTlm_Payload,
 * pads included: everything here is bus-observed counts and freshest bus
 * reports - the OBC's view of itself, never navigator truth. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  FcsMode;           /* from the latest FCS_HK_TLM (0/1/2)          */
    uint8  Unused;
    uint32 SensorFramesSeen;  /* frames hk_app itself watched on the bus    */
    uint32 OnboardFramesSeen;
    uint32 TorquePacketsSeen;
    uint32 FcsTorquesIssued;  /* issued counter mirrored from fcs HK         */
    uint8  AlignPad[4];
    double LastSensorSimTimeS;
    double LastOnboardSimTimeS;
    double WheelSpeeds[3];    /* latest wheel feedback [rad/s]               */
    double SunCosine;         /* max CSS cosine seen [-]                     */
    double MagFieldNormT;     /* |B| from the magnetometer [T]               */
    double MissionClockS;     /* CFE_TIME read in a sensor frame's wake: the
                               * wake-time skew a frame consumer inherits [s] */
    /* Fit report: mirrored from BSK_LINK/FitState, never derived.
     * The masks say which FRAMES the world declares and which the bus
     * streamed; the Fitted* bytes say which HARDWARE the world declares -
     * finer than the bundle bit, so "mag: unfitted" is a readable fact
     * rather than a missing bundle nobody dares delete. UNKNOWN means the
     * report has not been seen yet (absence declared, never guessed). */
    uint8  FitVerdict;      /* 0 no-manifest, 1 matched, 2 silent, 3 denied, 4 stale */
    uint8  FitPad0[3];        /* explicit EDS pad before the masks          */
    uint32 FitDeclaredBits;   /* frame rows the world declares              */
    uint32 FitStreamedBits;   /* frame rows the bus streamed                */
    uint32 FitSilentBits;     /* claimed and never streamed (absence, named)*/
    uint32 FitDeniedBits;     /* streamed and denied (alarm)                */
    uint32 FitBuiltHash;      /* registry digest the firmware was built with*/
    uint32 FitWorldHash;      /* registry digest the world runs             */
    /* Presence bytes, in sim/parts.py fit_type_list order (sorted). The
     * ORDER is the contract and the test gate pins these names against it;
     * 0 UNFITTED, 1 FITTED, 255 UNKNOWN (no fit report heard yet). */
    uint8  FittedCamera;
    uint8  FittedCoarseSunSensor;
    uint8  FittedFuelTank;
    uint8  FittedGpsReceiver;
    uint8  FittedMagnetometer;
    uint8  FittedPower;
    uint8  FittedReactionWheels;
    uint8  FittedStarTracker;
    uint8  FittedPad;         /* explicit EDS pad before the ages           */
    /* Per-source staleness age, in whole world frames: newest known
     * frame minus the source's own last frame, computed on the 1 Hz HK wake
     * - a heartbeat independent of the sources it judges, because a silent
     * feed cannot report its own silence. The whole set shares one clock
     * (AgeMaxFrame): all ages frozen while HK keeps flowing means the WORLD
     * is silent, not one instrument - the frozen-mirror diagnosis, now
     * onboard. A source never seen ages as the sentinel 0xFFFFFFFF. */
    uint32 AgeSensorTicks;
    uint32 AgeOnboardTicks;
    uint32 AgeFitTicks;
    uint32 AgeMaxFrame;       /* the frame the ages were measured against   */
} __attribute__((packed)) ObcHk_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    ObcHk_Payload_t           Payload;
} ObcHkTlm_t;

/* Compile-time wire contract: payload sizes exactly as codegen emits them in
 * the COSMOS defs (sensor/torque 40 B payloads, fcs hk 120 B with its pads). */
_Static_assert(sizeof(BskSensorFrame_Payload_t) == 40, "SensorFrame payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskOnboardState_Payload_t) == 128, "OnboardState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskNavState_Payload_t) == 64, "NavState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskFuelState_Payload_t) == 48, "FuelState payload drift vs bsk_link.xml");

/* BSK_LINK/ContactState: the ground access verdict, sampled onto the bus by
 * the world (union across the stations this vehicle references). Infrastructure
 * on the wire: no onboard app reads it - a real radio in a real blackout knows
 * nothing either. Visible rides as uint64 so every field stays an 8-byte
 * scalar; the whole frame is LE doubles. */
typedef struct
{
    double   SimTimeS;         /* sim time [s]                       */
    uint64   Frame;            /* sim frame counter                  */
    uint64   Visible;          /* 1 = a referenced station is up     */
    double   BestElevationDeg; /* best-station elevation, deg        */
    double   SlantRangeKm;     /* slant range to that station [km]   */
    double   CnrDb;            /* downlink CNR [dB]; 0 = no RF       */
    double   MarginDb;         /* CNR minus declared floor [dB]      */
    double   RxPowerDbw;       /* received power at site [dBW]       */
    double   FsplDb;           /* free-space path loss [dB]          */
    uint64   DarkCode;         /* 0 LINK / 1 BELOW HORIZON / 2 BELOW MARGIN */
} __attribute__((packed)) BskContactState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t    TelemetryHeader;
    BskContactState_Payload_t    Payload;
} BskContactStateTlm_t;

/* BSK_LINK/PowerState: the electrical budget, sampled onto the bus by the
 * world from the plant's own module books (battery level and net, panel
 * watts, each load side). Basilisk sign law rides unchanged: a LOAD is
 * negative, so array + housekeeping + wheels sums to the net. Read-only
 * aboard: no app reads it (subscribers = []); the craft flies on watts it
 * cannot see and the OPERATOR keeps the books. */
typedef struct
{
    double   SimTimeS;           /* sim time [s]                       */
    uint64   Frame;              /* sim frame counter                  */
    double   BatteryLevelFrac;   /* stored charge / capacity [-]       */
    double   NetPowerW;          /* battery net [W]; positive = charge */
    double   ArrayW;             /* panel output [W]; 0.0 in shadow    */
    double   HousekeepingW;      /* constant bus load [W]; negative    */
    double   WheelsW;            /* wheel loads summed [W]; negative   */
} __attribute__((packed)) BskPowerState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t    TelemetryHeader;
    BskPowerState_Payload_t      Payload;
} BskPowerStateTlm_t;

_Static_assert(sizeof(BskContactState_Payload_t) == 80, "ContactState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskPowerState_Payload_t) == 56, "PowerState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskTorqueCmd_Payload_t) == 40, "TorqueCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskStepAck_Payload_t) == 24, "StepAck payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskFitState_Payload_t) == 52, "FitState payload drift vs bsk_link.xml");
_Static_assert(sizeof(FcsSetGain_Payload_t) == 32, "SetGain payload drift vs fcs.xml");
/* The 24-byte pre-stamp form stays legal on the wire (apply on arrival);
 * see FCS_HandleSetGain for the two accepted lengths. */
#define FCS_SET_GAIN_LEGACY_LEN 24
_Static_assert(sizeof(FcsSetWheelLimit_Payload_t) == 8, "SetWheelLimit payload drift vs fcs.xml");
_Static_assert(sizeof(FcsSetAuthority_Payload_t) == 16, "SetAuthority payload drift vs fcs.xml");
_Static_assert(sizeof(FcsHkTlm_Payload_t) == 184, "FCS HK payload drift vs fcs.xml");
_Static_assert(sizeof(ObcHk_Payload_t) == 141, "OBC HK payload drift vs obc.xml");
_Static_assert(sizeof(CamSetConfig_Payload_t) == 16, "SetConfig payload drift vs cam.xml");
_Static_assert(sizeof(CamHkTlm_Payload_t) == 48, "CAM HK payload drift vs cam.xml");
_Static_assert(sizeof(BskCamConfig_Payload_t) == 48, "CamConfig payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskBurnCmd_Payload_t) == 56, "BurnCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(FcsBurn_Payload_t) == 40, "Burn payload drift vs fcs.xml");
_Static_assert(sizeof(BskCamStorage_Payload_t) == 96, "CamStorage payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskCamState_Payload_t) == 64, "CamState payload drift vs bsk_link.xml row");
_Static_assert(sizeof(BskImageChunkHeader_t) == 24, "IMG chunk header drift vs sim framing");

/* gs_tcp ground command count (COMMAND-COUNT). The three command structs are
 * payloadless BY LAW (gs_tcp.xml): the resync baseline rides the frame's own
 * GCC tag, so the packet that re-baselines the window cannot contradict it.
 * The row is the bridge's first telemetry and the operator's only window into
 * the count: read Vcc here before resyncing, never from memory. */
typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} GsTcpNoopCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} GsTcpSendVccCmd_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} GsTcpResyncCmd_t;

typedef struct
{
    uint32 Vcc;            /* last ground count accepted (28 bits)         */
    uint32 Accepted;       /* stamped frames obeyed since boot             */
    uint32 RejectedTagged; /* stamped frames refused: count was not VCC+1  */
    uint32 RejectedBare;   /* unnumbered frames refused (unnumbered sender) */
    uint32 StationNext;    /* the station's count, MODELLED: what an orderly */
                           /* station would be writing right now           */
    uint32 GccStation;     /* bare refusals the model calls in-sequence    */
    uint32 GccLost;        /* refusals a stamper would not have saved      */
    uint32 LastBadGcc;     /* offending count of the newest refusal        */
    uint16 LastBadMsgId;   /* message id of the newest refusal             */
    uint16 Resyncs;        /* rebaselines granted since boot               */
    uint32 MetSecsAtBoot;  /* MET when this boot's window opened           */
    uint8  Enforcement;    /* 1 = strict (accept iff gcc == vcc + 1)       */
} __attribute__((packed)) GsTcpVccTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    GsTcpVccTlm_Payload_t     Payload;
} GsTcpVccTlm_t;

_Static_assert(sizeof(GsTcpVccTlm_Payload_t) == 41, "VccTlm payload drift vs gs_tcp.xml");

#endif /* ORRERY_BUS_MSG_H */
