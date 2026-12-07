from __future__ import annotations

import fnmatch
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from asf.agents._shared.map_emit import emit_static_gate
from asf.agents._shared.security import redact_text
from asf.common.constants.errors import ERR_STATIC_GATE_CONFIG_TAMPER
from asf.configuration.project import static_gate_of
from asf.contracts.models import AgentResult, Artifact
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_diagnostics import (
    escalate_no_progress,
    handle_repeated_fix_changeset,
    is_unchanged_static_failure,
)
from asf.orchestrator.static_gate import (
    StaticCheckOutcome,
    StaticCheckSpec,
    StaticGateConfig,
    StaticGateStats,
    StaticViolation,
    build_safe_check_argv,
    build_static_review_artifact,
    find_protected_config_changes,
)
from asf.orchestrator.static_gate_parser import (
    base_ref_cache_key,
    classify_and_parse_output,
    filter_pre_existing_violations,
)
from asf.state_machine.machine import apply
from asf.state_machine.triggers import Trigger
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandResult, CommandSpec, SandboxPort
from asf.workflow.definition import WorkflowStepDef

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _GateRunContext:
    engine: Any
    config: StaticGateConfig
    changeset: ChangeSet
    base_ref: str


def prepare_code_publication(
    engine: Any,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> bool:
    """Validate linked code-loop artifacts and clear stale review/static-gate state."""
    if engine._code_loop is not None and step.agent_type in ("implement", "fix"):
        if not engine._linked_output(run, step, result):
            return False
        if handle_repeated_fix_changeset(engine, run, step.agent_type, result):
            return False
        run.artifacts.pop("CODE_REVIEW", None)
        run.artifacts.pop("TEST_REPORT", None)
        run.context.pop("_staticGatePassed", None)
    return True


def _serialize_stats(
    mode: str,
    stats: StaticGateStats,
    *,
    skip_reason: str = "",
    per_check: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "mode": mode,
        "checked": stats.checked,
        "passed": stats.passed,
        "blockedReview": stats.blocked_review,
        "observed": stats.observed,
        "observedViolations": stats.observed_violations,
        "infraFailures": stats.infra_failures,
        "skipped": stats.skipped,
        "skipReason": skip_reason,
        "reviewCallsSaved": stats.review_calls_saved,
        "staticGateFixRounds": stats.static_gate_fix_rounds,
        "perCheck": list(per_check),
    }


def _syntax_diagnostic_paths(code_artifact: Artifact) -> set[str]:
    meta = code_artifact.metadata.get("syntaxGate")
    if not isinstance(meta, Mapping):
        return set()
    diags = meta.get("diagnostics")
    if not isinstance(diags, list):
        return set()
    return {
        str(d["path"]).replace("\\", "/")
        for d in diags
        if isinstance(d, Mapping) and isinstance(d.get("path"), str)
    }


def _filter_candidate_files(
    changeset: ChangeSet,
    exclude_paths: tuple[str, ...],
    syntax_excluded: set[str],
) -> tuple[str, ...]:
    kept: list[str] = []
    for change in changeset.changes:
        if change.operation == "delete":
            continue
        norm = change.path.replace("\\", "/")
        if norm in syntax_excluded:
            continue
        if any(fnmatch.fnmatchcase(norm, pat) for pat in exclude_paths):
            continue
        kept.append(change.path)
    return tuple(kept)


def _extract_project_config(run: WorkflowExecution) -> StaticGateConfig | None:
    project = run.context.get("project")
    if not isinstance(project, Mapping):
        return None
    raw_cfg = project.get("configuration")
    if not isinstance(raw_cfg, Mapping):
        return None
    config = static_gate_of(raw_cfg)
    if not config.checks or config.mode == "off":
        return None
    return config


def _run_single_check(
    ctx: _GateRunContext,
    spec: StaticCheckSpec,
    files: Sequence[str],
    changeset: ChangeSet,
) -> StaticCheckOutcome:
    argv = (
        build_safe_check_argv(spec.command, files, workspace_root=Path("."))
        if spec.file_scoped
        else spec.command.argv
    )
    cmd = CommandSpec(
        argv=argv,
        timeout_seconds=spec.command.timeout_seconds,
        output_limit_bytes=spec.command.output_limit_bytes,
        stage="gate",
    )
    sandbox: SandboxPort = ctx.engine._static_sandbox
    sb_res = sandbox.run((cmd,), changeset, ctx.base_ref, fail_fast=False)
    cmd_res = (
        sb_res.commands[0]
        if sb_res.commands
        else CommandResult(exit_code=-1, stdout="", stderr="empty sandbox result", duration_ms=0)
    )
    return classify_and_parse_output(spec, cmd_res)


def _base_violations_for_file(
    ctx: _GateRunContext,
    spec: StaticCheckSpec,
    path: str,
    post_content: str,
) -> tuple[StaticViolation, ...]:
    cache_key = base_ref_cache_key(ctx.base_ref, post_content, spec.name)
    cache: dict[str, tuple[StaticViolation, ...]] = ctx.engine._base_ref_cache
    if cache_key in cache:
        return cache[cache_key]
    outcome = _run_single_check(ctx, spec, (path,), ChangeSet.model_construct(changes=[]))
    cache[cache_key] = outcome.violations
    return outcome.violations


def _file_contents(changeset: ChangeSet, *, modify_only: bool = False) -> dict[str, str]:
    return {
        c.path.replace("\\", "/"): c.content or ""
        for c in changeset.changes
        if c.operation == "modify" or (not modify_only and c.operation != "delete")
    }


def _filter_outcome_pre_existing(
    ctx: _GateRunContext,
    spec: StaticCheckSpec,
    outcome: StaticCheckOutcome,
) -> StaticCheckOutcome:
    if outcome.status != "violations" or not outcome.violations:
        return outcome
    modified = _file_contents(ctx.changeset, modify_only=True)
    base_collected: list[StaticViolation] = []
    for path, content in modified.items():
        if any(v.path == path for v in outcome.violations):
            base_collected.extend(_base_violations_for_file(ctx, spec, path, content))
    if not base_collected:
        return outcome
    filtered = filter_pre_existing_violations(
        post_violations=outcome.violations,
        base_violations=base_collected,
        post_files=modified,
        base_files=modified,
    )
    new_status: Literal["passed", "violations"] = "violations" if filtered else "passed"
    return StaticCheckOutcome(
        name=outcome.name,
        status=new_status,
        duration_ms=outcome.duration_ms,
        exit_code=outcome.exit_code,
        violations=filtered,
        tail=outcome.tail,
    )


def _execute_all_checks(
    ctx: _GateRunContext,
    candidate_files: Sequence[str],
) -> tuple[StaticCheckOutcome, ...]:
    outcomes: list[StaticCheckOutcome] = []
    deadline = time.monotonic() + ctx.config.total_timeout_seconds
    for spec in ctx.config.checks:
        if time.monotonic() >= deadline:
            outcomes.append(
                StaticCheckOutcome(spec.name, "timeout", 0.0, None, (), "total timeout")
            )
            continue
        files = candidate_files if spec.file_scoped else ()
        raw = _run_single_check(ctx, spec, files, ctx.changeset)
        outcomes.append(_filter_outcome_pre_existing(ctx, spec, raw))
    return tuple(outcomes)


def _link_metadata(run: WorkflowExecution, code_art: Artifact, base_ref: str) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "taskItemId": run.task_order[run.item_index] if run.task_order else run.task_id,
        "baseRef": base_ref,
        "codeArtifactId": code_art.id,
        "codeVersion": code_art.version,
        "source": "static-gate",
    }
    for kind in ("SPEC", "PLAN", "TASK"):
        upstream = run.artifacts.get(kind)
        if upstream is not None:
            meta[kind.lower() + "ArtifactId"] = upstream.id
            meta[kind.lower() + "Version"] = upstream.version
    return meta


def _fail_on_tamper(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
    tampered: tuple[str, ...],
) -> None:
    violations = tuple(
        StaticViolation(
            "static-gate",
            path,
            None,
            None,
            "static-gate-config",
            f"Protected static-gate configuration modified: {path}",
            source="static-gate-config",
        )
        for path in tampered
    )
    meta = {**_link_metadata(run, code_art, ctx.base_ref), "source": "static-gate-config"}
    art = build_static_review_artifact(
        violations=violations,
        post_files=_file_contents(ctx.changeset),
        link_metadata=meta,
        artifact_id=ctx.engine._new_id(),
    )
    run.artifact_history[art.id] = art.model_copy(deep=True)
    msg = f"Protected static-gate configuration modified: {', '.join(tampered)}"
    ctx.engine._fail(run, ERR_STATIC_GATE_CONFIG_TAMPER, msg, "VALIDATION")


def _check_preconditions(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
) -> Literal["proceed", "skip", "halt"]:
    tampered = find_protected_config_changes(ctx.changeset, ctx.config)
    if tampered:
        _logger.warning("Static gate detected protected config change on run %s", run.id)
        if ctx.config.mode == "enforce":
            _fail_on_tamper(ctx, run, code_art, tampered)
            return "halt"
        stats = StaticGateStats(checked=1, observed=1, observed_violations=1)
        run.context["staticGate"] = _serialize_stats(ctx.config.mode, stats)
        return "skip"
    if ctx.engine._static_sandbox is None:
        _logger.warning("%s", redact_text(f"Static gate skipped on {run.id}: no_sandbox"))
        stats = StaticGateStats(checked=1, skipped=1)
        run.context["staticGate"] = _serialize_stats(
            ctx.config.mode, stats, skip_reason="no_sandbox"
        )
        return "skip"
    return "proceed"


def _build_gate_context(
    engine: Any,
    run: WorkflowExecution,
    code_art: Artifact,
) -> _GateRunContext | None:
    config = _extract_project_config(run)
    if config is None:
        return None
    raw_cs = code_art.content.get("changeset") if isinstance(code_art.content, Mapping) else {}
    changeset = ChangeSet.model_validate(raw_cs)
    base_ref = str(code_art.metadata.get("baseRef") or run.context.get("baseRef") or "HEAD")
    return _GateRunContext(engine=engine, config=config, changeset=changeset, base_ref=base_ref)


def _deserialize_violations(raw: Any) -> tuple[StaticViolation, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        StaticViolation(
            check_name=str(v.get("check_name", "")),
            path=v.get("path"),
            line=v.get("line"),
            column=v.get("column"),
            code=str(v.get("code", "")),
            message=str(v.get("message", "")),
        )
        for v in raw
        if isinstance(v, Mapping)
    )


def _serialize_violations(violations: Sequence[StaticViolation]) -> list[dict[str, Any]]:
    return [
        {
            "check_name": v.check_name,
            "path": v.path,
            "line": v.line,
            "column": v.column,
            "code": v.code,
            "message": v.message,
        }
        for v in violations
    ]


def _per_check_rows(outcomes: Sequence[StaticCheckOutcome]) -> list[dict[str, Any]]:
    return [{"name": o.name, "status": o.status, "durationMs": o.duration_ms} for o in outcomes]


def _publish_static_review(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
    violations: Sequence[StaticViolation],
) -> None:
    run.context["_lastStaticViolations"] = _serialize_violations(violations)
    art = build_static_review_artifact(
        violations=violations,
        post_files=_file_contents(ctx.changeset),
        link_metadata=_link_metadata(run, code_art, ctx.base_ref),
        artifact_id=ctx.engine._new_id(),
    )
    run.artifacts["CODE_REVIEW"] = art
    run.artifact_history[art.id] = art.model_copy(deep=True)


def _record_blocked_stats(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    outcomes: Sequence[StaticCheckOutcome],
    fix_rounds: int,
) -> None:
    stats = StaticGateStats(
        checked=1,
        blocked_review=1,
        review_calls_saved=1,
        static_gate_fix_rounds=fix_rounds,
    )
    run.context["staticGate"] = _serialize_stats(
        ctx.config.mode, stats, per_check=_per_check_rows(outcomes)
    )


def _route_enforce_violations(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
    outcomes: Sequence[StaticCheckOutcome],
) -> None:
    violations = tuple(v for o in outcomes if o.status == "violations" for v in o.violations)
    prev_raw = run.context.get("_lastStaticViolations")
    prev_rounds = int(run.context.get("staticGate", {}).get("staticGateFixRounds", 0))
    run.state = apply(ctx.engine._graph, run.state, Trigger.COMPLETE)
    if is_unchanged_static_failure(_deserialize_violations(prev_raw), violations):
        _record_blocked_stats(ctx, run, outcomes, prev_rounds)
        run.state = apply(ctx.engine._graph, run.state, Trigger.REQUEST_CHANGES)
        escalate_no_progress(
            ctx.engine,
            run,
            "Static gate repeated identical violations — escalating (FIX_NO_PROGRESS)",
        )
        return
    _publish_static_review(ctx, run, code_art, violations)
    _record_blocked_stats(ctx, run, outcomes, prev_rounds + 1)
    ctx.engine._request_fix(run)


def _handle_outcomes(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
    outcomes: Sequence[StaticCheckOutcome],
) -> bool:
    per_check = _per_check_rows(outcomes)
    any_violations = any(o.status == "violations" for o in outcomes)
    if ctx.config.mode == "observe":
        stats = StaticGateStats(
            checked=1, observed=1, observed_violations=1 if any_violations else 0
        )
        run.context["staticGate"] = _serialize_stats(ctx.config.mode, stats, per_check=per_check)
        return True
    if any_violations:
        _route_enforce_violations(ctx, run, code_art, outcomes)
        return False
    if any(o.status in ("infra_failure", "timeout") for o in outcomes):
        stats = StaticGateStats(checked=1, infra_failures=1)
        run.context["staticGate"] = _serialize_stats(ctx.config.mode, stats, per_check=per_check)
        return True
    stats = StaticGateStats(checked=1, passed=1)
    run.context["staticGate"] = _serialize_stats(ctx.config.mode, stats, per_check=per_check)
    run.context["_staticGatePassed"] = {
        "codeArtifactId": code_art.id,
        "codeVersion": code_art.version,
        "checks": [o.name for o in outcomes],
    }
    return True


def _finalize_telemetry(
    engine: Any,
    run: WorkflowExecution,
    mode: str,
    finalized: bool,
) -> None:
    if not finalized or not isinstance(run.context.get("staticGate"), dict):
        fallback = StaticGateStats(checked=1, infra_failures=1)
        run.context["staticGate"] = _serialize_stats(mode, fallback)
    payload = run.context["staticGate"]
    _logger.info("Static gate finished (%s)", mode, extra={"static_gate": payload})
    emit_static_gate({**payload, "ts": engine._clock()}, run_id=run.id, task_id=run.task_id)


def _run_gate_body(
    ctx: _GateRunContext,
    run: WorkflowExecution,
    code_art: Artifact,
) -> bool:
    status = _check_preconditions(ctx, run, code_art)
    if status != "proceed":
        return status == "skip"
    candidates = _filter_candidate_files(
        ctx.changeset, ctx.config.exclude_paths, _syntax_diagnostic_paths(code_art)
    )
    if not candidates and all(chk.file_scoped for chk in ctx.config.checks):
        stats = StaticGateStats(checked=1, skipped=1)
        run.context["staticGate"] = _serialize_stats(
            ctx.config.mode, stats, skip_reason="all_files_excluded"
        )
        return True
    outcomes = _execute_all_checks(ctx, candidates)
    return _handle_outcomes(ctx, run, code_art, outcomes)


def run_pre_review_static_gate(
    engine: Any,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> bool:
    """Run configured pre-review static checks and enforce try/finally telemetry."""
    if engine._code_loop is None or step.agent_type not in ("implement", "fix"):
        return True
    code_art = result.artifacts[0]
    ctx = _build_gate_context(engine, run, code_art)
    if ctx is None:
        return True
    finalized = False
    try:
        outcome = _run_gate_body(ctx, run, code_art)
        finalized = True
        return outcome
    finally:
        _finalize_telemetry(engine, run, ctx.config.mode, finalized)
