"""Memory inspection: read a table's active buffer with MM and show where it went wrong.

Environment (Script Runner "Environment"):
  MEM_TABLE   FCS.Limits (default), or any table CS checksums on this vehicle
  MEM_REPAIR  1 to reload the table from its onboard file after the inspection
Reports CS's miscompare counters, asks table services for the table's registry entry
(CFE_TBL_SEND_REGISTRY: its active buffer address and size), peeks the buffer a 32-bit
word at a time with MM_PEEK, decodes the words with the table's layout and names every
bit that differs from the build default. The repair is a load from the file the table
last loaded, a validate and an activate; CS stops reporting once the contents match the
checksum it took at boot.
"""

import os
import struct

from openc3.script import cmd, tlm, wait, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, table layouts and defaults
TABLES: dict[str, dict] = {}
# end generated

TIMEOUT_S = 30.0
#: MM memory type of ordinary RAM (MM_MemType_RAM).
RAM = 1


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def checksum_report() -> None:
    """Print CS's miscompare counters."""
    hk = f"{TARGET} CS_HK_TLM"
    say(
        f"CS miscompares: tables {tlm(f'{hk} TABLES_CSERR_COUNTER')}, "
        f"cFE core {tlm(f'{hk} CFE_CORE_CSERR_COUNTER')}; "
        f"checksumming {tlm(f'{hk} CHECKSUM_STATE')}"
    )


def registry(name: str) -> tuple[int, int, str]:
    """Return the table's active buffer address, size and last loaded file."""
    frames = int(tlm(f"{TARGET} CFE_TBL_REG_TLM RECEIVED_COUNT"))
    cmd(TARGET, "CFE_TBL_SEND_REGISTRY", {"TABLE_NAME": name})
    wait_check(f"{TARGET} CFE_TBL_REG_TLM RECEIVED_COUNT > {frames}", TIMEOUT_S)
    if tlm(f"{TARGET} CFE_TBL_REG_TLM NAME") != name:
        raise RuntimeError(f"table services sent the registry of another table, not {name}")
    return (
        int(tlm(f"{TARGET} CFE_TBL_REG_TLM ACTIVE_BUFFER_ADDR")),
        int(tlm(f"{TARGET} CFE_TBL_REG_TLM SIZE")),
        str(tlm(f"{TARGET} CFE_TBL_REG_TLM LAST_FILE_LOADED")),
    )


def peek(address: int) -> int:
    """Return the 32-bit word MM reads at ``address``."""
    hk = f"{TARGET} MM_HK_TLM"
    done = int(tlm(f"{hk} COMMAND_COUNTER")) + int(tlm(f"{hk} COMMAND_ERROR_COUNTER"))
    cmd(
        TARGET,
        "MM_PEEK",
        {"DATA_SIZE": 32, "MEM_TYPE": RAM, "OFFSET": address, "SYM_NAME": ""},
    )
    cmd(TARGET, "MM_SEND_HK")
    for _ in range(int(TIMEOUT_S / 0.5)):
        if int(tlm(f"{hk} COMMAND_COUNTER")) + int(tlm(f"{hk} COMMAND_ERROR_COUNTER")) != done:
            break
        wait(0.5)
    else:
        raise RuntimeError(f"MM did not report the peek at {address:#x} in {TIMEOUT_S:.0f} s")
    if int(tlm(f"{hk} ADDRESS")) != address:
        raise RuntimeError(f"MM refused the peek at {address:#x}: see the event log")
    return int(tlm(f"{TARGET} MM_HK_TLM DATA_VALUE"))


def expected(name: str) -> bytes | None:
    """The table's build-default bytes, when this vehicle's layout is known."""
    spec = TABLES.get(name)
    if spec is None:
        return None
    flat = []
    for field, ctype, count in spec["fields"]:
        value = spec["defaults"][field]
        items = value if count > 1 else [value]
        flat += [int(v) if ctype == "u32" else float(v) for v in items]
    return struct.pack(spec["layout"], *flat)


def decode(name: str, data: bytes) -> None:
    """Print each field of the table as the bytes read decode."""
    spec = TABLES.get(name)
    if spec is None:
        return
    values = list(struct.unpack(spec["layout"], data[: struct.calcsize(spec["layout"])]))
    for field, _ctype, count in spec["fields"]:
        taken, values = values[:count], values[count:]
        say(f"  {field} = {taken[0] if count == 1 else taken}")


def main() -> None:
    """Inspect one table's memory, then reload it when asked."""
    name = os.environ.get("MEM_TABLE", "FCS.Limits")
    checksum_report()
    address, size, source = registry(name)
    say(f"{name}: {size} bytes at {address:#x}, last loaded from {source}")
    data = b"".join(
        struct.pack("<I", peek(address + offset)) for offset in range(0, size - size % 4, 4)
    )
    decode(name, data)
    default = expected(name)
    if default is not None:
        flips = [
            (offset, bit)
            for offset, (got, want) in enumerate(zip(data, default, strict=False))
            for bit in range(8)
            if (got ^ want) >> bit & 1
        ]
        for offset, bit in flips:
            say(f"  byte {offset} bit {bit} differs from the build default")
        if not flips:
            say("  every byte read matches the build default")
    if os.environ.get("MEM_REPAIR") != "1":
        say("inspection done; set MEM_REPAIR=1 to reload the table from its file")
        return
    validations = int(tlm(f"{TARGET} CFE_TBL_HK_TLM VALIDATION_COUNTER"))
    cmd(TARGET, "CFE_TBL_LOAD", {"LOAD_FILENAME": source})
    cmd(TARGET, "CFE_TBL_VALIDATE", {"ACTIVE_TABLE_FLAG": 0, "TABLE_NAME": name})
    wait_check(f"{TARGET} CFE_TBL_HK_TLM VALIDATION_COUNTER > {validations}", TIMEOUT_S)
    cmd(TARGET, "CFE_TBL_ACTIVATE", {"TABLE_NAME": name})
    say(f"{name} reloaded from {source}; CS's table miscompares stop at its next pass")
    checksum_report()


main()
