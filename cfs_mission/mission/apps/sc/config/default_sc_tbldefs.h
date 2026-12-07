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
 *  ORRERY tag law v2 (mission graft - see README.md): a PACKED PAIR,
 *  widened 2026-12-07 at owner direction ("We should be planning weeks
 *  to months in terms of the mission time"). Seconds live in the high
 *  32 bits - the same width CFE_TIME's own seconds already carry - so
 *  the ceiling is #SC_ATS_TAG_MAX_SECS (~136 years) and the craft can
 *  hold a whole ladder of months, not an 18.2-h window. The low 16 bits
 *  carry the fraction of a second in units of 1/65536 s (~15.3 us),
 *  UNCHANGED from v1: the sub-second ruler and the frame-exact wake are
 *  untouched, only the reach moved.
 *
 *  Unsigned integer order of packed tags is still lexicographic
 *  (seconds, fraction) order - the fraction is strictly below 2^16 - so
 *  #SC_MAX_TIME (all 64 bits set) still ranks above every legal tag as
 *  the "no next command" sentinel.
 *
 *  Hard cutover #2: a table encoded under v1 (u16 seconds in bits
 *  16..31) misreads under v2 BY DESIGN; every producer re-encodes
 *  (sim/ats_compose.py, staged tables, unit tests - see README.md).
 */
typedef uint64 SC_AbsTimeTag_t;

/**
 *  \brief Ceiling of the seconds half of an absolute time tag
 *
 *  The seconds half is a uint32 - CFE_TIME's own width - so no legal
 *  tag exceeds this; the composer (sim/ats_compose.py) refuses to build
 *  one, and packing saturates at (this value, 0xFFFF) instead of
 *  wrapping into the past. With 32 seconds-bits the saturation point is
 *  ~136 years of MET: reachable in arithmetic, not in a mission.
 */
#define SC_ATS_TAG_MAX_SECS 0xFFFFFFFFU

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
 *
 *  ORRERY tag law v2 wire shape (8 bytes, naturally aligned, no pad):
 *
 *      offset 0  uint32  TimeTag_Secs   whole seconds, 0..SC_ATS_TAG_MAX_SECS
 *      offset 4  uint16  CmdNumber      range 1..SC_MAX_ATS_CMDS
 *      offset 6  uint16  TimeTag_Frac   fraction of a second, 1/65536 s
 *
 *  v1 was [Pad u16][CmdNumber u16][Secs u16][Frac u16]. The pad is
 *  consumed by the widened seconds and the header stays 8 bytes, so the
 *  buffer math and the load-time byte-count identity survive; v1's
 *  TimeTag_MS/TimeTag_LS names retired with their meaning long ago and a
 *  field that lies about what it holds is the one kind of documentation
 *  this tree does not keep.
 *
 *  A table encoded under v1 misreads BY DESIGN, and misreads BIG: v1
 *  carried seconds in bits 16..31, v2 reads seconds from bits 16..47, so
 *  a v1 tag lands ~65 536x further in the future - never fired, never
 *  falsely fired as a past time. The boot line (SC_TAG_LAW_INF_EID)
 *  names the law this binary was built with; every producer re-encodes
 *  (hard cutover #2 - see README.md).
 */
typedef struct
{
    uint32 TimeTag_Secs; /**< \brief whole seconds, range = 0 to SC_ATS_TAG_MAX_SECS */

    SC_CommandNum_t CmdNumber; /**< \brief command number, range = 1 to SC_MAX_ATS_CMDS */

    uint16 TimeTag_Frac; /**< \brief fraction of a second, units of 1/65536 s */

    /*
     * Note: the command packet data is variable length,
     *       the command packet header (not shown here),
     *       comes directly after the time tag
     */
} SC_AtsEntryHeader_t;

/* the wire identity the load-time byte counts are built on: widening the
   seconds half must not move the header off 8 bytes, and the reorder is
   only pad-free because uint32 leads. If either stops being true, this
   binary must not build. */
_Static_assert(sizeof(SC_AtsEntryHeader_t) == 8, "ORRERY ATS entry header must stay 8 bytes");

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
