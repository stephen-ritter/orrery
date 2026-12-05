/************************************************************************
 * NASA Docket No. GSC-19,200-1, and identified as "cFS Draco"
 *
 * Copyright (c) 2023 United States Government as represented by the
 * Administrator of the National Aeronautics and Space Administration.
 * All Rights Reserved.
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you may
 * not use this file except in compliance with the License. You may obtain
 * a copy of the License at http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 ************************************************************************/

/**
 * @file
 *   Specification for the CFS Stored Command (SC) table related
 *   constant and structure definitions.
 *
 */
#ifndef DEFAULT_SC_TBLDEFS_H
#define DEFAULT_SC_TBLDEFS_H

#include "common_types.h"
#include "sc_extern_typedefs.h"

/************************************************************************
 * Type Definitions
 ************************************************************************/

/**
 *  \brief Absolute Value time tag for ATS entries
 *
 *  ORRERY tag law (mission graft - see README.md): a PACKED PAIR.
 *  Seconds live in the high 16 bits; the low 16 bits carry the fraction
 *  of a second in units of 1/65536 s (~15.3 us resolution). The ceiling
 *  is #SC_ATS_TAG_MAX_SECS (~18.2 h); the ground composer refuses tags
 *  past it and SC_PackAbsTime saturates rather than wraps. Unsigned
 *  integer order of packed tags is lexicographic (seconds, fraction)
 *  order, so #SC_MAX_TIME (0xFFFFFFFF) still ranks above every legal
 *  tag as the "no next command" sentinel.
 */
typedef uint32 SC_AbsTimeTag_t;

/**
 *  \brief Ceiling of the seconds half of an absolute time tag
 *
 *  The seconds half is a uint16, so no legal tag can exceed this; the
 *  composer (sim/ats_compose.py) refuses to build one, and packing a
 *  CFE time past it saturates at (this value, 0xFFFF) instead of
 *  wrapping into the past.
 */
#define SC_ATS_TAG_MAX_SECS 65535U

/**
 *  \brief Relative wakeup count
 */
typedef uint32 SC_RelWakeupCount_t;

/**
 * @brief A sequence number for commands.
 *
 * This value is intended to indicate the order with which commands
 * are executed within an ATS
 *
 * @note The command number in ATS entries is strictly for command
 * identification and referencing purposes.  Commands do not need to
 * appear in the table, nor be do they need to be numbered in order.
 *
 * For example, the command with SeqIndex == 3 will be the 4th command executed
 * within the ATS, after sorting by time.
 *
 * The valid range is [0..SC_MAX_ATS_CMDS-1]
 */
typedef uint16 SC_SeqIndex_t;

/**
 *  \brief ATS Table Entry Header Type
 */
typedef struct
{
    uint16 Pad; /**< \brief Structure padding */

    SC_CommandNum_t CmdNumber; /**< \brief command number, range = 1 to SC_MAX_ATS_CMDS */

    /* ORRERY tag law: the two halves carry (seconds, fraction of a
       second in 1/65536 s) - not the halves of a u32 second count.
       Upstream named these TimeTag_MS/TimeTag_LS ("most/least
       significant"); the position names survived the meaning change,
       the meaning names did not - a field that lies about what it
       holds is the one kind of documentation this tree does not keep.
       A legacy table encoded under the old law misreads by design
       (hard cutover; every producer re-encodes - see README.md). */
    uint16 TimeTag_Secs; /**< \brief whole seconds, range = 0 to SC_ATS_TAG_MAX_SECS */
    uint16 TimeTag_Frac; /**< \brief fraction of a second, units of 1/65536 s */

    /*
     * Note: the command packet data is variable length,
     *       the command packet header (not shown here),
     *       comes directly after the time tag
     */
} SC_AtsEntryHeader_t;

/**
 * \brief ATS header and message header
 */
typedef struct
{
    SC_AtsEntryHeader_t     Header; /**< \brief ATS header */
    CFE_MSG_CommandHeader_t Msg;    /**< \brief Command Message to be sent */
} SC_AtsEntry_t;

/**
 * \brief RTS Command Header Type
 */
typedef struct
{
    SC_RelWakeupCount_t WakeupCount; /**< \brief Relative wakeup count */

    /*
     * Note: the command packet data is variable length,
     *       the command packet header (not shown here),
     *       comes directly after WakeupCount.
     */
} SC_RtsEntryHeader_t;

/**
 * \brief RTS header and message header
 */
typedef struct
{
    SC_RtsEntryHeader_t     Header; /**< \brief RTS header */
    CFE_MSG_CommandHeader_t Msg;    /**< \brief Command Message to be sent */
} SC_RtsEntry_t;

/**
 *  \brief ATS Info Table Type - One of these records are kept for each ATS
 */
typedef struct
{
    uint16 AtsUseCtr;        /**< \brief How many times it has been used */
    uint16 NumberOfCommands; /**< \brief number of commands in the ATS */
    uint32 AtsSize;          /**< \brief size of the ATS */
} SC_AtsInfoTable_t;

/**
 *  \brief RTS info table entry type -One of these records is kept for each RTS
 */
typedef struct
{
    SC_Status_Enum_t RtsStatus;            /**< \brief status of the RTS */
    bool             DisabledFlag;         /**< \brief disabled/enabled flag */
    uint8            CmdCtr;               /**< \brief Cmds executed in current rts */
    uint8            CmdErrCtr;            /**< \brief errs in current RTS */
    uint32           NextCommandTgtWakeup; /**< \brief target wakeup count for next RTS command */
    SC_EntryOffset_t NextCommandPtr;       /**< \brief where next rts cmd is */
    uint16           UseCtr;               /**< \brief how many times RTS is run */
} SC_RtsInfoEntry_t;

#endif
