"""COSMOS command validator: refuse a command until its target's telemetry shows a state.

Generated VALIDATOR lines (codegen/emit_commands.py) pass key=value tokens:

    tlm=PACKET.ITEM    the telemetry item to read on the command's target
    equals=VALUE       the value it must read; equals=@PARAM reads the command's PARAM
    when=PARAM:STATE   check only when the command's PARAM is STATE (repeatable)
    among=PARAM:1,2    check only when PARAM is one of these values
    why=TEXT           what the operator does to meet it

COSMOS runs pre_check in the interface before sending; post_check accepts.
"""

from typing import Any

from openc3.api import tlm
from openc3.packets.command_validator import CommandValidator

Result = list[Any]


class OrreryPrerequisite(CommandValidator):
    """Telemetry the command needs before it is sent."""

    def __init__(self, command: Any = None, *args: str) -> None:  # noqa: ANN401 - a COSMOS Packet
        """Read the key=value tokens of the VALIDATOR line."""
        super().__init__(command)
        self.args = list(args)
        self.when: list[tuple[str, ...]] = []
        self.among: tuple[str, set[str]] | None = None
        self.tlm = ""
        self.equals = ""
        self.why = ""
        for token in self.args:
            key, _, value = str(token).partition("=")
            if key == "tlm":
                self.tlm = value.replace(".", " ", 1)
            elif key == "equals":
                self.equals = value
            elif key == "when":
                self.when.append(tuple(value.split(":", 1)))
            elif key == "among":
                param, _, values = value.partition(":")
                self.among = (param, {v for v in values.split(",") if v})
            elif key == "why":
                self.why = value

    def _applies(self, command: Any) -> bool:  # noqa: ANN401 - a COSMOS Packet
        for param, state in self.when:
            if str(command.read(param)) != state:
                return False
        if self.among is not None:
            param, values = self.among
            if str(command.read(param, "RAW")) not in values:
                return False
        return True

    def pre_check(self, command: Any) -> Result:  # noqa: ANN401 - a COSMOS Packet
        """Return [False, reason] when the telemetry does not show the needed value."""
        if not self._applies(command):
            return [True, None]
        if self.equals.startswith("@"):
            expected = str(command.read(self.equals[1:], "RAW"))
            seen = str(tlm(f"{command.target_name} {self.tlm}", type="RAW"))
        else:
            expected = self.equals
            seen = str(tlm(f"{command.target_name} {self.tlm}"))
        if seen != expected:
            return [False, f"{self.tlm} is {seen}, needs {expected}: {self.why}"]
        return [True, None]

    def post_check(self, command: Any) -> Result:  # noqa: ANN401 - a COSMOS Packet
        """Accept: the flight software reports the outcome in its own telemetry."""
        return [True, None]
