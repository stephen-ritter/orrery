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
 *   This file contains the utilty functions for Stored Command
 */

/**************************************************************************
 **
 ** Include section
 **
 **************************************************************************/

#include "cfe.h"
#include "sc_utils.h"
#include "sc_events.h"
#include "sc_msgids.h"
#include <string.h>

/**************************************************************************
 **
 ** Functions
 **
 **************************************************************************/

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/* Look up the time accessor corresponding to the chosen reference */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
SC_TimeAccessor_t SC_LookupTimeAccessor(SC_TimeRef_Enum_t TimeRef)
{
    static const SC_TimeAccessor_t TIMEREF_LOOKUP[] = { [SC_TimeRef_USE_CFE_TIME] = { CFE_TIME_GetTime },
                                                        [SC_TimeRef_USE_TAI]      = { CFE_TIME_GetTAI },
                                                        [SC_TimeRef_USE_UTC]      = { CFE_TIME_GetUTC } };

    SC_TimeAccessor_t Result = { NULL };

    if (TimeRef < (sizeof(TIMEREF_LOOKUP) / sizeof(TIMEREF_LOOKUP[0])))
    {
        Result = TIMEREF_LOOKUP[TimeRef];
    }

    if (Result.GetTime == NULL)
    {
        Result.GetTime = CFE_TIME_GetTime;
    }

    return Result;
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/* ORRERY TAG LAW (mission graft - see README.md):                 */
/*                                                                 */
/*   An SC_AbsTimeTag_t (LAW v2, 2026-12-07) is a PACKED PAIR:     */
/*   seconds u32 in the high 32 bits, fraction of a second in the  */
/*   low 16, in units of 1/65536 s (~15.3 us). Upstream truncated  */
/*   the CFE clock to whole seconds and split those across the     */
/*   header halves; law v1 carried seconds u16 (ceiling 18.2 h);   */
/*   the owner asked for weeks-to-months, and CFE_TIME's own       */
/*   seconds were always u32 - only the wire capped the reach.     */
/*   The fraction is UNCHANGED: the sub-second ruler and the       */
/*   frame-exact wake carry over verbatim; only the reach moved.    */
/*                                                                 */
/*   Consequences, all pinned:                                     */
/*     - the ceiling is 2^32-1 s (~136 y); the ground composer     */
/*       (sim/ats_compose.py) refuses tags past it, and packing    */
/*       saturates at the ceiling rather than wrapping - now       */
/*       saturation is arithmetic, not mission-reachable;          */
/*     - unsigned integer order of packed tags IS lexicographic    */
/*       (seconds, fraction) order - seconds dominate, the         */
/*       fraction is strictly below 2^16 - so the SC_MAX_TIME      */
/*       sentinel (all 64 bits) still outranks every legal tag;    */
/*     - comparisons still delegate to CFE_TIME_Compare on the     */
/*       unpacked pair: the TIME app stays the one comparison      */
/*       authority, and the unit tests' stub hooks keep steering.  */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */

SC_AbsTimeTag_t SC_PackAbsTime(CFE_TIME_SysTime_t Time)
{
    uint64 Seconds  = Time.Seconds; /* CFE carries u32 - it fits the widened half exactly */
    uint32 Fraction = Time.Subseconds >> 16; /* top 16 bits of the 2^-32 s subseconds */

    if (Seconds > SC_ATS_TAG_MAX_SECS)
    {
        /* past the ceiling the law saturates, never wraps: a wrapped tag
           would read as a time in the past and fire commands it owes */
        Seconds  = SC_ATS_TAG_MAX_SECS;
        Fraction = 0xFFFF;
    }

    return (SC_AbsTimeTag_t)((Seconds << 16) | (uint64)(Fraction & 0xFFFF));
}

CFE_TIME_SysTime_t SC_UnpackAbsTime(SC_AbsTimeTag_t Tag)
{
    CFE_TIME_SysTime_t Time;

    Time.Seconds    = (uint32)(Tag >> 16); /* the ceiling keeps this in u32: CFE's own width */
    Time.Subseconds = (uint32)(Tag & 0xFFFF) << 16; /* back into the 2^-32 s units */

    return Time;
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/* Get the Current time from CFE TIME                              */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
void SC_GetCurrentTime(void)
{
    CFE_TIME_SysTime_t TempTime;

    /* Use SC defined time */
    TempTime = SC_AppData.TimeRef.GetTime();

    /* ORRERY: the current time keeps its subseconds (tag law above).
       Upstream read "We don't care about subseconds" and truncated;
       this mission's fire law does care - a tag of T+0.3 must fire on
       the frame whose timecode reads T+0.3, not the one after it. */
    SC_AppData.CurrentTime = SC_PackAbsTime(TempTime);
}

SC_AbsTimeTag_t SC_GetAtsEntryTime(SC_AtsEntryHeader_t *Entry)
{
    /*
    ** ATS Entry Header looks like this...
    **
    **    uint16 Pad;
    **    uint16 CmdNumber;
    **
    **    uint32 TimeTag_Secs;  ** whole seconds (ORRERY tag law v2, leads the header)
    **    uint16 TimeTag_Cmd... ** (command number sits between the halves)
    **    uint16 TimeTag_Frac;  ** fraction of a second, 1/65536 s
    **
    **    CFE_SB_Buffer_t Buffer;
    **
    ** The command packet data is variable length,
    **    only the command packet header is shown here.
    **
    ** ORRERY: the halves carry (seconds, fraction), not the two halves
    ** of a u32 second count. The arithmetic is unchanged - the packed
    ** pair is exactly what the header holds - but the meaning is the
    ** mission's, and a legacy table encoded under the old law misreads
    ** here by design (hard cutover; every producer re-encodes).
    */

    return (SC_AbsTimeTag_t)(((uint64)Entry->TimeTag_Secs << 16) | (uint64)Entry->TimeTag_Frac);
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/* Compute Absolute time from relative time                       */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
SC_AbsTimeTag_t SC_ComputeAbsTime(uint32 RelTime)
{
    CFE_TIME_SysTime_t AbsoluteTimeWSubs;
    CFE_TIME_SysTime_t RelTimeWSubs;
    CFE_TIME_SysTime_t ResultTimeWSubs;
    /*
     ** get the current time
     **
     ** ORRERY: 'now' arrives carrying its fraction (tag law above), so
     ** a relative offset - an ATS start lead, a switch's one-second
     ** grace - lands on the same subsecond phase it started from
     ** instead of truncating to the second boundary.
     */
    AbsoluteTimeWSubs = SC_UnpackAbsTime(SC_AppData.CurrentTime);

    RelTimeWSubs.Seconds    = RelTime;
    RelTimeWSubs.Subseconds = 0;
    /*
     ** add the relative time the current time
     */
    ResultTimeWSubs         = CFE_TIME_Add(AbsoluteTimeWSubs, RelTimeWSubs);

    /* ORRERY: the result keeps its fraction (saturating at the ceiling) */
    return SC_PackAbsTime(ResultTimeWSubs);
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/* Compute absolute wakeup count from relative wakeup count        */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
uint32 SC_ComputeAbsWakeup(uint32 RelWakeup)
{
    return SC_AppData.CurrentWakeupCount + RelWakeup;
}

/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
/*                                                                 */
/*  Compare absolute times                                         */
/*                                                                 */
/* * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * */
bool SC_CompareAbsTime(SC_AbsTimeTag_t AbsTime1, SC_AbsTimeTag_t AbsTime2)
{
    bool               Status;
    CFE_TIME_SysTime_t Time1WSubs;
    CFE_TIME_SysTime_t Time2WSubs;
    CFE_TIME_Compare_t Result;

    /*
     ** ORRERY: both operands unpack to their (seconds, fraction) pair -
     ** the fraction back into the 2^-32 s units CFE_TIME_Compare reads.
     ** Upstream fed zeros here and compared whole seconds; this mission
     ** compares the tag it was handed. (The packed order and this
     ** comparison agree exactly: seconds dominate, the fraction is
     ** strictly below 2^16 - see the tag law at the top of this file.)
     */
    Time1WSubs = SC_UnpackAbsTime(AbsTime1);

    Time2WSubs = SC_UnpackAbsTime(AbsTime2);

    Result = CFE_TIME_Compare(Time1WSubs, Time2WSubs);

    if (Result == CFE_TIME_A_GT_B)
    {
        Status = true;
    }
    else
    {
        Status = false;
    }

    return Status;
}

SC_AtsIndex_t SC_ToggleAtsIndex(void)
{
    SC_AtsIndex_t CurrAtsIndex = SC_AtsNumToIndex(SC_OperData.AtsCtrlBlckAddr->CurrAtsNum);

    SC_IDX_INCREMENT(CurrAtsIndex);
    if (!SC_AtsIndexIsValid(CurrAtsIndex))
    {
        CurrAtsIndex = SC_ATS_IDX_C(0);
    }

    return CurrAtsIndex;
}
