"""The ``ForgeBody`` part that reads ``[[telemetry.<vehicle>]]`` sets from module outputs.

Each set reads one output message of a module bskforge built from ``[[modules]]`` or
``[[spacecraft.modules]]``, or of a hinge or body part, and becomes one
``BSK_LINK/ModuleTelemetry`` frame per tick.
"""

from __future__ import annotations

from typing import Any

from sim.eds_link import encode_container
from sim.forge_scenario.common import ForgeError, VehicleBase, module_tag
from sim.module_telemetry import (
    CONTAINER,
    MAX_VALUES,
    TelemetryError,
    TelemetrySet,
    output_message,
    output_payload,
    read_values,
    sample,
)
from sim.pack_modules import declared


class TelemetryMixin(VehicleBase):
    """Module output messages, read once per tick for the bus and the samples."""

    _telemetry: list[tuple[TelemetrySet, Any]]

    def _wire_module_telemetry(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        sets: list[TelemetrySet],
    ) -> None:
        """Find each set's module by ModelTag and check its fields against a live payload."""
        self._telemetry = []
        packs = declared()
        classes = {m.name: m.module for m in [*ctx.config.modules, *sc_cfg.modules]}
        for tset in sets:
            tag = module_tag(ctx.config, sc_cfg, tset.module)
            module = ctx.modules_by_tag.get(tag)
            if module is None:
                raise ForgeError(f"{self.name}: telemetry set {tset.name!r}: no module {tag!r}")
            message = output_message(module, tset.message)
            if message is None:
                raise ForgeError(
                    f"{self.name}: telemetry set {tset.name!r}: {tag} has no output message "
                    f"{tset.message!r}"
                )
            try:
                items = [item for item, _ in read_values(tset, message.read())]
                source = classes.get(tset.module)
                if source in packs:
                    told = read_values(tset, output_payload(source, tset.message, packs))
                    if [item for item, _ in told] != items:
                        raise TelemetryError(
                            f"set {tset.name!r}: {source} {tset.message} differs from what its "
                            "pack declares; list the set's fields or correct pack.toml"
                        )
            except TelemetryError as exc:
                raise ForgeError(f"{self.name}: {exc}") from exc
            self._telemetry.append((tset, message))
            print(
                f"{self.name}: telemetry set {len(self._telemetry)} {tset.name!r} carries "
                f"{len(items)} values of {tag}.{tset.message}",
                flush=True,
            )

    @property
    def has_module_telemetry(self) -> bool:
        """Whether the vehicle declares any ``[[telemetry.<vehicle>]]`` set."""
        return bool(self._telemetry)

    @property
    def telemetry_set_ids(self) -> set[int]:
        """The 1-based ids of the vehicle's sets."""
        return set(range(1, len(self._telemetry) + 1))

    def module_telemetry_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``ModuleTelemetry`` per set, in set-id order."""
        out: list[bytes] = []
        for set_id, (tset, message) in enumerate(self._telemetry, start=1):
            values = [v for _, v in read_values(tset, message.read())]
            out.append(
                encode_container(
                    CONTAINER,
                    {
                        "SimTimeS": float(sim_time_s),
                        "Frame": int(frame),
                        "SetId": set_id,
                        "ValueCount": len(values),
                        "Values": tuple(values + [0.0] * (MAX_VALUES - len(values))),
                    },
                )
            )
        return out

    def module_sample(self) -> dict[str, dict[str, float | list[float]]] | None:
        """Each set's fields as samples.jsonl keeps them, or None without sets."""
        if not self._telemetry:
            return None
        return {tset.name: sample(tset, message.read()) for tset, message in self._telemetry}
