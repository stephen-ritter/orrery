/*
 * bsk_link: Basilisk <-> cFS bridge application.
 *
 * Connects as a ZeroMQ SUB to the Basilisk scenario and decodes the sensor feed with
 * the mission's own EDS schema. The frames are the packed payload of
 * BSK_LINK/SensorFrame, and the database that describes them is the one edslink/
 * compiles from the same XML that codegen/eds2cosmos turns into the ground
 * definitions - so this app, the simulator and COSMOS cannot disagree about a field
 * order without the build failing.
 *
 * Wire format: ZMQ multipart, frame 1 the topic ("SENSOR"), frame 2 the EDS payload.
 * Payload fields are target-native little-endian, which is what the XML declares and
 * what EdsLib therefore reads here (see edslink/README.md for the measurement).
 */

#include "bsk_link_app.h"

#include <errno.h>
#include <stdio.h> /* snprintf, for naming fitted rows in an event line */
#include <stdlib.h>
#include <string.h>
#include <zmq.h>

#include "cfe.h"
#include "cfe_time_msg.h" /* TIME command structs + FC for the link timecode sync */
#include "bsk_link_events.h"
#include "edslib_binding_objects.h"
#include "edslib_displaydb.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
/* The store witness rides CF's MIDs (CF_CMD_MID, CF_EOT_TLM_MID): like cam
 * app's EOT witness, the header of MID constants reaches into CF's fsw/inc
 * (same pattern, same reason, see cam/CMakeLists.txt). Message layout stays
 * on the mission mirrors in orrery_bus_msg.h, never on CF's private structs. */
#include "cf_msgids.h"
/* The recorders this build ships, landed from the flying scenario's
 * [[store]] rows by codegen/emit_store. Empty table = no vehicle claims one. */
#include "orrery_store.h"

/* The compiled mission database, linked in whole-archive by this app's CMakeLists
 * (orrery_eds_db.a, produced by edslink/). Declared by name rather than included:
 * the generated database header is a build artifact, the symbol is the contract. */
extern const EdsLib_DatabaseObject_t ORRERY_DATABASE;

BSK_LinkAppData_t BSK_LinkAppData;

static void *BSK_LinkZmqContext  = NULL;
static void *BSK_LinkZmqSocket   = NULL;

/* Fleet addressing: resolved once at init from the host env, else the
 * compiled defaults - a real unit compiles its link in and has no env.
 * Copies, not pointers: the env is untrusted and may change under us. */
#define BSK_LINK_ENDPOINT_MAX 128
static char BSK_LinkSensorEndpoint[BSK_LINK_ENDPOINT_MAX] = BSK_LINK_ZMQ_ENDPOINT;
static char BSK_LinkCmdEndpoint[BSK_LINK_ENDPOINT_MAX]    = BSK_LINK_ZMQ_CMD_ENDPOINT;
static bool  BSK_LinkZmqConnected = false;

/* Egress (cFS -> sim) PUSH socket, kept separate from the SUB socket: a SUB
 * socket cannot write, and the two sides have different lifecycles - the
 * telemetry feed must reconnect invisibly, while a stalled command queue is
 * a condition worth counting. */
static void *BSK_LinkZmqPushSocket = NULL;

/*
 * Identity of BSK_LINK/SensorFrame inside the linked-in database. Resolved at startup
 * from its EDS name and cross-checked against the constant the generated header
 * derives from the same XML: the name is what a human reads in an EVS event, the
 * constant is what the compiler checked, and agreeing proves this app and the schema
 * were built from the same tree.
 */
static EdsLib_Id_t BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;

/*
 * Decode scratch space, allocated once at startup and reused every frame. EdsLib
 * reference-counts managed buffers and has no public release call, so allocating per
 * frame would leak one buffer per frame for the life of the app; a single buffer held
 * for the app's whole life has nothing to release. This app is single threaded.
 */
static EdsLib_Binding_Buffer_Content_t *BSK_LinkFrameBuffer = NULL;

/* Boot handshake: the FitManifest container, resolved like every other
 * inbound schema. The handshake is NOT a registry row (it is the link's own
 * control chatter, with no MsgId and no ground definition), so it has its own
 * id and buffer beside the sensor frame's. */
static EdsLib_Id_t                      BSK_LinkFitTypeId = EDSLIB_ID_INVALID;
static EdsLib_Binding_Buffer_Content_t *BSK_LinkFitBuffer = NULL;
static size_t                           BSK_LinkFitFrameSize = 0;

/* Wire length of one SensorFrame, straight out of the schema: a frame that is not
 * exactly this long cannot be this container, and saying so beats a decode error that
 * looks like corruption. */
static size_t BSK_LinkSensorFrameSize = 0;

/* World frames: observability parts no longer each own a triple of
 * statics - the generated registry table names them, and one array slot per
 * row holds what was once per-part ritual: resolved EDS identity, private
 * scratch buffer (decoding one frame must never scribble on another), and
 * the schema-derived wire length. */
static EdsLib_Id_t                      BSK_LinkWorldTypeIds[BSK_LINK_FRAME_ROWS];
static EdsLib_Binding_Buffer_Content_t *BSK_LinkWorldBuffers[BSK_LINK_FRAME_ROWS];

/* -------------------------------------------------------------------------- */

/**
 * Report a decode failure once, with the reason.
 *
 * A schema mismatch is a build-time fault, not a runtime condition: without this the
 * symptom is a silently dead link, which is the worst possible failure mode for a
 * telemetry path.
 */
static void BSK_Link_ReportDecodeFailure(const char *Where, size_t Size, size_t Expected)
{
    if (BSK_LinkAppData.MalformedMsgCount == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_DECODE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "link frame decode failed at %s (payload %u bytes, schema says %u)", Where,
                          (unsigned int)Size, (unsigned int)Expected);
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Read one scalar field out of a decoded container.
 *
 * Returns the EDS basic type of what it found, or EDSLIB_BASICTYPE_NONE when the
 * schema has no such field or it is not a scalar. During development a NONE means the
 * XML and this app have drifted apart, which is exactly the failure this decode path
 * exists to make loud.
 */
static EdsLib_BasicType_t BSK_Link_ReadScalar(const EdsLib_Binding_DescriptorObject_t *Frame, const char *Name,
                                              double *Out)
{
    EdsLib_DataTypeDB_EntityInfo_t    MemberInfo;
    EdsLib_Binding_DescriptorObject_t Field;
    EdsLib_GenericValueBuffer_t       Value;
    uint16                            SubIndex;

    if (EdsLib_DisplayDB_GetIndexByName(&ORRERY_DATABASE, Frame->EdsId, Name, &SubIndex) != EDSLIB_SUCCESS ||
        EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Frame->EdsId, SubIndex, &MemberInfo) != EDSLIB_SUCCESS)
    {
        return EDSLIB_BASICTYPE_NONE;
    }

    EdsLib_Binding_InitSubObject(&Field, Frame, &MemberInfo);
    memset(&Value, 0, sizeof(Value));
    if (EdsLib_Binding_LoadValue(&Field, &Value) != EDSLIB_SUCCESS)
    {
        return EDSLIB_BASICTYPE_NONE;
    }

    switch (Value.ValueType)
    {
        case EDSLIB_BASICTYPE_FLOAT:
            /* LoadValue stores floats in the union's FloatingPoint member (a long
             * double); reading fpdbl instead reinterprets the x87 mantissa bits as
             * a double - which for 5.0 is exactly -0.0. Verified live. */
            *Out = (double)Value.Value.FloatingPoint;
            return Value.ValueType;
        case EDSLIB_BASICTYPE_SIGNED_INT:
            *Out = (double)Value.Value.SignedInteger;
            return Value.ValueType;
        case EDSLIB_BASICTYPE_UNSIGNED_INT:
            *Out = (double)Value.Value.UnsignedInteger;
            return Value.ValueType;
        default:
            return EDSLIB_BASICTYPE_NONE;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Decode one BSK_LINK/SensorFrame payload.
 *
 * OmegaBnB is a Vector3 array, so it is walked element by element after the container
 * itself has been unpacked.
 */
static bool BSK_Link_DecodeSensorFrame(const void *Payload, size_t Size)
{
    EdsLib_Binding_DescriptorObject_t Frame;
    EdsLib_DataTypeDB_EntityInfo_t    MemberInfo;
    EdsLib_Binding_DescriptorObject_t Omega;
    uint16                            SubIndex;

    /*
     * A descriptor without a backing buffer cannot be unpacked into, which is exactly
     * what the first attempt here got wrong (silently: every frame failed to decode).
     * So attach the startup buffer, apply the EDS-declared defaults, and only then
     * unpack the wire bytes over it - the same order the EdsLib CPython binding uses.
     */
    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkSensorTypeId);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkFrameBuffer);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != BSK_LinkSensorFrameSize)
    {
        BSK_Link_ReportDecodeFailure("size", Size, BSK_LinkSensorFrameSize);
        return false;
    }

    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("unpack", Size, BSK_LinkSensorFrameSize);
        return false;
    }

    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_SIMTIME, &BSK_LinkAppData.LastSimTimeS) != EDSLIB_BASICTYPE_FLOAT)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_SIMTIME, Size, BSK_LinkSensorFrameSize);
        return false;
    }

    /* Frame is a counter, not a measurement: accept either integer width, reject
     * anything else, and never reinterpret the storage. */
    {
        double FrameValue = 0.0;
        if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_FRAME, &FrameValue) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_FRAME, Size, BSK_LinkSensorFrameSize);
            return false;
        }
        BSK_LinkAppData.LastFrame = (uint64)FrameValue;

        /* Learn the tick this craft rides, in sim time (frame-exact, no host
         * clock), and derive the pipe dwell from it: ONE PERIOD, clamped. The
         * first rule divided by ten, and the clock bench convicted it: at a 1 s
         * tick the dwell fell to 100 ms and the wake skew every frame consumer
         * inherits rose from the measured +0.12 s to +0.72..+0.84 s, sign
         * flipping run to run (one run read -0.90 s), which is a full tick of
         * drift on the quantity the SC arc schedules tags against. Fixed values
         * were tried to separate value from learning - 50, 100 and 250 ms all
         * failed the same way while 500 ms passed - so the harm is a dwell
         * SHORTER THAN THE TICK, not the learning: a pipe that times out two to
         * ten times per frame puts the link's per-pass work at a phase unrelated
         * to the frame it is supposed to be reading. One period still beats the
         * old flat 500 ms wherever the tick is faster than 0.5 s: fsw 0.1 dwells
         * 100 ms, not 500. See BSK_LINK_SB_DWELL_MIN_MS. */
        if ((BSK_LinkAppData.DwellPrevSimTimeS > 0.0) &&
            (BSK_LinkAppData.LastSimTimeS > BSK_LinkAppData.DwellPrevSimTimeS))
        {
            double PeriodMs = (BSK_LinkAppData.LastSimTimeS - BSK_LinkAppData.DwellPrevSimTimeS) * 1000.0;
            double Dwell    = PeriodMs;
            if (Dwell < (double)BSK_LINK_SB_DWELL_MIN_MS) Dwell = (double)BSK_LINK_SB_DWELL_MIN_MS;
            if (Dwell > (double)BSK_LINK_SB_DWELL_MAX_MS) Dwell = (double)BSK_LINK_SB_DWELL_MAX_MS;
            BSK_LinkAppData.SbDwellMs = (uint32)Dwell;
        }
        BSK_LinkAppData.DwellPrevSimTimeS = BSK_LinkAppData.LastSimTimeS;
    }

    if (EdsLib_DisplayDB_GetIndexByName(&ORRERY_DATABASE, Frame.EdsId, BSK_LINK_FIELD_OMEGA, &SubIndex) !=
        EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_OMEGA, Size, BSK_LinkSensorFrameSize);
        return false;
    }
    if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Frame.EdsId, SubIndex, &MemberInfo) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_OMEGA, Size, BSK_LinkSensorFrameSize);
        return false;
    }

    EdsLib_Binding_InitSubObject(&Omega, &Frame, &MemberInfo);
    for (uint16 Axis = 0; Axis < BSK_LINK_OMEGA_AXES; ++Axis)
    {
        EdsLib_DataTypeDB_EntityInfo_t    ElemInfo;
        EdsLib_Binding_DescriptorObject_t Elem;
        EdsLib_GenericValueBuffer_t       Value;

        if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Omega.EdsId, Axis, &ElemInfo) != EDSLIB_SUCCESS)
        {
            BSK_Link_ReportDecodeFailure("OmegaBnB[]", Size, BSK_LinkSensorFrameSize);
            return false;
        }
        EdsLib_Binding_InitSubObject(&Elem, &Omega, &ElemInfo);
        memset(&Value, 0, sizeof(Value));
        if (EdsLib_Binding_LoadValue(&Elem, &Value) != EDSLIB_SUCCESS ||
            Value.ValueType != EDSLIB_BASICTYPE_FLOAT)
        {
            return false;
        }
        BSK_LinkAppData.OmegaBnB[Axis] = (double)Value.Value.FloatingPoint;
    }

    return true;
}

/* -------------------------------------------------------------------------- */

/**
 * Put the last decoded sensor frame on the bus as BSK_LINK_SENSOR_FRAME_TLM.
 *
 * The payload copies the fields that came out of the EdsLib decode, so this
 * MsgId is byte-for-byte what the link carried (orrery_bus_msg.h pins the
 * layout; sim/wire_audit.py proves it against the generated defs on the
 * wire). One EVS event on the first publish failure, then counting: a
 * rejected publish means the control loop is open, which must never be quiet.
 */
static void BSK_Link_PublishSensorFrame(void)
{
    CFE_Status_t Status;

    BSK_LinkAppData.SensorFrameTlm.Payload.SimTimeS = BSK_LinkAppData.LastSimTimeS;
    memcpy(BSK_LinkAppData.SensorFrameTlm.Payload.OmegaBnB, BSK_LinkAppData.OmegaBnB,
           sizeof(BSK_LinkAppData.SensorFrameTlm.Payload.OmegaBnB));
    BSK_LinkAppData.SensorFrameTlm.Payload.Frame = BSK_LinkAppData.LastFrame;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader), true);
    if (Status != CFE_SUCCESS && BSK_LinkAppData.SensorTlmPublishFail == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                          "sensor frame publish rejected: 0x%08x", (unsigned int)Status);
    }
    if (Status != CFE_SUCCESS)
    {
        BSK_LinkAppData.SensorTlmPublishFail++;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Re-announce the craft's fit state on the bus.
 *
 * The handshake verdict used to be a syslog line: true, single-use, and
 * grepable by exactly one audience (the bench). obc_hk - the passive mirror
 * that owns the beacon's housekeeping surface - may only mirror bus traffic,
 * so for the fit to reach an operator screen the fit must cross the bus.
 * This packet is that crossing: a RESTATEMENT of state the last manifest
 * produced, never a re-judgement, published every tick beside the sensor
 * frame so the report itself can age. Like StepAck it is bus-internal and
 * beacon-excluded twice over (no RS row, no ground def): the operator's one
 * honest surface is OBC_HK's mirror, not a second copy beside it. Knowledge
 * rides beside the trajectory - never gates, never acks, touches no law.
 */
static void BSK_Link_AnnounceFitState(void)
{
    static BskFitState_Payload_t Last;
    static bool                  HaveLast = false;

    BSK_LinkAppData_t     *App = &BSK_LinkAppData;
    BskFitState_Payload_t  Now;
    CFE_Status_t           Status;

    Now.SimTimeS      = App->LastSimTimeS;
    Now.Frame         = App->LastFrame;
    Now.Verdict       = App->FitVerdict;
    Now.DeclaredBits  = App->FitDeclaredBits;
    Now.StreamedBits  = App->FitStreamingBits;
    Now.SilentBits    = App->FitSilentBits;
    Now.DeniedBits    = App->FitDeniedBits;
    Now.BuiltHash     = BSK_LINK_FIT_REGISTRY_HASH;
    Now.WorldHash     = App->FitFrameCount ? App->FitDeclaredHash : 0u;
    Now.DeclaredTypes = App->FitDeclaredTypes;

    /* Measured law on the anchored twin - told once wrongly, then told
     * true. A version of this announce rode every sensor-frame wake and
     * moved the chief digest every flight (8f0def1f -> f393a441); a slow
     * wall-clock keepalive at the loop bottom still moved it on some.
     * All of it blamed the publish - and the bench cleared the publish:
     * a build that announced NOTHING moved the digest just as reliably.
     * The real mover was the arrival-timed SET_GAIN command, whose
     * effect frame hinged on which pipe wake ran first; that command is
     * stamped to its frame now (see fcs), and no report seat had anything
     * to do with it. This announce stays change-only on its own merits,
     * not out of timing fear: re-stating unchanged knowledge carries no
     * information, so a healthy session crosses exactly the boot report
     * and then silence - silence is the normal shape of health, not a
     * liveness problem, and the HK ages read it that way. The operator's
     * surface stays alive regardless: obc_hk mirrors the last knowledge
     * into OBC_HK on its own 1 Hz wake, so the screen keeps flowing while
     * the fit report's age grows uneventfully beside it. */
    if (HaveLast && Last.Verdict == Now.Verdict && Last.DeclaredBits == Now.DeclaredBits &&
        Last.StreamedBits == Now.StreamedBits && Last.SilentBits == Now.SilentBits &&
        Last.DeniedBits == Now.DeniedBits && Last.BuiltHash == Now.BuiltHash &&
        Last.WorldHash == Now.WorldHash && Last.DeclaredTypes == Now.DeclaredTypes)
    {
        return;
    }

    App->FitStateTlm.Payload = Now;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(App->FitStateTlm.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(App->FitStateTlm.TelemetryHeader), true);
    if (Status != CFE_SUCCESS)
    {
        /* Counted, not evented: a link that cannot announce its own state is
         * visible on the ground as OBC_HK's absent fit report - the same
         * frozen-mirror diagnosis every other silent producer gets. */
        App->FitStatePublishFail++;
    }
    else
    {
        Last     = Now;
        HaveLast = true;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Validate one member of a world frame, descending through composites.
 *
 * Scalars must LOAD (a corrupt buffer fails right here); arrays refuse an
 * atomic load by design, so their elements are validated one level down.
 * The depth cap is generous for anything the EDS tree declares - a schema
 * that nests deeper than this has bigger problems than this walk.
 */
static bool BSK_Link_ValidateMember(const EdsLib_Binding_DescriptorObject_t *Parent, uint16 Index, size_t Size,
                                    uint16 Want, unsigned Depth)
{
    EdsLib_DataTypeDB_EntityInfo_t    Info;
    EdsLib_DataTypeDB_TypeInfo_t      SubInfo;
    EdsLib_Binding_DescriptorObject_t Obj;
    EdsLib_GenericValueBuffer_t       Value;

    if (Depth > 4)
    {
        BSK_Link_ReportDecodeFailure("member depth", Size, Want);
        return false;
    }
    if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Parent->EdsId, Index, &Info) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("member", Size, Want);
        return false;
    }
    EdsLib_Binding_InitSubObject(&Obj, Parent, &Info);
    memset(&Value, 0, sizeof(Value));
    if (EdsLib_Binding_LoadValue(&Obj, &Value) == EDSLIB_SUCCESS)
    {
        if (Value.ValueType == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure("member value", Size, Want);
            return false;
        }
        return true;
    }

    /* A composite (array) refuses atomic load: descend instead. An ATOMIC
     * member that refuses is a genuine failure, not a shape difference. */
    if (EdsLib_DataTypeDB_GetTypeInfo(&ORRERY_DATABASE, Obj.EdsId, &SubInfo) != EDSLIB_SUCCESS ||
        SubInfo.NumSubElements == 0)
    {
        BSK_Link_ReportDecodeFailure("member value", Size, Want);
        return false;
    }
    for (uint16 Sub = 0; Sub < SubInfo.NumSubElements; ++Sub)
    {
        if (!BSK_Link_ValidateMember(&Obj, Sub, Size, Want, Depth + 1))
        {
            return false;
        }
    }
    return true;
}

/**
 * Generic world-frame consumer: decode, validate, publish.
 *
 * Observability parts used to ship a bespoke decoder and publisher each
 * hand-walking fields into a payload struct, copied to the bus.
 * The registry knows each container now, so ONE function serves every row
 * of orrery_frames.h:
 *
 *   - the size must be exactly what the row declares,
 *   - EdsLib must unpack the packed buffer for the container,
 *   - EVERY top-level member must load - a whole-schema validation pass
 *     with no per-field C, so a container that grew a field still fails
 *     loudly, just not by name,
 *   - SimTimeS and Frame are read by name for the event line (every world
 *     frame carries them; the SENSOR control path keeps its own named walk
 *     because its values drive physics,
 *   - the published payload is the RAW container bytes: the EDS container
 *     IS the bus image (plain LE doubles, no padding), so what this puts
 *     on the bus is byte-identical to the typed messages of old, and fcs,
 *     obc_hk, and the generated ground defs all keep casting the same
 *     structs they always did.
 *
 * Knowledge stays observability: a disabled row (its schema never resolved)
 * or a malformed frame is counted, never fatal - missing knowledge changes
 * the screen, not the physics.
 */
static bool BSK_Link_WorldFrame(unsigned RowIndex, const void *Payload, size_t Size)
{
    const BskLink_WorldFrameDef_t        *Row        = &BskLink_WorldFrames[RowIndex];
    EdsLib_Binding_DescriptorObject_t     Frame;
    EdsLib_DataTypeDB_TypeInfo_t          TypeInfo;
    double                                SimTime    = 0.0;
    double                                FrameValue = 0.0;
    BSK_Link_WorldFrameTlm_t             *Msg        = &BSK_LinkAppData.WorldFrameTlm[RowIndex];
    CFE_Status_t                          Status;

    if (!EdsLib_Is_Valid(BSK_LinkWorldTypeIds[RowIndex]))
    {
        return false; /* init already said so on the event bus: never guess a schema */
    }

    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkWorldTypeIds[RowIndex]);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkWorldBuffers[RowIndex]);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != Row->Size)
    {
        BSK_Link_ReportDecodeFailure("size", Size, Row->Size);
        return false;
    }
    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("unpack", Size, Row->Size);
        return false;
    }

    /* Validation pass over the whole container: every declared member must
     * load out of this buffer (composites descend). Type-agnostic by design
     * - the registry made field-by-field C unnecessary, but a decode that
     * checked nothing would publish garbage as telemetry. */
    if (EdsLib_DataTypeDB_GetTypeInfo(&ORRERY_DATABASE, Frame.EdsId, &TypeInfo) != EDSLIB_SUCCESS ||
        TypeInfo.NumSubElements == 0)
    {
        BSK_Link_ReportDecodeFailure("members", Size, Row->Size);
        return false;
    }
    for (uint16 Index = 0; Index < TypeInfo.NumSubElements; ++Index)
    {
        if (!BSK_Link_ValidateMember(&Frame, Index, Size, Row->Size, 0))
        {
            return false;
        }
    }

    /* The event line reads its two constants by name: SimTimeS and Frame
     * head every world frame (the same convention the sensor walk uses). */
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_SIMTIME, &SimTime) != EDSLIB_BASICTYPE_FLOAT)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_SIMTIME, Size, Row->Size);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_FRAME, &FrameValue) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_FRAME, Size, Row->Size);
        return false;
    }

    memcpy(Msg->Payload, Payload, Row->Size);
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Msg->TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Msg->TelemetryHeader), true);
    if (Status != CFE_SUCCESS)
    {
        if (BSK_LinkAppData.WorldFramePublishFail[RowIndex] == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "%s publish rejected: 0x%08x", Row->Label, (unsigned int)Status);
        }
        BSK_LinkAppData.WorldFramePublishFail[RowIndex]++;
    }

    BSK_LinkAppData.WorldFrameCounts[RowIndex]++;
    if (Row->IdField != NULL)
    {
        /* The streamed twin of the manifest's claim, built from this frame's
         * own words: read the row's id field by name. NULL never lands here,
         * and a field name the container does not carry reads as NONE - the
         * id then never counts, and the handshake's own SILENT verdict names
         * the claim that failed to arrive. The typo polices itself. */
        double Id = 0.0;
        if (BSK_Link_ReadScalar(&Frame, Row->IdField, &Id) != EDSLIB_BASICTYPE_NONE && Id >= 1.0 && Id <= 32.0)
        {
            BSK_LinkAppData.FitStreamedIds[Row->IdSlot] |= 1u << ((unsigned)Id - 1u);
        }
    }
    if ((BSK_LinkAppData.WorldFrameCounts[RowIndex] == 1) ||
        ((BSK_LinkAppData.WorldFrameCounts[RowIndex] % BSK_LINK_SENSOR_EVENT_EVERY) == 0))
    {
        CFE_EVS_SendEvent(Row->EvsId, CFE_EVS_EventType_INFORMATION,
                          "basilisk %s t=%.1fs frame=%llu total=%lu", Row->Label, SimTime,
                          (unsigned long long)FrameValue,
                          (unsigned long)BSK_LinkAppData.WorldFrameCounts[RowIndex]);
    }
    return true;
}

static int BSK_Link_WorldFrameLookup(const char *Topic)
{
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (strcmp(Topic, BskLink_WorldFrames[Index].Topic) == 0)
        {
            return (int)Index;
        }
    }
    return -1;
}

/* -------------------------------------------------------------------------- */

/**
 * Slave the mission clock to the link timecode (the sim is the
 * spacecraft's time source - the HIL pattern in software).
 *
 * Every sensor frame carries SimTimeS, the sim instant the frame describes.
 * Promote it to the mission clock with the same TIME ground commands an
 * operator uses, BOTH terms of SCT = MET + STCF: SET_STCF pins the
 * spacecraft-time offset at zero, SET_MET pins elapsed time to the frame's
 * timecode. The link then owns every term of the craft clock and all three
 * TIME bases read physics seconds - the platform's 1e6 s default STCF would
 * otherwise sit under every timestamp, and the first clock bench caught it
 * sitting there. On a real bird a timecode unit does this once per tone;
 * here the link does it once per frame - and a frame is one sim second by
 * construction. A frozen sim freezes MET: onboard time advances exactly when
 * sim time does, and the time-tagged schedule waits with the sim. Between
 * frames the TIME task's 1 Hz software tone free-runs - sub-second wall-clock
 * slop on pure observability traffic, which is all a watching link is.
 * Control-path logic that must be frame-exact reads the frame's SimTimeS;
 * the wake-time clock bench (scripts/check_clock.sh) measures what the CFE
 * clock is worth at a wake, because a stored-command evaluator decides on it.
 *
 * TIME answers every accepted command with its own EVS event and counts it
 * in its HK: the sync is audible on the console and auditable on the beacon.
 */
static void BSK_Link_SyncMissionTime(void)
{
    CFE_TIME_SetMETCmd_t  MetCmd;
    CFE_TIME_SetSTCFCmd_t StcfCmd;
    double                Frac;

    memset(&StcfCmd, 0, sizeof(StcfCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(StcfCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(StcfCmd)) != CFE_SUCCESS)
    {
        return; /* fixed mid and size: impossible, but never send half a command */
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(StcfCmd.CommandHeader), CFE_TIME_SET_STCF_CC);
    /* The zeroed payload IS the point: spacecraft time = mission elapsed time,
     * epoch = sim start. Pin the offset before the elapsed time. */

    memset(&MetCmd, 0, sizeof(MetCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(MetCmd)) != CFE_SUCCESS)
    {
        return;
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_TIME_SET_MET_CC);

    MetCmd.Payload.Seconds = (uint32)BSK_LinkAppData.LastSimTimeS;
    Frac                   = BSK_LinkAppData.LastSimTimeS - (double)MetCmd.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0; /* malformed timecode: whole seconds still beat garbage */
    }
    MetCmd.Payload.MicroSeconds = (uint32)(Frac * 1000000.0);

    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(StcfCmd.CommandHeader), true) != CFE_SUCCESS)
    {
        return; /* no half-slaved clock counted */
    }
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) == CFE_SUCCESS)
    {
        BSK_LinkAppData.TimeSyncCount++;
        if (BSK_LinkAppData.TimeSyncCount == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_TIME_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "mission clock slaved to link timecode: MET %u s, STCF pinned 0",
                              (unsigned int)MetCmd.Payload.Seconds);
        }
    }
}

/**
 * TIME SET (ground): move MET, only while FREEZE, only forward, always
 * witnessed.
 *
 * WHY FREEZE-GATED. While FOLLOW, the next frame re-slaves MET anyway, so a
 * ground set in FOLLOW is either overwritten within a tick or - worse - wins
 * the race by one tick and moves the mission clock of every decision in that
 * frame without anyone meaning it. One authority at a time: the ground that
 * wants to move the clock says so LOUDLY (TIME SYNC FREEZE) first, and the
 * refusal names the missing step. Same measured ordering as everything else
 * here: the SET this function forwards reaches the TIME task's pipe before
 * any consumer the same event wakes.
 *
 * WHY FORWARD-ONLY AND WITNESSED. MET is the time ATS and SC compare on; a
 * step backwards is the accident class, not a nuisance. And the craft holds a
 * second witness - the last frame's physics time - so every accepted set is
 * graded against it: within tolerance is quiet truth (the ground and physics
 * agree), beyond it the craft says out loud, in the event line, that it just
 * believed the ground over physics. The set still lands: the FREEZE was
 * commanded, the ground owns the clock now, and obedience with a shout beats
 * second-guessing an operator who knows something the frame does not.
 */
static void BSK_Link_HandleTimeSet(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
{
    const BskTimeSetCmd_t *Cmd = (const BskTimeSetCmd_t *)BufPtr;
    CFE_TIME_SetMETCmd_t   MetCmd;
    CFE_TIME_SysTime_t     Met;
    CFE_MSG_FcnCode_t      FcnCode = 0;
    double                 Commanded;
    double                 MetS;
    double                 Delta;

    if (MsgSize != sizeof(BskTimeSetCmd_t))
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET bad length %u, expected %u: refused", (unsigned int)MsgSize,
                          (unsigned int)sizeof(BskTimeSetCmd_t));
        return;
    }
    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (FcnCode != 0)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET unknown function code %u: refused", (unsigned int)FcnCode);
        return;
    }

    Commanded = (double)Cmd->Payload.Seconds + (double)Cmd->Payload.MicroSeconds / 1000000.0;
    Met       = CFE_TIME_GetMET();
    MetS      = (double)Met.Seconds + (double)Met.Subseconds / 4294967296.0;

    if (BSK_LinkAppData.TimeFollowFrame)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET refused: FRAME is the time authority; command TIME SYNC FREEZE first "
                          "(commanded %.3f s, MET %.3f s)",
                          Commanded, MetS);
        return;
    }
    if (Commanded < MetS)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET refused: would walk MET backwards (%.3f -> %.3f); the clock never rewinds",
                          MetS, Commanded);
        return;
    }

    memset(&MetCmd, 0, sizeof(MetCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(MetCmd)) != CFE_SUCCESS)
    {
        return; /* fixed mid and size: impossible, but never send half a command */
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_TIME_SET_MET_CC);
    MetCmd.Payload.Seconds      = Cmd->Payload.Seconds;
    MetCmd.Payload.MicroSeconds = Cmd->Payload.MicroSeconds;
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) != CFE_SUCCESS)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET %.3f s not accepted by the bus: refused", Commanded);
        return;
    }

    BSK_LinkAppData.TimeSetCount++;
    Delta = Commanded - BSK_LinkAppData.LastSimTimeS;
    if (BSK_LinkAppData.LastFrame == 0 || Delta > BSK_LINK_TIME_SET_TOL_S || Delta < -BSK_LINK_TIME_SET_TOL_S)
    {
        /* No physics witness yet (no frame decoded), or the ground moved the
         * clock off the frame time by more than tolerance. Obey, and say so. */
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_OFF_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "TIME SET %.3f -> %.3f s: %.3f s off the frame time (%.3f s) - GROUND believed",
                          MetS, Commanded, Delta, BSK_LinkAppData.LastSimTimeS);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "TIME SET %.3f -> %.3f s (frame time %.3f, delta %+.3f within tolerance)",
                          MetS, Commanded, BSK_LinkAppData.LastSimTimeS, Delta);
    }
}

/**
 * TIME SYNC (ground): choose the time authority. Loud either way - the mode
 * decides whether the next tick's clock belongs to physics or to the ground,
 * and a silent flip of that is exactly the mystery this rung exists to kill.
 */
static void BSK_Link_HandleTimeSync(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
{
    const BskTimeSyncCmd_t *Cmd = (const BskTimeSyncCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t       FcnCode = 0;
    bool                    Follow;

    if (MsgSize != sizeof(BskTimeSyncCmd_t))
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC bad length %u, expected %u: refused (mode %s)", (unsigned int)MsgSize,
                          (unsigned int)sizeof(BskTimeSyncCmd_t),
                          BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE");
        return;
    }
    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (FcnCode != 0 || Cmd->Payload.Mode > 1)
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC unknown request (fc=%u mode=%u): refused (mode %s)", (unsigned int)FcnCode,
                          (unsigned int)Cmd->Payload.Mode, BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE");
        return;
    }

    Follow = (Cmd->Payload.Mode == 0);
    CFE_EVS_SendEvent(BSK_LINK_TIME_SYNC_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "TIME authority %s -> %s: frame %s re-slave MET",
                      BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE", Follow ? "FOLLOW" : "FREEZE",
                      Follow ? "will" : "will NOT");
    BSK_LinkAppData.TimeFollowFrame = Follow;
}

/* -------------------------------------------------------------------------- */

/**
 * Strobe the stored-command sequencer: sc's own wakeup, once per frame,
 * carrying the waking frame's physics time.
 *
 * WHY THE LINK SENDS IT. Upstream sc paced itself on a stock 1 Hz sch tick, a
 * wall-clock heartbeat that knows nothing about the physics world. This
 * mission's heartbeat is the sensor frame, so the frame is what has to wake
 * the sequencer: an ATS tag of N is a promise about the frame whose timecode
 * reads N, and a decision made on a timer beside the frame is a decision made
 * on somebody else's clock. The wake therefore follows BSK_Link_SyncMissionTime
 * in the same breath that publishes the frame - the same ordering the clock
 * bench measures for every other frame consumer.
 *
 * WHY THE TIME RIDES WITH THE WAKE. The edge alone is not enough. CFE_TIME
 * free-runs on the wall between frames, and at sub-second frame rates that
 * slop swamps the tag fraction: the sub-second bench measured a wake reading
 * CFE_TIME before the frame's SET_MET landed firing ATS entries ~0.4 s
 * early, stretching a 3-frame tag spacing into 5. So the wake carries this
 * frame's physics time - the same LastSimTimeS the frame reports and the MET
 * was slaved to - and sc's ATS decides on THAT: frame-exact at any sim pace,
 * because it never consults the wall clock for the fire decision. (Wire
 * mirror: ScWakeupCmd_t in orrery_bus_msg.h; both ends pin the size at
 * compile time.)
 *
 * WHY IT IS A MESSAGE OF ITS OWN. sc checks its wakeup with
 * SC_VerifyCmdLength(sizeof(SC_WakeupCmd_t)) - sixteen bytes, the command
 * header plus the frame's timecode. The first ATS flight seated the wake on
 * the sensor frame's
 * MsgId instead, and measured the result: a 56-byte frame arrives, the length
 * check refuses it, and the refusal is an EVS error and a tick of the command
 * error counter EVERY SECOND while the ATS sits frozen. A wake the app
 * refuses is not a wake. So the frame keeps its own MsgId and the wake is the
 * envelope sc asked for, on the seat the mission EDS already mints for it
 * (orrery_topicids.h carries the mirror law; an app does not read another
 * app's headers).
 *
 * Silence on failure: one event on the first refused wake, then counting. A
 * sequencer that stops being strobed stops executing the future, which must
 * never be quiet - but at frame cadence neither can it flood the bus.
 */
static void BSK_Link_WakeSequencer(void)
{
    ScWakeupCmd_t Wake;
    CFE_Status_t  Status;
    double        Frac;

    memset(&Wake, 0, sizeof(Wake));
    if (CFE_MSG_Init(CFE_MSG_PTR(Wake.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_SC_WAKEUP_MID), sizeof(Wake)) !=
        CFE_SUCCESS)
    {
        return; /* fixed mid and size: impossible, but never send half a command */
    }

    /* The frame's physics time, split exactly as SyncMissionTime splits it -
     * at 2^-32 s instead of microseconds: the resolution sc's tag law packs
     * from (SC_PackAbsTime floors the subseconds into the tag fraction, the
     * same floor the ground composer encodes with). */
    Wake.Payload.Seconds = (uint32)BSK_LinkAppData.LastSimTimeS;
    Frac                 = BSK_LinkAppData.LastSimTimeS - (double)Wake.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0; /* malformed timecode: whole seconds still beat garbage */
    }
    Wake.Payload.Subseconds = (uint32)(Frac * 4294967296.0);

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Wake.CommandHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Wake.CommandHeader), true);
    if (Status != CFE_SUCCESS)
    {
        if (BSK_LinkAppData.SeqWakeFail == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_WAKE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "sequencer wake refused: 0x%08x", (unsigned int)Status);
        }
        BSK_LinkAppData.SeqWakeFail++;
        return;
    }

    BSK_LinkAppData.SeqWakeCount++;
    if (BSK_LinkAppData.SeqWakeCount == 1)
    {
        CFE_EVS_SendEvent(BSK_LINK_WAKE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "sequencer woken: sc's frame-exact wake (header + frame time) on mid 0x%04X, one per frame",
                          (unsigned int)ORRERY_SC_WAKEUP_MID);
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Write one payload out the egress PUSH as a multipart frame [topic, payload].
 *
 * The bus payload is already the little-endian BSK_LINK wire layout (same
 * schema, same packing, checked by _Static_assert at build and by the sim's
 * EdsLib decode at the far end), so encode and forward are the same memcpy,
 * and neither can drift from the XML.
 *
 * Returns false if there is no socket or either part was rejected (queue
 * full). On the mixed case - topic sent, payload refused - the peer would see
 * a one-frame message; loopback PUSH with HWM headroom has not done that, and
 * both callers count the drop either way.
 */
static bool BSK_Link_EgressFrame(const void *Payload, size_t Size, const char *TopicText)
{
    zmq_msg_t Topic;
    zmq_msg_t Out;

    if (BSK_LinkZmqPushSocket == NULL)
    {
        return false;
    }

    zmq_msg_init_size(&Topic, strlen(TopicText));
    memcpy(zmq_msg_data(&Topic), TopicText, strlen(TopicText));
    zmq_msg_init_size(&Out, Size);
    memcpy(zmq_msg_data(&Out), Payload, Size);

    if (zmq_msg_send(&Topic, BSK_LinkZmqPushSocket, ZMQ_SNDMORE | ZMQ_DONTWAIT) > 0 &&
        zmq_msg_send(&Out, BSK_LinkZmqPushSocket, ZMQ_DONTWAIT) > 0)
    {
        return true;
    }

    /* msg_send consumed the message only on success; on failure the
     * messages are still owned here and must be released. */
    zmq_msg_close(&Topic);
    zmq_msg_close(&Out);
    return false;
}

/* -------------------------------------------------------------------------- */

/**
 * Forward one torque command from the bus out to the Basilisk sim.
 */
static void BSK_Link_ForwardTorque(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskTorqueCmd_Payload_t   Body;

    BSK_LinkAppData.TorqueRecvCount++;

    /* Take the payload by copying out of the bus buffer: the buffer is only
     * valid during this callback and the send must not alias it. */
    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskTorqueCmdTlm_t))
    {
        /* A wrong length here would be a struct/schema drift; the sim's decode
         * would reject it anyway, so count it here where it is attributable. */
        BSK_LinkAppData.TorqueDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CMD_TOPIC))
    {
        BSK_LinkAppData.TorqueFwdCount++;
        if ((BSK_LinkAppData.TorqueFwdCount == 1) ||
            ((BSK_LinkAppData.TorqueFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "torque forwarded t=%.1fs tx=%+.5f %+.5f %+.5f total=%lu", Body.SimTimeS,
                              Body.TorqueSumB[0], Body.TorqueSumB[1], Body.TorqueSumB[2],
                              (unsigned long)BSK_LinkAppData.TorqueFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.TorqueDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "torque dropped: no egress capacity (%s)", BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.TorqueDropCount++;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Forward one lockstep barrier ack from the bus out to the Basilisk sim.
 *
 * This frame is the sim's clock: its gate holds the next Basilisk step until
 * the ack for the frame it published arrives, so an ack that never leaves
 * cFS does not drop a nicety, it stops the simulation (loudly, on a timeout,
 * with this counter nonzero as the reason).
 */
static void BSK_Link_ForwardStepAck(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskStepAck_Payload_t     Body;

    BSK_LinkAppData.AckRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskStepAckTlm_t))
    {
        BSK_LinkAppData.AckDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_ACK_TOPIC))
    {
        BSK_LinkAppData.AckFwdCount++;
        if ((BSK_LinkAppData.AckFwdCount == 1) ||
            ((BSK_LinkAppData.AckFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "step ack forwarded t=%.1fs frame=%llu mode=%u total=%lu", Body.SimTimeS,
                              (unsigned long long)Body.Frame, (unsigned int)Body.Mode,
                              (unsigned long)BSK_LinkAppData.AckFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.AckDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_ACK_ERR_EID, CFE_EVS_EventType_ERROR,
                              "step ack dropped: no egress capacity (%s); sim will stall at its gate",
                              BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.AckDropCount++;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Forward one accepted camera config from the bus out to the Basilisk sim.
 *
 * The sim drains this topic between ticks and applies it at the next
 * frame boundary; nothing here waits for an answer. A failed egress is rare
 * (configs are commanded, not streamed) and loud: the ground will otherwise
 * see CAM_HK.RenderRateCmd frozen against CamState.RenderRateS and chase the
 * wrong wire.
 */
static void BSK_Link_ForwardCamConfig(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskCamConfig_Payload_t   Body;

    BSK_LinkAppData.CamRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskCamConfigTlm_t))
    {
        BSK_LinkAppData.CamDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CAM_TOPIC))
    {
        BSK_LinkAppData.CamFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_CAM_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam config forwarded t=%.1fs camera=%llu shutter=%llu rate=%.3fs total=%lu",
                          Body.SimTimeS, (unsigned long long)Body.CameraId, (unsigned long long)Body.Shutter,
                          Body.RenderRateS, (unsigned long)BSK_LinkAppData.CamFwdCount);
    }
    else
    {
        if (BSK_LinkAppData.CamDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam config dropped: no egress capacity (%s)", BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.CamDropCount++;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Forward one per-tick burn frame from the bus out to the Basilisk sim.
 *
 * The frame stream IS the thrust: fcs egresses one frame per sensor frame
 * while a quota is open, the sim buys one tick of thrust per frame received,
 * so a stall here costs exactly one tick of under-thrust - never a lingering
 * wrong force the sim would keep applying. Frames are small and paced by
 * the control loop (1 Hz while a burn runs, silent otherwise), so the event
 * throttle is the torque one: first frame plus every N, drops loud once.
 */
static void BSK_Link_ForwardBurn(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskBurnCmd_Payload_t     Body;

    BSK_LinkAppData.BurnRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskBurnCmdTlm_t))
    {
        BSK_LinkAppData.BurnDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_BURN_TOPIC))
    {
        BSK_LinkAppData.BurnFwdCount++;
        if ((BSK_LinkAppData.BurnFwdCount == 1) ||
            ((BSK_LinkAppData.BurnFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_BURN_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "burn frame forwarded t=%.1fs F=%.3g N burn=%llu total=%lu", Body.SimTimeS, Body.ForceN,
                              (unsigned long long)Body.BurnId, (unsigned long)BSK_LinkAppData.BurnFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.BurnDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "burn frame dropped: no egress capacity (%s); one tick of thrust lost",
                              BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.BurnDropCount++;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Pull one multipart frame off the feed, if one is fully queued, and account for it.
 *
 * Reading topic and payload together matters: a topic consumed without its payload
 * desynchronises every later frame from its topic, and a payload read without its
 * topic loses the channel identity. A poll first means a half-arrived message is
 * simply left in the queue for the next cycle.
 */
/* -------------------------------------------------------------------------- */

/**
 * Name the rows a mask selects, for an event line a human can act on.
 *
 * Truncation is deliberate: the event text has a limit and a fleet's part list
 * is short; a mask wider than the line still reports its bits.
 */
static void BSK_Link_FitMaskNames(uint32 Mask, char *Out, size_t Size)
{
    size_t Used = 0;

    Out[0] = '\0';
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if ((Mask & (1u << Index)) == 0)
        {
            continue;
        }
        const int Written = snprintf(Out + Used, Size - Used, "%s%s", (Used ? "," : ""),
                                     BskLink_WorldFrames[Index].Label);
        if (Written < 0 || (size_t)Written >= Size - Used)
        {
            break;
        }
        Used += (size_t)Written;
    }
    if (Used == 0)
    {
        snprintf(Out, Size, "-");
    }
}

/**
 * Compare the three views of this vehicle's fit.
 *
 * The world's manifest CLAIMS a fit; this binary was BUILT from a registry
 * digest; the bus STREAMS whatever actually decoded. The two ways they can
 * disagree are categorically different, and the code says so:
 *
 *   - The DIGESTS differ: this firmware predates (or postdates) the catalog the
 *     world is running. Sizes may match while layouts differ, so a decoded
 *     field could be another field's bytes. A mission must not fly on data it
 *     may be mislabelling: latch the abort, refuse the barrier, and say both
 *     digests out loud. The sim then stalls with a named cause instead of
 *     quietly drifting on invented knowledge.
 *
 *   - The BITS differ with the digests agreed: a claimed part that never
 *     streams (SILENT), or a stream the manifest denies (DENIED). Both are
 *     facts about this vehicle, not lies about the schema, so the mission flies
 *     and the event names the rows - absence stays declared, never zero-filled
 *     and an undeclared stream stays an alarm rather than telemetry.
 *
 * Events fire on TRANSITIONS only: the manifest arrives every tick, and a
 * verdict that repeated itself at 1 Hz would drown the console it reports to.
 */
static const char *BSK_Link_FitSlotLabel(uint8 Slot)
{
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (BskLink_WorldFrames[Index].IdSlot == (int8_t)Slot)
        {
            return BskLink_WorldFrames[Index].Label;
        }
    }
    return "instance";
}

static unsigned BSK_Link_FitFirstId(uint32 Mask)
{
    for (unsigned Bit = 0; Bit < 32; ++Bit)
    {
        if ((Mask & (1u << Bit)) != 0)
        {
            return Bit + 1;
        }
    }
    return 0;
}

static void BSK_Link_EvaluateFit(void)
{
    BSK_LinkAppData_t *App = &BSK_LinkAppData;
    char               Claimed[96];
    char               Denied[96];
    uint8              Verdict;

    App->FitStreamingBits = 0;
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (App->WorldFrameCounts[Index] > 0)
        {
            App->FitStreamingBits |= (1u << Index);
        }
    }

    if (App->FitDeclaredHash != BSK_LINK_FIT_REGISTRY_HASH)
    {
        App->FitSilentBits = 0;
        App->FitDeniedBits = 0;
        App->FitIdBits     = 0;
        Verdict            = BSK_LINK_FIT_STALE;
    }
    else if (App->FitFrameCount <= BSK_LINK_FIT_GRACE_TICKS)
    {
        /* No verdict yet. The mask of what has streamed is meaningless until
         * every declared part has had a tick or five to arrive, and a
         * MATCHED printed over an empty bus is not agreement - it is the
         * absence of evidence. Silence here is honest: the operator gets one
         * verdict per boot, not a guess and then a correction. */
        App->FitSilentBits = 0;
        App->FitDeniedBits = 0;
        App->FitIdBits     = 0;
        App->FitVerdict    = BSK_LINK_FIT_UNKNOWN;
        return;
    }
    else
    {
        App->FitSilentBits = App->FitDeclaredBits & ~App->FitStreamingBits;
        App->FitDeniedBits = App->FitStreamingBits & ~App->FitDeclaredBits;
        App->FitIdBits     = 0;
        App->FitIdDenied   = false;
        if (App->FitSilentBits != 0)
        {
            Verdict = BSK_LINK_FIT_SILENT;
        }
        else if (App->FitDeniedBits != 0)
        {
            Verdict = BSK_LINK_FIT_DENIED;
        }
        else
        {
            /* Rows agree; are the instances honest? An id claim no frame
             * carried, or an id on the bus the manifest never named, is the
             * same defect one tier down - it names the instance that
             * stalled, not just the part that went quiet. */
            Verdict = BSK_LINK_FIT_MATCHED;
            for (uint8 Slot = 0; Slot < BSK_LINK_FIT_ID_SLOTS; ++Slot)
            {
                uint32 IdSilent = App->FitDeclaredIds[Slot] & ~App->FitStreamedIds[Slot];
                uint32 IdDenied = App->FitStreamedIds[Slot] & ~App->FitDeclaredIds[Slot];
                if (IdSilent != 0)
                {
                    App->FitIdBits     = IdSilent;
                    App->FitIdSlot     = Slot;
                    App->FitIdDenied   = false;
                    Verdict            = BSK_LINK_FIT_SILENT;
                    break;
                }
                if (IdDenied != 0)
                {
                    App->FitIdBits   = IdDenied;
                    App->FitIdSlot   = Slot;
                    App->FitIdDenied = true;
                    Verdict          = BSK_LINK_FIT_DENIED;
                    break;
                }
            }
        }
    }

    if (Verdict == App->FitVerdict)
    {
        return;
    }
    App->FitVerdict = Verdict;

    switch (Verdict)
    {
        case BSK_LINK_FIT_STALE:
            App->FitAbort = true;
            CFE_EVS_SendEvent(BSK_LINK_FIT_ERR_EID, CFE_EVS_EventType_CRITICAL,
                              "FIT ABORT: firmware built from registry %08x, world runs %08x - declared=%08x. "
                              "Rebuild (cfs_mission/build.sh) or match the scenario; refusing the barrier.",
                              (unsigned int)BSK_LINK_FIT_REGISTRY_HASH, (unsigned int)App->FitDeclaredHash,
                              (unsigned int)App->FitDeclaredBits);
            break;
        case BSK_LINK_FIT_SILENT:
            if (App->FitIdBits != 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_FIT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "FIT SILENT: manifest claims %s id %u but no frame carried it - "
                                  "ids declared=%08x streamed=%08x",
                                  BSK_Link_FitSlotLabel(App->FitIdSlot), BSK_Link_FitFirstId(App->FitIdBits),
                                  (unsigned int)App->FitDeclaredIds[App->FitIdSlot],
                                  (unsigned int)App->FitStreamedIds[App->FitIdSlot]);
            }
            else
            {
                BSK_Link_FitMaskNames(App->FitSilentBits, Claimed, sizeof(Claimed));
                CFE_EVS_SendEvent(BSK_LINK_FIT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "FIT SILENT: manifest claims %s (%08x) but the bus never streamed it - "
                                  "channel stays off, declared=%08x streamed=%08x",
                                  Claimed, (unsigned int)App->FitSilentBits, (unsigned int)App->FitDeclaredBits,
                                  (unsigned int)App->FitStreamingBits);
            }
            break;
        case BSK_LINK_FIT_DENIED:
            if (App->FitIdBits != 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_FIT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "FIT DENIED: bus streams %s id %u that the manifest denies - "
                                  "ids declared=%08x streamed=%08x",
                                  BSK_Link_FitSlotLabel(App->FitIdSlot), BSK_Link_FitFirstId(App->FitIdBits),
                                  (unsigned int)App->FitDeclaredIds[App->FitIdSlot],
                                  (unsigned int)App->FitStreamedIds[App->FitIdSlot]);
            }
            else
            {
                BSK_Link_FitMaskNames(App->FitDeniedBits, Denied, sizeof(Denied));
                CFE_EVS_SendEvent(BSK_LINK_FIT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "FIT DENIED: bus streams %s (%08x) that the manifest denies - "
                                  "declared=%08x streamed=%08x",
                                  Denied, (unsigned int)App->FitDeniedBits, (unsigned int)App->FitDeclaredBits,
                                  (unsigned int)App->FitStreamingBits);
            }
            break;
        case BSK_LINK_FIT_MATCHED:
            CFE_EVS_SendEvent(BSK_LINK_FIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "FIT MATCHED: declared=%08x streamed=%08x registry=%08x - manifest, build, and bus agree",
                              (unsigned int)App->FitDeclaredBits, (unsigned int)App->FitStreamingBits,
                              (unsigned int)BSK_LINK_FIT_REGISTRY_HASH);
            break;
        default:
            break;
    }
}

/**
 * Decode and judge one BSK_LINK/FitManifest.
 *
 * The handshake fields are the declared fit mask, the registry digest, and
 * the instance-id slots; SimTimeS and Frame exist so the frame reads like
 * every other frame on the wire, and so a stale counter in the operator's
 * log is a stale counter rather than an unreadable packet.
 */
static bool BSK_Link_DecodeFitFrame(const void *Payload, size_t Size)
{
    EdsLib_Binding_DescriptorObject_t Frame;
    double                            Bits = 0.0;
    double                            Hash = 0.0;

    if (!EdsLib_Is_Valid(BSK_LinkFitTypeId))
    {
        return false; /* init already said so on the event bus */
    }

    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkFitTypeId);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkFitBuffer);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != BSK_LinkFitFrameSize)
    {
        BSK_Link_ReportDecodeFailure("fit size", Size, BSK_LinkFitFrameSize);
        return false;
    }
    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("fit unpack", Size, BSK_LinkFitFrameSize);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_DECLARED_BITS, &Bits) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_DECLARED_BITS, Size, BSK_LinkFitFrameSize);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_REGISTRY_HASH, &Hash) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_REGISTRY_HASH, Size, BSK_LinkFitFrameSize);
        return false;
    }
    for (unsigned Slot = 0; Slot < BSK_LINK_FIT_ID_SLOTS; ++Slot)
    {
        char   Field[16];
        double Mask = 0.0;
        snprintf(Field, sizeof(Field), "DeclaredIds%u", Slot);
        if (BSK_Link_ReadScalar(&Frame, Field, &Mask) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure(Field, Size, BSK_LinkFitFrameSize);
            return false;
        }
        BSK_LinkAppData.FitDeclaredIds[Slot] = (uint32)Mask;
    }
    {
        /* Hardware presence. Read as a scalar double like the frame
         * counter above (same precision headroom: the catalog caps its type
         * count far below 2^53, and the loader refuses a list that grows
         * past the mask). bsk_link STORES and FORWARDS this - it is the
         * world's word on its own hardware, judged by no one onboard. */
        double Types = 0.0;
        if (BSK_Link_ReadScalar(&Frame, "DeclaredTypes", &Types) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure("DeclaredTypes", Size, BSK_LinkFitFrameSize);
            return false;
        }
        BSK_LinkAppData.FitDeclaredTypes = (uint64)Types;
    }

    BSK_LinkAppData.FitDeclaredBits = (uint32)Bits;
    BSK_LinkAppData.FitDeclaredHash = (uint32)Hash;
    BSK_LinkAppData.FitFrameCount++;
    BSK_Link_EvaluateFit();
    return true;
}

/* --------------------------------------------------------------------------
 * The recorder: obeying the [[store]] row the scenario compiled in.
 *
 * The bounds arrive via codegen/emit_store (orrery_store.h): this vehicle
 * looks up its own name (ORRERY_VEHICLE) and either owns a recorder or flies
 * unclaimed - unclaimed means bytes land unbounded, exactly the pre-recorder
 * behaviour, and the telemetry says so as state 3 rather than pretending.
 *
 * Occupancy lives in a RAM ledger of the files standing under /cf/img now,
 * restored at boot from the store's own catalog - /cf/img/.catalog, a file
 * the recorder rewrites whenever the store changes: path, size, creation,
 * and whether an acknowledged transfer PROVED the ground holds that path.
 * The catalog is the ledger's memory across restarts; the ledger is its
 * working set. Boot nets are one-directional and conservative: a standing
 * file the catalog never heard of joins UNPROVEN (it may be occupancy, it
 * may never be deleted on the strength of a receipt it never earned), and
 * a catalog line whose file is gone is dropped with an event. The catalog
 * can be wrong, but never dangerous.
 *
 * The law has three lanes and one witness that opens the second:
 * a capture is admitted when the recorder has headroom; a PROVEN frame is
 * recycled the moment its receipt lands - the queue law, a frame's life
 * ends at delivery, with or without pressure; and a recorder that is full
 * with nothing proven refuses new captures and says so on the event bus.
 * (Admission still recycles on the spot when it can: a receipt whose
 * delete failed - disk busy, file stuck - waits for the next admission
 * to finish the job.) Receipt is proven only when CF was handed an
 * acknowledged (class 2) transfer - witnessed on CF's own command MID,
 * not on a relayer's intention - and CF's end-of-transaction report for
 * that exact path closes clean, TX and NO_ERROR. A class 1 completion
 * says "we sent it"; ground never answered; it proves nothing and
 * recycles nothing.
 * -------------------------------------------------------------------------- */
static void BSK_Link_EmitCamStorage(void); /* defined with the outlet below     */

#define BSK_LINK_STORE_LEDGER_MAX   512 /* same RAM budget as cam's manifest walk;
                                         * the build door keeps capacity_files <= this */
#define BSK_LINK_STORE_PENDING_MAX  8   /* in-flight acknowledged transfers        */

typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When;   /* mtime seconds: the file's own creation stamp */
    uint8  Proven; /* 1: an acknowledged transfer for this path was witnessed */
    uint8  Seen;   /* boot scratch: the standing file behind a catalog line is
                    * really there; a line the walk does not see is dropped */
} BskStoreEntry_t;

static BskStoreEntry_t BskStoreLedger[BSK_LINK_STORE_LEDGER_MAX];
static uint32          BskStoreLedgerCount;
static uint8           BskStoreUntrackedWarned;
static char            BskStorePending[BSK_LINK_STORE_PENDING_MAX][BSK_LINK_STORE_PATH_MAX];
static uint32          BskStorePendingCount;

/* Seconds since the Unix epoch -> "YYYY-MM-DDTHH:MM:SSZ". Hand-rolled civil
 * calendar arithmetic (the days-from-civil algorithm) instead of libc's
 * gmtime(): flight code has no business consulting the host's timezone
 * table, and the integer form is exact. The clock this names is the
 * container's wall clock - on the bench, the host's - not mission time:
 * it records when the store PHYSICALLY gained a file. */
static void BSK_Link_FormatUtc(int64 Seconds, char *Buf, size_t Len)
{
    int64 Days = Seconds / 86400;
    int64 Secs = Seconds % 86400;
    int64 Era, Doe, Yoe, Year, Doy, Mp, Day, Month;

    if (Secs < 0)
    {
        Secs += 86400;
        Days -= 1; /* floor, so a pre-1970 stamp still names its true day */
    }
    Days += 719468;
    Era   = (Days >= 0 ? Days : Days - 146096) / 146097;
    Doe   = Days - Era * 146097;                     /* day of era  [0,146096] */
    Yoe   = (Doe - Doe / 1460 + Doe / 36524 - Doe / 146096) / 365;
    Year  = Yoe + Era * 400;
    Doy   = Doe - (365 * Yoe + Yoe / 4 - Yoe / 100); /* day of year   [0,365] */
    Mp    = (5 * Doy + 2) / 153;                     /* month probe   [0,11]  */
    Day   = Doy - (153 * Mp + 2) / 5 + 1;
    Month = Mp < 10 ? Mp + 3 : Mp - 9;
    Year += (Month <= 2);
    snprintf(Buf, Len, "%04llu-%02llu-%02lluT%02llu:%02llu:%02lluZ",
             (unsigned long long)Year, (unsigned long long)Month, (unsigned long long)Day,
             (unsigned long long)(Secs / 3600), (unsigned long long)((Secs / 60) % 60),
             (unsigned long long)(Secs % 60));
}

/* The ground's inventory: /cf/manifest.txt, published by the store itself.
 *
 * The inventory law: whoever admits, lands, and recycles files is the only
 * author who can never be behind its own story. The catalog rewrites at the
 * boot census and at every mutation; the ground's CSV rides those same
 * moments. But its lines come from a FRESH WALK of the store directory,
 * not the ledger: the ledger knows the frames the outlet landed, while the
 * directory knows everything - a CFDP upload from the ground or a file an
 * operator placed by hand becomes requestable the instant it stands, and
 * an inventory that waits for the next outlet frame to notice it would
 * hide a file the store already answers for. Cam's clerk walked; the store
 * walks. The format is kept byte-for-byte (header path,size_bytes,
 * created_utc; FULL path first, because a reader must not rebuild
 * locations from bare names; creation order with ties by path, because
 * capture order is the order a reader can act on - filesystem hash order
 * reads as random): the file the ground fetches is an API, and APIs do
 * not twitch. Draft-and-swap: a CFDP read already in flight holds the
 * whole old inventory while the new one lands. */
typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When; /* mtime seconds; ties broken by Path */
} BskManifestEntry_t;

static BskManifestEntry_t BskManifestWalk[BSK_LINK_STORE_LEDGER_MAX];
static uint8              BskManifestPublished; /* one INFO per boot; after that the file is its own exhibit */

/* Keep the walk ordered by creation time, ties by name: a table a reader
 * can diff is worth more than a table that merely looks sorted, and a
 * multi-eye bird captures several files inside one second. */
static void BSK_Link_ManifestInsert(uint32 *Count, const char *Path, uint64 Size, int64 When)
{
    uint32 At = *Count;

    while (At > 0 && (BskManifestWalk[At - 1u].When > When ||
                      (BskManifestWalk[At - 1u].When == When && strcmp(BskManifestWalk[At - 1u].Path, Path) > 0)))
    {
        BskManifestWalk[At] = BskManifestWalk[At - 1u];
        At--;
    }
    snprintf(BskManifestWalk[At].Path, sizeof(BskManifestWalk[At].Path), "%s", Path);
    BskManifestWalk[At].Size = Size;
    BskManifestWalk[At].When = When;
    *Count += 1;
}

static void BSK_Link_ManifestWrite(void)
{
    char        Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t   DirId;
    osal_id_t   Fd;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    bool        Ok;
    uint32      Walked = 0;
    uint32      Files  = 0;

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory refused: %s unreadable - has the store ever run?", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part corpses and the catalog itself */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            /* A file nobody can request has no business on the inventory,
             * but dropping it in silence moves the lie to the reader. */
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory skipped %s: status %d", Name, (int)OS_stat(Path, &Stats));
            continue;
        }
        if (Walked >= BSK_LINK_STORE_LEDGER_MAX)
        {
            /* The sort budget is the store's size in files; a fuller store
             * gets a refusal, never a shorter list pretending to be all. */
            OS_DirectoryClose(DirId);
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory refused: store holds over %u files (sort budget) - previous kept",
                              (unsigned int)BSK_LINK_STORE_LEDGER_MAX);
            return;
        }
        BSK_Link_ManifestInsert(&Walked, Path, (uint64)OS_FILESTAT_SIZE(Stats), (int64)OS_FILESTAT_TIME(Stats));
    }
    OS_DirectoryClose(DirId);

    Ok = OS_OpenCreate(&Fd, BSK_LINK_STORE_MANIFEST_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                       OS_WRITE_ONLY) == OS_SUCCESS;
    if (!Ok)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory unwriteable: %s refused creation", BSK_LINK_STORE_MANIFEST_PART);
        return;
    }
    snprintf(Line, sizeof(Line), "path,size_bytes,created_utc\n");
    if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
    {
        Ok = false;
    }
    for (uint32 At = 0; At < Walked && Ok; ++At)
    {
        char When[32];

        BSK_Link_FormatUtc(BskManifestWalk[At].When, When, sizeof(When));
        snprintf(Line, sizeof(Line), "%s,%llu,%s\n", BskManifestWalk[At].Path,
                 (unsigned long long)BskManifestWalk[At].Size, When);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false; /* a partial line is worse than no manifest */
        }
        else
        {
            Files++;
        }
    }
    OS_close(Fd);

    if (Ok)
    {
        Ok = OS_mv(BSK_LINK_STORE_MANIFEST_PART, BSK_LINK_STORE_MANIFEST) == OS_SUCCESS;
    }
    if (!Ok)
    {
        OS_remove(BSK_LINK_STORE_MANIFEST_PART); /* the old inventory, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory write failed: %s may be telling yesterday", BSK_LINK_STORE_MANIFEST);
        return;
    }
    if (!BskManifestPublished)
    {
        BskManifestPublished = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "inventory published: %s - %u files standing", BSK_LINK_STORE_MANIFEST,
                          (unsigned int)Files);
    }
}

/* The store's memory across restarts: one CSV line per standing file -
 * path, size, creation, proven - rewritten whole on every mutation of the
 * store. The rewrite lands as .catalog.part and is OS_mv'd into place, so
 * a restart mid-write leaves the previous catalog intact rather than a
 * half-line that could point at nothing. A dot name keeps the catalog
 * invisible to both the boot walk and the ground's inventory: the index
 * is never its own file. Nothing here is trusted on read - boot matches
 * every line against the real file and resolves disagreement in the
 * conservative direction (a line may prove at most what it itself says
 * it proved, and only for a file that is really standing). */
static void BSK_Link_CatalogWrite(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t Fd;
    bool      Ok;

    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                      OS_WRITE_ONLY) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog unwriteable: receipts will not survive a restart");
        return;
    }
    Ok = true;
    if (OS_write(Fd, "path,size_bytes,created_utc,proven\n", strlen("path,size_bytes,created_utc,proven\n")) < 0)
    {
        Ok = false;
    }
    for (uint32 At = 0; At < BskStoreLedgerCount && Ok; ++At)
    {
        snprintf(Line, sizeof(Line), "%s,%llu,%lld,%u\n", BskStoreLedger[At].Path,
                 (unsigned long long)BskStoreLedger[At].Size, (long long)BskStoreLedger[At].When,
                 (unsigned int)BskStoreLedger[At].Proven);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false;
        }
    }
    OS_close(Fd);
    if (!Ok || OS_mv(BSK_LINK_STORE_CATALOG_PART, BSK_LINK_STORE_CATALOG) != OS_SUCCESS)
    {
        OS_remove(BSK_LINK_STORE_CATALOG_PART); /* the old catalog, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog write failed: receipts stand for this boot only");
    }
    /* The inventory follows the catalog wherever it goes: same ledger, same
     * moment, no command needed. A catalog failure does not veto this - a
     * /cf that takes one file can still keep the ground's truth current,
     * and if both fail, each says so in its own event. */
    BSK_Link_ManifestWrite();
}

static uint64 BskCatalogNumber(const char **At, int64 *Signed) /* digits, optional sign */
{
    uint64 Acc = 0;
    bool   Neg = false;

    if (**At == '-')
    {
        Neg = true;
        (*At)++;
    }
    if (**At < '0' || **At > '9')
    {
        return 0xFFFFFFFFFFFFFFFFull; /* marker: not a number */
    }
    while (**At >= '0' && **At <= '9')
    {
        Acc = Acc * 10ull + (uint64)(**At - '0');
        (*At)++;
    }
    if (Signed != NULL)
    {
        *Signed = Neg ? -(int64)Acc : (int64)Acc;
    }
    return Acc;
}

static bool BskCatalogParseLine(char *Line, char *Path, uint64 *Size, int64 *When, uint32 *Proven)
{
    const char *At;
    char       *Comma = strchr(Line, ',');
    uint64      Value;

    if (Comma == NULL || Comma == Line || strlen(Line) >= BSK_LINK_STORE_PATH_MAX)
    {
        return false; /* header and garbage take the same path: no claim */
    }
    *Comma = '\0';
    snprintf(Path, BSK_LINK_STORE_PATH_MAX, "%s", Line);
    At = Comma + 1;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    *Size = Value;
    At++;
    Value = BskCatalogNumber(&At, When);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    At++;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || Value > 1u || *At != '\0')
    {
        return false;
    }
    *Proven = (uint32)Value;
    return true;
}

/* Boot, first half: read what the last boot left standing, receipts and
 * all. Entries arrive Seen=0 and only a real file on disk lets a line keep
 * its place in the ledger (the walk below marks Seen). */
static void BSK_Link_CatalogLoad(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    char      Chunk[256];
    osal_id_t Fd;
    int32     Got;
    uint32    Len = 0;
    uint32    Garbage = 0;
    uint32    Skipped = 0;
    bool      Poison = false;

    os_fstat_t Probe;

    if (OS_stat(BSK_LINK_STORE_CATALOG, &Probe) != OS_SUCCESS)
    {
        return; /* first boot of this store: nothing to remember */
    }
    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG, OS_FILE_FLAG_NONE, OS_READ_ONLY) != OS_SUCCESS)
    {
        return; /* it stood a heartbeat ago and cannot be opened: still no claims */
    }
    while ((Got = OS_read(Fd, Chunk, sizeof(Chunk))) > 0)
    {
        for (int32 At = 0; At < Got; ++At)
        {
            if (Chunk[At] == '\n')
            {
                char   Path[BSK_LINK_STORE_PATH_MAX];
                uint64 Size;
                int64  When;
                uint32 Proven;

                Line[Len] = '\0';
                Len = 0;
                if (Poison)
                {
                    /* line too long to be a path: it makes no claim */
                }
                else if (BskStoreLedgerCount >= BSK_LINK_STORE_LEDGER_MAX)
                {
                    Skipped++;
                }
                else if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
                {
                    snprintf(BskStoreLedger[BskStoreLedgerCount].Path,
                             sizeof(BskStoreLedger[BskStoreLedgerCount].Path), "%s", Path);
                    BskStoreLedger[BskStoreLedgerCount].Size   = 0; /* stat decides */
                    BskStoreLedger[BskStoreLedgerCount].When   = 0;
                    BskStoreLedger[BskStoreLedgerCount].Proven = (uint8)Proven;
                    BskStoreLedger[BskStoreLedgerCount].Seen   = 0;
                    BskStoreLedgerCount++;
                }
                else
                {
                    Garbage++; /* header, or a line that does not parse */
                }
                Poison = false;
                continue;
            }
            if (Len + 1u < sizeof(Line))
            {
                Line[Len++] = Chunk[At];
            }
            else
            {
                Poison = true; /* a line longer than the ledger's path: not a claim */
            }
        }
    }
    if (Len > 0) /* trailing line without its newline: still a line */
    {
        Line[Len] = '\0';
        if (!Poison && BskStoreLedgerCount < BSK_LINK_STORE_LEDGER_MAX)
        {
            char   Path[BSK_LINK_STORE_PATH_MAX];
            uint64 Size;
            int64  When;
            uint32 Proven;

            if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
            {
                snprintf(BskStoreLedger[BskStoreLedgerCount].Path,
                         sizeof(BskStoreLedger[BskStoreLedgerCount].Path), "%s", Path);
                BskStoreLedger[BskStoreLedgerCount].Size   = 0;
                BskStoreLedger[BskStoreLedgerCount].When   = 0;
                BskStoreLedger[BskStoreLedgerCount].Proven = (uint8)Proven;
                BskStoreLedger[BskStoreLedgerCount].Seen   = 0;
                BskStoreLedgerCount++;
            }
            else
            {
                Garbage++;
            }
        }
    }
    OS_close(Fd);
    if (Garbage != 0u || Skipped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog: %u lines unreadable, %u refused for reach - no claims taken from them",
                          (unsigned int)Garbage, (unsigned int)Skipped);
    }
}

/* The seeded ledger is in filesystem order, which is hash order, not age.
 * "Oldest" therefore asks the files themselves - their mtimes - and ties
 * break on the path so every scan picks the same victim. */
static int BSK_Link_StoreOldestProven(void)
{
    int Pick = -1;

    for (uint32 At = 0; At < BskStoreLedgerCount; ++At)
    {
        if (!BskStoreLedger[At].Proven)
        {
            continue;
        }
        if (Pick < 0 || BskStoreLedger[At].When < BskStoreLedger[Pick].When ||
            (BskStoreLedger[At].When == BskStoreLedger[Pick].When &&
             strcmp(BskStoreLedger[At].Path, BskStoreLedger[Pick].Path) < 0))
        {
            Pick = (int)At;
        }
    }
    return Pick;
}

static void BSK_Link_StoreLedgerDrop(uint32 At)
{
    for (uint32 Shift = At; Shift + 1u < BskStoreLedgerCount; ++Shift)
    {
        BskStoreLedger[Shift] = BskStoreLedger[Shift + 1u];
    }
    BskStoreLedgerCount--;
}

static void BSK_Link_StoreUpdateState(void)
{
    uint64 Pct;
    uint8  State = BSK_LINK_STORE_NOMINAL;

    if (!BSK_LinkAppData.StoreClaimed)
    {
        return; /* an unclaimed recorder has no denominator: no percentages,
                 * no transitions - and no divide by zero. This guard lives
                 * BEFORE the arithmetic, forever: the record bench is the
                 * witness of what the other order ends in (integer divide
                 * by zero at boot, app dead before it dials the world). */
    }
    Pct = (BSK_LinkAppData.StoreUsedBytes * 100u) / BSK_LinkAppData.StoreCapacityBytes;
    if (((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles > Pct)
    {
        Pct = ((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles;
    }
    if (Pct >= 100u)
    {
        State = BSK_LINK_STORE_FULL;
    }
    else if (Pct >= (uint64)BSK_LINK_STORE_WATERMARK)
    {
        State = BSK_LINK_STORE_NEAR_FULL;
    }
    if (State == BSK_LinkAppData.StoreState)
    {
        return; /* events mark transitions; the ledger rides every emit */
    }
    BSK_LinkAppData.StoreState = State;
    if (State == BSK_LINK_STORE_NEAR_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_WATERMARK_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %llu%% full (WARN): files=%u/%u bytes=%llu/%llu - a pass is the time to transfer",
                          (unsigned long long)Pct, (unsigned)BSK_LinkAppData.StoreFilesNow,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
    else if (State == BSK_LINK_STORE_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recorder FULL: files=%u/%u bytes=%llu/%llu - new captures refused until room is proven",
                          (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
}

/* One file, the oldest the ground has proven, recycled. Under the queue
 * law this runs the moment a receipt lands; the admission loop keeps
 * calling it for whatever else stands proven (a receipt carried across a
 * restart, or a second proven frame whose turn was not yet first). A
 * failed delete SPENDS the receipt - the entry stops offering itself, and
 * the file would need a fresh acknowledged transfer to become recyclable
 * again: a byte the disk refused to give up is not a byte to keep poking.
 * The byte-side can still refuse: occupancy stands. */
static void BSK_Link_StoreEvictOne(void)
{
    int At = BSK_Link_StoreOldestProven();

    if (At < 0)
    {
        return;
    }
    if (OS_remove(BskStoreLedger[At].Path) != OS_SUCCESS)
    {
        BskStoreLedger[At].Proven = 0;
        BSK_Link_CatalogWrite(); /* the catalog must not remember a claim it lost */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recycle failed on %s: bytes stay, occupancy stands", BskStoreLedger[At].Path);
        return;
    }
    BSK_LinkAppData.StoreUsedBytes -= BskStoreLedger[At].Size;
    BSK_LinkAppData.StoreFilesNow--;
    BSK_LinkAppData.FilesEvicted++;
    BSK_LinkAppData.StoreGeneration++;
    CFE_EVS_SendEvent(BSK_LINK_STORE_EVICT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recycled %s (%llu B): ground holds it - files=%u bytes=%llu",
                      BskStoreLedger[At].Path, (unsigned long long)BskStoreLedger[At].Size,
                      (unsigned)BSK_LinkAppData.StoreFilesNow,
                      (unsigned long long)BSK_LinkAppData.StoreUsedBytes);
    BSK_Link_StoreLedgerDrop((uint32)At);
    BSK_Link_CatalogWrite();
    BSK_Link_StoreUpdateState();
    BSK_Link_EmitCamStorage(); /* the manifest's turn to follow the store's */
}

/* Room for one more capture, making it if the recorder can honestly say it
 * may forget. False means: at the bound, and every byte in here is a byte
 * the ground has not been proven to hold. */
static bool BSK_Link_StoreHasRoom(void)
{
    uint32 Guard = 0;

    while ((BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
            BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes) &&
           Guard++ < BSK_LINK_STORE_LEDGER_MAX)
    {
        BSK_Link_StoreEvictOne();
    }
    return !(BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
             BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes);
}

/* A file just landed: count it, index it, and let the bounds notice. */
static void BSK_Link_StoreLand(const char *Path, uint64 Size)
{
    os_fstat_t Stats;
    int64      When = 0;

    if (OS_stat(Path, &Stats) == OS_SUCCESS)
    {
        When = (int64)OS_FILESTAT_TIME(Stats);
    }
    BSK_LinkAppData.StoreFilesNow++;
    BSK_LinkAppData.StoreUsedBytes += Size;
    BSK_LinkAppData.StoreGeneration++;
    if (BskStoreLedgerCount < BSK_LINK_STORE_LEDGER_MAX)
    {
        snprintf(BskStoreLedger[BskStoreLedgerCount].Path, sizeof(BskStoreLedger[BskStoreLedgerCount].Path),
                 "%s", Path);
        BskStoreLedger[BskStoreLedgerCount].Size   = Size;
        BskStoreLedger[BskStoreLedgerCount].When   = When;
        BskStoreLedger[BskStoreLedgerCount].Proven = 0;
        BskStoreLedger[BskStoreLedgerCount].Seen   = 1;
        BskStoreLedgerCount++;
        BSK_Link_CatalogWrite(); /* a landing the catalog forgot is a landing
                                  * that comes back unproven after restart */
    }
    else if (!BskStoreUntrackedWarned)
    {
        /* Unreachable while the build door keeps capacity_files within the
         * ledger; if a store ever arrives past it, those files occupy the
         * recorder without ever becoming recyclable - said once, loudly. */
        BskStoreUntrackedWarned = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "ledger full at %u entries: further files occupy the store but cannot be recycled",
                          (unsigned)BSK_LINK_STORE_LEDGER_MAX);
    }
    BSK_Link_StoreUpdateState();
}

/* Boot: the catalog speaks first (paths and receipts the last boot earned),
 * then the directory walk decides what is real. A file the catalog knows
 * keeps its receipt; a file it never heard of joins UNPROVEN; a line whose
 * file is gone is dropped with an event - the catalog can be wrong but
 * never dangerous. Proven frames carried this way wait for the next
 * admission to be recycled: boot is not a capture. */
static void BSK_Link_StoreSeed(void)
{
    osal_id_t   DirId;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    uint32      Dropped = 0;
    uint32      Carried = 0;

    BSK_Link_CatalogLoad();

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder seeded empty: %s unreadable yet", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);
        uint32      At;

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part corpses and the catalog itself */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            continue;
        }
        BSK_LinkAppData.StoreFilesNow++;
        BSK_LinkAppData.StoreUsedBytes += (uint64)OS_FILESTAT_SIZE(Stats);
        for (At = 0; At < BskStoreLedgerCount; ++At)
        {
            if (strcmp(BskStoreLedger[At].Path, Path) == 0)
            {
                BskStoreLedger[At].Size = (uint64)OS_FILESTAT_SIZE(Stats);
                BskStoreLedger[At].When = (int64)OS_FILESTAT_TIME(Stats);
                BskStoreLedger[At].Seen = 1; /* the receipt's file is really here */
                break;
            }
        }
        if (At == BskStoreLedgerCount && BskStoreLedgerCount < BSK_LINK_STORE_LEDGER_MAX)
        {
            snprintf(BskStoreLedger[BskStoreLedgerCount].Path, sizeof(BskStoreLedger[BskStoreLedgerCount].Path),
                     "%s", Path);
            BskStoreLedger[BskStoreLedgerCount].Size = (uint64)OS_FILESTAT_SIZE(Stats);
            BskStoreLedger[BskStoreLedgerCount].When = (int64)OS_FILESTAT_TIME(Stats);
            BskStoreLedger[BskStoreLedgerCount].Proven = 0; /* no line, no claim */
            BskStoreLedger[BskStoreLedgerCount].Seen = 1;
            BskStoreLedgerCount++;
        }
        else if (At == BskStoreLedgerCount && !BskStoreUntrackedWarned)
        {
            BskStoreUntrackedWarned = 1;
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "seed hit the ledger's reach (%u entries): the rest is occupancy without an index",
                              (unsigned)BSK_LINK_STORE_LEDGER_MAX);
        }
    }
    OS_DirectoryClose(DirId);

    for (uint32 At = BskStoreLedgerCount; At > 0; --At)
    {
        if (!BskStoreLedger[At - 1u].Seen)
        {
            BSK_Link_StoreLedgerDrop(At - 1u);
            Dropped++;
        }
    }
    for (uint32 At = 0; At < BskStoreLedgerCount; ++At)
    {
        if (BskStoreLedger[At].Proven)
        {
            Carried++;
        }
    }
    if (Dropped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog held %u paths no longer standing: dropped", (unsigned int)Dropped);
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recorder restored: files=%u bytes=%llu proven=%u carried",
                      (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                      (unsigned int)Carried);
    BSK_Link_StoreUpdateState();
    /* Boot signs the inventory: whatever the census settled - empty, seeded,
     * or a store this boot adopted from a previous life - is exactly what
     * /cf/manifest.txt now says. No ground command arms anything anymore. */
    BSK_Link_ManifestWrite();
}

/* Which row, if any, is this craft's recorder? No vehicle name means no
 * claim: the build default is the union, which claims nothing. */
static void BSK_Link_StoreResolve(void)
{
    const char *Vehicle = getenv("ORRERY_VEHICLE");

    if (Vehicle == NULL)
    {
        Vehicle = "";
    }
    for (size_t At = 0; At < ORRERY_STORE_ROW_COUNT; ++At)
    {
        if (strcmp(OrreryStore_Rows[At].Vehicle, Vehicle) != 0 ||
            strcmp(OrreryStore_Rows[At].Payload, "cam") != 0)
        {
            continue;
        }
        if (OrreryStore_Rows[At].CapacityFiles > BSK_LINK_STORE_LEDGER_MAX)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "recorder %s/cam claims %u files, the ledger reaches %u: unenforced",
                              Vehicle, (unsigned)OrreryStore_Rows[At].CapacityFiles,
                              (unsigned)BSK_LINK_STORE_LEDGER_MAX);
            return;
        }
        BSK_LinkAppData.StoreClaimed       = 1;
        BSK_LinkAppData.StoreCapacityBytes = OrreryStore_Rows[At].CapacityBytes;
        BSK_LinkAppData.StoreCapacityFiles = OrreryStore_Rows[At].CapacityFiles;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %s/cam: %llu B, %u files (compiled from the flying scenario)",
                          Vehicle, (unsigned long long)BSK_LinkAppData.StoreCapacityBytes,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles);
        return;
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "no recorder declared for vehicle '%s': the store writes unenforced", Vehicle);
}

/* CF accepts a file for downlink on its own command MID, and the class the
 * ground asked for rides in the payload. Only an acknowledged (class 2,
 * CF's numbering 1) transfer can ever become proof, so only those get a
 * pending line. The table is small on purpose: if it overflows, the dropped
 * transfer can land safely and still prove nothing - forgetting is always
 * in the conservative direction. */
static void BSK_Link_WitnessCfCommand(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfTxFileCmd_t *Tx = (const CfTxFileCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t    FcnCode = 0;

    if (Size != sizeof(CfTxFileCmd_t))
    {
        return; /* schema drift: no transfer is claimed by a frame nobody sized */
    }
    if (CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode) != CFE_SUCCESS || FcnCode != (CFE_MSG_FcnCode_t)CF_TX_FILE_CC)
    {
        return;
    }
    if (Tx->Payload.CfdpClass != 1u)
    {
        return; /* class 1 says "we sent it"; ground never answered */
    }
    if (BskStorePendingCount == BSK_LINK_STORE_PENDING_MAX)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ACKWRN_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "ack-pending table full (NOTICE): dropped %s - its completion will prove nothing",
                          BskStorePending[0]);
        for (uint32 At = 1; At < BSK_LINK_STORE_PENDING_MAX; ++At)
        {
            memcpy(BskStorePending[At - 1u], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
        }
        BskStorePendingCount--;
    }
    snprintf(BskStorePending[BskStorePendingCount], BSK_LINK_STORE_PATH_MAX, "%s", Tx->Payload.SrcFilename);
    BskStorePendingCount++;
}

/* CF's per-file closing statement. TX and NO_ERROR for a path this app put
 * on the ack-pending table is the mission's definition of RECEIVED: the
 * ground's answer came back through CFDP's handshake before CF wrote this
 * packet. Anything else - failures, class 1 completions, files this store
 * never held - proves nothing here. */
static void BSK_Link_WitnessEot(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfEotTlm_t *Eot = (const CfEotTlm_t *)BufPtr;
    uint32            Held = 0;
    bool              Acked = false;

    if (Size != sizeof(CfEotTlm_t))
    {
        return;
    }
    if (Eot->Payload.Direction != 1u || Eot->Payload.TxnStat != 0u)
    {
        return;
    }
    for (uint32 At = 0; At < BskStorePendingCount; ++At)
    {
        if (!Acked && strcmp(BskStorePending[At], Eot->Payload.SrcFile) == 0)
        {
            Acked = true; /* this line retires below */
        }
        else if (Held < BSK_LINK_STORE_PENDING_MAX)
        {
            if (Held != At)
            {
                memcpy(BskStorePending[Held], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
            }
            Held++;
        }
    }
    BskStorePendingCount = Held;
    if (!Acked)
    {
        return; /* never an acknowledged transfer: the file stays unproven */
    }
    for (uint32 At = 0; At < BskStoreLedgerCount; ++At)
    {
        if (strcmp(BskStoreLedger[At].Path, Eot->Payload.SrcFile) == 0)
        {
            if (!BskStoreLedger[At].Proven)
            {
                BskStoreLedger[At].Proven = 1;
                BSK_LinkAppData.TransfersAcked++;
                BSK_Link_CatalogWrite(); /* the receipt lives next to the file:
                                          * a restart may not un-know this */
                /* The queue law: a frame's life ends at delivery. Recycle
                 * now - oldest proven first, which this frame joins - with
                 * or without pressure. Whatever does not get deleted this
                 * instant (a failed delete spends the receipt, said on the
                 * event bus) is still news the ground must see. */
                BSK_Link_StoreEvictOne();
                BSK_Link_EmitCamStorage();
            }
            return;
        }
    }
    /* A proven file this ledger never held - the manifest, a ground upload -
     * leaves no claim behind: the store can only forget its own frames. */
}

/* Store outlet: the sim's IMG chunks become /cf/img files.
 *
 * The framing is orrery's own and deliberately OUTSIDE the EDS model (the
 * STEP_ACK precedent for non-ground frames): a packed 24 B header - cam id,
 * capture ordinal, part index, part total - then the binary slice. TCP
 * orders, ZMQ frames, and NOTHING here acks: an incomplete capture stays a
 * `.part` file, a visible corpse on the record rather than a retransmit
 * request. Paths ride OSAL so the PSP's /cf mapping keeps its meaning even
 * when the yard moves the binary's cwd. */
static void BSK_Link_EmitCamStorage(void)
{
    BSK_LinkAppData.CamStorageTlm.Payload.SimTimeS    = BSK_LinkAppData.LastSimTimeS;
    BSK_LinkAppData.CamStorageTlm.Payload.Frame       = BSK_LinkAppData.LastFrame;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesStored = BSK_LinkAppData.FilesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.BytesStored = BSK_LinkAppData.BytesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityBytes = BSK_LinkAppData.StoreCapacityBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityFiles = BSK_LinkAppData.StoreCapacityFiles;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesNow      = BSK_LinkAppData.StoreFilesNow;
    BSK_LinkAppData.CamStorageTlm.Payload.UsedBytes     = BSK_LinkAppData.StoreUsedBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.Generation    = BSK_LinkAppData.StoreGeneration;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesEvicted  = BSK_LinkAppData.FilesEvicted;
    BSK_LinkAppData.CamStorageTlm.Payload.CapturesLost  = BSK_LinkAppData.CapturesLost;
    BSK_LinkAppData.CamStorageTlm.Payload.TransfersAcked = BSK_LinkAppData.TransfersAcked;
    BSK_LinkAppData.CamStorageTlm.Payload.State =
        BSK_LinkAppData.StoreClaimed ? BSK_LinkAppData.StoreState : (uint8)BSK_LINK_STORE_UNCLAIMED;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader));
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader), true) != CFE_SUCCESS)
    {
        BSK_LinkAppData.StorePublishFail++;
        if (BSK_LinkAppData.StorePublishFail == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam storage ledger publish rejected");
        }
    }
}

static void BSK_Link_IngestImageChunk(const void* Data, size_t Size)
{
    BskImageChunkHeader_t Header;
    const uint8*          Slice = (const uint8*)Data;
    char                  PartPath[64];
    char                  FinalPath[64];
    int32                 OsStatus;
    size_t                SliceLen;

    BSK_LinkAppData.ImgChunkCount++;
    if (Size <= sizeof(Header) || Size - sizeof(Header) > (size_t)BSK_LINK_IMG_SLICE_MAX)
    {
        BSK_LinkAppData.ImgDropCount++;
        return;
    }
    memcpy(&Header, Data, sizeof(Header));
    SliceLen = Size - sizeof(Header);

    if (BSK_LinkAppData.RefusedActive && Header.CamId == BSK_LinkAppData.RefusedCam &&
        Header.Capture == BSK_LinkAppData.RefusedCapture)
    {
        /* A refused capture stays refused, slice by slice: the recorder said
         * no to these bytes when it still could, and half a file would
         * re-ask the question at rename time with worse options. */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    if (Header.Part == 0)
    {
        /* a new capture: any still-open stream is a dropped corpse; close
         * the fd but LEAVE the .part file - evidence, not garbage */
        if (OS_ObjectIdDefined(BSK_LinkAppData.StoreFd))
        {
            OS_close(BSK_LinkAppData.StoreFd);
            BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        }
        if (BSK_LinkAppData.StoreClaimed && !BSK_Link_StoreHasRoom())
        {
            /* Full, and every byte in here is a byte the ground has not been
             * proven to hold. Refuse the capture, count the loss, and name
             * the bind the first time and every hundredth after. */
            BSK_LinkAppData.CapturesLost++;
            BSK_LinkAppData.RefusedActive   = 1;
            BSK_LinkAppData.RefusedCam      = Header.CamId;
            BSK_LinkAppData.RefusedCapture  = Header.Capture;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.CapturesLost == 1 ||
                BSK_LinkAppData.CapturesLost % BSK_LINK_SENSOR_EVENT_EVERY == 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "capture %llu/%llu refused: recorder full, nothing proven to recycle "
                                  "(lost=%llu files=%u/%u bytes=%llu/%llu)",
                                  (unsigned long long)Header.CamId, (unsigned long long)Header.Capture,
                                  (unsigned long long)BSK_LinkAppData.CapturesLost,
                                  (unsigned)BSK_LinkAppData.StoreFilesNow,
                                  (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                                  (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                                  (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
            }
            /* The ledger rides EVERY refusal, unthrottled like the events are
             * not: a ground that stopped seeing updates would read a frozen
             * CapturesLost as "only one frame lost" while the recorder kept
             * eating captures. One packet per refused capture is the price of
             * a counter that is never behind its own story. */
            BSK_Link_EmitCamStorage();
            return;
        }
        BSK_LinkAppData.RefusedActive = 0;
        snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
                 (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
        OsStatus = OS_OpenCreate(&BSK_LinkAppData.StoreFd, PartPath,
                                 OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE, OS_WRITE_ONLY);
        if (OsStatus != OS_SUCCESS)
        {
            BSK_LinkAppData.StoreFd     = OS_OBJECT_ID_UNDEFINED;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.ImgDropCount == 1)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "store cannot open %s (status %d)", PartPath, (int)OsStatus);
            }
            return;
        }
        BSK_LinkAppData.StoreCam      = Header.CamId;
        BSK_LinkAppData.StoreCapture  = Header.Capture;
        BSK_LinkAppData.StoreTotal    = Header.Total;
        BSK_LinkAppData.StoreNextPart = 0;
        BSK_LinkAppData.StoreBytes    = 0;
    }
    else if (!OS_ObjectIdDefined(BSK_LinkAppData.StoreFd) ||
             Header.CamId != BSK_LinkAppData.StoreCam ||
             Header.Capture != BSK_LinkAppData.StoreCapture ||
             Header.Part != BSK_LinkAppData.StoreNextPart || Header.Total != BSK_LinkAppData.StoreTotal)
    {
        /* out of order, foreign, or mid-stream metadata drift: count it,
         * do not chase it - the sender never hears back, by law */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    OsStatus = OS_write(BSK_LinkAppData.StoreFd, Slice + sizeof(Header), SliceLen);
    if (OsStatus != (int32)SliceLen)
    {
        OS_close(BSK_LinkAppData.StoreFd);
        BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        BSK_LinkAppData.ImgDropCount++;
        if (BSK_LinkAppData.ImgDropCount == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "store write refused (status %d, wanted %u)", (int)OsStatus,
                              (unsigned)SliceLen);
        }
        return;
    }
    BSK_LinkAppData.StoreBytes += (uint64)SliceLen;
    BSK_LinkAppData.StoreNextPart++;

    if (Header.Part + 1u < Header.Total)
    {
        return; /* mid-capture: silence is the normal voice here */
    }

    /* the last byte landed: move the file into daylight under its real name */
    snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    snprintf(FinalPath, sizeof(FinalPath), "/cf/img/frame_%llu_%llu.png",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    OS_close(BSK_LinkAppData.StoreFd);
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    if (OS_mv(PartPath, FinalPath) != OS_SUCCESS)
    {
        BSK_LinkAppData.ImgDropCount++;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "store rename failed into %s", FinalPath);
        return;
    }
    BSK_LinkAppData.FilesStored++;
    BSK_LinkAppData.BytesStored += BSK_LinkAppData.StoreBytes;
    if (BSK_LinkAppData.StoreClaimed)
    {
        BSK_Link_StoreLand(FinalPath, BSK_LinkAppData.StoreBytes);
    }
    else
    {
        /* Unclaimed is not un-inventoried: bounds may be unenforced, but a
         * file that stands is requestable, and the ground's inventory walks
         * the DIRECTORY - it never needed the ledger the claim owns. */
        BSK_Link_ManifestWrite();
    }
    BSK_Link_EmitCamStorage();
    if (BSK_LinkAppData.FilesStored == 1 ||
        BSK_LinkAppData.FilesStored % BSK_LINK_SENSOR_EVENT_EVERY == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam stored %s (%llu B) files=%llu bytes=%llu", FinalPath,
                          (unsigned long long)BSK_LinkAppData.StoreBytes,
                          (unsigned long long)BSK_LinkAppData.FilesStored,
                          (unsigned long long)BSK_LinkAppData.BytesStored);
    }
}

static void BSK_Link_DrainOneFrame(void)
{
    zmq_pollitem_t Item;
    zmq_msg_t      Topic;
    zmq_msg_t      Body;
    size_t         TopicLen;
    int            More;
    size_t         MoreLen;
    /* Roomier than the topic itself: sizing this to strlen("SENSOR") left no NUL
     * slot, so the comparison below could never match and every frame was quietly
     * counted as a foreign topic. */
    char TopicText[32];

    memset(&Item, 0, sizeof(Item));
    Item.socket = BSK_LinkZmqSocket;
    Item.events = ZMQ_POLLIN;
    if (zmq_poll(&Item, 1, 0) <= 0)
    {
        return;
    }

    if (zmq_msg_init(&Topic) != 0)
    {
        return;
    }
    if (zmq_msg_recv(&Topic, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
    {
        zmq_msg_close(&Topic);
        return;
    }

    TopicLen = zmq_msg_size(&Topic);
    memset(TopicText, 0, sizeof(TopicText));
    if (TopicLen < sizeof(TopicText))
    {
        memcpy(TopicText, zmq_msg_data(&Topic), TopicLen);
    }
    zmq_msg_close(&Topic);

    /* The payload must belong to the message whose topic we just took: if RCVMORE
     * is not set, a first frame arrived without its pair and reading on would
     * consume the NEXT message's topic as this message's payload, desynchronising
     * every frame after it. Never seen for small loopback frames, but the pairing
     * guarantee is only real if it is enforced here. */
    More    = 0;
    MoreLen = sizeof(More);
    if (zmq_getsockopt(BSK_LinkZmqSocket, ZMQ_RCVMORE, &More, &MoreLen) != 0 || !More)
    {
        BSK_LinkAppData.MalformedMsgCount++;
        return;
    }

    if (zmq_msg_init(&Body) != 0)
    {
        return;
    }
    if (zmq_msg_recv(&Body, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
    {
        zmq_msg_close(&Body);
        return;
    }

    /* The contract is exactly [topic, payload]. Frames beyond that belong to this
     * message and must be consumed with it: leaving one behind makes it the next
     * message's topic. */
    for (;;)
    {
        zmq_msg_t Extra;

        More    = 0;
        MoreLen = sizeof(More);
        if (zmq_getsockopt(BSK_LinkZmqSocket, ZMQ_RCVMORE, &More, &MoreLen) != 0 || !More)
        {
            break;
        }
        if (zmq_msg_init(&Extra) != 0)
        {
            break;
        }
        if (zmq_msg_recv(&Extra, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
        {
            zmq_msg_close(&Extra);
            break;
        }
        zmq_msg_close(&Extra);
        BSK_LinkAppData.MalformedMsgCount++;
    }

    BSK_LinkAppData.MsgRecvCount++;

    if (strcmp(TopicText, BSK_LINK_FIT_TOPIC) == 0)
    {
        /* Read even while aborting, so the console keeps saying what the world
         * claims now. The ABORT ITSELF is latched until restart, on purpose: a
         * mission that refused its ticks has already broken the lockstep gate's
         * timing, and a link that resumed on its own after a world edit would
         * hide the very mistake this verdict exists to make loud. */
        if (!BSK_Link_DecodeFitFrame(zmq_msg_data(&Body), zmq_msg_size(&Body)))
        {
            BSK_LinkAppData.MalformedMsgCount++;
        }
        zmq_msg_close(&Body);
        return;
    }

    if (strcmp(TopicText, BSK_LINK_SENSOR_TOPIC) == 0)
    {
        if (BSK_LinkAppData.FitAbort)
        {
            /* A mission that cannot say WHICH parts it is flying does not
             * fly. Refusing the tick stalls the lockstep gate, which names the
             * stall in its own log; silently decoding a fit known to be
             * mislabelled would be the worse failure. */
            BSK_LinkAppData.FitRefusedTicks++;
            zmq_msg_close(&Body);
            return;
        }
        if (!BSK_Link_DecodeSensorFrame(zmq_msg_data(&Body), zmq_msg_size(&Body)))
        {
            BSK_LinkAppData.MalformedMsgCount++;
            zmq_msg_close(&Body);
            return;
        }

        BSK_LinkAppData.SensorMsgCount++;

        /* The timecode this frame carries becomes the mission clock BEFORE the
         * frame wakes anyone: SET_MET reaches the TIME task's pipe first, so
         * TIME is queued ahead of every consumer this publish wakes, and a task
         * deciding on this frame reads a clock freshly set to physics time.
         * No API promises that task order - the clock bench measures it.
         * Gated by the TIME AUTHORITY: in FREEZE the frame stops touching the
         * clock, and the ground's sets stand until FOLLOW is restored. */
        if (BSK_LinkAppData.TimeFollowFrame)
        {
            BSK_Link_SyncMissionTime();
        }

        /* The decoded frame becomes mission telemetry: fcs runs its control law
         * on this MsgId, and the beacon streams it, so COSMOS sees exactly what
         * the satellite senses - nothing the simulator knows can sneak in,
         * because only decoded link bytes are copied into the payload. */
        BSK_Link_PublishSensorFrame();

        /* The fit report does NOT ride here. It was once blamed for the
         * chief digest's move (8f0def1f -> f393a441, every flight), and
         * the bench cleared it: a build that published nothing moved the
         * digest too. The mover was the arrival-timed gain command -
         * stamped to its frame now - not the report's seat. The seat law
         * stands for the report's own reason: it speaks on a CHANGE of
         * fit knowledge (BSK_Link_AnnounceFitState at the bottom of the
         * run loop), never on the tick's metronome, so a healthy session
         * crosses exactly one report and says nothing more. */

        /* ...and the same edge strobes the sequencer, so a whole-second ATS tag
         * is decided on the frame that owns it, on the clock just slaved to
         * that frame. (Why this is its own 8-byte message: BSK_Link_WakeSequencer.) */
        BSK_Link_WakeSequencer();

        /* EVS on the first frame and then once per N, so a 1 Hz feed does not
         * flood the event bus. Values here came out of the EDS decode. */
        if ((BSK_LinkAppData.SensorMsgCount == 1) ||
            ((BSK_LinkAppData.SensorMsgCount % BSK_LINK_SENSOR_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_SENSOR_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "basilisk sensor frame t=%.1fs frame=%llu wx=%+.5f wy=%+.5f wz=%+.5f total=%lu",
                              BSK_LinkAppData.LastSimTimeS, (unsigned long long)BSK_LinkAppData.LastFrame,
                              BSK_LinkAppData.OmegaBnB[0], BSK_LinkAppData.OmegaBnB[1], BSK_LinkAppData.OmegaBnB[2],
                              (unsigned long)BSK_LinkAppData.SensorMsgCount);
        }
    }
    else if (strcmp(TopicText, BSK_LINK_IMG_TOPIC) == 0)
    {
        /* Store outlet: bytes become files. Fire-and-forget by
         * design - counted and reported, never acked; the record of a
         * damaged transfer is the .part file itself. */
        BSK_Link_IngestImageChunk(zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else
    {
        /* Observability frames are registry rows: one generic consumer
         * per topic in orrery_frames.h, each on its own scratch space and its
         * own MsgId, never part of the barrier. Failure is counted, not
         * fatal - knowledge missing changes the screen, not the physics. */
        const int RowIndex = BSK_Link_WorldFrameLookup(TopicText);

        if (RowIndex >= 0)
        {
            if (!BSK_Link_WorldFrame((unsigned)RowIndex, zmq_msg_data(&Body), zmq_msg_size(&Body)))
            {
                BSK_LinkAppData.MalformedMsgCount++;
            }
        }
        else
        {
            BSK_LinkAppData.TopicSkipCount++;
            if (BSK_LinkAppData.TopicSkipCount == 1)
            {
                CFE_EVS_SendEvent(BSK_LINK_TOPIC_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "link frame on unexpected topic '%s'", TopicText);
            }
        }
    }

    zmq_msg_close(&Body);
}

/* -------------------------------------------------------------------------- */

static void BSK_Link_ResolveEndpoint(char *Buffer, const char *EnvName)
{
    const char *Env = getenv(EnvName);

    if (Env != NULL && Env[0] != '\0')
    {
        strncpy(Buffer, Env, BSK_LINK_ENDPOINT_MAX - 1);
        Buffer[BSK_LINK_ENDPOINT_MAX - 1] = '\0';
    }
    /* else: keep the compiled default already in the buffer */
}

static int32 BSK_Link_AppInit(void)
{
    CFE_Status_t Status;

    memset(&BSK_LinkAppData, 0, sizeof(BSK_LinkAppData));

    /* Fleet blocks: before any socket or EVS uses the endpoints. */
    BSK_Link_ResolveEndpoint(BSK_LinkSensorEndpoint, "ORRERY_ZMQ_SENSOR_ENDPOINT");
    BSK_Link_ResolveEndpoint(BSK_LinkCmdEndpoint, "ORRERY_ZMQ_CMD_ENDPOINT");

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    /* TIME AUTHORITY boots in the frame's hands: the clock follows physics
     * until the ground commands FREEZE. Forgetting can only leave the clock
     * with the world, never with a stale recollection of a command. */
    BSK_LinkAppData.TimeFollowFrame = true;

    Status = CFE_SB_CreatePipe(&BSK_LinkAppData.CmdPipe, BSK_LINK_PIPE_DEPTH, "BSK_LINK.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08x",
                          (unsigned int)Status);
        return Status;
    }

    /* The control loop closes through this app: fcs publishes torque on the bus
     * and bsk_link is its only exit to the sim. A failed subscribe would leave
     * the satellite unable to act on its own decisions, so it is an init-time
     * error, loudly, not a silent drop. */
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_SENSOR_FRAME_TLM_MID), sizeof(BSK_LinkAppData.SensorFrameTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.FitStateTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_FIT_STATE_TLM_MID), sizeof(BSK_LinkAppData.FitStateTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_CAM_STORAGE_TLM_MID), sizeof(BSK_LinkAppData.CamStorageTlm));
    /* The store's home, and the idle seat of a fd that is only
     * ever real mid-capture. mkdir is best-effort by law (EEXIST is fine);
     * if the directory genuinely cannot exist, the first chunk's EVS line
     * says so loudly instead of the first frame dying quietly. */
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    OS_mkdir("/cf/img", 0);
    for (unsigned RowIndex = 0; RowIndex < BSK_LINK_FRAME_ROWS; ++RowIndex)
    {
        /* One pre-initialized message per registry row: header sized once,
         * like the stock apps, so sequence counts flow. Total length is the
         * 16 B header plus the container bytes the registry declared. */
        CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.WorldFrameTlm[RowIndex].TelemetryHeader),
                     CFE_SB_ValueToMsgId(BskLink_WorldFrames[RowIndex].Mid),
                     sizeof(CFE_MSG_TelemetryHeader_t) + BskLink_WorldFrames[RowIndex].Size);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TORQUE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "torque subscribe failed, status=%08x; control egress DEAD", (unsigned int)Status);
    }
    /* The lockstep gate depends on this subscription exactly as the control
     * loop depends on the one above: an unforwarded ack stalls the sim. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_STEP_ACK_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "step ack subscribe failed, status=%08x; lockstep gate DEAD", (unsigned int)Status);
    }
    /* Camera config egress. A failed subscribe costs a bird its
     * eye's command surface, never its control loop: loud, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_CAM_CONFIG_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cam config subscribe failed, status=%08x; camera command surface DEAD",
                          (unsigned int)Status);
    }
    /* Burn frame egress. Failed subscribe = the craft thinks it is thrusting
     * while the world sees nothing - the two ledgers will show it at the
     * bench; the control and gate paths above stay untouched. Loud, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_BURN_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "burn frame subscribe failed, status=%08x; burn egress DEAD", (unsigned int)Status);
    }
    /* TIME AUTHORITY ground commands. A failed subscribe leaves the clock in
     * the frame's hands forever - a degraded craft, not a broken one, so it
     * is loud, not fatal: without these the ground simply keeps losing the
     * TIME SET refusals, which is the honest failure to see. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SET_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SYNC_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    /* The recorder's witnesses, both on CF's own MIDs: what CF was asked to
     * transfer (with the class the ground chose) and how CF closed each
     * transaction. A failed subscribe costs the store its ability to forget
     * - frames still land, nothing recycles - so: loud, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_CMD_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cf command witness subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_EOT_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "eot witness subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }

    /* The recorder, before any byte can land: claim the scenario's row, then
     * take stock of what the store already holds. */
    BSK_Link_StoreResolve();
    BSK_Link_StoreSeed();

    /* Resolve the linked-in database before accepting any traffic: if the schema is
     * not there, every frame would otherwise count as malformed. Looking the type
     * name up also proves the display half of the database survived the link
     * (whole-archive is what keeps it there at all).
     *
     * The name is the identity we resolve at runtime. The generated constant from
     * bsk_link_eds_defines.h is a data-type-dictionary INDEX, not a packed EdsLib_Id_t
     * (which also encodes genre/app/format), so the two are not comparable - the
     * constant's job is to prove this app was compiled against the same EDS tree. */
    EdsLib_Binding_Initialize();
    BSK_LinkSensorTypeId = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, BSK_LINK_SENSOR_TYPE_NAME);

    if (!EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "EDS database has no %s; link decode disabled", BSK_LINK_SENSOR_TYPE_NAME);
    }
    else if (!EdsLib_Is_DataType(BSK_LinkSensorTypeId))
    {
        /* Name resolved to something that is not a data type: wrong package, wrong
         * kind of entity. Either way, decoding it would produce nonsense. */
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "%s is not an EDS data type (id=%lu); link decode disabled", BSK_LINK_SENSOR_TYPE_NAME,
                          (unsigned long)BSK_LinkSensorTypeId);
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
    }

    if (EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        EdsLib_DataTypeDB_DerivedTypeInfo_t DerivInfo;

        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkSensorTypeId, &DerivInfo) != EDSLIB_SUCCESS)
        {
            DerivInfo.MaxSize.Bytes = 0;
        }
        BSK_LinkSensorFrameSize = DerivInfo.MaxSize.Bytes;
        BSK_LinkFrameBuffer = EdsLib_Binding_AllocManagedBuffer(DerivInfo.MaxSize.Bytes);
        if (BSK_LinkFrameBuffer == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte sensor frame; link decode disabled",
                              (unsigned int)DerivInfo.MaxSize.Bytes);
            BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
        }
    }

    /* Referenced so the generated header stays load-bearing: if the BSK_LINK package
     * ever disappears from the EDS tree, this app stops compiling rather than failing
     * in flight. */
    if (EdsContainer_BSK_LINK_SensorFrame_DATADICTIONARY == EDS_PACKAGE_BSK_LINK_DATATYPEDB_RESERVED)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "compiled EDS schema has no SensorFrame; rebuild edslink/");
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
    }

    /* Boot handshake: resolve the FitManifest schema like every other
     * inbound frame. A defs build without the container is reported once and
     * simply leaves the link without a verdict - which the operator learns
     * from the missing FIT event, not from a silent pass. */
    BSK_LinkFitTypeId = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, BSK_LINK_FIT_TYPE_NAME);
    if (EdsLib_Is_DataType(BSK_LinkFitTypeId))
    {
        EdsLib_DataTypeDB_DerivedTypeInfo_t FitInfo;

        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkFitTypeId, &FitInfo) == EDSLIB_SUCCESS)
        {
            BSK_LinkFitFrameSize = FitInfo.MaxSize.Bytes;
            BSK_LinkFitBuffer    = EdsLib_Binding_AllocManagedBuffer(FitInfo.MaxSize.Bytes);
        }
        if (BSK_LinkFitBuffer == NULL)
        {
            BSK_LinkFitTypeId = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte fit manifest; handshake disabled",
                              (unsigned int)BSK_LinkFitFrameSize);
        }
    }
    else
    {
        BSK_LinkFitTypeId = EDSLIB_ID_INVALID;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "EDS database has no %s; fit handshake disabled", BSK_LINK_FIT_TYPE_NAME);
    }

    /* World frames: resolve every generated table row against the
     * linked schema, and disable - by name - any row the schema cannot
     * answer for. This is also the runtime registry check: the REAL size of
     * the container must equal the registry's declared size, or the table
     * is stale (re-run codegen/emit_frames.py) - a row that disagrees never
     * decodes, and the event bus says which and why. Never guess a schema. */
    for (unsigned RowIndex = 0; RowIndex < BSK_LINK_FRAME_ROWS; ++RowIndex)
    {
        const BskLink_WorldFrameDef_t     *Row       = &BskLink_WorldFrames[RowIndex];
        EdsLib_DataTypeDB_DerivedTypeInfo_t DerivInfo;

        BSK_LinkWorldTypeIds[RowIndex] = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, Row->Container);
        if (!EdsLib_Is_DataType(BSK_LinkWorldTypeIds[RowIndex]))
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "EDS database has no %s; %s decode disabled", Row->Container, Row->Label);
            continue;
        }
        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkWorldTypeIds[RowIndex], &DerivInfo) !=
                EDSLIB_SUCCESS ||
            DerivInfo.MaxSize.Bytes != Row->Size)
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "%s is %u bytes in schema but %u in the registry table - re-run emit_frames",
                              Row->Container, (unsigned int)DerivInfo.MaxSize.Bytes, (unsigned int)Row->Size);
            continue;
        }
        BSK_LinkWorldBuffers[RowIndex] = EdsLib_Binding_AllocManagedBuffer(DerivInfo.MaxSize.Bytes);
        if (BSK_LinkWorldBuffers[RowIndex] == NULL)
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte %s frame; decode disabled",
                              (unsigned int)DerivInfo.MaxSize.Bytes, Row->Label);
        }
    }

    CFE_ES_WaitForStartupSync(true);

    /* Egress socket, created once: PUSH connects eagerly (ZeroMQ keeps
     * retrying on its own), and the HWM bounds the queue so a sim that never
     * comes up costs a bounded ring of commands, never unbounded memory. */
    if (BSK_LinkZmqContext == NULL)
    {
        BSK_LinkZmqContext = zmq_ctx_new();
    }
    if (BSK_LinkZmqContext == NULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_ctx_new failed");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    BSK_LinkZmqPushSocket = zmq_socket(BSK_LinkZmqContext, ZMQ_PUSH);
    if (BSK_LinkZmqPushSocket == NULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq PUSH socket failed: %s",
                          zmq_strerror(errno));
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    {
        int Hwm = BSK_LINK_EGRESS_HWM;
        zmq_setsockopt(BSK_LinkZmqPushSocket, ZMQ_SNDHWM, &Hwm, sizeof(Hwm));
    }
    zmq_connect(BSK_LinkZmqPushSocket, BSK_LinkCmdEndpoint);

    CFE_EVS_SendEvent(BSK_LINK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "BSK_LINK initialized, basilisk feed %s -> tlm, %s <- commands, EDS decode %s",
                      BSK_LinkSensorEndpoint, BSK_LinkCmdEndpoint,
                      EdsLib_Is_Valid(BSK_LinkSensorTypeId) ? "ready" : "DISABLED");

    return CFE_SUCCESS;
}

/* -------------------------------------------------------------------------- */

static void BSK_Link_ZmqTryConnect(void)
{
    int    ReconnectDelayMs = 250; /* ms; ZMQ_RECONNECT_IVL value, not the option id */
    int    OptionRc;

    if (BSK_LinkZmqConnected)
    {
        return;
    }

    if (BSK_LinkZmqContext == NULL)
    {
        BSK_LinkZmqContext = zmq_ctx_new();
        if (BSK_LinkZmqContext == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_ctx_new failed");
            return;
        }
    }

    if (BSK_LinkZmqSocket == NULL)
    {
        BSK_LinkZmqSocket = zmq_socket(BSK_LinkZmqContext, ZMQ_SUB);
        if (BSK_LinkZmqSocket == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_socket failed: %s",
                              zmq_strerror(errno));
            return;
        }

        /* Subscribe to every topic and filter in code: the command echo and truth
         * channels are on other ports, but a future multi-topic sensor feed should
         * not need a config change here. */
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_SUBSCRIBE, "", 0);
        /* ZeroMQ retries TCP connect on its own; cap the interval so a sim
         * that starts after cFS still gets picked up quickly. */
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_RECONNECT_IVL, &ReconnectDelayMs, sizeof(ReconnectDelayMs));
    }

    OptionRc = zmq_connect(BSK_LinkZmqSocket, BSK_LinkSensorEndpoint);
    BSK_LinkAppData.ZmqConnectAttempts++;
    if (OptionRc == 0)
    {
        BSK_LinkZmqConnected = true;
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_CONNECT_INF_EID, CFE_EVS_EventType_INFORMATION, "connected to basilisk feed %s",
                          BSK_LinkSensorEndpoint);
    }
}

/* -------------------------------------------------------------------------- */

static void BSK_Link_DrainZmq(void)
{
    if (!BSK_LinkZmqConnected)
    {
        BSK_Link_ZmqTryConnect();
        if (!BSK_LinkZmqConnected)
        {
            return;
        }
    }

    if (!EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        return;
    }

    /* Bound the drain: a scenario faster than the app must not starve the pipe. */
    for (uint32 Count = 0; Count < BSK_LINK_DRAIN_BUDGET; ++Count)
    {
        BSK_Link_DrainOneFrame();
    }
}

/* -------------------------------------------------------------------------- */

void BSK_LINK_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = BSK_Link_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            /* Ground commands and fcs torque, both on one pipe. */
            Status = CFE_SB_ReceiveBuffer(&BufPtr, BSK_LinkAppData.CmdPipe,
                                  (BSK_LinkAppData.SbDwellMs == 0 ? BSK_LINK_SB_DWELL_MAX_MS
                                                        : (int)BSK_LinkAppData.SbDwellMs));
            if (Status == CFE_SUCCESS)
            {
                CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
                CFE_SB_MsgId_Atom_t MsgIdValue;
                size_t          MsgSize = 0;

                CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
                CFE_MSG_GetSize(&BufPtr->Msg, &MsgSize);
                MsgIdValue = CFE_SB_MsgIdToValue(MsgId);
                if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TORQUE_COMMAND_TLM_MID)
                {
                    BSK_Link_ForwardTorque(BufPtr);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_STEP_ACK_TLM_MID)
                {
                    BSK_Link_ForwardStepAck(BufPtr);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_CAM_CONFIG_TLM_MID)
                {
                    BSK_Link_ForwardCamConfig(BufPtr);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_BURN_COMMAND_TLM_MID)
                {
                    BSK_Link_ForwardBurn(BufPtr);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SET_MID)
                {
                    BSK_Link_HandleTimeSet(BufPtr, MsgSize);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SYNC_MID)
                {
                    BSK_Link_HandleTimeSync(BufPtr, MsgSize);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_CMD_MID)
                {
                    BSK_Link_WitnessCfCommand(BufPtr, MsgSize);
                }
                else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_EOT_TLM_MID)
                {
                    BSK_Link_WitnessEot(BufPtr, MsgSize);
                }
                /* Any other MsgId (e.g. future ground commands) is accounted in
                 * MsgRecvCount only; there is no second consumer to surprise. */
            }

            BSK_Link_DrainZmq();

            /* The fit report crosses only when its knowledge changed - no
             * cadence, no metronome, never the tick the physics rides
             * (BSK_Link_AnnounceFitState carries the measurements). */
            BSK_Link_AnnounceFitState();
        }
    }

    CFE_ES_WriteToSysLog("BSK_LINK exit: recv=%lu frames=%lu bad=%lu other_topic=%lu torque=%lu/%lu/%lu acks=%lu/%lu/%lu cam=%lu/%lu/%lu burn=%lu/%lu/%lu store=%llu files/%llu B drops=%lu\n",
                         (unsigned long)BSK_LinkAppData.MsgRecvCount,
                         (unsigned long)BSK_LinkAppData.SensorMsgCount,
                         (unsigned long)BSK_LinkAppData.MalformedMsgCount,
                         (unsigned long)BSK_LinkAppData.TopicSkipCount,
                         (unsigned long)BSK_LinkAppData.TorqueRecvCount,
                         (unsigned long)BSK_LinkAppData.TorqueFwdCount,
                         (unsigned long)BSK_LinkAppData.TorqueDropCount,
                         (unsigned long)BSK_LinkAppData.AckRecvCount,
                         (unsigned long)BSK_LinkAppData.AckFwdCount,
                         (unsigned long)BSK_LinkAppData.AckDropCount,
                         (unsigned long)BSK_LinkAppData.CamRecvCount,
                         (unsigned long)BSK_LinkAppData.CamFwdCount,
                         (unsigned long)BSK_LinkAppData.CamDropCount,
                         (unsigned long)BSK_LinkAppData.BurnRecvCount,
                         (unsigned long)BSK_LinkAppData.BurnFwdCount,
                         (unsigned long)BSK_LinkAppData.BurnDropCount,
                         (unsigned long long)BSK_LinkAppData.FilesStored,
                         (unsigned long long)BSK_LinkAppData.BytesStored,
                         (unsigned long)BSK_LinkAppData.ImgDropCount);

    CFE_ES_ExitApp(RunStatus);
}
