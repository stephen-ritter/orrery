"""PUT refusals: the craft's file laws, enforced before the air is used.

The first CFDP PUT flights (2026-11-28) measured what a craft does with a name it
cannot keep: the bytes arrive complete, the CRC matches, and then ``CF 83: cannot
move file to ..., error=-104`` - ``OS_FS_ERR_NAME_TOO_LONG`` - and the craft deletes
a file it received perfectly. It also stored a file at ``/ram`` without complaint,
which is the other half of the same lesson: CF enforces no destination policy, so
the ground has one or nobody does. This is that policy, and these tests are the
refusal bench - each case is a wire conversation that must never happen.

The lengths are not constants of this module's invention: they are read from the
mission's own EDS config, which is what CF is compiled from, so a mission that
raises ``CORE_API_MAX_FILE_LEN`` moves the ground's ceiling with its firmware.
"""

from __future__ import annotations

import pytest

from sim.cf_put import (
    REFUSAL_CASES,
    SANCTIONED_VOLUMES,
    CfPutError,
    check_destination,
    check_stage_key,
    is_good,
    name_laws,
    page_continuation,
    page_records,
    refusal_verdict,
    shipped,
)

# The engine's own words for the three endings the yard measured, kept here as data
# so the assertions below read as the measurements they are.
LANDED: dict[str, object] = {
    "indication_type": "Transaction-Finished",
    "condition_code": "NO_ERROR",
    "file_status": "FILESTORE_SUCCESS",
    "delivery_code": "DATA_COMPLETE",
}
STORE_REFUSED: dict[str, object] = {  # leg d: complete file, name the craft cannot keep (-104)
    "indication_type": "Transaction-Finished",
    "condition_code": "FILESTORE_REJECTION",
    "file_status": "FILESTORE_REJECTION",
    "delivery_code": "DATA_COMPLETE",
}
STARVED: dict[str, object] = {  # leg c: the bearer overran CF and the temp file was discarded
    "indication_type": "Transaction-Finished",
    "condition_code": "INACTIVITY_DETECTED",
    "file_status": "FILE_DISCARDED",
    "delivery_code": "DATA_INCOMPLETE",
}
ABANDONED_WITHOUT_ERROR: dict[str, object] = {  # the trap: an abandoned put reports NO_ERROR
    "indication_type": "Transaction-Finished",
    "condition_code": "NO_ERROR",
    "file_status": "FILE_DISCARDED",
    "delivery_code": "DATA_INCOMPLETE",
}


def test_the_laws_come_from_the_mission_config() -> None:
    """20 and 64 are OSAL's ceilings and the EDS's, and the ground reads the EDS."""
    laws = name_laws()
    assert (laws.max_file_len, laws.max_path_len) == (20, 64)
    # OSAL counts the NUL: the check is a NUL within OS_MAX_FILE_NAME bytes.
    assert laws.max_file_name == 19
    assert laws.max_path == 63


@pytest.mark.parametrize(("dest", "want"), REFUSAL_CASES)
def test_every_measured_shape_refuses_as_measured(dest: str, want: str) -> None:
    """The table the module's own CLI prints; each row is a flight outcome."""
    assert refusal_verdict(dest) == want


def test_the_craft_keeps_exactly_nineteen_characters() -> None:
    """The boundary is measured, not inferred: 19 is retained, 20 is thrown away."""
    assert check_destination("/cf/" + "x" * 15 + ".tbl")  # 19 characters
    with pytest.raises(CfPutError, match="OS_MAX_FILE_NAME"):
        check_destination("/cf/" + "x" * 16 + ".tbl")  # 20: -104 on the craft


def test_the_path_law_is_checked_before_the_name_law() -> None:
    """OS_TranslatePath refuses the long path first, so the ground says the same word.

    A name of 60 characters breaks both laws; the craft's answer for that shape
    would be OS_FS_ERR_PATH_TOO_LONG, and a ground message quoting -104 instead
    would send an operator to the wrong line of osapi-filesys.c.
    """
    with pytest.raises(CfPutError, match="OS_FS_ERR_PATH_TOO_LONG"):
        check_destination("/cf/" + "y" * 60)


def test_a_volume_the_mission_does_not_name_is_refused() -> None:
    """The craft stored /ram/s6...txt happily and said 'successfully retained'.

    That is the whole argument for this refusal: nothing on the craft says no, so
    the list of sanctioned volumes IS the mission's policy and a PUT outside it is
    a file the mission then has to explain.
    """
    assert SANCTIONED_VOLUMES == ("/cf",)
    for volume in ("/ram", "/tmp", "/cfe"):
        with pytest.raises(CfPutError, match="anywhere OSAL mounts"):
            check_destination(f"{volume}/table.tbl")


def test_only_the_absolute_path_is_a_destination() -> None:
    """CF joins dest_dir + file name; a relative path is a different question."""
    for dest in ("cf/table.tbl", "table.tbl", ""):
        with pytest.raises(CfPutError):
            check_destination(dest)


def test_a_stage_key_is_exactly_one_name() -> None:
    """A PUT's source is a bucket KEY, so it cannot carry a path of its own."""
    assert check_stage_key("sc_ats_tbl1.tbl") == "sc_ats_tbl1.tbl"
    for name in ("", ".", "..", "nested/sc_ats_tbl1.tbl", "/etc/passwd"):
        with pytest.raises(CfPutError):
            check_stage_key(name)


def test_only_the_landing_combination_is_a_success() -> None:
    """Law 4: three fields together, because each of them lies on its own."""
    assert is_good(LANDED)
    starved: tuple[dict[str, object], ...] = (STORE_REFUSED, STARVED, ABANDONED_WITHOUT_ERROR)
    for verdict in starved:
        assert not is_good(verdict)


def test_condition_code_alone_is_not_a_verdict() -> None:
    """The abandoned transfer reported condition_code NO_ERROR at 91136 bytes in.

    A gate that looked only at that field would have called a starved transaction
    a success, which is how a file pipe starts lying.
    """
    assert ABANDONED_WITHOUT_ERROR["condition_code"] == "NO_ERROR"
    assert not is_good(ABANDONED_WITHOUT_ERROR)


def test_a_perfect_verdict_can_describe_an_empty_file() -> None:
    """The fourth field is the engine's byte count, because the other three lied together.

    Transaction 23__34, measured 2026-11-28: the PUT named its source by bucket key
    (``cfdp/q900869.bin``) instead of by the bare name the engine resolves inside its
    staging directory, so there was nothing to read - and the transaction crossed the
    air, finished NO_ERROR / FILESTORE_SUCCESS / DATA_COMPLETE, and the craft retained
    a ZERO-BYTE file. The ledger's ``progress`` is the only field that knows.
    """
    empty_transfer: dict[str, object] = {
        "id": "23__34",
        "state": "FINISHED",
        "transaction_status": "TERMINATED",
        "progress": 0,
        "condition_code": "NO_ERROR",
        "source_file_name": "cfdp/q900869.bin",
        "destination_file_name": "/cf/q900869b.txt",
    }
    full_transfer: dict[str, object] = {**empty_transfer, "id": "23__33", "progress": 4096}
    assert shipped(full_transfer, 4096)
    assert not shipped(empty_transfer, 4096)
    # and the empty one's verdict fields are indistinguishable from a landing
    assert not shipped(None, 4096)  # a transaction the engine has already forgotten


def test_the_station_pages_indications_by_continuation() -> None:
    """The page shapes this yard paid several failed gate runs for, pinned as fixtures.

    The records live under `indications` and the cursor is `continuation`; the
    station answers 200 and the whole history for a parameter it does not know, so
    a client that invents `updates`/`cursor` sees an empty page and calls a live
    transaction dead, or sees yesterday's and calls a dead one alive. The ledger is
    a bare list, which is its own shape again.
    """
    page: dict[str, object] = {"continuation": "1795901149089-0", "indications": [LANDED]}
    assert page_records(page) == [LANDED]
    assert page_continuation(page, "0-0") == "1795901149089-0"
    assert page_records([LANDED]) == [LANDED]  # /cfdp/transactions answers a bare list
    assert page_records({"refused": 400, "body": "continuation required"}) == []
    # a page with no cursor of its own leaves the caller where it was
    assert page_continuation({"indications": []}, "1795901149089-0") == "1795901149089-0"
