/* fcs event IDs. Numbers are stable: COSMOS decodes them by number. */
#ifndef FCS_EVENTS_H
#define FCS_EVENTS_H

#define FCS_INIT_INF_EID         1 /* app initialized                       */
#define FCS_NOOP_INF_EID         2 /* NOOP acknowledged                     */
#define FCS_ENABLE_INF_EID       3 /* control loop enabled                  */
#define FCS_DISABLE_INF_EID      4 /* control loop disabled                 */
#define FCS_CMD_ERR_EID          6 /* bad function code / bad length / mid  */
#define FCS_TORQUE_ERR_EID       8 /* torque publish rejected (reported 1x) */
#define FCS_PIPE_ERR_EID         9 /* pipe/subscribe failure at init        */
#define FCS_STEP_ACK_ERR_EID    10 /* step ack publish rejected (sim hangs)  */
#define FCS_SESSION_INF_EID     11 /* basilisk frame counter rewound: new run */
#define FCS_MODE_SAFE_ERR_EID   12 /* supervisor trip: ENABLED -> SAFE        */
#define FCS_ENABLE_REJ_ERR_EID  13 /* ENABLE refused: SAFE, wheels at limit   */
#define FCS_CFDP_DOWN_INF_EID   16 /* file handed to CF for downlink          */
#define FCS_CFDP_DOWN_ERR_EID   17 /* request malformed or relay rejected     */
#define FCS_BURN_INF_EID        18 /* burn accepted: quota open, per-frame fwd */
#define FCS_BURN_REJ_ERR_EID    19 /* burn refused: bad argument or overlap   */
#define FCS_BURN_TLM_ERR_EID    20 /* burn frame publish rejected (reported 1x)*/
#define FCS_BURNSTOP_INF_EID    21 /* BURNSTOP accepted: quota closed by ground*/
#define FCS_BURN_DONE_INF_EID   22 /* quota elapsed: burn closed by duration */
#define FCS_SENSOR_STALL_ERR_EID 23 /* rate feed silent past the watchdog: ENABLED->SAFE */
#define FCS_SET_AUTH_STAGED_INF_EID  26 /* enable/disable staged: enters on its stamped frame */
#define FCS_SET_AUTH_APPLY_INF_EID   27 /* staged authority took effect on its stamped frame */
#define FCS_SET_AUTH_LATE_ERR_EID    28 /* staged authority arrived after its frame */
#define FCS_SET_AUTH_REJ_ERR_EID     29 /* staged ENABLE refused AT its frame (SAFE, wheels at limit) */
#define FCS_SET_CONTROL_MODE_STAGED_INF_EID     30 /* control-mode handover staged: enters on its stamped frame */
#define FCS_SET_CONTROL_MODE_APPLY_INF_EID      31 /* control-mode handover in force from its stamped frame */
#define FCS_SET_CONTROL_MODE_LATE_ERR_EID       32 /* handover stamp already past when it arrived */
#define FCS_SET_CONTROL_MODE_TLM_ERR_EID        33 /* handover publish rejected: mode unchanged */
#define FCS_TBL_INIT_ERR_EID       34 /* table register or default load failed: app exits */
#define FCS_TBL_REJECT_ERR_EID     35 /* table image refused: names the field and value */
#define FCS_TBL_UPDATE_INF_EID     36 /* table contents in force, with its CRC */
#define FCS_TBL_MANAGE_ERR_EID     37 /* table address unavailable: last good copy kept */
#define FCS_POINTING_STAGED_INF_EID 38 /* SET_POINTING accepted: sent on the next frame */
#define FCS_POINTING_REJ_ERR_EID    39 /* SET_POINTING refused: mode, count or value */
#define FCS_POINTING_APPLY_INF_EID  40 /* the simulation put the requested mode in force */
#define FCS_POINTING_SIM_ERR_EID    41 /* the simulation refused the request, or it never left */
#define FCS_SLEW_DONE_INF_EID       42 /* attitude and rate error within FCS.Limits */
#define FCS_SLEW_SLOW_ERR_EID       43 /* off the reference past FCS.Limits SlewTimeoutS */
#define FCS_SAFE_CMD_ERR_EID        44 /* SAFE commanded (fault-protection RTS or ground) */
#define FCS_SAFE_POINTING_INF_EID   45 /* SAFE hands the wheels to onboard control in sun_safe */
#define FCS_SAFE_CLEAR_INF_EID      46 /* a ground pointing command ends SAFE */
#define FCS_SAFE_PLAN_INF_EID       47 /* at startup: what SAFE does on this vehicle */
#define FCS_MON_ERR_EID             48 /* monitor or actionpoint sample publish rejected (reported 1x) */
#define FCS_DETUMBLE_INF_EID        49 /* DETUMBLE entered: B-dot on the magnetorquers */
#define FCS_DETUMBLE_REJ_ERR_EID    50 /* DETUMBLE refused: no torquers or magnetometer, or already in it */
#define FCS_DETUMBLE_DONE_INF_EID   51 /* body rate under the exit rate: DETUMBLE->SAFE */
#define FCS_UNLOAD_START_INF_EID    52 /* wheel unloading started */
#define FCS_UNLOAD_DONE_INF_EID     53 /* wheel momentum within UnloadStopNms of the target */
#define FCS_UNLOAD_REJ_ERR_EID      54 /* UNLOAD_START refused: disabled, detumbling or no torquers */
#define FCS_UNLOAD_STOP_INF_EID     55 /* wheel unloading stopped by command or mode change */
#define FCS_DIPOLE_ERR_EID          56 /* dipole frame publish rejected (reported 1x) */
#define FCS_CDS_INF_EID             57 /* control mode resumed from the critical data store */
#define FCS_CDS_ERR_EID             58 /* critical data store unavailable: the mode is not kept */
#define FCS_PROP_ARM_INF_EID        59 /* latch valve armed, safed, or the arm expired */
#define FCS_PROP_REJ_ERR_EID        60 /* BURN refused: the latch valve is not armed */

#endif /* FCS_EVENTS_H */
