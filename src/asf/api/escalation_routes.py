"""Retest and CI escalation routes extracted from app.py to stay within file-line limits."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from asf.api.service import FactoryService
from asf.api.service.escalation_ops import (
    retest_escalated_run,
    retrigger_ci_escalation,
    send_ci_to_fix,
)

_MAX_REASON_CHARS = 500


async def _parse_escalation_request(
    request: Request,
) -> tuple[str, str] | JSONResponse:
    payload = await request.json()
    raw_reason = payload.get("reason") if isinstance(payload, dict) else None
    if not isinstance(raw_reason, str) or not raw_reason.strip():
        return JSONResponse(
            status_code=422, content={"detail": "reason must be a non-empty string"}
        )
    reason = raw_reason.strip()
    if len(reason) > _MAX_REASON_CHARS:
        return JSONResponse(
            status_code=422,
            content={"detail": f"reason must be at most {_MAX_REASON_CHARS} characters"},
        )
    operator = (request.headers.get("x-operator") or "").strip() or "operator"
    return reason, operator


def _run_escalation_op(
    op: Callable[[], dict[str, Any] | None],
) -> Any:
    try:
        view = op()
    except KeyError:
        return JSONResponse(status_code=404, content={"detail": "Run not found"})
    except ValueError as error:
        return JSONResponse(status_code=409, content={"detail": str(error)})
    if view is None:
        return JSONResponse(status_code=404, content={"detail": "Run not found"})
    return view


def _register_project_branches_route(app: FastAPI, service: FactoryService) -> None:
    @app.get("/projects/{project_id}/branches")
    async def list_project_branches(project_id: str) -> Any:
        from asf.api.service import ProjectNotFoundError
        from asf.api.service.escalation_ops import list_project_branches_view

        try:
            return list_project_branches_view(service, project_id)
        except ProjectNotFoundError:
            return JSONResponse(status_code=404, content={"detail": "Project not found"})

    @app.get("/diagnostics/slots")
    async def get_slot_diagnostics() -> Any:
        return service.list_queue()

    @app.post("/runs/{run_id}/queue/prioritize")
    async def prioritize_run(run_id: str) -> Any:
        try:
            return service.prioritize_queued_run(run_id)
        except KeyError:
            return JSONResponse(status_code=404, content={"detail": "Run not found"})
        except ValueError as error:
            return JSONResponse(status_code=409, content={"detail": str(error)})


def _register_ci_routes(app: FastAPI, service: FactoryService) -> None:
    @app.post("/runs/{run_id}/escalation/retrigger-ci")
    async def retrigger_ci(run_id: str, request: Request) -> Any:
        parsed = await _parse_escalation_request(request)
        if isinstance(parsed, JSONResponse):
            return parsed
        reason, operator = parsed
        return _run_escalation_op(
            lambda: retrigger_ci_escalation(service, run_id, reason=reason, operator=operator)
        )

    @app.post("/runs/{run_id}/escalation/send-ci-fix")
    async def send_ci_fix(run_id: str, request: Request) -> Any:
        parsed = await _parse_escalation_request(request)
        if isinstance(parsed, JSONResponse):
            return parsed
        reason, operator = parsed
        return _run_escalation_op(
            lambda: send_ci_to_fix(service, run_id, reason=reason, operator=operator)
        )


def register_retest_route(app: FastAPI, service: FactoryService) -> None:
    """Register escalation retest, CI retrigger/send-to-fix, and sandbox diagnostics routes."""
    from asf.api.sandbox_diagnostics import register_sandbox_diagnostics_route

    register_sandbox_diagnostics_route(app, service)
    _register_project_branches_route(app, service)
    _register_ci_routes(app, service)

    @app.post("/runs/{run_id}/escalation/retest")
    async def retest_escalation(run_id: str, request: Request) -> Any:
        parsed = await _parse_escalation_request(request)
        if isinstance(parsed, JSONResponse):
            return parsed
        reason, operator = parsed
        return _run_escalation_op(
            lambda: retest_escalated_run(service, run_id, reason=reason, operator=operator)
        )
