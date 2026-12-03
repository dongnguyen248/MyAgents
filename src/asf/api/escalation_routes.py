"""Retest escalation route extracted from app.py to stay within file-line limits."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from asf.api.service import FactoryService
from asf.api.service.escalation_ops import retest_escalated_run

_MAX_REASON_CHARS = 500


def _register_project_branches_route(app: FastAPI, service: FactoryService) -> None:
    @app.get("/projects/{project_id}/branches")
    async def list_project_branches(project_id: str) -> Any:
        from asf.api.service import ProjectNotFoundError
        from asf.api.service.escalation_ops import list_project_branches_view

        try:
            return list_project_branches_view(service, project_id)
        except ProjectNotFoundError:
            return JSONResponse(status_code=404, content={"detail": "Project not found"})


def register_retest_route(app: FastAPI, service: FactoryService) -> None:
    """Register POST /runs/{run_id}/escalation/retest and sandbox diagnostics."""
    from asf.api.sandbox_diagnostics import register_sandbox_diagnostics_route

    register_sandbox_diagnostics_route(app, service)
    _register_project_branches_route(app, service)

    @app.post("/runs/{run_id}/escalation/retest")
    async def retest_escalation(run_id: str, request: Request) -> Any:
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
        try:
            view = retest_escalated_run(service, run_id, reason=reason, operator=operator)
        except KeyError:
            return JSONResponse(status_code=404, content={"detail": "Run not found"})
        except ValueError as error:
            return JSONResponse(status_code=409, content={"detail": str(error)})
        if view is None:
            return JSONResponse(status_code=404, content={"detail": "Run not found"})
        return view
