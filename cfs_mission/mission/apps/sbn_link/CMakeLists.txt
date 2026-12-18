project(ORRERY_SBN_LINK C)

# SBN protocol module: crosslink frames to and from the link service. SBN loads it by name.
if (NOT IS_DIRECTORY "${SBN_APP_SOURCE_DIR}")
    message(FATAL_ERROR "sbn_link needs sbn ahead of it in the app list")
endif ()
include_directories(${SBN_APP_SOURCE_DIR}/fsw/platform_inc)
add_cfe_app(sbn_link fsw/src/sbn_link.c)
