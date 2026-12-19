/* bsk_link application global data and constants. */

#ifndef BSK_LINK_APP_H
#define BSK_LINK_APP_H

#include <stdbool.h>

#include "cfe.h"
#include "bsk_link_eds_defines.h"
#include "orrery_bus_msg.h"
#include "orrery_frames.h"

/**
 * \name Configuration \{ */

/** Basilisk sensor feed (Basilisk binds PUB); loopback reaches a host-side scenario. */
#define BSK_LINK_ZMQ_ENDPOINT "tcp://127.0.0.1:5580"

/** Basilisk command sink (Basilisk binds PULL); the only path for commands into the sim. */
#define BSK_LINK_ZMQ_CMD_ENDPOINT "tcp://127.0.0.1:5581"

/** ZMQ topic of the sensor frame; observability frames are registry rows in orrery_frames.h. */
#define BSK_LINK_SENSOR_TOPIC "SENSOR"
/** Boot handshake with the sim's equipment manifest; it has no MsgId and stays onboard. */
#define BSK_LINK_EQUIPMENT_TOPIC "EQUIPMENT"

/** ZMQ topic of the commanded torque (egress). */
#define BSK_LINK_CMD_TOPIC "CMD"

/** ZMQ topic of the lockstep step ack (egress); the sim holds its next step until it arrives. */
#define BSK_LINK_ACK_TOPIC "ACK"

/** ZMQ topic of the camera config (egress); fire-and-forget, never blocks the step. */
#define BSK_LINK_CAM_TOPIC "CAM"

/** ZMQ topic of the per-tick burn frame (egress); each frame applies exactly one tick of thrust. */
#define BSK_LINK_BURN_TOPIC "BURN"

/** ZMQ topic of a control mode change (egress); each frame is applied exactly once. */
#define BSK_LINK_CONTROL_MODE_TOPIC "MODE"

/** ZMQ topic of a pointing-mode request (egress); each frame is applied exactly once. */
#define BSK_LINK_POINTING_TOPIC "POINT"

/** ZMQ topic of one tick of magnetorquer dipoles (egress); each frame applies for one tick. */
#define BSK_LINK_DIPOLE_TOPIC "DIPOLE"

/** ZMQ topic of a PDU switch command (egress); each frame is applied exactly once. */
#define BSK_LINK_PDU_TOPIC "PDU"

/** ZMQ topic of a payload command (egress); each frame is applied exactly once. */
#define BSK_LINK_PAYLOAD_TOPIC "PAYLOAD"

/** ZMQ topic of a ground module command (egress); each frame is applied exactly once. */
#define BSK_LINK_MODULE_COMMAND_TOPIC "MODULE_CMD"

/** ZMQ topic of the watchdog state HS keeps (egress), sent ahead of every step ack. */
#define BSK_LINK_WATCHDOG_TOPIC "WATCHDOG"

/** Instructor app fault (ingress): the payload names the cFS app to delete, NUL-padded. */
#define BSK_LINK_SIM_FAULT_TOPIC      "SIM_FAULT"
#define BSK_LINK_SIM_FAULT_NAME_BYTES 20

/** Instructor memory upset (ingress): flips one bit of a table's active buffer. */
#define BSK_LINK_SIM_UPSET_TOPIC      "SIM_UPSET"
#define BSK_LINK_SIM_UPSET_NAME_BYTES 40

/** SIM_UPSET payload, little-endian: the table's full name, NUL-padded, the byte and the bit. */
typedef struct
{
    char   Table[BSK_LINK_SIM_UPSET_NAME_BYTES];
    uint32 Offset;
    uint8  Bit;
    uint8  Spare[3];
} BSK_Link_SimUpset_t;

/* Image bytes arrive on their own sensor-feed topic, sliced into chunks. */
#define BSK_LINK_IMG_TOPIC      "IMG"
#define BSK_LINK_IMG_SLICE_MAX  16384

/* Image store; dot-named files are internal and never listed. */
#define BSK_LINK_STORE_DIR        "/cf/img"
#define BSK_LINK_STORE_CATALOG     BSK_LINK_STORE_DIR "/.catalog"
#define BSK_LINK_STORE_CATALOG_PART BSK_LINK_STORE_DIR "/.catalog.part"

/** Store inventory for the ground, kept outside /cf/img and written via temp file and rename. */
#define BSK_LINK_STORE_MANIFEST      "/cf/manifest.txt"
#define BSK_LINK_STORE_MANIFEST_PART "/cf/manifest.part"
#define BSK_LINK_STORE_PATH_MAX   96 /* enough for the longest frame path + headroom */
#define BSK_LINK_STORE_WATERMARK  80 /* percent of either bound that warns ground */
#define BSK_LINK_STORE_NOMINAL    0
#define BSK_LINK_STORE_NEAR_FULL  1
#define BSK_LINK_STORE_FULL       2
#define BSK_LINK_STORE_UNASSIGNED  3 /* this vehicle declares no recorder: no bound */

/**
 * EDS identities of the sensor frame, compiled from the mission XML into orrery_eds_db. \{ */
#define BSK_LINK_SENSOR_TYPE EdsContainer_BSK_LINK_SensorFrame_DATADICTIONARY
#define BSK_LINK_SENSOR_TYPE_NAME "BSK_LINK/SensorFrame"
#define BSK_LINK_FIELD_SIMTIME "SimTimeS"
#define BSK_LINK_EQUIPMENT_TYPE_NAME "BSK_LINK/EquipmentManifest"
#define BSK_LINK_FIELD_DECLARED_BITS "DeclaredBits"
#define BSK_LINK_FIELD_REGISTRY_HASH "RegistryHash"
#define BSK_LINK_FIELD_OMEGA "OmegaBnB"
#define BSK_LINK_FIELD_FRAME "Frame"
#define BSK_LINK_OMEGA_AXES 3
/** \} */


/** Command pipe depth; lockstep queues two egress messages (torque, ack) per sensor frame. */
#define BSK_LINK_PIPE_DEPTH 8

/** Reader poll timeout, ms; matches ZMQ_RECONNECT_IVL. */
#define BSK_LINK_READER_WAIT_MS 250

/** Reader task stack and priority; keep in step with the bsk_link line in generate_startup.cmake. */
#define BSK_LINK_READER_STACK    131072
#define BSK_LINK_READER_PRIORITY 55

/* Largest TIME SET offset from the last frame's sim time accepted without a warning. */
#define BSK_LINK_TIME_SET_TOL_S 0.5

/* Largest MET error against the frame's sim time that FOLLOW leaves uncorrected [s]. */
#define BSK_LINK_TIME_SYNC_TOL_S 0.001

/** Emit one EVS event per N decoded sensor frames (plus the first) */
#define BSK_LINK_SENSOR_EVENT_EVERY 100

/** Emit one EVS event per N forwarded torque frames (plus the first) */
#define BSK_LINK_TORQUE_EVENT_EVERY 100

/** Egress PUSH send queue cap; sends fail with EAGAIN when full and count as drops. */
#define BSK_LINK_EGRESS_HWM 32

/** Max link frames consumed per main-loop pass (keeps the SB pipe responsive) */
#define BSK_LINK_DRAIN_BUDGET 16

/** Ticks to wait before reporting declared rows that have not streamed. */
#define BSK_LINK_EQUIPMENT_GRACE_TICKS 5

/** \} */

/* --------------------------------------------------------------------------
 */

/**
 * Observability frame message: header plus raw EDS container bytes. */
typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    uint8                     Payload[BSK_LINK_FRAME_MAX_PAYLOAD];
} BSK_Link_WorldFrameTlm_t;

/**
 * Equipment check result; only STALE stops the mission. */
typedef enum
{
    BSK_LINK_EQUIPMENT_UNKNOWN = 0, /* no manifest heard (a world without the frame) */
    BSK_LINK_EQUIPMENT_MATCHED,     /* declared == built == streaming                */
    BSK_LINK_EQUIPMENT_SILENT,      /* the manifest declares rows the bus never sent */
    BSK_LINK_EQUIPMENT_DENIED,      /* the bus sends rows the manifest denies        */
    BSK_LINK_EQUIPMENT_STALE        /* registry digest disagrees: refuse to fly      */
} BSK_Link_EquipmentStatus_t;

typedef struct
{
    CFE_SB_PipeId_t CmdPipe;

    uint32 SensorMsgCount;     /* sensor frames decoded from the feed            */
    uint32 MalformedMsgCount;  /* frames that failed EDS decode                  */
    uint32 TopicSkipCount;     /* frames on a topic other than SENSOR            */
    uint32 MsgRecvCount;       /* multipart messages taken off the socket        */
    uint32 ZmqConnectAttempts;
    uint32 SensorTlmPublishFail; /* SB publishes rejected (reported once)        */
    uint32 TorqueRecvCount;    /* torque commands taken off the bus              */
    uint32 TorqueFwdCount;     /* torque frames written to the sim               */
    uint32 TorqueDropCount;    /* egress queue full / send failed                */
    uint32 AckRecvCount;       /* step acks taken off the bus                    */
    uint32 AckFwdCount;        /* step acks written to the sim                   */
    uint32 AckDropCount;       /* ack egress failed: the sim stalls and aborts   */
    uint32 CamRecvCount;       /* cam configs taken off the bus                  */
    uint32 CamFwdCount;        /* cam configs written to the sim                 */
    uint32 CamDropCount;       /* wrong length or egress send failed             */
    uint32 BurnRecvCount;      /* burn frames taken off the bus (1 Hz while open)*/
    uint32 BurnFwdCount;       /* burn frames written to the sim (each = 1 tick) */
    uint32 BurnDropCount;      /* wrong length or egress failed: one tick lost   */
    uint32 ControlModeRecvCount;       /* mode change frames taken off the bus           */
    uint32 ControlModeFwdCount;        /* mode changes written to the sim                */
    uint32 ControlModeDropCount;       /* wrong length or egress failed: change lost     */
    uint32 PointingRecvCount;          /* pointing requests taken off the bus            */
    uint32 PointingFwdCount;           /* pointing requests written to the sim           */
    uint32 PointingDropCount;          /* wrong length or egress failed: request lost    */
    uint32 DipoleRecvCount;            /* dipole frames taken off the bus                */
    uint32 DipoleFwdCount;             /* dipole frames written to the sim (each = 1 tick) */
    uint32 DipoleDropCount;            /* wrong length or egress failed: one tick lost   */
    uint32 PduRecvCount;               /* PDU switch commands taken off the bus          */
    uint32 PduFwdCount;                /* PDU switch commands written to the sim         */
    uint32 PduDropCount;               /* wrong length or egress failed: command lost    */
    uint32 PayloadFwdCount;            /* payload commands written to the sim            */
    uint32 PayloadDropCount;           /* wrong length or egress failed: command lost    */
    uint32 ModuleCmdFwdCount;          /* ground module commands written to the sim      */
    uint32 ModuleCmdRejectCount;       /* refused by its checks, or egress failed        */
    /* Reassembly of the sim's IMG chunks into one open /cf/img file. */
    osal_id_t StoreFd;         /* OSAL id of the open .part, UNDEFINED idle    */
    uint64 StoreCam;           /* capture identity of the open stream            */
    uint64 StoreCapture;
    uint32 StoreNextPart;      /* part index the socket must produce next        */
    uint32 StoreTotal;
    uint64 StoreBytes;         /* bytes written to the open .part                */
    uint32 ImgChunkCount;      /* IMG frames taken off the socket                */
    uint32 ImgDropCount;       /* refused chunks (ordering, size, file errors)   */
    uint32 StorePublishFail;   /* CamStorage TLM rejected (reported once)        */
    uint64 FilesStored;        /* complete files under /cf/img since boot        */
    uint64 BytesStored;        /* payload bytes across those files               */
    /* Recorder bounds from the scenario's [[store]] rows (codegen/emit_store). */
    uint8  StoreAssigned;       /* 1: this vehicle ships a declared recorder      */
    uint64 StoreCapacityBytes;
    uint32 StoreCapacityFiles;
    uint32 StoreFilesNow;      /* complete files occupying the store right now   */
    uint64 StoreUsedBytes;
    uint64 StoreGeneration;    /* store changes (added or deleted)               */
    uint64 FilesEvicted;       /* acknowledged files deleted to make room        */
    uint64 CapturesLost;       /* captures refused because the store was full    */
    uint64 TransfersAcked;     /* files an acknowledged transfer proved received */
    uint8  StoreState;         /* BSK_LINK_STORE_{NOMINAL,NEAR,FULL}             */
    uint8  RefusedActive;      /* 1 while the current capture is refused         */
    uint64 RefusedCam;
    uint64 RefusedCapture;
    BskCamStorageTlm_t CamStorageTlm; /* the store index as published on the bus */
    uint32 TimeSyncCount;      /* STCF+MET corrections sent in FOLLOW              */
    uint32 SeqWakeCount;       /* sequencer wakes sent: one per sensor frame      */
    uint32 SeqWakeFail;        /* wakes the bus refused (first one is an EVS)     */
    uint32 WorldFrameCounts[BSK_LINK_FRAME_ROWS];      /* per registry row      */
    uint32 WorldFramePublishFail[BSK_LINK_FRAME_ROWS]; /* rejected, reported once */

    /* Equipment check: declared by the sim, built into this binary, and streaming on the bus. */
    uint32 EquipmentFrameCount;    /* manifests received since boot                  */
    uint32 EquipmentDeclaredBits;  /* last declared equipment mask                   */
    uint32 EquipmentStreamingBits; /* last derived streaming mask                    */
    uint32 EquipmentSilentBits;    /* declared, never seen                           */
    uint32 EquipmentDeniedBits;    /* seen, denied by the manifest                   */
    /* Per-instance ids: slot k covers the k-th id-carrying frame row. */
    uint32 EquipmentDeclaredIds[BSK_LINK_EQUIPMENT_ID_SLOTS]; /* ids declared per slot   */
    uint32 EquipmentStreamedIds[BSK_LINK_EQUIPMENT_ID_SLOTS]; /* ids seen in frames      */
    uint8  EquipmentIdSlot;        /* slot of the current id-level result            */
    uint32 EquipmentIdBits;        /* id mask of the current id-level result         */
    bool   EquipmentIdDenied;      /* the id-level result denies a stream            */
    uint32 EquipmentDeclaredHash;  /* registry digest the sim started with           */
    uint64 EquipmentDeclaredTypes; /* hardware presence mask; forwarded in
                              * EquipmentState, never checked against streams */
    uint8  EquipmentStatus;       /* BSK_Link_EquipmentStatus_t, for transitions only    */
    bool   EquipmentAbort;         /* firmware/registry mismatch: refuse to fly       */
    uint32 EquipmentRefusedTicks;  /* step ticks refused because of that abort       */

    /* Last decoded frame, for events, the sensor-frame MsgId and housekeeping. */
    double LastSimTimeS;
    double OmegaBnB[BSK_LINK_OMEGA_AXES];
    uint64 LastFrame;

    /* Time authority: FOLLOW (boot default) keeps MET on each frame's sim time and refuses
     * TIME SET; FREEZE gives MET to the ground and accepts TIME SET forward-only. */
    bool   TimeFollowFrame;
    bool   TimeFollowing; /* MET agreed with the frame at the last check */
    uint32 TimeSetCount;        /* accepted sets (any mode)                  */
    uint32 TimeSetRefusedCount; /* refused sets: mode, direction, or schema   */

    /* Bus telemetry for fcs and the downlink; one raw EDS container per registry row. */
    BskSensorFrameTlm_t SensorFrameTlm;
    BskEquipmentStateTlm_t    EquipmentStateTlm;   /* equipment report for obc_hk            */
    uint32              EquipmentStatePublishFail; /* rejected publishes (counted)    */
    BSK_Link_WorldFrameTlm_t WorldFrameTlm[BSK_LINK_FRAME_ROWS];
} BSK_LinkAppData_t;

extern BSK_LinkAppData_t BSK_LinkAppData;

/**
 * \brief Application entry point (startup table: BSK_LINK_AppMain). */
void BSK_LINK_AppMain(void);

#endif /* BSK_LINK_APP_H */
