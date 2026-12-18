/*
 * bsk_link sockets and reader task: the SUB feed from the sim, its topic dispatch, and the
 * egress PUSH socket. The reader holds BSK_LinkDataMutex around app data, never across a wait. */

/* dl_iterate_phdr and RTLD_NODELETE are GNU extensions. */
#define _GNU_SOURCE

#include "bsk_link_internal.h"

#include <dlfcn.h>
#include <errno.h>
#include <link.h>
#include <stdlib.h>
#include <string.h>
#include <zmq.h>

#include "bsk_link_events.h"

static void *BSK_LinkZmqContext  = NULL;
static void *BSK_LinkZmqSocket   = NULL;

/* Endpoints resolved once at init from the environment, else the compiled defaults. */
#define BSK_LINK_ENDPOINT_MAX 128
static char BSK_LinkSensorEndpoint[BSK_LINK_ENDPOINT_MAX] = BSK_LINK_ZMQ_ENDPOINT;
static char BSK_LinkCmdEndpoint[BSK_LINK_ENDPOINT_MAX]    = BSK_LINK_ZMQ_CMD_ENDPOINT;
static bool  BSK_LinkZmqConnected = false;

/* Egress (cFS -> sim) PUSH socket; SUB sockets cannot send. */
static void *BSK_LinkZmqPushSocket = NULL;

static CFE_ES_TaskId_t BSK_LinkReaderTaskID;
static volatile bool   BSK_LinkReaderRun    = false;
static volatile bool   BSK_LinkReaderActive = false;

static void BSK_Link_ReaderTask(void);

/* --------------------------------------------------------------------------
 */

/**
 * Send [topic, payload] on the egress PUSH socket; false if there is no socket or the queue is full.
 * The bus payload already has the BSK_LINK wire layout, so no encoding is needed. */
bool BSK_Link_EgressFrame(const void *Payload, size_t Size, const char *TopicText)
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

    /* On failure the messages are still owned here and must be closed. */
    zmq_msg_close(&Topic);
    zmq_msg_close(&Out);
    return false;
}

/**
 * Delete the app an instructor SIM_FAULT frame names, as that app crashing; ground restarts it. */
static void BSK_Link_SimFault(const void *Data, size_t Size)
{
    char           Name[BSK_LINK_SIM_FAULT_NAME_BYTES + 1];
    CFE_ES_AppId_t AppId;
    CFE_Status_t   Status;

    if (Size == 0 || Size > BSK_LINK_SIM_FAULT_NAME_BYTES)
    {
        BSK_LinkAppData.MalformedMsgCount++;
        return;
    }
    memset(Name, 0, sizeof(Name));
    memcpy(Name, Data, Size);

    Status = CFE_ES_GetAppIDByName(&AppId, Name);
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_ES_DeleteApp(AppId);
    }
    if (Status == CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SIM_FAULT_EID, CFE_EVS_EventType_ERROR,
                          "instructor fault: app %s deleted", Name);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_SIM_FAULT_EID, CFE_EVS_EventType_ERROR,
                          "instructor fault: app %s not deleted, status 0x%08lX", Name,
                          (unsigned long)Status);
    }
}

/**
 * Flip the bit an instructor SIM_UPSET frame names in a table's active buffer, as a single-event
 * upset in the memory that holds it. Table services and the table's owner see nothing; CS does. */
_Static_assert(sizeof(BSK_Link_SimUpset_t) == 48, "SIM_UPSET wire layout");
_Static_assert(BSK_LINK_SIM_UPSET_NAME_BYTES <= CFE_MISSION_TBL_MAX_FULL_NAME_LEN, "SIM_UPSET table name");

static void BSK_Link_SimUpset(const void *Data, size_t Size)
{
    BSK_Link_SimUpset_t Upset;
    CFE_TBL_Info_t      Info;
    CFE_TBL_Handle_t    Handle = CFE_TBL_BAD_TABLE_HANDLE;
    void               *Addr   = NULL;
    CFE_Status_t        Status;

    if (Size != sizeof(Upset))
    {
        BSK_LinkAppData.MalformedMsgCount++;
        return;
    }
    memcpy(&Upset, Data, sizeof(Upset));
    Upset.Table[sizeof(Upset.Table) - 1] = '\0';

    Status = CFE_TBL_GetInfo(&Info, Upset.Table);
    if (Status == CFE_SUCCESS && (Upset.Offset >= Info.Size || Upset.Bit > 7))
    {
        CFE_EVS_SendEvent(BSK_LINK_SIM_UPSET_EID, CFE_EVS_EventType_ERROR,
                          "instructor fault: no bit %u of byte %lu in table %s (%lu bytes)",
                          (unsigned)Upset.Bit, (unsigned long)Upset.Offset, Upset.Table,
                          (unsigned long)Info.Size);
        return;
    }
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_TBL_Share(&Handle, Upset.Table);
    }
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_TBL_GetAddress(&Addr, Handle);
        if (Status >= CFE_SUCCESS && Addr != NULL)
        {
            ((uint8 *)Addr)[Upset.Offset] ^= (uint8)(1u << Upset.Bit);
            CFE_TBL_ReleaseAddress(Handle);
            Status = CFE_SUCCESS;
        }
        CFE_TBL_Unregister(Handle);
    }
    if (Status == CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SIM_UPSET_EID, CFE_EVS_EventType_ERROR,
                          "instructor fault: bit %u of byte %lu flipped in table %s",
                          (unsigned)Upset.Bit, (unsigned long)Upset.Offset, Upset.Table);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_SIM_UPSET_EID, CFE_EVS_EventType_ERROR,
                          "instructor fault: table %s not upset, status 0x%08lX", Upset.Table,
                          (unsigned long)Status);
    }
}

/**
 * Receive one multipart [topic, payload] frame from the feed, if one is queued, and dispatch it. */
static void BSK_Link_DrainOneFrame(void)
{
    zmq_pollitem_t Item;
    zmq_msg_t      Topic;
    zmq_msg_t      Body;
    size_t         TopicLen;
    int            More;
    size_t         MoreLen;
    /* Sized past "SENSOR" so the NUL fits and the comparison can match. */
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

    /* Without RCVMORE the next read would take the next message's topic as this payload. */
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

    /* Drain extra frames so they do not become the next message's topic. */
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

    if (strcmp(TopicText, BSK_LINK_EQUIPMENT_TOPIC) == 0)
    {
        /* Keep decoding while aborted for the console; the abort latches until restart. */
        if (!BSK_Link_DecodeEquipmentFrame(zmq_msg_data(&Body), zmq_msg_size(&Body)))
        {
            BSK_LinkAppData.MalformedMsgCount++;
        }
        zmq_msg_close(&Body);
        return;
    }

    if (strcmp(TopicText, BSK_LINK_SENSOR_TOPIC) == 0)
    {
        if (BSK_LinkAppData.EquipmentAbort)
        {
            /* Refuse the tick; the lockstep driver reports the stall. */
            BSK_LinkAppData.EquipmentRefusedTicks++;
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

        /* Set the clock before publishing so every consumer sees this frame's time. */
        BSK_Link_SyncMissionTime();

        /* Publish the decoded frame; fcs and the downlink consume it. */
        BSK_Link_PublishSensorFrame();

        /* The equipment report is published on change only (BSK_Link_AnnounceEquipmentState). */

        /* Wake the sequencer on the same frame so ATS tags resolve against this frame's time. */
        BSK_Link_WakeSequencer();

        /* Event on the first frame, then once per N. */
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
    else if (strcmp(TopicText, BSK_LINK_SIM_FAULT_TOPIC) == 0)
    {
        BSK_Link_SimFault(zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else if (strcmp(TopicText, BSK_LINK_SIM_UPSET_TOPIC) == 0)
    {
        BSK_Link_SimUpset(zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else if (strcmp(TopicText, BSK_LINK_IMG_TOPIC) == 0)
    {
        /* Image chunks: counted and reported, never acknowledged. */
        BSK_Link_IngestImageChunk(zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else
    {
        /* Observability frames: one generic consumer per row in orrery_frames.h; failures are counted. */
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

/* --------------------------------------------------------------------------
 */

static void BSK_Link_ResolveEndpoint(char *Buffer, const char *EnvName)
{
    const char *Env = getenv(EnvName);

    if (Env != NULL && Env[0] != '\0')
    {
        strncpy(Buffer, Env, BSK_LINK_ENDPOINT_MAX - 1);
        Buffer[BSK_LINK_ENDPOINT_MAX - 1] = '\0';
    }
    /* else: keep the compiled default */
}

/**
 * Resolve both endpoints from the environment; call before any socket or EVS use. */
void BSK_Link_ResolveEndpoints(void)
{
    BSK_Link_ResolveEndpoint(BSK_LinkSensorEndpoint, "ORRERY_ZMQ_SENSOR_ENDPOINT");
    BSK_Link_ResolveEndpoint(BSK_LinkCmdEndpoint, "ORRERY_ZMQ_CMD_ENDPOINT");
}

const char *BSK_Link_SensorEndpoint(void)
{
    return BSK_LinkSensorEndpoint;
}

const char *BSK_Link_CmdEndpoint(void)
{
    return BSK_LinkCmdEndpoint;
}

/** dl_iterate_phdr callback: mark the loaded libzmq as never unloaded. */
static int BSK_Link_PinZmqObject(struct dl_phdr_info *Info, size_t Size, void *Pinned)
{
    (void)Size;
    if (Info->dlpi_name != NULL && strstr(Info->dlpi_name, "/libzmq.so") != NULL)
    {
        *(bool *)Pinned = dlopen(Info->dlpi_name, RTLD_NOW | RTLD_NOLOAD | RTLD_NODELETE) != NULL;
        return 1;
    }
    return 0;
}

/**
 * Keep libzmq mapped after bsk_link.so unloads. A SIGTERM shutdown unloads app modules
 * without running the app's exit path, and ZMQ's I/O threads would then run unmapped code. */
static void BSK_Link_PinZmq(void)
{
    bool Pinned = false;
    (void)dl_iterate_phdr(BSK_Link_PinZmqObject, &Pinned);
    if (!Pinned)
    {
        CFE_ES_WriteToSysLog("BSK_LINK: libzmq not pinned; a shutdown may fault in a ZMQ thread\n");
    }
}

/** Create the ZMQ context and pin libzmq for the life of the process. */
static void *BSK_Link_NewZmqContext(void)
{
    void *Context = zmq_ctx_new();
    if (Context != NULL)
    {
        BSK_Link_PinZmq();
    }
    return Context;
}

/**
 * Close both sockets and end the ZMQ context; call only after the reader has stopped. */
void BSK_Link_CloseZmq(void)
{
    int Linger = 0;
    if (BSK_LinkReaderActive)
    {
        return;
    }
    if (BSK_LinkZmqSocket != NULL)
    {
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_LINGER, &Linger, sizeof(Linger));
        zmq_close(BSK_LinkZmqSocket);
        BSK_LinkZmqSocket = NULL;
    }
    if (BSK_LinkZmqPushSocket != NULL)
    {
        zmq_setsockopt(BSK_LinkZmqPushSocket, ZMQ_LINGER, &Linger, sizeof(Linger));
        zmq_close(BSK_LinkZmqPushSocket);
        BSK_LinkZmqPushSocket = NULL;
    }
    if (BSK_LinkZmqContext != NULL)
    {
        zmq_ctx_term(BSK_LinkZmqContext);
        BSK_LinkZmqContext = NULL;
    }
}

/**
 * Open and connect the egress PUSH socket. */
int32 BSK_Link_OpenEgress(void)
{
    /* PUSH connects eagerly; the HWM bounds the queue if the sim never comes up. */
    if (BSK_LinkZmqContext == NULL)
    {
        BSK_LinkZmqContext = BSK_Link_NewZmqContext();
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

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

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
        BSK_LinkZmqContext = BSK_Link_NewZmqContext();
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

        /* Subscribe to all topics and filter in code. */
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_SUBSCRIBE, "", 0);
        /* Cap the reconnect interval so a late sim is picked up quickly. */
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

/* --------------------------------------------------------------------------
 */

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

    if (!BSK_Link_SensorDecodeReady())
    {
        return;
    }

    /* Bound the drain so the pipe is not starved. */
    for (uint32 Count = 0; Count < BSK_LINK_DRAIN_BUDGET; ++Count)
    {
        BSK_Link_DrainOneFrame();
    }
}

/* Reader task: blocks in zmq_poll until a frame arrives; the timeout bounds connect retry
 * and shutdown latency. */
static void BSK_Link_ReaderTask(void)
{
    zmq_pollitem_t Item;

    BSK_LinkReaderActive = true;
    while (BSK_LinkReaderRun)
    {
        if (BSK_LinkZmqSocket != NULL)
        {
            memset(&Item, 0, sizeof(Item));
            Item.socket = BSK_LinkZmqSocket;
            Item.events = ZMQ_POLLIN;
            (void)zmq_poll(&Item, 1, BSK_LINK_READER_WAIT_MS);
        }
        else
        {
            OS_TaskDelay(BSK_LINK_READER_WAIT_MS);
        }

        if (OS_MutSemTake(BSK_LinkDataMutex) == OS_SUCCESS)
        {
            BSK_Link_DrainZmq();
            BSK_Link_AnnounceEquipmentState();
            OS_MutSemGive(BSK_LinkDataMutex);
        }
    }
    BSK_LinkReaderActive = false;
}

/**
 * Start the reader task; it creates the SUB socket itself. */
int32 BSK_Link_StartReader(void)
{
    BSK_LinkReaderRun = true;
    if (CFE_ES_CreateChildTask(&BSK_LinkReaderTaskID, "BSK_LinkReader", BSK_Link_ReaderTask,
                               CFE_ES_TASK_STACK_ALLOCATE, BSK_LINK_READER_STACK,
                               BSK_LINK_READER_PRIORITY, 0) != CFE_SUCCESS)
    {
        BSK_LinkReaderRun = false;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "could not start the world's reader task");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    return CFE_SUCCESS;
}

/**
 * Stop the reader task and wait, bounded, until it has left its loop. */
void BSK_Link_StopReader(void)
{
    BSK_LinkReaderRun = false;
    for (uint32 Wait = 0; BSK_LinkReaderActive && Wait < BSK_LINK_READER_WAIT_MS; ++Wait)
    {
        OS_TaskDelay(1);
    }
}
