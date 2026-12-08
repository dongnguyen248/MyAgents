"""Operator sandbox diagnostics endpoint and helper (S4)."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from asf.agents._shared.security import redact_text
from asf.api.auth import OPERATOR_ENV_VAR, header_token, token_matches
from asf.tools.changeset import ChangeSet
from asf.tools.local import LocalSandbox, SandboxSettings
from asf.tools.ports import CommandSpec
from asf.tools.sandbox_python import resolve_sandbox_python

_CHECKED_MODULES = ("fastapi", "httpx", "pymysql", "pytest")
_SAFE_CONFIG_KEYS = ("sandboxPython", "testCommands", "stackRoots")
_PROBE_TIMEOUT_SECONDS = 10
_PROBE_OUTPUT_LIMIT_BYTES = 8192
_DIAGNOSTICS_TTL_SECONDS = 2.0
_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_PROBE_SCRIPT = (
    "import importlib.util, json, sys; "
    "mods = ['fastapi', 'httpx', 'pymysql', 'pytest']; "
    "res = {m: bool(importlib.util.find_spec(m)) for m in mods}; "
    "print(json.dumps({'version': sys.version.split()[0], 'modules': res}))"
)


def _parse_probe_stdout(stdout: str) -> tuple[str, dict[str, bool]]:
    if not stdout.strip():
        return "", {m: False for m in _CHECKED_MODULES}
    data = json.loads(stdout.strip().splitlines()[-1])
    mods = {k: bool(v) for k, v in data.get("modules", {}).items()}
    return str(data.get("version") or ""), mods


def _probe_interpreter(interpreter: str, repo_path: str) -> tuple[str, dict[str, bool]]:
    root = Path(repo_path) if repo_path and Path(repo_path).is_dir() else Path.cwd()
    sandbox = LocalSandbox(
        root,
        settings=SandboxSettings(python_executable=interpreter),
        allow_relabel=True,
    )
    empty = ChangeSet.model_construct(changes=[])
    try:
        res = sandbox.run(
            [
                CommandSpec(
                    argv=("python", "-c", _PROBE_SCRIPT),
                    timeout_seconds=_PROBE_TIMEOUT_SECONDS,
                    output_limit_bytes=_PROBE_OUTPUT_LIMIT_BYTES,
                )
            ],
            empty,
            "HEAD",
            fail_fast=False,
        )
        cmd = res.commands[0] if res.commands else None
        if cmd is not None and cmd.exit_code == 0:
            return _parse_probe_stdout(cmd.stdout)
    except (OSError, ValueError):
        return "", {m: False for m in _CHECKED_MODULES}
    return "", {m: False for m in _CHECKED_MODULES}


def _build_warnings(interpreter: str, repo_path: str) -> list[str]:
    warnings: list[str] = []
    lowered = interpreter.lower()
    if "anaconda" in lowered or "miniconda" in lowered:
        warnings.append(f"Interpreter points to Conda/system Python ({interpreter}).")
    if repo_path:
        venv_root = str(Path(repo_path) / ".venv").lower()
        if not lowered.startswith(venv_root):
            warnings.append(f"Interpreter is outside project .venv ({venv_root}).")
    return warnings


def _resolve_interpreter_and_source(
    cfg: Mapping[str, Any] | None, project_id: str, path_py: str
) -> tuple[str, str]:
    raw_py = cfg.get("sandboxPython") if isinstance(cfg, Mapping) else None
    if raw_py == "backend":
        return resolve_sandbox_python(raw_py, project_id=project_id) or path_py, "backend"
    if isinstance(raw_py, str) and raw_py.strip() and raw_py != "inherit":
        return resolve_sandbox_python(raw_py, project_id=project_id) or path_py, "sandboxPython"
    return path_py, "PATH"


def _safe_config(cfg: Any) -> dict[str, Any]:
    if not isinstance(cfg, Mapping):
        return {}
    return {k: cfg[k] for k in _SAFE_CONFIG_KEYS if k in cfg}


def _invalidate_preflight(service: Any, project_id: str) -> None:
    preflight = getattr(service, "_preflight", None)
    if preflight is not None and hasattr(preflight, "invalidate"):
        preflight.invalidate(project_id)


def collect_sandbox_diagnostics(service: Any, project_id: str) -> dict[str, Any]:
    """Collect live sandbox Python diagnostics for a configured project."""
    profile = getattr(service, "_project_profiles", {}).get(project_id)
    if not isinstance(profile, Mapping):
        raise KeyError(project_id)
    cfg = profile.get("configuration")
    path_py = shutil.which("python") or ""
    interpreter, source = _resolve_interpreter_and_source(cfg, project_id, path_py)
    _invalidate_preflight(service, project_id)
    repo = profile.get("repository")
    repo_path = str(repo.get("path") or "") if isinstance(repo, Mapping) else ""
    version, modules = _probe_interpreter(interpreter, repo_path) if interpreter else ("", {})
    cmd_diags, cmd_warnings = _test_command_diagnostics(cfg)
    warnings = _build_warnings(interpreter, repo_path) + cmd_warnings
    return {
        "projectId": project_id,
        "configuration": _safe_config(cfg),
        "testCommands": cmd_diags,
        "interpreter": redact_text(interpreter),
        "interpreterSource": source,
        "pythonVersion": version,
        "pathPython": redact_text(path_py),
        "modules": modules,
        "warnings": warnings,
        "platform": os.name,
    }


def _test_command_diagnostics(cfg: Any) -> tuple[list[dict[str, Any]], list[str]]:
    from asf.agents.test.agent import checked_test_commands
    from asf.agents.test.stages import is_pytest_argv

    raw = cfg.get("testCommands") if isinstance(cfg, Mapping) else None
    if not isinstance(raw, list) or not raw:
        return [], []
    try:
        specs = checked_test_commands(raw)
    except ValueError:
        return [], []
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw_item, spec in zip(raw, specs, strict=True):
        entry = {
            "argv": [redact_text(a) for a in spec.argv],
            "effectiveTimeoutSeconds": spec.timeout_seconds,
            "stage": spec.stage,
        }
        entries.append(entry)
        if isinstance(raw_item, list) and is_pytest_argv(spec.argv):
            _append_timeout_warning(warnings, spec.argv)
    return entries, warnings


def _append_timeout_warning(warnings: list[str], argv: tuple[str, ...]) -> None:
    if not _looks_like_full_pytest(argv):
        return
    cmd_str = redact_text(" ".join(argv))
    warnings.append(
        f"Command '{cmd_str}' may exceed default 300s timeout; configure stage/timeoutSeconds."
    )


def _looks_like_full_pytest(argv: tuple[str, ...]) -> bool:
    start = 3 if len(argv) >= 3 and argv[1:3] == ("-m", "pytest") else 1
    args = argv[start:]
    if any(a in ("-m", "-x", "--exitfirst", "-k") or a.startswith(("-m=", "-k=")) for a in args):
        return False
    has_target = any(not a.startswith("-") for a in args)
    return not has_target


def _operator_token_of(service: Any) -> str:
    """The token this deployment expects: service override, then the environment."""
    service_token = str(getattr(service, "_operator_token", None) or "").strip()
    return service_token or (os.environ.get(OPERATOR_ENV_VAR) or "").strip()


def _check_operator_auth(request: Request, service: Any) -> JSONResponse | None:
    """The route's own check, for deployments that build the app without a guard."""
    expected = _operator_token_of(service)
    if not expected:
        return None
    token = header_token(request)
    if not token:
        return JSONResponse(status_code=401, content={"detail": "Missing operator token"})
    if not token_matches(token, expected):
        return JSONResponse(status_code=403, content={"detail": "Invalid operator token"})
    return None


def _cached_diagnostics(service: Any, project_id: str) -> dict[str, Any]:
    key = (id(service), project_id)
    now = time.monotonic()
    with _PROBE_LOCK:
        cached = _PROBE_CACHE.get(key)
        if cached is not None and (now - cached[0]) < _DIAGNOSTICS_TTL_SECONDS:
            return cached[1]
        result = collect_sandbox_diagnostics(service, project_id)
        _PROBE_CACHE[key] = (now, result)
        return result


def register_sandbox_diagnostics_route(app: FastAPI, service: Any) -> None:
    """Register GET /projects/{project_id}/sandbox/diagnostics."""

    @app.get("/projects/{project_id}/sandbox/diagnostics")
    async def sandbox_diagnostics(project_id: str, request: Request) -> Any:
        if (auth_err := _check_operator_auth(request, service)) is not None:
            return auth_err
        try:
            return _cached_diagnostics(service, project_id)
        except KeyError:
            return JSONResponse(status_code=404, content={"detail": "Project not found"})
        except ValueError as err:
            return JSONResponse(status_code=422, content={"detail": redact_text(str(err))})
