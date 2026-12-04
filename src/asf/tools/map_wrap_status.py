from __future__ import annotations

from asf.contracts.map_events import MapStatus
from asf.tools.ports import CommandObservation, CommandResult


def observation_status(
    observation: CommandObservation | CommandResult,
) -> tuple[MapStatus, str | None]:
    error_code = getattr(observation, "error_code", None)
    if error_code:
        return "error", error_code
    if observation.skipped:
        return "blocked", None
    if observation.timed_out:
        return "error", "TIMEOUT"
    if observation.exit_code is not None and observation.exit_code != 0:
        return "error", f"EXIT_{observation.exit_code}"
    return "ok", None
