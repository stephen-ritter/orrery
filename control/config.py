"""Control settings, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _urls(raw: str) -> tuple[str, ...]:
    return tuple(u.strip().rstrip("/") for u in raw.split(",") if u.strip())


@dataclass(frozen=True)
class Settings:
    """Where control keeps runs, where the other services answer, and how it is served."""

    state_dir: Path
    firmware_url: str
    world_url: str
    render_url: str
    link_url: str
    fsw_urls: tuple[str, ...]
    world_host: str
    render_host: str
    link_host: str
    host: str
    port: int

    @property
    def runs_dir(self) -> Path:
        """One directory per run: snapshot, log, record and frames."""
        return self.state_dir / "runs"

    @property
    def drafts_dir(self) -> Path:
        """One directory per scenario opened for planning before launch, with its predictions."""
        return self.state_dir / "drafts"

    @property
    def flights_dir(self) -> Path:
        """Flight records: world log, report and camera stores, one directory per flight."""
        return self.state_dir / "flights"

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``ORRERY_*`` service addresses and ``STATE_DIR``."""
        return cls(
            state_dir=Path(os.environ.get("STATE_DIR", REPO / "state" / "control")).resolve(),
            firmware_url=os.environ.get("ORRERY_FIRMWARE_URL", "http://firmware:8480").rstrip("/"),
            world_url=os.environ.get("ORRERY_WORLD_URL", "http://world:8491").rstrip("/"),
            render_url=os.environ.get("ORRERY_RENDER_URL", "http://render:8492").rstrip("/"),
            link_url=os.environ.get("ORRERY_LINK_URL", "http://link:8493").rstrip("/"),
            fsw_urls=_urls(os.environ.get("ORRERY_FSW_URLS", "http://fsw-0:8490")),
            world_host=os.environ.get("ORRERY_WORLD_HOST", "world"),
            render_host=os.environ.get("ORRERY_RENDER_HOST", "render"),
            link_host=os.environ.get("ORRERY_LINK_HOST", "link"),
            host=os.environ.get("ORRERY_CONTROL_HOST", "0.0.0.0"),
            port=int(os.environ.get("ORRERY_CONTROL_PORT", "8400")),
        )

    def ensure_dirs(self) -> None:
        """Create the directories control writes into."""
        for path in (self.runs_dir, self.drafts_dir, self.flights_dir):
            path.mkdir(parents=True, exist_ok=True)
