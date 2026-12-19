"""The ``ForgeBody`` part that writes ground commands to module inputs.

Each ``[[commands.<vehicle>]]`` set names one input message of a module bskforge built from
``[[modules]]`` or ``[[spacecraft.modules]]``, or of a hinge or body part. A command is
applied at the tick boundary after the successor of the frame bsk_link stamped it with; the
first command of a set subscribes the input to a message of the world's own, so until then
the input keeps what the scenario connected.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from Basilisk.architecture import messaging
from bskforge.build.bodies import part_classes

from sim.eds_link import ModuleCommand
from sim.forge_scenario.common import ForgeError, VehicleBase
from sim.module_commands import (
    CommandError,
    CommandSet,
    fill,
    input_message,
    items,
    message_type,
)


@dataclass
class _Target:
    """One set's input: the reader, its message type, and the world's message once commanded."""

    cset: CommandSet
    tag: str
    reader: Any
    kind: str
    message: Any = None


class CommandMixin(VehicleBase):
    """Module inputs the ground commands, applied at tick boundaries."""

    _commands: list[_Target]
    _command_queue: list[ModuleCommand]
    _command_frame: int
    _command_log: list[dict[str, Any]]

    def _wire_module_commands(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        sets: list[CommandSet],
    ) -> None:
        """Find each set's module by ModelTag and check its fields against its input payload."""
        self._commands = []
        self._command_queue = []
        self._command_frame = 0
        self._command_log = []
        own = {m.name for m in sc_cfg.modules} | set(part_classes(sc_cfg))
        for cset in sets:
            tag = f"{self.name}_{cset.module}" if cset.module in own else cset.module
            module = ctx.modules_by_tag.get(tag)
            if module is None:
                raise ForgeError(f"{self.name}: command set {cset.name!r}: no module {tag!r}")
            reader = input_message(module, cset.message)
            if reader is None:
                raise ForgeError(
                    f"{self.name}: command set {cset.name!r}: {tag} has no input message "
                    f"{cset.message!r}"
                )
            try:
                kind = message_type(reader)
                payload = getattr(messaging, kind + "Payload")()
                fill(cset, payload, [0.0] * len(items(cset, payload)))
            except (CommandError, AttributeError) as exc:
                raise ForgeError(f"{self.name}: {exc}") from exc
            self._commands.append(_Target(cset, tag, reader, kind))
            print(
                f"{self.name}: command set {len(self._commands)} {cset.name!r} sets "
                f"{', '.join(cset.fields)} of {tag}.{cset.message}",
                flush=True,
            )

    @property
    def has_module_commands(self) -> bool:
        """Whether the vehicle declares any ``[[commands.<vehicle>]]`` set."""
        return bool(self._commands)

    def apply_module_command(self, cmd: ModuleCommand) -> None:
        """Queue one forwarded ground command for its tick boundary."""
        self._command_queue.append(cmd)

    def module_command_boundary(self) -> None:
        """Apply the commands due at this boundary, in arrival order."""
        self._command_frame += 1
        due = [c for c in self._command_queue if c.frame + 1 <= self._command_frame]
        self._command_queue = [c for c in self._command_queue if c.frame + 1 > self._command_frame]
        for cmd in due:
            self._apply_module_command(cmd)

    def _apply_module_command(self, cmd: ModuleCommand) -> None:
        if not 1 <= cmd.set_id <= len(self._commands):
            why = f"set {cmd.set_id} is not one of {len(self._commands)}"
            self._refuse_module_command(cmd, why)
            return
        target = self._commands[cmd.set_id - 1]
        payload = getattr(messaging, target.kind + "Payload")()
        try:
            fill(target.cset, payload, cmd.values)
        except CommandError as exc:
            self._refuse_module_command(cmd, str(exc))
            return
        if target.message is None:
            target.message = getattr(messaging, target.kind)()
            target.message.write(payload)
            target.reader.subscribeTo(target.message)
        else:
            target.message.write(payload)
        self._command_log.append(
            {"t": self.sim_time_s, "set": target.cset.name, "values": list(cmd.values)}
        )
        print(
            f"{self.name}: command {target.cset.name} "
            f"{', '.join(f'{v:.6g}' for v in cmd.values)} to {target.tag}.{target.cset.message} "
            f"at frame {self._command_frame} (sim {self.sim_time_s:.1f} s)",
            flush=True,
        )

    def _refuse_module_command(self, cmd: ModuleCommand, why: str) -> None:
        self._command_log.append({"t": self.sim_time_s, "set_id": cmd.set_id, "refused": why})
        print(f"{self.name}: module command refused: {why}", flush=True)

    @property
    def module_command_log(self) -> list[dict[str, Any]]:
        """Every command applied or refused, in order."""
        return list(self._command_log)
