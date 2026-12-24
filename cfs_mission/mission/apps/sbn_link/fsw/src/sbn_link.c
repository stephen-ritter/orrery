/*
 * SBN protocol module for crosslinks carried by the link service.
 *
 * The net listens on its configured address, on port ORRERY_XLINK_PORT when that is set.
 * The link service dials it once per crosslink and first sends a hello (module message
 * SBN_LINK_HELLO_MSG) whose processor id names the peer at the far end. Frames are SBN's
 * packed messages back to back, so the link service reads their length from the header.
 * A peer is connected from its hello until its connection closes; SBN then sends it the
 * protocol and subscriptions.
 */
#include <string.h>

#include "cfe.h"
#include "orrery_port.h"
#include "sbn_interfaces.h"
#include "sbn_platform_cfg.h"

/* Module message types carry SBN_MODULE_SPECIFIC_MESSAGE_ID_MASK; the core ignores them. */
#define SBN_LINK_HELLO_MSG 0xA1

#define SBN_LINK_EXPECTED_VERSION 6

typedef struct
{
    bool                 InUse;
    osal_id_t            Socket;
    SBN_PeerInterface_t *Peer;
    uint8                Buf[SBN_MAX_PACKED_MSG_SZ];
} SBN_Link_Conn_t;

typedef struct
{
    OS_SockAddr_t Addr;
    osal_id_t     Socket;
} SBN_Link_Net_t;

typedef struct
{
    SBN_Link_Conn_t *Conn;
} SBN_Link_Peer_t;

static SBN_ProtocolOutlet_t SBN;
static SBN_Link_Conn_t      Conns[SBN_MAX_PEER_CNT];
static uint8                SendBuf[SBN_MAX_PACKED_MSG_SZ];

_Static_assert(sizeof(SBN_Link_Net_t) <= sizeof(((SBN_NetInterface_t *)0)->ModulePvt), "net state too big");
_Static_assert(sizeof(SBN_Link_Peer_t) <= sizeof(((SBN_PeerInterface_t *)0)->ModulePvt), "peer state too big");

static SBN_Status_t Init(int Version, CFE_EVS_EventID_t BaseEID, SBN_ProtocolOutlet_t *Outlet)
{
    (void)BaseEID;
    if (Version != SBN_LINK_EXPECTED_VERSION || Outlet == NULL)
    {
        OS_printf("SBN_LINK: protocol version %d, expected %d\n", Version, SBN_LINK_EXPECTED_VERSION);
        return SBN_ERROR;
    }
    memcpy(&SBN, Outlet, sizeof(SBN));
    memset(Conns, 0, sizeof(Conns));
    return SBN_SUCCESS;
}

/* "host:port" with a numeric host, as OSAL parses it. */
static SBN_Status_t ConfAddr(OS_SockAddr_t *Addr, const char *Address)
{
    char        Host[OS_MAX_API_NAME];
    const char *Colon = strchr(Address, ':');
    char       *End   = NULL;
    long        Port;

    if (Colon == NULL || (size_t)(Colon - Address) >= sizeof(Host))
    {
        return SBN_ERROR;
    }
    memcpy(Host, Address, (size_t)(Colon - Address));
    Host[Colon - Address] = '\0';
    Port                  = strtol(Colon + 1, &End, 0);
    if (End == Colon + 1 || Port < 0 || Port > 65535)
    {
        return SBN_ERROR;
    }
    if (OS_SocketAddrInit(Addr, OS_SocketDomain_INET) != OS_SUCCESS || OS_SocketAddrFromString(Addr, Host) != OS_SUCCESS
        || OS_SocketAddrSetPort(Addr, (uint16)Port) != OS_SUCCESS)
    {
        return SBN_ERROR;
    }
    return SBN_SUCCESS;
}

static SBN_Status_t LoadNet(SBN_NetInterface_t *Net, const char *Address)
{
    OS_SockAddr_t *Addr = &((SBN_Link_Net_t *)Net->ModulePvt)->Addr;
    uint16         Port = ORRERY_PortFromEnv("ORRERY_XLINK_PORT", 0);

    if (ConfAddr(Addr, Address) != SBN_SUCCESS)
    {
        return SBN_ERROR;
    }
    if (Port != 0 && OS_SocketAddrSetPort(Addr, Port) != OS_SUCCESS)
    {
        return SBN_ERROR;
    }
    return SBN_SUCCESS;
}

/* A peer's address is unused: the link service dials this net. */
static SBN_Status_t LoadPeer(SBN_PeerInterface_t *Peer, const char *Address)
{
    (void)Address;
    ((SBN_Link_Peer_t *)Peer->ModulePvt)->Conn = NULL;
    return SBN_SUCCESS;
}

static SBN_Status_t InitNet(SBN_NetInterface_t *Net)
{
    SBN_Link_Net_t *NetData = (SBN_Link_Net_t *)Net->ModulePvt;
    osal_id_t       Socket  = OS_OBJECT_ID_UNDEFINED;

    if (OS_SocketOpen(&Socket, OS_SocketDomain_INET, OS_SocketType_STREAM) != OS_SUCCESS)
    {
        return SBN_ERROR;
    }
    if (OS_SocketBind(Socket, &NetData->Addr) != OS_SUCCESS)
    {
        OS_printf("SBN_LINK: cannot listen on the crosslink port\n");
        OS_close(Socket);
        return SBN_ERROR;
    }
    NetData->Socket = Socket;
    return SBN_SUCCESS;
}

static SBN_Status_t InitPeer(SBN_PeerInterface_t *Peer)
{
    ((SBN_Link_Peer_t *)Peer->ModulePvt)->Conn = NULL;
    return SBN_SUCCESS;
}

static void CloseConn(SBN_Link_Conn_t *Conn)
{
    SBN_PeerInterface_t *Peer = Conn->Peer;

    OS_close(Conn->Socket);
    Conn->InUse = false;
    Conn->Peer  = NULL;
    if (Peer != NULL)
    {
        ((SBN_Link_Peer_t *)Peer->ModulePvt)->Conn = NULL;
        SBN.Disconnected(Peer);
    }
}

/* Take every waiting connection from the link service. */
static void Accept(SBN_NetInterface_t *Net)
{
    SBN_Link_Net_t *NetData = (SBN_Link_Net_t *)Net->ModulePvt;
    osal_id_t       Client  = OS_OBJECT_ID_UNDEFINED;
    OS_SockAddr_t   Addr;
    int             Idx;

    while (OS_SocketAccept(NetData->Socket, &Client, &Addr, 0) == OS_SUCCESS)
    {
        for (Idx = 0; Idx < SBN_MAX_PEER_CNT && Conns[Idx].InUse; Idx++)
        {
        }
        if (Idx == SBN_MAX_PEER_CNT)
        {
            OS_close(Client);
            continue;
        }
        Conns[Idx].Peer   = NULL;
        Conns[Idx].InUse  = true;
        Conns[Idx].Socket = Client;
    }
}

static SBN_Status_t PollPeer(SBN_PeerInterface_t *Peer)
{
    Accept(Peer->Net);
    return SBN_SUCCESS;
}

static SBN_Status_t Send(SBN_PeerInterface_t *Peer, SBN_MsgType_t MsgType, SBN_MsgSz_t MsgSz, void *Msg)
{
    SBN_Link_Conn_t *Conn = ((SBN_Link_Peer_t *)Peer->ModulePvt)->Conn;
    int32            Size = (int32)(MsgSz + SBN_PACKED_HDR_SZ);

    if (Conn == NULL)
    {
        return SBN_SUCCESS;
    }
    SBN.PackMsg(SendBuf, MsgSz, MsgType, CFE_PSP_GetProcessorId(), CFE_PSP_GetSpacecraftId(), Msg);
    if (OS_write(Conn->Socket, SendBuf, (size_t)Size) != Size)
    {
        CloseConn(Conn);
        return SBN_ERROR;
    }
    return SBN_SUCCESS;
}

/* Affiliate a connection with the peer its hello names. */
static void Hello(SBN_NetInterface_t *Net, SBN_Link_Conn_t *Conn, CFE_ProcessorID_t ProcessorID,
                  CFE_SpacecraftID_t SpacecraftID)
{
    SBN_PeerInterface_t *Peer = SBN.GetPeer(Net, ProcessorID, SpacecraftID);
    SBN_Link_Peer_t     *PeerData;

    if (Peer == NULL)
    {
        OS_printf("SBN_LINK: hello names unknown processor %u\n", (unsigned int)ProcessorID);
        CloseConn(Conn);
        return;
    }
    PeerData = (SBN_Link_Peer_t *)Peer->ModulePvt;
    if (PeerData->Conn != NULL && PeerData->Conn != Conn)
    {
        CloseConn(PeerData->Conn);
    }
    PeerData->Conn = Conn;
    Conn->Peer     = Peer;
    SBN.Connected(Peer);
}

/* Read exactly Size bytes; the link service writes whole frames. Closes on a short read. */
static bool ReadFull(SBN_Link_Conn_t *Conn, uint8 *Into, uint32 Size)
{
    uint32 Have = 0;

    while (Have < Size)
    {
        int32 Got = OS_read(Conn->Socket, Into + Have, Size - Have);
        if (Got <= 0)
        {
            CloseConn(Conn);
            return false;
        }
        Have += (uint32)Got;
    }
    return true;
}

static SBN_Status_t RecvFromNet(SBN_NetInterface_t *Net, SBN_MsgType_t *MsgTypePtr, SBN_MsgSz_t *MsgSzPtr,
                                CFE_ProcessorID_t *ProcessorIDPtr, CFE_SpacecraftID_t *SpacecraftIDPtr,
                                void *PayloadBuffer)
{
    OS_FdSet FdSet;
    int      Idx;

    Accept(Net);
    OS_SelectFdZero(&FdSet);
    for (Idx = 0; Idx < SBN_MAX_PEER_CNT; Idx++)
    {
        if (Conns[Idx].InUse)
        {
            OS_SelectFdAdd(&FdSet, Conns[Idx].Socket);
        }
    }
    if (OS_SelectMultiple(&FdSet, NULL, 0) != OS_SUCCESS)
    {
        return SBN_IF_EMPTY;
    }
    for (Idx = 0; Idx < SBN_MAX_PEER_CNT; Idx++)
    {
        SBN_Link_Conn_t *Conn = &Conns[Idx];
        uint32           Body;

        if (!Conn->InUse || !OS_SelectFdIsSet(&FdSet, Conn->Socket))
        {
            continue;
        }
        if (!ReadFull(Conn, Conn->Buf, SBN_PACKED_HDR_SZ))
        {
            return SBN_IF_EMPTY;
        }
        Body = ((uint32)Conn->Buf[0] << 24) | ((uint32)Conn->Buf[1] << 16) | ((uint32)Conn->Buf[2] << 8)
               | (uint32)Conn->Buf[3];
        if (Body > sizeof(Conn->Buf) - SBN_PACKED_HDR_SZ)
        {
            OS_printf("SBN_LINK: frame body of %u bytes is larger than SBN carries\n", (unsigned int)Body);
            CloseConn(Conn);
            return SBN_IF_EMPTY;
        }
        if (!ReadFull(Conn, Conn->Buf + SBN_PACKED_HDR_SZ, Body))
        {
            return SBN_IF_EMPTY;
        }
        if (!SBN.UnpackMsg(Conn->Buf, MsgSzPtr, MsgTypePtr, ProcessorIDPtr, SpacecraftIDPtr, PayloadBuffer))
        {
            return SBN_ERROR;
        }
        if (*MsgTypePtr == SBN_LINK_HELLO_MSG)
        {
            Hello(Net, Conn, *ProcessorIDPtr, *SpacecraftIDPtr);
            return SBN_IF_EMPTY;
        }
        if (Conn->Peer == NULL)
        {
            return SBN_IF_EMPTY; /* nothing passes before the hello */
        }
        return SBN_SUCCESS;
    }
    return SBN_IF_EMPTY;
}

static SBN_Status_t UnloadPeer(SBN_PeerInterface_t *Peer)
{
    SBN_Link_Conn_t *Conn = ((SBN_Link_Peer_t *)Peer->ModulePvt)->Conn;

    if (Conn != NULL)
    {
        CloseConn(Conn);
    }
    return SBN_SUCCESS;
}

static SBN_Status_t UnloadNet(SBN_NetInterface_t *Net)
{
    SBN_Link_Net_t *NetData = (SBN_Link_Net_t *)Net->ModulePvt;
    int             Idx;

    for (Idx = 0; Idx < SBN_MAX_PEER_CNT; Idx++)
    {
        if (Conns[Idx].InUse)
        {
            CloseConn(&Conns[Idx]);
        }
    }
    if (OS_ObjectIdDefined(NetData->Socket))
    {
        OS_close(NetData->Socket);
    }
    return SBN_SUCCESS;
}

SBN_IfOps_t SBN_LINK_Ops = {Init, InitNet, InitPeer, LoadNet, LoadPeer, PollPeer, Send, NULL, RecvFromNet, UnloadNet,
                            UnloadPeer};
