/*
 * Software bus structs for the Basilisk link frames and the orrery apps' commands and telemetry.
 *
 * The EDS packages in orrery_defs/eds own the byte layout. Every payload is packed and its
 * size is pinned by a _Static_assert, so a layout change fails the build.
 */
#ifndef ORRERY_BUS_MSG_H
#define ORRERY_BUS_MSG_H

#include <string.h>

#include "cfe_msg_hdr.h"
#include "orrery_part_topicids.h"

/* BSK_LINK/SensorFrame: body rate from the simulation. */
typedef struct
{
    double   SimTimeS;   /* sim time [s]                        */
    double   OmegaBnB[3]; /* body rate [rad/s]                  */
    uint64   Frame;      /* sim frame counter                   */
} __attribute__((packed)) BskSensorFrame_Payload_t;

/* Coarse sun sensors in BSK_LINK/OnboardState (CssCos arraySize in bsk_link.xml). */
#define ORRERY_CSS_COUNT 4

/* Wheel slots in BSK_LINK/OnboardState, generated from registry/parts.toml. */
#define ORRERY_MAX_WHEELS CFE_MISSION_BSK_LINK_MAX_WHEELS

/* Magnetorquer slots in DipoleCommand, TorquerState and FCS HK (registry wire size). */
#define ORRERY_MAX_TORQUERS CFE_MISSION_BSK_LINK_MAX_TORQUERS

/* PDU switch slots in PduState and EPS housekeeping (registry wire size). */
#define ORRERY_MAX_SWITCHES CFE_MISSION_BSK_LINK_MAX_SWITCHES

/* Heater slots in THERMAL.Setpoints and THERMAL housekeeping. */
#define ORRERY_MAX_HEATERS 4

/* BSK_LINK/OnboardState: wheel, star tracker, CSS and magnetometer readings. */
typedef struct
{
    double   SimTimeS;     /* sim time [s]                           */
    uint64   Frame;        /* sim frame counter                      */
    uint64   WheelCount;   /* filled WheelSpeeds slots               */
    double   WheelSpeeds[ORRERY_MAX_WHEELS]; /* spin-axis speeds, scenario order [rad/s] */
    double   StQuatBn[4];  /* ST quaternion, scalar-first            */
    double   CssCos[ORRERY_CSS_COUNT]; /* CSS cosine outputs [-]     */
    double   MagB[3];      /* measured field, body frame [T]         */
} __attribute__((packed)) BskOnboardState_Payload_t;

/* BSK_LINK/NavState: modelled GNSS receiver fix, with the simulation's seeded error model applied. */
typedef struct
{
    double   SimTimeS;        /* sim time [s]                        */
    uint64   Frame;           /* sim frame counter                   */
    double   RBnN[3];         /* receiver position fix, inertial [m] */
    double   VBnN[3];         /* receiver velocity fix, inertial [m] */
} __attribute__((packed)) BskNavState_Payload_t;

/* BSK_LINK/FuelState: tank state for the ground; no onboard app reads it.
 * Counts are doubles because the whole frame is little-endian doubles. */
typedef struct
{
    double   SimTimeS;        /* sim time [s]                        */
    uint64   Frame;           /* sim frame counter                   */
    double   FuelRemainingKg; /* tank mass now; NaN = no tank data   */
    double   FuelSpentKg;     /* declared load minus remaining [kg]  */
    double   TicksStarved;    /* world ticks withheld for a dry tank */
    double   TicksThrottled;  /* world ticks squeezed to fit the tank*/
} __attribute__((packed)) BskFuelState_Payload_t;

/* BSK_LINK/TorqueCommand: body torque commanded by the flight software. */
typedef struct
{
    double   SimTimeS;      /* sim time of the source frame [s] */
    double   TorqueSumB[3]; /* commanded body torque [N m]      */
    uint64   Frame;         /* source frame counter             */
} __attribute__((packed)) BskTorqueCmd_Payload_t;

/* BSK_LINK/StepAck: lockstep ack; the simulation holds its next step until the ack for its last frame arrives. */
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

/* BSK_LINK/EquipmentState: installed-equipment report, published by bsk_link when any field
 * other than SimTimeS and Frame changes, so obc_hk can mirror it into housekeeping. */
typedef struct
{
    double   SimTimeS;      /* sim time of the tick that carried it [s]   */
    uint64   Frame;         /* sim frame counter (ages measure in these)  */
    uint8    Result;       /* BSK_Link_EquipmentStatus_t (0..4)               */
    uint8    AlignPad[3];   /* explicit EDS pad, not a compiler pad       */
    uint32   DeclaredBits;  /* frame rows the world declares              */
    uint32   StreamedBits;  /* frame rows the bus actually streamed       */
    uint32   SilentBits;    /* declared and never streamed                */
    uint32   DeniedBits;    /* streamed but not declared (alarm)          */
    uint32   BuiltHash;     /* registry digest this firmware was built with */
    uint32   WorldHash;     /* registry digest the simulation started with */
    uint64   DeclaredTypes; /* hardware presence mask (equipment_type_list order) */
} __attribute__((packed)) BskEquipmentState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskEquipmentState_Payload_t     Payload;
} BskEquipmentStateTlm_t;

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

/* FCS ground commands: function codes on FCS_CMD_MID; argument-bearing commands have their own MIDs. */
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

/* FCS_SET_AUTHORITY: enter Mode starting at sensor frame ApplyFrame, so the switch
 * lands on a known frame rather than on arrival. ENABLE/DISABLE remain on-arrival forms. */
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

/* FCS_CFDP_DOWN: ask CF to downlink one onboard file; FCS relays it as a CF TX_FILE.
 * There is no keep flag: a downlink request never deletes the onboard file. */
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
 * Copies of CF's published message layouts, so mission code does not include CF's private headers. */

/* CF expects the TX_FILE payload in target-native byte order. */
#define CF_TX_FILE_CC 2 /* pinned by cf.xml's TxFileCmd subtype (cFS/apps/cf/eds) */

typedef struct
{
    uint8  CfdpClass;   /* CF numbering: 0 = class 1, 1 = class 2      */
    uint8  Keep;        /* 1 keeps the onboard file; requests never delete */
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

/* CF end-of-transaction telemetry (CF_EotPacket_t): nine native u32s, then two 64-byte names.
 * The telemetry header is 16 bytes. */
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

/* FCS housekeeping. Field order and explicit pads mirror FCS/HkTlm_Payload. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  Mode; /* 0 disabled, 1 enabled, 2 safe (supervisor latch), 3 detumble */
    uint8  Unused;
    uint32 SensorFramesReceived;
    uint32 TorqueCommandsIssued;
    uint32 SensorFramesBadLen;
    double LastSimTimeS;
    double LastTorqueB[3];
    double Kp[3];
    uint32 OnboardFramesReceived; /* knowledge frames ingested         */
    uint32 WheelCount;            /* installed wheels                    */
    double WheelLimit;            /* supervisor trip threshold [rad/s]   */
    double WheelSpeeds[ORRERY_MAX_WHEELS]; /* latest wheel feedback [rad/s] */
    double SunCosine;             /* max CSS cosine seen [-]             */
    /* Burn counters as fcs commanded them; the applied impulse is simulation truth. */
    uint8  BurnState;             /* 0 idle, 1 burning                   */
    uint8  PropArmed;             /* 1 while a PROP_ARM is valid         */
    uint8  BurnPad[2];            /* explicit EDS pad before the counters */
    uint32 BurnCommandsAccepted;
    uint32 BurnCommandsRefused;   /* BURN and BURNSTOP refusals          */
    uint32 BurnFramesForwarded;
    double BurnImpulseReported;    /* sum of forwarded force x thrust time [N s] */
    double LastBurnForceN;
    uint64 LastBurnId;
    double LastBurnAxisB[3];
    /* Which tables are in force: CRC of each active buffer and updates since boot. */
    uint32 GainsCrc;
    uint32 LimitsCrc;
    uint32 GainsUpdates;
    uint32 LimitsUpdates;
    uint32 TableRejects;          /* table images the validators refused */
    uint8  PointingMode;          /* mode id the simulation reports, 0 none */
    uint8  PointingState;         /* FCS_POINTING_* slew supervision      */
    uint8  PointingPad[2];        /* explicit EDS pad                     */
    uint32 PointingAccepted;      /* requests the simulation applied      */
    uint32 PointingRefused;       /* requests fcs or the simulation refused */
    /* Magnetorquers: B-dot detumble and wheel unloading. */
    uint8  TorquerCount;          /* rods the vehicle carries             */
    uint8  UnloadState;           /* 0 idle, 1 unloading                  */
    uint8  MomentumPad[2];        /* explicit EDS pad                     */
    uint32 DipoleFramesSent;
    uint32 DetumbleEntries;
    uint32 UnloadsStarted;
    uint32 UnloadsCompleted;
    uint32 MomentumCrc;
    uint32 MomentumUpdates;
    double WheelMomentumNms;      /* |wheel momentum| [N m s]             */
    double WheelMomentumB[3];     /* wheel momentum, body frame [N m s]   */
    double BodyRateDps;           /* |measured body rate| [deg/s]         */
    double DipoleCmd[ORRERY_MAX_TORQUERS]; /* last commanded dipoles [A m^2] */
} __attribute__((packed)) FcsHkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    FcsHkTlm_Payload_t        Payload;
} FcsHkTlm_t;

/* CAM ground commands. RenderRateS must be > 0: vizInterface divides by it. */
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

/* CAM housekeeping: the commanded state; the simulation reports the applied state in CamState. */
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
    uint32 SnapshotCmds;        /* SNAP commands accepted; compare CamState.Snapshots */
    uint8  TailPad[4];          /* explicit EDS pad keeps the payload 8-aligned */
} __attribute__((packed)) CamHkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    CamHkTlm_Payload_t        Payload;
} CamHkTlm_t;

/* BSK_LINK/CamConfig: one accepted camera command, sent by bsk_link to the simulation.
 * Pulse is 1 only on the frame carrying a snapshot trigger, so a resent frame never captures twice. */
typedef struct
{
    double   SimTimeS;   /* sim time at the command [s]       */
    uint64   Frame;      /* sim frame the command rode         */
    uint64   CameraId;   /* the [[camera]] to configure        */
    uint64   Shutter;    /* 1 open, 0 closed                   */
    double   RenderRateS;/* image interval [s], ground unit    */
    uint64   Pulse;      /* 1: snapshot trigger on this frame  */
} __attribute__((packed)) BskCamConfig_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskCamConfig_Payload_t    Payload;
} BskCamConfigTlm_t;

/* BSK_LINK/BurnCommand: one tick of an accepted burn; each frame thrusts for ThrustS and is applied once. */
typedef struct
{
    double   SimTimeS;   /* sim time at the command [s]        */
    double   ForceN;     /* thrust magnitude this tick [N]      */
    double   AxisB[3];   /* unit thrust axis, body frame        */
    uint64   Frame;      /* sim frame the command rode          */
    uint64   BurnId;     /* burn ordinal, matches fcs HK        */
    double   ThrustS;    /* thrust time within this tick [s]    */
} __attribute__((packed)) BskBurnCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskBurnCmd_Payload_t      Payload;
} BskBurnCmdTlm_t;

/* BSK_LINK/ControlModeCommand: hand one simulation control mode's effector to the controller or the ground.
 * Applied once per frame, so a lost frame leaves the mode unchanged. */
typedef struct
{
    double   SimTimeS;   /* sim time at the handover [s]   */
    uint64   Frame;      /* sim frame the handover rode     */
    uint64   ControlMode;        /* 1 pointing, 2 station-keeping   */
    uint64   Owner;      /* 1 controller, 2 ground          */
} __attribute__((packed)) BskControlModeCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskControlModeCmd_Payload_t       Payload;
} BskControlModeCmdTlm_t;

/* BSK_LINK/PointingCommand: one pointing-mode request, applied once at the tick boundary it rides. */
typedef struct
{
    double SimTimeS;   /* sim time the request rode [s]              */
    uint64 Frame;      /* sim frame the request rode                 */
    uint64 Seq;        /* fcs request number, echoed by GuidanceState */
    uint64 ModeId;     /* 1-based in scenario order                  */
    uint64 ParamCount; /* 0, or every slot the mode has              */
    double Params[6];  /* values in the mode's slot order            */
} __attribute__((packed)) BskPointingCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskPointingCmd_Payload_t  Payload;
} BskPointingCmdTlm_t;

/* BSK_LINK/GuidanceState: the active mode and Basilisk's tracking error, one row per tick. */
typedef struct
{
    double SimTimeS;       /* sim time [s]                                    */
    uint64 Frame;          /* sim frame counter                               */
    uint64 ActiveMode;     /* mode id the controller follows                  */
    double TimeInModeS;    /* since the mode was entered [s]                  */
    double AttErrorDeg;    /* attitude error angle [deg]                      */
    double RateErrorDps;   /* rate error norm [deg/s]                         */
    uint64 ReferenceValid; /* 1 when the guidance output is written and finite */
    uint64 Saturated;      /* 1 when a wheel is at its torque or speed limit  */
    uint64 Engaged;        /* 1 when the onboard controller drives the wheels */
    uint64 LastSeq;        /* last request the simulation handled             */
    uint64 LastResult;     /* 0 none, 1 applied, 2 refused                    */
} __attribute__((packed)) BskGuidanceState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t  TelemetryHeader;
    BskGuidanceState_Payload_t Payload;
} BskGuidanceStateTlm_t;

/* BSK_LINK/DipoleCommand: one tick of magnetorquer dipoles, applied for that tick only. */
typedef struct
{
    double SimTimeS;                     /* sim time the command rode [s] */
    uint64 Frame;                        /* sim frame the command rode    */
    uint64 RodCount;                     /* filled Dipoles slots          */
    double Dipoles[ORRERY_MAX_TORQUERS]; /* per rod, scenario order [A m^2] */
} __attribute__((packed)) BskDipoleCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskDipoleCmd_Payload_t    Payload;
} BskDipoleCmdTlm_t;

/* BSK_LINK/ThermalState: one temperature gauge's report. */
typedef struct
{
    double SimTimeS; /* sim time [s]                   */
    uint64 Frame;    /* sim frame counter              */
    uint64 GaugeId;  /* 1-based gauge index            */
    double TempC;    /* the gauge's report [deg C]     */
} __attribute__((packed)) BskThermalState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskThermalState_Payload_t Payload;
} BskThermalStateTlm_t;

/* BSK_LINK/PduState: switch positions and currents, the undervoltage cutoff, bus voltage. */
typedef struct
{
    double SimTimeS;
    uint64 Frame;
    uint64 SwitchCount;
    uint64 OnMask;      /* bit n: switch n closed                       */
    uint64 TrippedMask; /* bit n: opened by the undervoltage cutoff     */
    uint64 FaultedMask; /* bit n: switch n carries an injected fault    */
    uint64 Undervoltage;
    uint64 CutoffTrips;
    double BusVoltageV;
    double SocFrac;
    double NetPowerW;
    double SwitchCurrentA[ORRERY_MAX_SWITCHES];
    uint64 CommandsApplied;
    uint64 CommandsRefused;
} __attribute__((packed)) BskPduState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskPduState_Payload_t     Payload;
} BskPduStateTlm_t;

/* BSK_LINK/PduCommand: open or close one switch (eps -> bsk_link -> sim). */
#define ORRERY_PDU_SOURCE_GROUND     1u
#define ORRERY_PDU_SOURCE_SHED       2u
#define ORRERY_PDU_SOURCE_RESTORE    3u
#define ORRERY_PDU_SOURCE_THERMOSTAT 4u

typedef struct
{
    double SimTimeS; /* sim time of the newest sensor frame eps had seen [s] */
    uint64 Frame;    /* that frame                                           */
    uint64 Switch;   /* 1-based slot                                         */
    uint64 State;    /* 0 off, 1 on                                          */
    uint64 Source;   /* ORRERY_PDU_SOURCE_*                                  */
} __attribute__((packed)) BskPduCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskPduCmd_Payload_t       Payload;
} BskPduCmdTlm_t;

/* EPS_SWITCH: the ground's switch command. Action 0 off, 1 on, 2 arm an essential switch. */
#define EPS_ACTION_OFF 0u
#define EPS_ACTION_ON  1u
#define EPS_ACTION_ARM 2u

typedef struct
{
    uint8 Switch; /* 1-based slot */
    uint8 Action;
    uint8 Pad[6];
} __attribute__((packed)) EpsSwitch_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    EpsSwitch_Payload_t     Payload;
} EpsSwitchCmd_t;

/* EPS_SWITCH_REQ: an onboard app asks eps to move a switch. */
typedef struct
{
    uint8  Switch;    /* 1-based slot                            */
    uint8  State;     /* 0 off, 1 on                             */
    uint8  Requester; /* ORRERY_PDU_SOURCE_*                     */
    uint8  Pad[5];
    uint64 Frame;     /* sensor frame the request was decided on */
} __attribute__((packed)) EpsSwitchReq_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    EpsSwitchReq_Payload_t  Payload;
} EpsSwitchReqCmd_t;

/* THERMAL_SET_CONTROL: put one heater under its thermostat (AUTO) or the ground (MANUAL). */
typedef struct
{
    uint8 Heater;  /* 1-based slot          */
    uint8 Control; /* 0 manual, 1 auto      */
    uint8 Pad[6];
} __attribute__((packed)) ThermalSetControl_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t     CommandHeader;
    ThermalSetControl_Payload_t Payload;
} ThermalSetControlCmd_t;

/* Time-sync ground commands (bsk_link). In FOLLOW each sensor frame sets MET and TIME SET is refused;
 * in FREEZE the frame leaves the clock alone and TIME SET is accepted, forward only. */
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
    uint8 Mode;          /* 0 FOLLOW (frame sets MET), 1 FREEZE (ground sets) */
} __attribute__((packed)) BskTimeSync_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t   CommandHeader;
    BskTimeSync_Payload_t     Payload;
} BskTimeSyncCmd_t;

_Static_assert(sizeof(BskTimeSync_Payload_t) == 1, "TimeSync payload drift vs bsk_link.xml");

/* MODULE COMMAND (ground -> bsk_link): values for one [[commands.<vehicle>]] set. bsk_link checks
 * it and forwards BskModuleCommand_Payload_t to the simulation, stamped with the newest frame. */
#define BSK_LINK_MODULE_COMMAND_SETS 8u

typedef struct
{
    uint8  SetId;                                         /* 1-based in the scenario's order */
    uint8  ValueCount;                                    /* values filled in Values         */
    uint8  Pad[6];
    double Values[CFE_MISSION_BSK_LINK_MAX_MODULE_VALUES]; /* field order; unfilled are zero  */
} __attribute__((packed)) BskModuleCommandReq_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t       CommandHeader;
    BskModuleCommandReq_Payload_t Payload;
} BskModuleCommandCmd_t;

typedef struct
{
    double SimTimeS;                                      /* newest sensor frame's time [s] */
    uint64 Frame;                                         /* that frame                     */
    uint64 SetId;
    uint64 ValueCount;
    double Values[CFE_MISSION_BSK_LINK_MAX_MODULE_VALUES];
} __attribute__((packed)) BskModuleCommand_Payload_t;

_Static_assert(sizeof(BskModuleCommandReq_Payload_t) == 264, "ModuleCommandRequest payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskModuleCommand_Payload_t) == 288, "ModuleCommand payload drift vs bsk_link.xml");

/* SC wakeup (bsk_link -> sc, internal): sent on each sensor frame with that frame's simulation time,
 * so ATS timing follows the simulation rather than the wall clock between frames.
 * Mirrors sc's SC_WakeupCmd_t: 8-byte command header, then CFE_TIME_SysTime_t. */
typedef struct
{
    uint32 Seconds;    /* whole seconds of the frame's simulation time       */
    uint32 Subseconds; /* fractional part [2^-32 s]                          */
} __attribute__((packed)) ScWakeup_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    ScWakeup_Payload_t      Payload;
} ScWakeupCmd_t;

_Static_assert(sizeof(ScWakeupCmd_t) == 16, "SC wake mirror drifted from sc's published 16-byte command");

/* FCS/BurnPayload: ground burn request in newtons and seconds; the axis is normalized onboard. */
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

/* FCS/SetControlModePayload: enable or disable one simulation control mode (1 pointing via wheels,
 * 2 station-keeping via thrusters) from sensor frame ApplyFrame; 0 = on arrival. */
typedef struct
{
    uint8  ControlMode;         /* 1 = pointing, 2 = station-keeping                */
    uint8  Mode;        /* 1 = ENABLE the mode, 2 = DISABLE it              */
    uint8  Pad[6];      /* explicit filler, the EDS declares it too          */
    uint64 ApplyFrame;  /* apply from sensor frames >= this; 0 = on arrival  */
} __attribute__((packed)) FcsSetControlMode_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
    FcsSetControlMode_Payload_t     Payload;
} FcsSetControlModeCmd_t;

/* FCS/SetPointingPayload: one pointing mode and its parameters in the mode's slot order. */
typedef struct
{
    uint8  ModeId;     /* 1-based in scenario order               */
    uint8  ParamCount; /* 0 keeps the mode's current parameters   */
    uint8  Pad[6];     /* explicit filler, the EDS declares it too */
    double Params[6];  /* values in the mode's slot order          */
} __attribute__((packed)) FcsSetPointing_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t  CommandHeader;
    FcsSetPointing_Payload_t Payload;
} FcsSetPointingCmd_t;

/* BSK_LINK/CamStorage: onboard image store status, owned by bsk_link, which writes /cf/img.
 * The capacity fields come from the scenario's [[store]] row (codegen/emit_store).
 * State: 0 nominal, 1 past the watermark, 2 full, 3 no recorder declared. */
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
    uint64  Generation;      /* store changes: files added or evicted     */
    uint64  FilesEvicted;    /* acknowledged files deleted to free space  */
    uint64  CapturesLost;    /* captures refused at a full recorder       */
    uint64  TransfersAcked;  /* files confirmed by an acknowledged transfer */
    uint8   State;           /* BSK_LINK_STORE_{NOMINAL,NEAR,FULL,UNCL}   */
    uint8   Pad[7];          /* explicit filler, the EDS declares it too  */
} __attribute__((packed)) BskCamStorage_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t  TelemetryHeader;
    BskCamStorage_Payload_t    Payload;
} BskCamStorageTlm_t;

/* BSK_LINK/CamState for cam app, which reads it without linking the EDS database. */
typedef struct
{
    double  SimTimeS;
    uint64  Frame;
    uint64  CameraId;
    uint64  Shutter;
    double  RenderRateS;
    uint64  Captured;
    uint64  FramesRecorded; /* store outlet sends */
    uint64  Snapshots;      /* snapshot captures delivered (CAM_CMD FC 2) */
} __attribute__((packed)) BskCamState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskCamState_Payload_t     Payload;
} BskCamStateTlm_t;

/* Image chunk header: orrery framing outside EDS, a packed 24-byte header then the data.
 * Must match struct.pack("<QQII") in sim/forge_scenario. */
typedef struct
{
    uint64 CamId;    /* the [[camera]] that captured it          */
    uint64 Capture;  /* capture ordinal since boot (1-based)     */
    uint32 Part;     /* 0-based index within this capture        */
    uint32 Total;    /* parts in this capture                    */
} __attribute__((packed)) BskImageChunkHeader_t;

/* OBC housekeeping (obc_hk). Field order and pads mirror OBC/HkTlm_Payload; all values come from the bus. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  FcsMode;           /* from the latest FCS_HK_TLM (0/1/2)          */
    uint8  Unused;
    uint32 SensorFramesSeen;  /* sensor frames seen on the bus              */
    uint32 OnboardFramesSeen;
    uint32 TorquePacketsSeen;
    uint32 FcsTorquesIssued;  /* issued counter mirrored from fcs HK         */
    uint32 WheelCount;        /* installed wheels in the latest onboard state */
    double LastSensorSimTimeS;
    double LastOnboardSimTimeS;
    double WheelSpeeds[ORRERY_MAX_WHEELS]; /* latest wheel feedback [rad/s] */
    double SunCosine;         /* max CSS cosine seen [-]                     */
    double MagFieldNormT;     /* |B| from the magnetometer [T]               */
    double MissionClockS;     /* CFE_TIME when a sensor frame was handled [s] */
    /* Installed-equipment report, mirrored from BSK_LINK/EquipmentState. */
    uint8  EquipmentStatus;      /* 0 no-manifest, 1 matched, 2 silent, 3 denied, 4 stale */
    uint8  EquipmentPad0[3];        /* explicit EDS pad before the masks          */
    uint32 EquipmentDeclaredBits;   /* frame rows the world declares              */
    uint32 EquipmentStreamedBits;   /* frame rows the bus streamed                */
    uint32 EquipmentSilentBits;     /* declared and never streamed                */
    uint32 EquipmentDeniedBits;     /* streamed but not declared (alarm)          */
    uint32 EquipmentBuiltHash;      /* registry digest the firmware was built with*/
    uint32 EquipmentWorldHash;      /* registry digest the simulation runs        */
    /* Presence bytes in sim/parts.py equipment_type_list order: 0 not installed, 1 installed,
     * 255 unknown (no report yet). */
    uint8  InstalledCamera;
    uint8  InstalledCoarseSunSensor;
    uint8  InstalledFuelTank;
    uint8  InstalledGpsReceiver;
    uint8  InstalledHinge;       /* hinged appendage presence                  */
    uint8  InstalledMagnetometer;
    uint8  InstalledPower;
    uint8  InstalledReactionWheels;
    uint8  InstalledStarTracker;
    uint8  InstalledThermal;     /* thermal gauge presence                     */
    uint8  InstalledPad;         /* explicit EDS pad before the ages           */
    /* Per-source age in frames (AgeMaxFrame minus the source's last frame), computed on the 1 Hz HK
     * wakeup. All ages frozen while HK flows means the simulation stopped. Never seen = 0xFFFFFFFF. */
    uint32 AgeSensorTicks;
    uint32 AgeOnboardTicks;
    uint32 AgeEquipmentTicks;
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
_Static_assert(sizeof(BskOnboardState_Payload_t) == 160, "OnboardState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskNavState_Payload_t) == 64, "NavState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskFuelState_Payload_t) == 48, "FuelState payload drift vs bsk_link.xml");

/* BSK_LINK/TransponderState: the transponder's view of the uplink carrier.
 * Every field is an 8-byte scalar. */
typedef struct
{
    double   SimTimeS;      /* sim time [s]                               */
    uint64   Frame;         /* sim frame counter                          */
    uint64   CarrierLock;   /* 1 = uplink receiver locked                 */
    uint64   ReceiverState; /* 0 NO SIGNAL / 1 ACQUIRING / 2 LOCKED       */
    double   CnrEstDb;      /* receiver CNR estimate [dB], with noise     */
    uint64   LockCount;     /* carrier lock acquisitions since start      */
} __attribute__((packed)) BskTransponderState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t        TelemetryHeader;
    BskTransponderState_Payload_t    Payload;
} BskTransponderStateTlm_t;

/* BSK_LINK/PowerState: electrical budget from the simulation, for the ground only.
 * Basilisk sign convention: loads are negative, so array + housekeeping + wheels = net. */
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

_Static_assert(sizeof(BskTransponderState_Payload_t) == 48, "TransponderState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskPowerState_Payload_t) == 56, "PowerState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskTorqueCmd_Payload_t) == 40, "TorqueCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskStepAck_Payload_t) == 24, "StepAck payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskEquipmentState_Payload_t) == 52, "EquipmentState payload drift vs bsk_link.xml");
_Static_assert(sizeof(FcsSetAuthority_Payload_t) == 16, "SetAuthority payload drift vs fcs.xml");
_Static_assert(sizeof(FcsHkTlm_Payload_t) == 356, "FCS HK payload drift vs fcs.xml");
_Static_assert(sizeof(ObcHk_Payload_t) == 167, "OBC HK payload drift vs obc.xml");
_Static_assert(sizeof(CamSetConfig_Payload_t) == 16, "SetConfig payload drift vs cam.xml");
_Static_assert(sizeof(CamHkTlm_Payload_t) == 48, "CAM HK payload drift vs cam.xml");
_Static_assert(sizeof(BskCamConfig_Payload_t) == 48, "CamConfig payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskBurnCmd_Payload_t) == 64, "BurnCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(FcsBurn_Payload_t) == 40, "Burn payload drift vs fcs.xml");
_Static_assert(sizeof(FcsSetControlMode_Payload_t) == 16, "SetControlMode payload drift vs fcs.xml");
_Static_assert(sizeof(BskControlModeCmd_Payload_t) == 32, "ControlModeCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(FcsSetPointing_Payload_t) == 56, "SetPointing payload drift vs fcs.xml");
_Static_assert(sizeof(BskPointingCmd_Payload_t) == 88, "PointingCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskGuidanceState_Payload_t) == 88, "GuidanceState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskDipoleCmd_Payload_t) == 72, "DipoleCommand payload drift vs bsk_link.xml");
/* BSK_LINK/PayloadState: the instrument and its partitioned storage. */
#define ORRERY_MAX_PARTITIONS CFE_MISSION_BSK_LINK_MAX_PARTITIONS

typedef struct
{
    double SimTimeS;
    uint64 Frame;
    uint64 Collecting; /* the instrument produced data on the last step      */
    uint64 Target;     /* partition being written, 1-based; 0 = none         */
    uint64 Powered;    /* the payload's PDU switch is closed                  */
    uint64 FailedMask; /* bit n: partition n+1 keeps no data                  */
    double DataRateBps;
    double StoredBits;
    double CapacityBits;
    double PartitionBits[ORRERY_MAX_PARTITIONS];
    uint64 CommandsApplied;
} __attribute__((packed)) BskPayloadState_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskPayloadState_Payload_t Payload;
} BskPayloadStateTlm_t;

/* BSK_LINK/PayloadCommand: start or stop collection, or free stored data (payload -> sim). */
#define ORRERY_PAYLOAD_STOP    0u
#define ORRERY_PAYLOAD_COLLECT 1u
#define ORRERY_PAYLOAD_FREE    2u

typedef struct
{
    double SimTimeS; /* sim time of the newest sensor frame the payload app had seen [s] */
    uint64 Frame;    /* that frame                                                    */
    uint64 Action;   /* ORRERY_PAYLOAD_*                                              */
    uint64 Target;   /* partition, 1-based                                            */
    double Bits;     /* data to free [bit] (FREE only)                                */
} __attribute__((packed)) BskPayloadCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    BskPayloadCmd_Payload_t   Payload;
} BskPayloadCmdTlm_t;

_Static_assert(sizeof(BskPayloadState_Payload_t) == 144, "PayloadState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskPayloadCmd_Payload_t) == 40, "PayloadCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskThermalState_Payload_t) == 32, "ThermalState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskPduState_Payload_t) == 168, "PduState payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskPduCmd_Payload_t) == 40, "PduCommand payload drift vs bsk_link.xml");
_Static_assert(sizeof(EpsSwitch_Payload_t) == 8, "EPS Switch payload drift vs eps.xml");
_Static_assert(sizeof(EpsSwitchReq_Payload_t) == 16, "EPS SwitchReq payload drift vs eps.xml");
_Static_assert(sizeof(ThermalSetControl_Payload_t) == 8, "THERMAL SetControl payload drift vs thermal.xml");
_Static_assert(sizeof(BskCamStorage_Payload_t) == 96, "CamStorage payload drift vs bsk_link.xml");
_Static_assert(sizeof(BskCamState_Payload_t) == 64, "CamState payload drift vs bsk_link.xml row");
_Static_assert(sizeof(BskImageChunkHeader_t) == 24, "IMG chunk header drift vs sim framing");

/* gs_tcp ground command counter. The commands carry no payload: RESYNC takes its baseline
 * from the frame's own GCC tag. */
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
    uint32 RejectedBare;   /* unnumbered frames refused                    */
    uint32 StationNext;    /* modelled next count of an in-sequence station */
    uint32 GccStation;     /* bare refusals the model calls in-sequence    */
    uint32 GccLost;        /* refusals a stamper would not have saved      */
    uint32 LastBadGcc;     /* offending count of the newest refusal        */
    uint16 LastBadMsgId;   /* message id of the newest refusal             */
    uint16 Resyncs;        /* rebaselines granted since boot               */
    uint32 MetSecsAtBoot;  /* MET when this boot's window opened           */
    uint8  Enforcement;    /* 1 = strict (accept iff gcc == vcc + 1)       */
    uint8  FilterPad[3];
    uint32 Filtered;       /* packets GS_TCP.Filter held back              */
    uint32 FilterUpdates;  /* GS_TCP.Filter images taken into force        */
    uint32 FilterCrc;      /* CRC of the GS_TCP.Filter image in force      */
} __attribute__((packed)) GsTcpVccTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    GsTcpVccTlm_Payload_t     Payload;
} GsTcpVccTlm_t;

_Static_assert(sizeof(GsTcpVccTlm_Payload_t) == 56, "VccTlm payload drift vs gs_tcp.xml");

/* FCS/MonTlm: the values LC watches. Field order mirrors fcs.xml. */
typedef struct
{
    uint32 Frame;            /* sensor frame (low 32 bits)                    */
    uint32 FcsMode;          /* 0 disabled, 1 enabled, 2 safe, 3 detumble     */
    uint32 WheelCount;       /* installed wheels                              */
    float  MaxWheelSpeed;    /* fastest wheel |speed| [rad/s]                 */
    float  AttErrorDeg;      /* attitude error against the reference [deg]    */
    float  RateErrorDps;     /* rate error against the reference [deg/s]      */
    uint32 PointingEngaged;  /* 1 while onboard control follows a reference   */
    uint32 PointingState;    /* FCS_POINTING_* state                          */
    uint32 ImuFrozenFrames;  /* consecutive frames with an unchanged body rate */
    uint32 OnboardAgeFrames; /* frames since the last onboard state           */
    float  CmdSilenceS;      /* sim time since a ground command was accepted [s] */
    float  BodyRateDps;      /* |measured body rate| [deg/s]                  */
    float  WheelMomentumNms; /* |wheel momentum - UnloadTargetNms| [N m s]    */
    uint32 UnloadArmed;      /* 1 when UNLOAD_START would start unloading     */
} __attribute__((packed)) FcsMon_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    FcsMon_Payload_t          Payload;
} FcsMonTlm_t;

_Static_assert(sizeof(FcsMon_Payload_t) == 56, "MonTlm payload drift vs fcs.xml");

/* LC_SAMPLE_AP, mirrored from lc's LC_SampleAPCmd_t so fcs builds without lc headers. */
typedef struct
{
    uint16 StartIndex;
    uint16 EndIndex;
    uint16 UpdateAge;
    uint16 Padding;
} OrreryLcSampleAp_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t    CommandHeader;
    OrreryLcSampleAp_Payload_t Payload;
} OrreryLcSampleApCmd_t;

/* LC_SET_AP_STATE, mirrored from lc's LC_SetAPStateCmd_t. */
#define ORRERY_LC_SET_AP_STATE_CC 3
#define ORRERY_LC_APSTATE_ACTIVE  1

typedef struct
{
    uint16 APNumber;
    uint16 NewAPState;
} OrreryLcSetApState_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t      CommandHeader;
    OrreryLcSetApState_Payload_t Payload;
} OrreryLcSetApStateCmd_t;

#endif /* ORRERY_BUS_MSG_H */
