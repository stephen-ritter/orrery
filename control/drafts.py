"""Scenarios opened for planning before launch: ``drafts/<id>/``.

A draft is a scenario's text with the predictions made from its opening state. Its id comes
from the scenario and the text, so the same text opens on the plans it had, and a run of that
text finds the plans made for it.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

DRAFT_ID = re.compile(r"^draft-[0-9a-f]{16}$")
#: What control keeps of a draft besides its scenario and predictions.
DRAFT_FILE = "draft.json"
#: Drafts kept on disk; the longest unopened go when another is made.
KEEP = 50


def draft_id(scenario_id: str, text: str) -> str:
    """Return the id of the draft of ``text`` under ``scenario_id``."""
    digest = hashlib.sha256(f"{scenario_id}\0{text}".encode()).hexdigest()
    return f"draft-{digest[:16]}"


def write_draft(directory: Path, record: dict[str, Any], text: str) -> None:
    """Keep a draft's record and scenario in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{record['stem']}.toml").write_text(text, encoding="utf-8")
    (directory / DRAFT_FILE).write_text(json.dumps(record) + "\n", encoding="utf-8")


def read_draft(directory: Path) -> dict[str, Any] | None:
    """Return the record kept in ``directory``, or None."""
    path = directory / DRAFT_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def prune(root: Path, keep: int = KEEP) -> None:
    """Remove the drafts of ``root`` longest unopened, beyond ``keep``."""
    kept = [d for d in root.glob("draft-*") if (d / DRAFT_FILE).is_file()]
    for old in sorted(kept, key=lambda d: (d / DRAFT_FILE).stat().st_mtime)[
        : max(0, len(kept) - keep)
    ]:
        shutil.rmtree(old, ignore_errors=True)
