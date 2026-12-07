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

/*
 * ORRERY MISSION GRAFT - RE-PINNED UNIT TESTS.
 *
 * Upstream's sc_utils_tests pinned the truncating law ("We don't care
 * about subseconds"): GetCurrentTime dropped the CFE fraction, and the
 * ATS header halves were the two halves of a u32 second count. This
 * mission's graft carries the fraction (see the tag law at the top of
 * sc_utils.c and README.md), so these tests pin the packed-pair law
 * instead. Note for the next reader: no yard gate builds or runs the
 * cFS unit tests - the live witness for the tag law is the capability
 * bench (a non-integer tag firing frame-exact at fsw = 0.1). These tests
 * are kept honest, not load-bearing.
 */

#include "cfe.h"
#include "sc_utils.h"
#include "sc_events.h"
#include "sc_msgids.h"
#include "sc_test_utils.h"

/* UT includes */
#include "uttest.h"
#include "utassert.h"
#include "utstubs.h"

/* sc_utils_tests globals */

static CFE_TIME_SysTime_t UT_TimeRefFunc(void)
{
    /* 1234 s + 5678/65536 s: the fraction is what the graft keeps */
    return (CFE_TIME_SysTime_t) { 1234, ((uint32)5678 << 16) };
}

/* what the spy hook last saw CFE_TIME_Add handed */
static CFE_TIME_SysTime_t UT_AddSpyTime1;
static CFE_TIME_SysTime_t UT_AddSpyTime2;

static int32 UT_SC_AddSpy(void *UserObj, int32 StubRetcode, uint32 CallCount, const UT_StubContext_t *Context)
{
    const CFE_TIME_SysTime_t *Time1 = UT_Hook_GetArgPtr(Context, "Time1", sizeof(CFE_TIME_SysTime_t));
    const CFE_TIME_SysTime_t *Time2 = UT_Hook_GetArgPtr(Context, "Time2", sizeof(CFE_TIME_SysTime_t));

    UT_AddSpyTime1 = *Time1;
    UT_AddSpyTime2 = *Time2;
    return 0; /* the configured data buffer is the return value */
}

/* what the spy hook last saw CFE_TIME_Compare handed */
static CFE_TIME_SysTime_t UT_CompareSpyTimeA;
static CFE_TIME_SysTime_t UT_CompareSpyTimeB;

static int32 UT_SC_CompareSpy(void *UserObj, int32 StubRetcode, uint32 CallCount, const UT_StubContext_t *Context)
{
    const CFE_TIME_SysTime_t *TimeA = UT_Hook_GetArgPtr(Context, "TimeA", sizeof(CFE_TIME_SysTime_t));
    const CFE_TIME_SysTime_t *TimeB = UT_Hook_GetArgPtr(Context, "TimeB", sizeof(CFE_TIME_SysTime_t));

    UT_CompareSpyTimeA = *TimeA;
    UT_CompareSpyTimeB = *TimeB;
    return CFE_TIME_A_LT_B; /* the steer the test wants from the comparison */
}

void SC_LookupTimeAccessor_Test(void)
{
    union
    {
        SC_TimeAccessor_t Obj;
        void             *Addr;
    } Accessor;

    Accessor.Addr = NULL;
    Accessor.Obj  = SC_LookupTimeAccessor(SC_TimeRef_USE_TAI);
    UtAssert_NOT_NULL(Accessor.Addr);

    Accessor.Addr = NULL;
    Accessor.Obj  = SC_LookupTimeAccessor((SC_TimeRef_Enum_t)134);
    UtAssert_NOT_NULL(Accessor.Addr);
}

void SC_PackAbsTime_Test(void)
{
    CFE_TIME_SysTime_t Time;
    CFE_TIME_SysTime_t Maxed;

    /* the fraction is the top 16 bits of the 2^-32 s subseconds */
    Time = (CFE_TIME_SysTime_t) { 1234, ((uint32)5678 << 16) };
    UtAssert_UINT64_EQ(SC_PackAbsTime(Time), (((SC_AbsTimeTag_t)1234 << 16) | 5678));

    /* the ceiling saturates, never wraps: a wrapped tag would read as
       a time in the past and fire commands it owes. LAW v2: the ceiling
       is the u32 seconds max - 2^32-1 s, ~136 y - reachable in
       arithmetic only. */
    /* v2 makes saturation UNREACHABLE through a CFE_TIME pair (its u32
       seconds top out exactly at the ceiling) - the branch stays as
       defensive law, and this is the far corner it guards. */
    Maxed = (CFE_TIME_SysTime_t) { SC_ATS_TAG_MAX_SECS, (uint32)0xFFFF << 16 };
    UtAssert_UINT64_EQ(SC_PackAbsTime(Maxed), 0xFFFFFFFFFFFFFFFFULL);
}

void SC_PackAbsTime_MonthsScale_Test(void)
{
    /* the point of law v2 (owner-directed 2026-12-06): a 30-day tag is an
       ordinary citizen of the tag space, where v1's 18.2-h ceiling had
       refused it outright */
    CFE_TIME_SysTime_t Month = (CFE_TIME_SysTime_t) { 30u * 86400u, ((uint32)32768 << 16) };
    SC_AbsTimeTag_t    Tag   = SC_PackAbsTime(Month);
    CFE_TIME_SysTime_t Back;

    UtAssert_UINT64_EQ(Tag, (((SC_AbsTimeTag_t)(30u * 86400u)) << 16) | 32768);
    Back = SC_UnpackAbsTime(Tag);
    UtAssert_UINT32_EQ(Back.Seconds, 30u * 86400u);
    UtAssert_UINT32_EQ(Back.Subseconds, ((uint32)32768 << 16));

    /* order survives the widening at every magnitude: the old ceiling is
       mid-range, and the sentinel outranks the whole legal space */
    UtAssert_TRUE(((SC_AbsTimeTag_t)(65535u * 65536u)) < Tag);
    UtAssert_TRUE(Tag < SC_MAX_TIME);
}

void SC_UnpackAbsTime_Test(void)
{
    CFE_TIME_SysTime_t   Time;
    SC_AbsTimeTag_t      Tag;
    CFE_TIME_SysTime_t   RoundTrip;

    Tag = (((SC_AbsTimeTag_t)1234 << 16) | 5678);
    Time = SC_UnpackAbsTime(Tag);
    UtAssert_UINT32_EQ(Time.Seconds, 1234);
    UtAssert_UINT32_EQ(Time.Subseconds, ((uint32)5678 << 16));

    /* round trip: pack(unpack(tag)) == tag for every legal tag */
    RoundTrip = SC_PackAbsTime(Time);
    UtAssert_UINT64_EQ(RoundTrip, Tag);
}

void SC_GetCurrentTime_Test(void)
{
    SC_AppData.TimeRef     = (SC_TimeAccessor_t) { UT_TimeRefFunc };
    SC_AppData.CurrentTime = 0;

    /* Execute the function being tested */
    UtAssert_VOIDCALL(SC_GetCurrentTime());

    /* Verify results - the ORRERY law: the fraction rides, it is not
       truncated away the way upstream's "we don't care about
       subseconds" did */
    UtAssert_UINT64_EQ(SC_AppData.CurrentTime, (((SC_AbsTimeTag_t)1234 << 16) | 5678));
}

void SC_GetAtsEntryTime_Test(void)
{
    SC_AtsEntryHeader_t Entry;

    /* the halves carry (seconds, fraction), not the halves of a u32 */
    Entry.TimeTag_Secs = 1;
    Entry.TimeTag_Frac = 32768; /* half a second */

    UtAssert_UINT64_EQ(SC_GetAtsEntryTime(&Entry), (((SC_AbsTimeTag_t)1 << 16) | 32768));

    /* a whole-second tag is the fraction-zero case: the old law's
       integer tables stay expressible, bit for bit */
    Entry.TimeTag_Secs = 60;
    Entry.TimeTag_Frac = 0;
    UtAssert_UINT32_EQ(SC_GetAtsEntryTime(&Entry), 60 << 16);
}

void SC_ComputeAbsTime_Test(void)
{
    CFE_TIME_SysTime_t AddResult = { 200, ((uint32)4096 << 16) };

    /* 'now' carries a fraction: 100 s + 2048/65536 s */
    SC_AppData.CurrentTime = (((SC_AbsTimeTag_t)100 << 16) | 2048);

    UT_SetDataBuffer(UT_KEY(CFE_TIME_Add), &AddResult, sizeof(AddResult), false);

    /* Execute the function being tested */
    UtAssert_UINT32_EQ(SC_ComputeAbsTime(50), (((SC_AbsTimeTag_t)200 << 16) | 4096));
}

void SC_ComputeAbsTime_PassesFractionThrough_Test(void)
{
    CFE_TIME_SysTime_t AddResult = { 200, ((uint32)4096 << 16) };

    SC_AppData.CurrentTime = (((SC_AbsTimeTag_t)100 << 16) | 2048);

    UT_SetHookFunction(UT_KEY(CFE_TIME_Add), UT_SC_AddSpy, NULL);
    UT_SetDataBuffer(UT_KEY(CFE_TIME_Add), &AddResult, sizeof(AddResult), false);

    UtAssert_VOIDCALL(SC_ComputeAbsTime(50));

    /* the law that matters for a subsecond start lead: 'now' went into
       the add carrying its fraction, not truncated to the second */
    UtAssert_UINT32_EQ(UT_AddSpyTime1.Seconds, 100);
    UtAssert_UINT32_EQ(UT_AddSpyTime1.Subseconds, ((uint32)2048 << 16));
    UtAssert_UINT32_EQ(UT_AddSpyTime2.Seconds, 50);
    UtAssert_UINT32_EQ(UT_AddSpyTime2.Subseconds, 0);
}

void SC_CompareAbsTime_Test_True(void)
{
    SC_AbsTimeTag_t AbsTimeTag1 = { 0 };
    SC_AbsTimeTag_t AbsTimeTag2 = { 0 };

    UT_SetDeferredRetcode(UT_KEY(CFE_TIME_Compare), 1, CFE_TIME_A_GT_B);

    /* Execute the function being tested */
    UtAssert_BOOL_TRUE(SC_CompareAbsTime(AbsTimeTag1, AbsTimeTag2));
}

void SC_CompareAbsTime_Test_False(void)
{
    SC_AbsTimeTag_t AbsTimeTag1 = { 0 };
    SC_AbsTimeTag_t AbsTimeTag2 = { 0 };

    UT_SetDeferredRetcode(UT_KEY(CFE_TIME_Compare), 1, -1);

    /* Execute the function being tested */
    UtAssert_BOOL_FALSE(SC_CompareAbsTime(AbsTimeTag1, AbsTimeTag2));
}

void SC_CompareAbsTime_UnpacksBothOperands_Test(void)
{
    SC_AbsTimeTag_t Earlier = (((SC_AbsTimeTag_t)5 << 16) | 1000);
    SC_AbsTimeTag_t Later   = (((SC_AbsTimeTag_t)5 << 16) | 2000);

    UT_SetHookFunction(UT_KEY(CFE_TIME_Compare), UT_SC_CompareSpy, NULL);

    /* Execute the function being tested */
    UtAssert_BOOL_FALSE(SC_CompareAbsTime(Earlier, Later));

    /* the law the fire path stands on: both tags arrive at the TIME app
       as their (seconds, fraction) pair - same second, fraction breaks
       the tie - not as truncated seconds that would compare equal */
    UtAssert_UINT32_EQ(UT_CompareSpyTimeA.Seconds, 5);
    UtAssert_UINT32_EQ(UT_CompareSpyTimeA.Subseconds, ((uint32)1000 << 16));
    UtAssert_UINT32_EQ(UT_CompareSpyTimeB.Seconds, 5);
    UtAssert_UINT32_EQ(UT_CompareSpyTimeB.Subseconds, ((uint32)2000 << 16));
}

void SC_ComputeAbsWakeup_Test(void)
{
    SC_AppData.CurrentWakeupCount = 0;

    /* Execute the function being tested */
    UtAssert_UINT32_EQ(SC_ComputeAbsWakeup(1), 1);
}

void SC_ToggleAtsIndex_Test(void)
{
    SC_OperData.AtsCtrlBlckAddr->CurrAtsNum = SC_ATS_NUM_C(1);

    UtAssert_UINT32_EQ(SC_IDX_AS_UINT(SC_ToggleAtsIndex()), 1);

    SC_OperData.AtsCtrlBlckAddr->CurrAtsNum = SC_ATS_NUM_C(2);

    UtAssert_UINT32_EQ(SC_IDX_AS_UINT(SC_ToggleAtsIndex()), 0);
}

void UtTest_Setup(void)
{
    UtTest_Add(SC_LookupTimeAccessor_Test, SC_Test_Setup, SC_Test_TearDown, "SC_LookupTimeAccessor_Test");
    UtTest_Add(SC_PackAbsTime_Test, SC_Test_Setup, SC_Test_TearDown, "SC_PackAbsTime_Test");
    UtTest_Add(SC_PackAbsTime_MonthsScale_Test, SC_Test_Setup, SC_Test_TearDown, "SC_PackAbsTime_MonthsScale_Test");
    UtTest_Add(SC_UnpackAbsTime_Test, SC_Test_Setup, SC_Test_TearDown, "SC_UnpackAbsTime_Test");
    UtTest_Add(SC_GetCurrentTime_Test, SC_Test_Setup, SC_Test_TearDown, "SC_GetCurrentTime_Test");
    UtTest_Add(SC_GetAtsEntryTime_Test, SC_Test_Setup, SC_Test_TearDown, "SC_GetAtsEntryTime_Test");
    UtTest_Add(SC_ComputeAbsTime_Test, SC_Test_Setup, SC_Test_TearDown, "SC_ComputeAbsTime_Test");
    UtTest_Add(SC_ComputeAbsTime_PassesFractionThrough_Test, SC_Test_Setup, SC_Test_TearDown,
               "SC_ComputeAbsTime_PassesFractionThrough_Test");
    UtTest_Add(SC_CompareAbsTime_Test_True, SC_Test_Setup, SC_Test_TearDown, "SC_CompareAbsTime_Test_True");
    UtTest_Add(SC_CompareAbsTime_Test_False, SC_Test_Setup, SC_Test_TearDown, "SC_CompareAbsTime_Test_False");
    UtTest_Add(SC_CompareAbsTime_UnpacksBothOperands_Test, SC_Test_Setup, SC_Test_TearDown,
               "SC_CompareAbsTime_UnpacksBothOperands_Test");
    UtTest_Add(SC_ComputeAbsWakeup_Test, SC_Test_Setup, SC_Test_TearDown, "SC_ComputeAbsWakeup_Test");
    UtTest_Add(SC_ToggleAtsIndex_Test, SC_Test_Setup, SC_Test_TearDown, "SC_ToggleAtsIndex_Test");
}