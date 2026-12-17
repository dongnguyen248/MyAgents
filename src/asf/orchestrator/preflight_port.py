"""PreflightPort strategy, cache, and sandbox/provider preflight implementation."""

from __future__ import annotations

import hashlib
import logging
import socket
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from asf.agents._shared.security import redact_text
from asf.orchestrator.sandbox_preflight import (
    _missing_modules_from,
    _uses_pytest,
    argv_commands,
)
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandSpec, SandboxPort

LOGGER = logging.getLogger(__name__)

PREFLIGHT_CACHE_TTL_SECONDS = 300.0
# Escalation reasons that mean "the machine is not ready", not "the work
# failed": the operator fixes the environment and retests, there is no
# fix budget to spend and no artifact to approve.
PREFLIGHT_ENV_REASONS = ("ENV_FAILURE", "PROVIDER_UNREACHABLE")
# The provider never answered: nothing ran, so there is no fix budget to
# spend — the operator starts the endpoint and retests.
PROVIDER_UNREACHABLE = "PROVIDER_UNREACHABLE"
_MAX_LOCK_BYTES = 8 * 1024 * 1024
_PIP_INSTALL_HINT = 'Run: pip install -e ".[dev,api,mariadb]" -c requirements.lock'
_SANDBOX_PYTHON_HINT = "Or set configuration.sandboxPython to the project venv Python."
_PROVIDER_HINT = "Start the configured model provider or update baseUrl in Model Settings."
# A provider that is restarting, or busy warming a browser, refuses or
# stalls a single connect attempt; a few seconds of retries separate
# "not up yet" from "not there".
_PROVIDER_TIMEOUT_SECONDS = 2.0
_PROVIDER_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0)


@dataclass(frozen=True)
class PreflightRequest:
    """Inputs needed to validate sandbox environment and model provider reachability."""

    run_id: str
    project_id: str
    project_profile: Mapping[str, Any]
    test_commands: Sequence[Any]
    model_base_url: str | None = None
    model_agent: str | None = None
    bypass_cache: bool = False


@dataclass(frozen=True)
class PreflightResult:
    """Outcome of pre-dispatch sandbox and provider checks."""

    ok: bool
    reason: str = ""
    message: str = ""
    missing_modules: tuple[str, ...] = ()
    interpreter: str = ""
    interpreter_source: str = ""
    host_port: str = ""
    suggested_actions: tuple[str, ...] = ()


class PreflightPort(Protocol):
    """Strategy port executed before the first model-calling agent dispatch."""

    def check(self, request: PreflightRequest) -> PreflightResult:
        """Return PreflightResult(ok=True) when safe to dispatch, else escalation details."""
        ...


class NullPreflight:
    """No-op preflight strategy for unit/fake-gateway test assemblies."""

    def check(self, request: PreflightRequest) -> PreflightResult:
        return PreflightResult(ok=True)


def _lock_fingerprint(profile: Mapping[str, Any]) -> str:
    repo = profile.get("repository")
    if not isinstance(repo, Mapping):
        return ""
    raw_path = repo.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return ""
    lock_file = Path(raw_path) / "requirements.lock"
    try:
        with lock_file.open("rb") as file:
            data = file.read(_MAX_LOCK_BYTES + 1)
        if len(data) > _MAX_LOCK_BYTES:
            return ""
        return hashlib.sha256(data).hexdigest()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return ""


def _configured_interpreter_key(profile: Mapping[str, Any]) -> str:
    cfg = profile.get("configuration")
    if isinstance(cfg, Mapping):
        raw = cfg.get("sandboxPython")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return "default"


def _interpreter_source(profile: Mapping[str, Any]) -> str:
    configured = _configured_interpreter_key(profile)
    if configured == "backend":
        return "backend"
    if configured in ("default", "inherit"):
        return "PATH"
    return "sandboxPython"


def _base_url_of(settings: Mapping[str, Any]) -> str:
    """The endpoint a settings mapping points the gateway at."""
    provider = str(settings.get("provider") or "").strip().lower()
    if not provider or provider == "scripted":
        return ""
    base = str(settings.get("baseUrl") or "").strip()
    if base:
        return base
    from asf.api.configured_gateway import DEFAULT_BASE_URLS

    return str(DEFAULT_BASE_URLS.get(provider, ""))


def _resolve_base_url(request: PreflightRequest, model_settings: Any) -> str:
    """The endpoint the run's first agent will call.

    Dispatch resolves every call through ``effective_settings(agent)``:
    a per-agent connection profile wins over the shared settings. The
    preflight checks the same endpoint, so a stale shared baseUrl (an
    old local proxy, say) cannot block a run whose agent is configured
    to a live one.
    """
    if request.model_base_url:
        return request.model_base_url.strip()
    if model_settings is None:
        return ""
    effective = getattr(model_settings, "effective_settings", None)
    if request.model_agent and callable(effective):
        resolved = _base_url_of(effective(request.model_agent))
        if resolved:
            return resolved
    current = getattr(model_settings, "current", None)
    if not callable(current):
        return ""
    settings = current()
    if not isinstance(settings, Mapping):
        return ""
    return _base_url_of(settings)


def _connect(host: str, port: int, timeout: float | None = None) -> OSError | None:
    """One TCP connect: the error it raised, or None when it answered."""
    try:
        with socket.create_connection((host, port), timeout=timeout or _PROVIDER_TIMEOUT_SECONDS):
            return None
    except OSError as error:
        return error


def _check_provider(base_url: str, timeout: float | None = None) -> PreflightResult:
    parsed = urlparse(base_url)
    host = parsed.hostname
    if not host:
        return PreflightResult(ok=True)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    last: OSError | None = None
    for delay in (0.0, *_PROVIDER_RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        last = _connect(host, port, timeout)
        if last is None:
            return PreflightResult(ok=True)
    host_port = f"{host}:{port}"
    attempts = len(_PROVIDER_RETRY_DELAYS) + 1
    LOGGER.warning(
        "preflight: model provider %s unreachable after %d TCP attempts (last: %s)",
        host_port,
        attempts,
        last,
    )
    msg = f"Model provider unreachable at {host_port} ({attempts} attempts): {last}"
    return PreflightResult(
        ok=False,
        reason=PROVIDER_UNREACHABLE,
        message=redact_text(msg),
        host_port=host_port,
        suggested_actions=(_PROVIDER_HINT,),
    )


class SandboxProviderPreflight:
    """Real preflight checking sandbox Python modules and model provider TCP reachability."""

    def __init__(
        self,
        *,
        sandbox: SandboxPort,
        workspace: Any = None,
        model_settings: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sandbox = sandbox
        self._workspace = workspace
        self._model_settings = model_settings
        self._clock = clock
        self._ttl_seconds = PREFLIGHT_CACHE_TTL_SECONDS
        self._cache: dict[
            tuple[str, str, str, str, tuple[tuple[str, ...], ...]],
            tuple[float, PreflightResult],
        ] = {}

    def invalidate(self, project_id: str | None = None) -> None:
        """Clear cached preflight entries for one project or all projects."""
        if project_id is None:
            self._cache.clear()
            return
        for key in [k for k in self._cache if k[0] == project_id]:
            self._cache.pop(key, None)

    def check(self, request: PreflightRequest) -> PreflightResult:
        request = replace(request, test_commands=argv_commands(request.test_commands))
        base_url = _resolve_base_url(request, self._model_settings)
        cache_key = (
            request.project_id,
            _configured_interpreter_key(request.project_profile),
            _lock_fingerprint(request.project_profile),
            base_url,
            tuple(request.test_commands),
        )
        now = self._clock()
        if not request.bypass_cache and cache_key[2]:
            cached = self._cache.get(cache_key)
            if cached is not None and cached[0] > now:
                return cached[1]
        result = self._run_checks(request, base_url)
        if result.ok and cache_key[2]:
            self._cache[cache_key] = (now + self._ttl_seconds, result)
        return result

    def _run_checks(self, request: PreflightRequest, base_url: str) -> PreflightResult:
        if not request.test_commands:
            return PreflightResult(
                ok=False,
                reason="NO_TEST_COMMANDS",
                message="No testCommands configured or inferred from project technologies.",
                suggested_actions=("Set configuration.testCommands in the project profile.",),
            )
        py_result = PreflightResult(ok=True)
        if _uses_pytest(request.test_commands):
            py_result = self._check_python(request)
            if not py_result.ok:
                return py_result
        if base_url:
            prov = _check_provider(base_url)
            if not prov.ok:
                return prov
        return py_result

    def _run_python_probe(self, project_id: str) -> Any:
        # ChangeSet requires >= 1 change for agent outputs; preflight runs read-only.
        empty_changes = ChangeSet.model_construct(changes=[])
        commands = [
            CommandSpec(argv=("python", "-c", "import sys; print(sys.executable)")),
            CommandSpec(argv=("python", "-m", "pytest", "--collect-only", "-q")),
        ]
        token = (
            self._workspace.bind(project_id, None)
            if self._workspace is not None and hasattr(self._workspace, "bind")
            else None
        )
        try:
            return self._sandbox.run(commands, empty_changes, "HEAD", fail_fast=False)
        finally:
            if token is not None:
                self._workspace.reset_binding(token)

    def _check_python(self, request: PreflightRequest) -> PreflightResult:
        res = self._run_python_probe(request.project_id)
        interpreter = res.commands[0].stdout.strip() if res.commands else "unknown"
        source = _interpreter_source(request.project_profile)
        collect = res.commands[1] if len(res.commands) > 1 else None
        if collect is None or collect.exit_code == 0:
            return PreflightResult(ok=True, interpreter=interpreter, interpreter_source=source)
        missing = tuple(
            dict.fromkeys(
                (
                    *_missing_modules_from(f"{collect.stdout}\n{collect.stderr}"),
                    *collect.missing_modules,
                )
            )
        )
        if not missing:
            return PreflightResult(ok=True, interpreter=interpreter, interpreter_source=source)
        mods = ", ".join(missing)
        msg = f"Missing Python modules in sandbox interpreter ({interpreter}, {source}): {mods}."
        if collect.missing_modules_truncated:
            msg += " Missing module list truncated."
        return PreflightResult(
            ok=False,
            reason="ENV_FAILURE",
            message=redact_text(msg),
            missing_modules=missing,
            interpreter=interpreter,
            interpreter_source=source,
            suggested_actions=(_PIP_INSTALL_HINT, _SANDBOX_PYTHON_HINT),
        )


def record_preflight_escalation(engine: Any, run_id: str, res: PreflightResult) -> None:
    """Transition an un-dispatched run to ESCALATED and log preflight metadata."""
    from asf.orchestrator.state_transitions import transition
    from asf.state_machine.machine import InvalidTransition
    from asf.state_machine.triggers import Trigger

    with engine._edit(run_id) as edited:
        with suppress(InvalidTransition):
            transition(engine._graph, edited, Trigger.ESCALATE)
        engine._event(
            edited,
            "WORKFLOW_ESCALATED",
            redact_text(res.message),
            metadata={
                "reason": res.reason,
                "missingModules": list(res.missing_modules),
                "interpreter": res.interpreter,
                "interpreterSource": res.interpreter_source,
                "hostPort": res.host_port,
                "suggestedActions": list(res.suggested_actions),
            },
        )


def _pending_agent_type(service: Any, run: Any) -> str | None:
    """The agent type the run will dispatch first, when the service can name it."""
    step_fn = getattr(service, "_step_for_stage", None)
    if not callable(step_fn):
        return None
    try:
        step = step_fn(run, run.state.stage)
    except Exception:  # noqa: BLE001 - an unreadable definition must not block dispatch
        return None
    agent_type = getattr(step, "agent_type", None)
    return str(agent_type) if agent_type else None


def run_driver_preflight(service: Any, run_id: str) -> bool:
    """Run sandbox/provider preflight before the first model-calling dispatch."""
    preflight = getattr(service, "_preflight", None)
    if preflight is None:
        return True
    run = service._engine.get(run_id)
    if run.results or run.in_flight is not None:
        return True
    if service._workflow_status(run) not in ("RUNNING", "AI_REVIEWING"):
        return True
    profile = getattr(service, "_project_profiles", {}).get(run.project_id) or {}
    test_fn = getattr(service, "_default_test_commands", None)
    test_cmds = test_fn(run.project_id) if callable(test_fn) else ()
    res = preflight.check(
        PreflightRequest(
            run_id=run.id,
            project_id=run.project_id,
            project_profile=profile,
            test_commands=test_cmds,
            model_agent=_pending_agent_type(service, run),
        )
    )
    if res.ok:
        _record_preflight_ok(service._engine, run_id, res)
        return True
    record_preflight_escalation(service._engine, run_id, res)
    service._flush_observations_quietly(run_id)
    return False


def _record_preflight_ok(engine: Any, run_id: str, res: PreflightResult) -> None:
    if not res.interpreter:
        return
    with engine._edit(run_id) as edited:
        already = any(
            obs.event is not None and obs.event.event_type == "SANDBOX_PREFLIGHT_OK"
            for obs in edited.observations
        )
        if already:
            return
        source = res.interpreter_source or "PATH"
        engine._event(
            edited,
            "SANDBOX_PREFLIGHT_OK",
            f"Sandbox preflight ok: {res.interpreter} ({source})",
            metadata={"interpreter": res.interpreter, "interpreterSource": source},
        )
