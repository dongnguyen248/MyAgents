"""Workspace binding wrapper for code/test/fix agents."""

from __future__ import annotations

import logging
from typing import Any

from asf.common.constants.workflow import DELIVERY_MODE_DIRECT_PUSH
from asf.contracts.models import AgentMetadata, AgentRequest, AgentResult, ValidationResult
from asf.tools.local import LocalWorkspace
from asf.tools.provenance import resolve_workspace_provenance, stamp_code_provenance_meta

logger = logging.getLogger(__name__)


def _test_report_verdict(result: AgentResult) -> str | None:
    report = next((a for a in result.artifacts if a.type == "TEST_REPORT"), None)
    if report is None or not isinstance(report.content, dict):
        return None
    structured = report.content.get("report")
    if not isinstance(structured, dict):
        return None
    verdict = structured.get("verdict")
    return verdict if isinstance(verdict, str) else None


def _green_state_message(request: AgentRequest) -> str:
    code = next((a for a in request.artifacts if a.type == "CODE"), None)
    item = code.metadata.get("taskItemId") if code is not None else None
    item = item or request.input.get("taskItemId") or "?"
    code_id = code.id if code is not None else "?"
    code_version = code.version if code is not None else "?"
    return f"asf: task item {item} — code {code_id} v{code_version} (tests passed)"


class WorkspaceBindingAgent:
    """Agent wrapper that binds the local workspace to the run's project and run."""

    def __init__(
        self,
        inner: Any,
        workspace: LocalWorkspace,
        *,
        role: str = "code",
    ) -> None:
        self._inner = inner
        self._workspace = workspace
        self._role = role

    def get_metadata(self) -> AgentMetadata:
        return self._inner.get_metadata()

    def validate(self, request: AgentRequest) -> ValidationResult:
        return self._inner.validate(request)

    def _register_run_branch(self, request: AgentRequest) -> None:
        run_id = request.metadata.get("runId")
        branch_name = request.metadata.get("branchName")
        worktrees = self._workspace.worktrees
        if (
            worktrees is not None
            and isinstance(run_id, str)
            and run_id
            and isinstance(branch_name, str)
            and branch_name
        ):
            worktrees.register_run_branch(run_id, branch_name, allow_existing=True)

    def execute(self, request: AgentRequest) -> AgentResult:
        direct_override = request.context.get("deliveryMode") == DELIVERY_MODE_DIRECT_PUSH
        if not direct_override:
            self._register_run_branch(request)
        run_id = request.metadata.get("runId")
        token = self._workspace.bind(
            request.project_id,
            run_id if isinstance(run_id, str) and run_id else None,
            force_direct=direct_override,
        )
        try:
            if self._workspace.has_local_root(request.project_id):
                with self._workspace.project_lock(request.project_id):
                    provenance = resolve_workspace_provenance(self._workspace, request, self._role)
                    result = self._inner.execute(request)
                    stamp_code_provenance_meta(result, provenance, self._role)
                    self._commit_after_passing_tests(request, result)
                    return result
            return self._inner.execute(request)
        finally:
            self._workspace.reset_binding(token)

    def _commit_after_passing_tests(self, request: AgentRequest, result: AgentResult) -> None:
        if self._role != "test" or _test_report_verdict(result) != "PASS":
            return
        message = _green_state_message(request)
        try:
            self._workspace.record_green_state(message)
        except Exception:
            # Losing the green-state record must not fail a passing test step,
            # but must be logged loudly since fix-loop baseline depends on it.
            logger.exception(
                "Could not record the green state of project %s after "
                "passing tests; the passing state is uncommitted",
                request.project_id,
            )
