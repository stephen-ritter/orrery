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
#ifndef SC_UTILS_H
#define SC_UTILS_H

#include "cfe.h"
#include "sc_app.h"

/**
 * \brief Packs a CFE time into the mission's absolute time tag
 *
 *  \par Description
 *       ORRERY tag law (see sc_utils.c header and README.md): the tag is
 *       a packed pair - seconds in the high 16 bits, fraction of a second
 *       in the low 16 bits, units of 1/65536 s. The fraction is taken from
 *       the top 16 bits of the CFE 2^-32-second subseconds. Seconds past
 *       #SC_ATS_TAG_MAX_SECS saturate at the ceiling; they never wrap.
 *
 *  \param [in]        Time         The CFE time to pack
 *
 *  \return The packed absolute time tag
 */
SC_AbsTimeTag_t SC_PackAbsTime(CFE_TIME_SysTime_t Time);

/**
 * \brief Unpacks an absolute time tag into a CFE time
 *
 *  \par Description
 *       Inverse of SC_PackAbsTime: seconds from the high half, the
 *       fraction (1/65536 s) back into the CFE 2^-32-second subseconds.
 *
 *  \param [in]        Tag         The packed absolute time tag
 *
 *  \return The unpacked CFE time
 */
CFE_TIME_SysTime_t SC_UnpackAbsTime(SC_AbsTimeTag_t Tag);

/**
 * \brief Gets the current time from CFE
 *
 *  \par Description
 *       Queries the CFE TIME services and retrieves the current time,
 *       packed per the ORRERY tag law - subseconds included.
 *
 *  \par Assumptions, External Events, and Notes:
 *        This routine stores the time in #SC_AppData
 */
void SC_GetCurrentTime(void);

/**
 * \brief Gets the absolute time from an ATS entry
 *
 *  \par Description
 *       This function returns the absolute time tag contained within
 *       the ATS entry passed into the function. Under the ORRERY tag
 *       law the entry's two u16 halves carry (seconds, fraction of a
 *       second in 1/65536 s) - not the halves of a u32 second count.
 *
 *  \par Assumptions, External Events, and Notes:
 *        None
 *
 *  \param [in]        Entry         Pointer to ATS entry
 *
 *  \return The absolute time tag
 */
SC_AbsTimeTag_t SC_GetAtsEntryTime(SC_AtsEntryHeader_t *Entry);

/**
 * \brief Computes an absolute time from relative time
 *
 *  \par Description
 *       This function computes an absolute time from 'now' and the
 *       relative time passed into the function. 'now' carries its
 *       fraction (ORRERY tag law), so the result keeps the same
 *       subsecond phase.
 *
 *  \par Assumptions, External Events, and Notes:
 *        None
 *
 *  \param [in]        RelTime         The relative time to compute from
 *
 *  \return The absolute time tag
 */
SC_AbsTimeTag_t SC_ComputeAbsTime(uint32 RelTime);

/**
 * \brief Computes an absolute wakeup count from a relative wakeup count
 *
 *  \par Description
 *       This function computes an absolute wakeup count based on the
 *       current wakeup count and the relative wakeup count passed into
 *       the function
 *
 *  \par Assumptions, External Events, and Notes:
 *        None
 *
 *  \param [in]        RelWakeup        The relative wakeup count to compute from
 *
 *  \return The absolute wakeup count
 */
uint32 SC_ComputeAbsWakeup(uint32 RelWakeup);

/**
 * \brief Compares absolute time
 *
 *  \par Description
 *
 *       This function compares two absolutes time. Under the ORRERY tag
 *       law both operands are (seconds, fraction) pairs; the comparison
 *       delegates to CFE_TIME_Compare on the unpacked values, so the
 *       fraction breaks ties the seconds cannot.
 *
 *  \par Assumptions, External Events, and Notes:
 *        None
 *
 *  \param [in]    AbsTime1            The first time to compare
 *  \param [in]    AbsTime2            The second time to compare
 *
 *  \return Boolean comparison result
 *  \retval true    AbsTime1 is greater than AbsTime2
 *  \retval false   AbsTime1 is less than AbsTime2
 */
bool SC_CompareAbsTime(SC_AbsTimeTag_t AbsTime1, SC_AbsTimeTag_t AbsTime2);

/**
 * \brief Toggles the ATS index
 *
 *  \par Description
 *       This function toggles the ATS index between 0 and 1.  This
 *       function does not modify global data, but rather returns a
 *       new ATS index that can be used and saved by the calling
 *       function.
 *
 *  \par Assumptions, External Events, and Notes:
 *       None
 *
 *  \return Toggled ATS index
 *  \retval 0 When current ATS index is 1
 *  \retval 1 When current ATS index is 0
 *
 *  \sa #SC_CMD_LEN_ERR_EID
 */
SC_AtsIndex_t SC_ToggleAtsIndex(void);

/**
 * \brief Finds the time accessor object associated with the given time ref
 *
 * \par Description
 *      Translates the enumeration value into a time accessor
 *
 * \param TimeRef Selected time reference enumeration value
 * \returns Time accessor object
 */
SC_TimeAccessor_t SC_LookupTimeAccessor(SC_TimeRef_Enum_t TimeRef);

#endif
