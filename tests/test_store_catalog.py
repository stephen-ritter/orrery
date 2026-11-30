"""The store's index is invisible, conservative, and spent at delivery.

The catalog (/cf/img/.catalog) is the recorder's memory across restarts:
path, size, creation, and whether a receipt proved the ground holds that
path. Three laws hold it honest, pinned here without a toolchain because
they are laws of text and order that a compiler would never catch:

* the catalog is a DOT NAME under the store directory: the boot walk and
  the ground's inventory both skip dot entries, so the index can never
  list itself;
* boot treats every catalog line as a claim to verify, never a fact -
  the walk confirms the file stands before a receipt carries over;
* the queue law's order of operations: a receipt is persisted BEFORE the
  recycle runs, so a restart between the two moments cannot un-know the
  receipt and strand a proven frame.

And the ground never sees a vehicle-side claim: the inventory CSV keeps
three columns; the receipt column lives only in the internal catalog.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_H = REPO / "cfs_mission" / "mission" / "apps" / "bsk_link" / "fsw" / "src" / "bsk_link_app.h"
LINK_C = REPO / "cfs_mission" / "mission" / "apps" / "bsk_link" / "fsw" / "src" / "bsk_link.c"
CAM_C = REPO / "cfs_mission" / "mission" / "apps" / "cam" / "fsw" / "src" / "cam_app.c"


def test_the_catalog_hides_behind_a_dot_name() -> None:
    """An index the walks can see is a file that inventories itself."""
    header = APP_H.read_text()
    match = re.search(r'#define\s+BSK_LINK_STORE_CATALOG\s+BSK_LINK_STORE_DIR\s+"([^"]+)"', header)
    assert match, "the catalog path no longer derives from the store directory"
    name = match.group(1)
    assert name.startswith("/."), f"catalog name {name} is visible to the walks"
    part = re.search(
        r'#define\s+BSK_LINK_STORE_CATALOG_PART\s+BSK_LINK_STORE_DIR\s+"([^"]+)"', header
    )
    assert part and part.group(1).startswith("/."), "the staging file must hide too"


def test_both_walks_skip_store_internals() -> None:
    """The boot seed and the ground's inventory share one blindness: dot names.

    Both walks live in the store's own source now - the clerk that used to
    walk from cam is retired - so the guard must stand TWICE in bsk_link
    and not at all in cam.
    """
    guard = "Name[0] == '\\0' || Name[0] == '.'"
    assert LINK_C.read_text().count(guard) >= 2, "a store walk lost its blindness to dot names"
    assert CAM_C.read_text().count(guard) == 0, (
        "cam walks the store again - the clerk was not retired"
    )


def test_the_receipt_is_written_before_the_delete() -> None:
    """Queue law ordering: persist the receipt, then spend it."""
    text = LINK_C.read_text()
    start = text.index("static void BSK_Link_WitnessEot")
    body = text[start : text.index("\nstatic ", start + 10)]
    wrote = body.find("BSK_Link_CatalogWrite()")
    evicted = body.find("BSK_Link_StoreEvictOne()")
    assert wrote != -1 and evicted != -1, "the EOT witness no longer persists or spends receipts"
    assert wrote < evicted, "a receipt deleted before it was written can survive nothing"


def test_the_inventory_speaks_no_receipts() -> None:
    """The ground sees files; the proven column is a vehicle-side claim.

    And the inventory's author is the store: the three-column header is
    written where the files are admitted, landed, and recycled - not by a
    bystander app.
    """
    assert '"path,size_bytes,created_utc\\n"' in LINK_C.read_text()
    assert '"path,size_bytes,created_utc,proven\\n"' in LINK_C.read_text()


def test_cam_holds_no_clerk_left_to_wake() -> None:
    """Retirement is total or it is folklore: no path, no flag, no writer."""
    text = CAM_C.read_text() + "\n" + CAM_C.with_suffix(".h").read_text()
    for residue in ("CAM_MANIFEST", "ManifestWrite", "HandleManifest", "FormatUtc"):
        assert residue not in text, f"the retired clerk left {residue} behind in cam"


def test_the_fleet_door_boots_every_world_on_an_empty_store() -> None:
    """Yard-door fence (2026-11-27): a fresh world inherits no frames.

    The recorder's stage lives in the host build tree and survives every
    `fleet down`; without this fence a swapped-in scenario adopts the dead
    world's /cf/img - a census of files this world can never have made and
    an inventory of ghosts. What the door must do is sweep img/, manifest.txt
    and manifest.part inside `up`, beside the startup tables and build list it
    already re-lands. (Live acceptance: the yard handover after the purge
    battery - pre-seed an orphan file, boot, demand files=0 and an empty
    published inventory.)

    The WORDING and the DELETION moved to `scripts/store_stage.sh` on 2026-11-30,
    so the craft's own boot door can speak the same law as this one - a bench that
    `docker run`s its craft never passed through `up`, and the first full ladder
    paid for that in 132 inherited frames. What remains this test's business is
    that the door still sweeps, and delegates rather than duplicating; the law's
    own shape is pinned in test_store_stage_law.py.
    """
    door = (REPO / "scripts" / "fleet.sh").read_text(encoding="utf-8")
    assert 'CF_STAGE="cfs_mission/mission/build/exe/cpu1/cf"' in door
    assert re.search(r"store_stage\.sh sweep", door), (
        "fleet.sh no longer sweeps the store stage inside up"
    )
    # the override exists for exactly one subject - inheritance itself - and
    # must announce itself; a silent FRESH_STORE=0 is a fence with amnesia.
    bench = (REPO / "scripts" / "check_cam_store.sh").read_text(encoding="utf-8")
    assert "FRESH_STORE=0" in bench, "the inheritance bench no longer names its override"
