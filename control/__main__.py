"""``python -m control``: run the control service, or drive it from a terminal.

    python -m control serve                       the service (in its container)
    python -m control run pair_ops                fly a scenario to its end, print the result
    python -m control up pair_ops                 fly it and return once it is flying
    python -m control wait | down | status | plan | build | flights | contact | resync | reset
    python -m control inject chief rw1 fail       a fault at the active run's next tick
    python -m control clear | note | components | timeline
    python -m control repeat FLIGHT               fly a record again and compare the two
    python -m control recorded [FLIGHT]           recorded telemetry the ground played back

A scenario is a path, or a stem under ``sim/scenarios/``. ``ORRERY_CONTROL_URL``
(default ``http://localhost:8400``) is where the client finds the service.
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    """Serve, or hand the arguments to the client."""
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["serve"]:
        import uvicorn

        from control.api import create_app
        from control.config import Settings

        settings = Settings.from_env()
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")
        return 0
    from control.cli import main as cli

    return cli(args)


if __name__ == "__main__":
    raise SystemExit(main())
