/*
 * CS table of tables: one enabled row per table [memory.<vehicle>] names, generated into
 * orrery_tables.h. CS finds each table by name every cycle, so a reload keeps its row.
 */
#include "cfe.h"
#include "cfe_tbl_filedef.h"
#include "cs_msgdefs.h"
#include "cs_platform_cfg.h"
#include "cs_tbldefs.h"
#include "orrery_tables.h"

#define ORRERY_CS_TABLE(TableName)                                \
    {                                                             \
        .State = CS_ChecksumState_ENABLED, .Name = TableName      \
    }

_Static_assert(ORRERY_CS_TABLES_COUNT <= CS_MAX_NUM_TABLES_TABLE_ENTRIES, "more checksummed tables than CS holds");

CS_Def_Tables_Table_Entry_t CS_TablesTable[CS_MAX_NUM_TABLES_TABLE_ENTRIES] = {ORRERY_CS_TABLES};

CFE_TBL_FILEDEF(CS_TablesTable, CS.DefTablesTbl, CS Tables Tbl, cs_tablestbl.tbl)
