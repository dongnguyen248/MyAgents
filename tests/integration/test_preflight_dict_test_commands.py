"""Drive crash visibility and dict-form testCommands preflight handling.

Reproduces the operator report "Stalled - No drive is advancing this run" on the
first step: a project whose testCommands carry ``timeoutSeconds`` / ``stage``
(dict form, as in project YAML configs) crashed the sandbox preflight with
``KeyError: 0`` before any model call, and the crash left no trace on the run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.orchestrator.preflight_port import PreflightRequest, SandboxProviderPreflight
from tests.integration.test_preflight_wiring_r1 import _build_service, _HealthySandbox

_DICT_COMMANDS: list[Any] = [
    {
        "argv": ["python", "-m", "pytest", "-q", "-x", "--timeout=60"],
        "timeoutSeconds": 600,
        "stage": "gate",
    }
]
_REQUIREMENT = {"spec": {"requirement": "Add ping"}}


def _event_types(engine: Any, run_id: str) -> list[str]:
    stored = engine.get(run_id)
    return [obs.event.event_type for obs in stored.observations if obs.event is not None]


def test_dict_form_test_commands_pass_preflight_and_reach_the_model(tmp_path: Path) -> None:
    service, gateway, _engine = _build_service(
        tmp_path, sandbox=_HealthySandbox(), test_commands=_DICT_COMMANDS
    )
    run = service.start_run(task_id="T1", project_id="myagent", inputs=_REQUIREMENT)

    service._drive(run.id)

    assert gateway.calls >= 1, "preflight must pass so the first agent actually runs"


def test_preflight_accepts_dict_form_commands_directly(tmp_path: Path) -> None:
    preflight = SandboxProviderPreflight(sandbox=_HealthySandbox())
    request = PreflightRequest(
        run_id="r1",
        project_id="myagent",
        project_profile={"repository": {"path": str(tmp_path)}},
        test_commands=_DICT_COMMANDS,
    )

    assert preflight.check(request).ok


def test_a_drive_that_crashes_before_its_first_tick_leaves_a_reason(tmp_path: Path) -> None:
    service, _gateway, engine = _build_service(tmp_path, sandbox=_HealthySandbox())
    run = service.start_run(task_id="T1", project_id="myagent", inputs=_REQUIREMENT)

    class _ExplodingPreflight:
        def check(self, request: PreflightRequest) -> Any:
            raise KeyError(0)

    service._preflight = _ExplodingPreflight()

    service._drive_worker(run.id)

    view = service.get_workflow(run.id)
    assert view is not None
    assert "DRIVE_STOPPED" in _event_types(engine, run.id)
    assert view["driver"]["lastStopReason"] == "error"
    assert view["waiting"]["kind"] != "STALLED"


def test_stalled_run_surfaces_recorded_drive_stop_reason() -> None:
    from types import SimpleNamespace

    from asf.api.service.status_fallback import stalled_reason

    run = SimpleNamespace(in_flight=None)
    assert (
        stalled_reason(run, {"lastStopReason": "error", "lastErrorType": "KeyError"})
        == "Drive stopped: error (KeyError)"
    )
    assert stalled_reason(run, {"lastStopReason": "lost_race"}) == "Drive stopped: lost_race"
    assert stalled_reason(run, None) == "No drive is advancing this run"


def test_valid_test_commands_accepts_dict_form() -> None:
    from asf.api.service import _valid_test_commands

    assert _valid_test_commands(_DICT_COMMANDS) == [
        ["python", "-m", "pytest", "-q", "-x", "--timeout=60"]
    ]


def test_description_test_commands_of_accepts_dict_form() -> None:
    from asf.integrations.hosting.description import test_commands_of

    profile = {"configuration": {"testCommands": _DICT_COMMANDS}}
    assert test_commands_of(profile) == ("python -m pytest -q -x --timeout=60",)


def test_fix_diagnostics_normalized_test_commands_accepts_dict_form() -> None:
    from asf.orchestrator.fix_diagnostics import _normalized_test_commands

    assert _normalized_test_commands(_DICT_COMMANDS) == (
        ("python", "-m", "pytest", "-q", "-x", "--timeout=60"),
    )
