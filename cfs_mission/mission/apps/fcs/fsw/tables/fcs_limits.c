/* Default FCS.Limits image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "fcs_tbl.h"
#include "orrery_tables.h"

FCS_LimitsTbl_t FCS_Limits = {
    .WheelLimit       = ORRERY_FCS_LIMITS_WHEEL_LIMIT,
    .SensorStallBeats = ORRERY_FCS_LIMITS_SENSOR_STALL_BEATS,
    .OnboardMaxAge    = ORRERY_FCS_LIMITS_ONBOARD_MAX_AGE,
    .BurnMaxForceN    = ORRERY_FCS_LIMITS_BURN_MAX_FORCE_N,
    .BurnMaxDurationS = ORRERY_FCS_LIMITS_BURN_MAX_DURATION_S,
    .SlewDoneDeg      = ORRERY_FCS_LIMITS_SLEW_DONE_DEG,
    .SlewDoneRateDps  = ORRERY_FCS_LIMITS_SLEW_DONE_RATE_DPS,
    .SlewTimeoutS     = ORRERY_FCS_LIMITS_SLEW_TIMEOUT_S,
    .SlewRearmDeg     = ORRERY_FCS_LIMITS_SLEW_REARM_DEG,
    .PropArmTimeoutS  = ORRERY_FCS_LIMITS_PROP_ARM_TIMEOUT_S,
};

CFE_TBL_FILEDEF(FCS_Limits, FCS.Limits, FCS supervisor limits, fcs_limits.tbl)
