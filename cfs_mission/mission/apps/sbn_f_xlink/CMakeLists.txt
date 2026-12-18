project(ORRERY_SBN_F_XLINK C)

# SBN filter module: the relays a scenario's crosslinks carry. SBN loads it by name.
if (NOT IS_DIRECTORY "${SBN_APP_SOURCE_DIR}")
    message(FATAL_ERROR "sbn_f_xlink needs sbn ahead of it in the app list")
endif ()
include_directories(${SBN_APP_SOURCE_DIR}/fsw/platform_inc)
add_cfe_app(sbn_f_xlink fsw/src/sbn_f_xlink.c)
