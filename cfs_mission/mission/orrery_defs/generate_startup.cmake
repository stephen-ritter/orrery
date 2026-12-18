# Fallback cfe_es_startup.scr, used when no per-vehicle table from codegen/emit_startup.py is
# installed. It lists only apps this build compiled. tests/test_startup_table.py checks it
# against registry/apps.toml.
function (generate_cfs_startup_script CFS_INSTALL_DIR)
    set (STARTUP_FILE "$ENV{DESTDIR}${CMAKE_INSTALL_PREFIX}/${CFS_INSTALL_DIR}/cfe_es_startup.scr")

    # One ES startup record per app (eight fields, ';' ends each, no comments).
    # cfe_assert is always written; each app is written only if it was built.
    set (LINE_cfe_assert   "CFE_LIB, cfe_assert,  CFE_Assert_LibInit, ASSERT_LIB,    0,   0,     0x0, 0;\n")
    set (LINE_tick_sch     "CFE_APP, tick_sch,     TICK_SCH_AppMain,   TICK_SCH,     35,   32768,  0x0, 0;\n")
    set (LINE_bsk_link     "CFE_APP, bsk_link,     BSK_LINK_AppMain,   BSK_LINK,     55,   131072, 0x0, 0;\n")
    set (LINE_fcs          "CFE_APP, fcs,          FCS_AppMain,        FCS,          65,   65536,  0x0, 0;\n")
    set (LINE_obc_hk       "CFE_APP, obc_hk,       OBC_HK_AppMain,     OBC_HK,       66,   65536,  0x0, 0;\n")
    set (LINE_eps          "CFE_APP, eps,          EPS_AppMain,        EPS,          62,   65536,  0x0, 0;\n")
    set (LINE_thermal      "CFE_APP, thermal,      THERMAL_AppMain,    THERMAL,      67,   65536,  0x0, 0;\n")
    set (LINE_ds           "CFE_APP, ds,           DS_AppMain,         DS,           72,   65536,  0x0, 0;\n")
    set (LINE_fm           "CFE_APP, fm,           FM_AppMain,         FM,           74,   65536,  0x0, 0;\n")
    set (LINE_hk           "CFE_APP, hk,           HK_AppMain,         HK,           73,   65536,  0x0, 0;\n")
    set (LINE_payload      "CFE_APP, payload,      PAYLOAD_AppMain,    PAYLOAD,      68,   65536,  0x0, 0;\n")
    set (LINE_cam          "CFE_APP, cam,          CAM_AppMain,        CAM,          68,   65536,  0x0, 0;\n")
    set (LINE_cf_tcp       "CFE_APP, cf_tcp,       CF_TCP_AppMain,     CF_TCP,       69,   65536,  0x0, 0;\n")
    set (LINE_gs_tcp       "CFE_APP, gs_tcp,       GS_TCP_AppMain,     GS_TCP,       60,   65536,  0x0, 0;\n")
    set (LINE_cf           "CFE_APP, cf,           CF_AppMain,         CF,           70,   131072, 0x0, 0;\n")
    set (LINE_mm           "CFE_APP, mm,           MM_AppMain,         MM,           90,   65536,  0x0, 0;\n")
    set (LINE_md           "CFE_APP, md,           MD_AppMain,         MD,           90,   65536,  0x0, 0;\n")
    set (LINE_cs           "CFE_APP, cs,           CS_AppMain,         CS,           95,   65536,  0x0, 0;\n")
    set (LINE_sbn          "CFE_APP, sbn,          SBN_AppMain,        SBN,          70,   65536,  0x0, 0;\n")
    set (LINE_lc           "CFE_APP, lc,           LC_AppMain,         LC,           70,   131072, 0x0, 0;\n")
    set (LINE_sc           "CFE_APP, sc,           SC_AppMain,         SC,           70,   131072, 0x0, 0;\n")
    set (LINE_hs           "CFE_APP, hs,           HS_AppMain,         HS,           75,   65536,  0x0, 0;\n")

    file (WRITE ${STARTUP_FILE} "${LINE_cfe_assert}")
    # sc starts after every app its ATS commands is listening, and hs after every app it monitors.
    foreach (APP tick_sch bsk_link fcs obc_hk eps thermal ds fm hk payload cam cf_tcp gs_tcp cf mm md cs sbn lc sc hs)
        # list(FIND) rather than IN_LIST, which needs policy CMP0057.
        list (FIND ARGN ${APP} SHOULD_START)
        if (SHOULD_START GREATER -1)
            file (APPEND ${STARTUP_FILE} "${LINE_${APP}}")
        endif ()
    endforeach ()

endfunction(generate_cfs_startup_script)
