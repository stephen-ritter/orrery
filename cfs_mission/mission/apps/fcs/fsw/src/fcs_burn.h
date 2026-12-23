/* Burn quota timing: how long each burn frame thrusts. */
#ifndef FCS_BURN_H
#define FCS_BURN_H

/** Thrust time per full burn frame [s]: one simulation control period. */
#define FCS_BURN_TICK_S 1.0

/** Remainder (s) treated as none, so clock rounding cannot add a burn frame. */
#define FCS_BURN_CLOSE_GUARD_S 1.0e-4

/**
 * Seconds of the coming tick that a burn thrusts for; 0 closes the quota.
 * The first frame after acceptance has \p ElapsedS of one tick and thrusts for the burn's first tick.
 */
static inline double FCS_BurnTickThrustS(double ElapsedS, double DurationS)
{
    const double RemainingS = DurationS - (ElapsedS - FCS_BURN_TICK_S);

    if (RemainingS <= FCS_BURN_CLOSE_GUARD_S)
    {
        return 0.0;
    }
    if (RemainingS >= FCS_BURN_TICK_S - FCS_BURN_CLOSE_GUARD_S)
    {
        return FCS_BURN_TICK_S;
    }
    return RemainingS;
}

#endif /* FCS_BURN_H */
