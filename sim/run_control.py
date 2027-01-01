"""The world's run-control channel: instructor and scenario commands, applied between ticks.

The world binds a ZMQ REP socket and serves it only at tick boundaries, so a command never
lands inside a tick. A request is one JSON object with a ``kind``; the reply comes once the
command is applied and names the tick it applied at. A scenario's ``[[events]]`` timeline
applies through the same handlers at the start of each boundary, before any request.
Every applied command is printed to the world log and appended to the events file as one
JSON line whose ``source`` is ``instructor`` or ``scenario``. A command an instructor set for
later is logged when it fires, with its id under ``queued``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import zmq

if TYPE_CHECKING:
    from sim.scenario_events import Timeline

#: The events file name, in the world's workspace and in the flight record.
EVENTS_FILE = "events.jsonl"

Handler = Callable[[dict[str, Any]], dict[str, Any]]
#: ``measure(vehicle, field)``: the quantity a timeline condition tests, or None.
Measure = Callable[[str, str], float | None]


class Refused(ValueError):
    """A command the world will not apply; the message goes back to the caller."""


class RunControl:
    """A REP socket served between ticks, a handler per command kind and the events file."""

    def __init__(self, endpoint: str | None, events: Path | None = None) -> None:
        """Bind ``endpoint`` (None: no socket, the timeline only); log to ``events`` if given."""
        self.handlers: dict[str, Handler] = {}
        self.events = events
        self.applied = 0
        #: Simulated seconds since the start of the run at the newest boundary.
        self.elapsed_s = 0.0
        self.timeline: Timeline | None = None
        self.measure: Measure = lambda _vehicle, _field: None
        self._sock: zmq.Socket | None = None
        if endpoint is not None:
            self._sock = zmq.Context.instance().socket(zmq.REP)
            self._sock.setsockopt(zmq.LINGER, 0)
            self._sock.bind(endpoint)

    def register(self, kind: str, handler: Handler) -> None:
        """Route commands of ``kind`` to ``handler``, which returns the reply's fields."""
        self.handlers[kind] = handler

    def run_scheduled(self, tick: int, sim_time_s: float, elapsed_s: float) -> int:
        """Apply every timeline event due at this boundary, in file order; return how many."""
        self.elapsed_s = elapsed_s
        if self.timeline is None:
            return 0
        due = self.timeline.due(elapsed_s, self.measure)
        for index, command in due:
            self.apply(command, tick, sim_time_s, source="scenario", event=index)
        planned = self.timeline.due_scheduled(elapsed_s)
        for entry in planned:
            self.apply({**entry.command, "plan": entry.tag}, tick, sim_time_s, source="plan")
        queued = self.timeline.due_queued(elapsed_s)
        for later in queued:
            self.apply(later.command, tick, sim_time_s, source="instructor", queued=later.id)
        return len(due) + len(planned) + len(queued)

    def serve(self, tick: int, sim_time_s: float, timeout_s: float = 0.0) -> int:
        """Answer every waiting request, waiting up to ``timeout_s`` for the first one.

        Returns how many requests were answered.
        """
        if self._sock is None:
            time.sleep(max(0.0, timeout_s))
            return 0
        answered = 0
        wait_ms = max(0, int(timeout_s * 1000))
        while self._sock.poll(wait_ms if answered == 0 else 0, zmq.POLLIN):
            raw = self._sock.recv()
            self._sock.send_string(json.dumps(self._apply(raw, tick, sim_time_s)))
            answered += 1
        return answered

    def _apply(self, raw: bytes, tick: int, sim_time_s: float) -> dict[str, Any]:
        """Decode one request and apply it as the instructor's."""
        try:
            command = json.loads(raw)
        except ValueError as exc:
            command = exc
        if not isinstance(command, dict):
            message = "a command is a JSON object"
            print(f"control: tick {tick} refused: {message}", flush=True)
            return {"ok": False, "error": message, "tick": tick, "sim_time_s": sim_time_s}
        return self.apply(command, tick, sim_time_s, source="instructor")

    def apply(
        self,
        command: dict[str, Any],
        tick: int,
        sim_time_s: float,
        source: str,
        event: int | None = None,
        queued: str | None = None,
    ) -> dict[str, Any]:
        """Run one command's handler, log it with its tick and source, and return the reply."""
        where = {"tick": tick, "sim_time_s": sim_time_s}
        try:
            kind = command.get("kind")
            handler = self.handlers.get(kind) if isinstance(kind, str) else None
            if handler is None:
                raise Refused(f"unknown command kind {kind!r}; known: {sorted(self.handlers)}")
            result = handler(command)
        except (ValueError, TypeError, KeyError) as exc:
            print(f"control: tick {tick} {source} refused: {exc}", flush=True)
            if source == "plan" or queued is not None:
                # Nobody waits on its reply, so its refusal is kept with the applied.
                self._log(command, source, {"refused": str(exc)}, where, event, queued)
            return {"ok": False, "error": str(exc), **where}
        self.applied += 1
        args = {k: v for k, v in command.items() if k != "kind"}
        detail = " ".join(f"{k}={v}" for k, v in {**args, **result}.items())
        print(
            f"control: tick {tick} t={sim_time_s:.3f} s {source} {kind} {detail}".rstrip(),
            flush=True,
        )
        self._log(command, source, {"result": result}, where, event, queued)
        return {"ok": True, "kind": kind, **result, **where}

    def _log(
        self,
        command: dict[str, Any],
        source: str,
        outcome: dict[str, Any],
        where: dict[str, Any],
        event: int | None,
        queued: str | None,
    ) -> None:
        """Append one command and its result or refusal to the events file."""
        if self.events is None:
            return
        record = {
            "kind": command.get("kind"),
            "source": source,
            "args": {k: v for k, v in command.items() if k != "kind"},
            **outcome,
            **where,
            "wall_utc": time.time(),
        }
        if event is not None:
            record["event"] = event
        if queued is not None:
            record["queued"] = queued
        with self.events.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    def close(self) -> None:
        """Release the socket."""
        if self._sock is not None:
            self._sock.close()


def send_command(endpoint: str, command: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """Send one command to a world's control socket and return its reply.

    Raises ``TimeoutError`` when the world does not reach a tick boundary in time.
    """
    sock = zmq.Context.instance().socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    try:
        sock.connect(endpoint)
        sock.send_string(json.dumps(command))
        if not sock.poll(int(timeout_s * 1000), zmq.POLLIN):
            raise TimeoutError(f"the world did not reach a tick boundary within {timeout_s:g} s")
        return json.loads(sock.recv())
    finally:
        sock.close()
