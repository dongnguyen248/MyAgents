from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any, Literal

from asf.approval.errors import ApprovalError
from asf.approval.models import ApprovalDecision, ApprovalPolicy, ApprovalRequest, ApprovalSpec
from asf.approval.service import ApprovalService
from asf.contracts.models import ActivityEvent, AgentRequest, AgentResult, PlatformError
from asf.orchestrator.ai_review import ai_stage, dispatch_claimed
from asf.orchestrator.ai_review_apply import apply_review_result
from asf.orchestrator.blocked import fail_or_block_budget
from asf.orchestrator.budget import RunBudget, budget_exceeded_message, run_budget_metadata
from asf.orchestrator.ci_escalation import (
    DEFAULT_TRANSPORT_RETRY_POLICY,
    apply_non_success,
    compute_retry_delay_seconds,
)
from asf.orchestrator.ci_push_state import (
    IntegrationContext,
    ci_push_metadata,
    maybe_run_post_test_integration,
    record_pushed_commit,
    send_terminal_teams_report,
)
from asf.orchestrator.code_loop import (
    ESCALATED_STAGE,
    FIX_STAGE,
    FIX_STEP,
    REWORK_STAGE,
    CodeLoopPolicy,
    code_steps,
    ordered_task_ids,
)
from asf.orchestrator.execution import Observation, WorkflowExecution, request_feedback
from asf.orchestrator.fast_track import append_preseeded_types
from asf.orchestrator.fix_attempt_history import prepare_fix_step_inputs
from asf.orchestrator.ports import (
    ConcurrentModificationError,
    EventPublisher,
    ExecutionStore,
    MetricsRecorder,
)
from asf.orchestrator.quality_routing import apply_quality_result
from asf.orchestrator.registry import AgentRegistry
from asf.orchestrator.run_report import finalize_terminal_run
from asf.orchestrator.static_gate_runner import (
    prepare_code_publication,
    run_pre_review_static_gate,
)
from asf.orchestrator.workflow_catalog import CompiledWorkflow, WorkflowCatalog
from asf.state_machine.graph import StageGraph
from asf.state_machine.machine import InvalidTransition, RunState, allowed_triggers, apply
from asf.state_machine.status import kind_of, run_status, task_status
from asf.state_machine.triggers import StageKind, Trigger
from asf.tools.local_process import (
    ACTIVE_TEST_HOOKS,
    ProgressContext,
    clear_cancel_signal,
    get_cancel_signal,
)
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_LOOP_STAGES = {FIX_STAGE, REWORK_STAGE, ESCALATED_STAGE}
type _IntegrationState = tuple[
    Callable[[WorkflowExecution], IntegrationContext | None] | None,
    Callable[[WorkflowExecution], bool | None] | None,
    Any,
    dict[str, Any],
]


def _comparable_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Settings as compared at load time.

    The code loop's ``max_fixes`` is masked out: it is an operator
    budget, not a structural policy — raising it in the platform
    config and restarting must not orphan every stored run (the
    supported way out of an escalation is exactly that: raise the
    budget, restart, resume). Every other field, including the
    loop's structural options, still compares strictly.
    """
    comparable = dict(settings)
    code_loop = comparable.get("codeLoop")
    if isinstance(code_loop, dict):
        # Mask runtime retry/triage tuning fields so old stored runs do not
        # fail load-time policy comparison when new defaults are introduced.
        comparable["codeLoop"] = {
            "max_fixes": 0,
            "all_task_items": code_loop.get("all_task_items", True),
            "fix_retry_policy": code_loop.get("fix_retry_policy"),
        }
    return comparable


_TERMINAL_KINDS = (
    StageKind.COMPLETED,
    StageKind.COMPLETED_WITH_WARNINGS,
    StageKind.FAILED,
    StageKind.CANCELLED,
    StageKind.BLOCKED,
)


class Orchestrator:
    """Synchronous, single-process dispatcher. Each tick executes at most one agent."""

    def __init__(
        self,
        definition: WorkflowDefinition,
        registry: AgentRegistry,
        *,
        clock: Callable[[], datetime],
        new_id: Callable[[], str],
        approvals: ApprovalService | None = None,
        approval_policy: ApprovalPolicy | None = None,
        store: ExecutionStore | None = None,
        code_loop: CodeLoopPolicy | None = None,
        budget: RunBudget | None = None,
        actions: Mapping[str, Callable[[AgentRequest], AgentResult]] | None = None,
        events: EventPublisher | None = None,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        from asf.orchestrator.run_lifecycle import validate_orchestrator_init

        approvals = validate_orchestrator_init(
            definition, approvals, approval_policy, (store, new_id)
        )
        self._code_loop = code_loop.model_copy(deep=True) if code_loop else None
        self._budget = budget.model_copy(deep=True) if budget else None
        self._catalog = WorkflowCatalog(definition, code_loop=self._code_loop)
        self._active_workflow: contextvars.ContextVar[CompiledWorkflow | None] = (
            contextvars.ContextVar("asf_active_workflow", default=None)
        )
        self._registry = registry
        self._clock = clock
        self._new_id = new_id
        self._approvals = approvals
        self._approval_policy = approval_policy.model_copy(deep=True) if approval_policy else None
        self._runs: dict[str, WorkflowExecution] = {}
        self._active: set[str] = set()
        self._store = store
        self._actions = dict(actions or {})
        self._telemetry: tuple[EventPublisher | None, MetricsRecorder | None] = (events, metrics)
        self._integration: _IntegrationState = (None, None, None, {})

    @property
    def _events(self) -> EventPublisher | None:
        return self._telemetry[0]

    @_events.setter
    def _events(self, value: EventPublisher | None) -> None:
        self._telemetry = (value, self._telemetry[1])

    @property
    def _metrics(self) -> MetricsRecorder | None:
        return self._telemetry[1]

    @_metrics.setter
    def _metrics(self, value: MetricsRecorder | None) -> None:
        self._telemetry = (self._telemetry[0], value)

    @property
    def _integration_resolver(
        self,
    ) -> Callable[[WorkflowExecution], IntegrationContext | None] | None:
        return self._integration[0]

    @property
    def _teams_reporter(self) -> Callable[[WorkflowExecution], bool | None] | None:
        return self._integration[1]

    @property
    def _static_sandbox(self) -> Any:
        return self._integration[2]

    @property
    def _base_ref_cache(self) -> dict[str, Any]:
        return self._integration[3]

    def configure_integration(
        self,
        *,
        resolver: Callable[[WorkflowExecution], IntegrationContext | None] | None = None,
        teams_reporter: Callable[[WorkflowExecution], bool | None] | None = None,
    ) -> None:
        """Configure post-test Git/CI integration and terminal Teams reporting."""
        self._integration = (resolver, teams_reporter, self._integration[2], self._integration[3])

    def configure_static_gate(self, sandbox: Any) -> None:
        """Configure the SandboxPort used by the pre-review static gate."""
        self._integration = (
            self._integration[0],
            self._integration[1],
            sandbox,
            self._integration[3],
        )

    def _settings(self) -> dict[str, Any]:
        # (see _comparable_settings for the load-time comparison)
        return {
            "approvalPolicy": (
                self._approval_policy.to_contract() if self._approval_policy else None
            ),
            "codeLoop": self._code_loop.model_dump() if self._code_loop else None,
        }

    def _load_raw(self, run_id: str, *, for_update: bool = False) -> WorkflowExecution:
        return (
            self._store.get_execution(run_id, for_update=for_update)
            if self._store
            else self._runs[run_id]
        )

    @property
    def _definition(self) -> WorkflowDefinition:
        active = self._active_workflow.get()
        return active.definition if active is not None else self._catalog.default.definition

    @property
    def _graph(self) -> StageGraph:
        active = self._active_workflow.get()
        return active.graph if active is not None else self._catalog.default.graph

    @contextmanager
    def _bind_workflow(self, compiled: CompiledWorkflow) -> Iterator[None]:
        token = self._active_workflow.set(compiled)
        try:
            yield
        finally:
            self._active_workflow.reset(token)

    def _load(self, run_id: str, *, for_update: bool = False) -> WorkflowExecution:
        run = self._load_raw(run_id, for_update=for_update)
        if self._catalog.match_contract(run.definition) is None or (
            _comparable_settings(run.settings) != _comparable_settings(self._settings())
        ):
            raise ValueError("Stored workflow definition or execution policy differs")
        self._runs[run_id] = run
        return run

    @contextmanager
    def _edit(self, run_id: str, *, lock: bool = False) -> Iterator[WorkflowExecution]:
        from asf.orchestrator.run_lifecycle import finalize_edited_run

        with self._store.transaction() if self._store else nullcontext():
            run = self._load(run_id, for_update=lock)
            before = run.snapshot()
            token = self._active_workflow.set(self._catalog.for_run_definition(run.definition))
            try:
                yield run
                finalize_edited_run(self, run, before)
            except BaseException:
                self._runs[run_id] = before
                raise
            finally:
                self._active_workflow.reset(token)

    def _event(
        self,
        run: WorkflowExecution,
        event_type: str,
        message: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        event = ActivityEvent(
            id=self._new_id(),
            timestamp=self._now(),
            project_id=run.project_id,
            task_id=run.task_id,
            workflow_id=self._definition.id,
            event_type=event_type,
            message=message,
            metadata={"runId": run.id, "stage": run.state.stage, **(metadata or {})},
        )
        run.observations.append(Observation(id=event.id, event=event))

    def _now(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Clock must return a timezone-aware datetime")
        return now

    def start(
        self,
        *,
        task_id: str,
        project_id: str,
        inputs: Mapping[str, dict[str, Any]] | None = None,
        context: Mapping[str, Any] | None = None,
    ) -> WorkflowExecution:
        from asf.orchestrator.run_lifecycle import StartExecutionRequest, start_execution

        return start_execution(
            self,
            StartExecutionRequest(
                task_id=task_id, project_id=project_id, inputs=inputs, context=context
            ),
        )

    def get(self, run_id: str, *, copy: bool = True) -> WorkflowExecution:
        """The run, as an independent copy by default.

        ``copy=False`` returns the live stored object for internal
        read-only paths (view building, observation scans): callers
        must not mutate it. Public callers keep the safe default.
        """
        run = self._load(run_id)
        return run.snapshot() if copy else run

    def workflow_run(self, run_id: str) -> dict[str, Any]:
        run = self.get(run_id, copy=False)
        compiled = self._catalog.for_run_definition(run.definition)
        with self._bind_workflow(compiled):
            status = run_status(self._graph, run.state.stage)
            if run.retry_at is not None:
                status = "WAITING"
            return run.workflow_run(status, self._definition.id, self._definition.version)

    def task(self, run_id: str) -> dict[str, Any]:
        run = self.get(run_id, copy=False)
        compiled = self._catalog.for_run_definition(run.definition)
        with self._bind_workflow(compiled):
            return {
                "id": run.task_id,
                "projectId": run.project_id,
                "workflowId": self._definition.id,
                "title": run.task_id,
                "description": "",
                "priority": "NORMAL",
                "assignedAgent": None,
                "status": "WAITING" if run.retry_at else task_status(self._graph, run.state.stage),
                "stage": run.state.stage,
                "artifacts": [artifact.to_contract() for artifact in run.artifact_history.values()],
                "createdAt": run.started_at.isoformat(),
                "updatedAt": run.updated_at.isoformat(),
                "metadata": {"runId": run.id},
            }

    def _step(self, run: WorkflowExecution) -> WorkflowStepDef:
        if run.state.stage in (FIX_STAGE, ESCALATED_STAGE):
            return WorkflowStepDef(
                id=FIX_STEP,
                name="Fix code",
                type="AGENT",
                stage=FIX_STAGE,
                agent_type="fix",
                requires_approval=False,
                consumes=["SPEC", "PLAN", "TASK", "CODE"],
                produces=["CODE"],
                retry_policy=self._code_loop.fix_retry_policy if self._code_loop else None,
            )
        step_id = next(
            stage.step_id for stage in self._graph.stages if stage.name == run.state.stage
        )
        return next(step for step in self._definition.steps if step.id == step_id)

    def _announce_step_start(self, run: WorkflowExecution) -> None:
        step = self._step(run)
        attempt = run.attempts.get(step.id, 0) + 1
        message = f"{step.name} started"
        if step.agent_type == "implement" and run.task_order:
            message += f" · item {run.task_order[run.item_index]}"
        if attempt > 1:
            message += f" (attempt {attempt})"
        self._event(
            run,
            "STEP_STARTED",
            message,
            metadata={
                "stepId": step.id,
                "agentType": step.agent_type,
                "attempt": attempt,
            },
        )

    def _fail(
        self,
        run: WorkflowExecution,
        code: str,
        message: str,
        category: Literal["VALIDATION", "AGENT", "WORKFLOW", "APPROVAL", "INTEGRATION"],
    ) -> None:
        run.errors.append(
            PlatformError(
                code=code,
                message=message,
                category=category,
                retryable=False,
                timestamp=self._now(),
            )
        )
        run.state = apply(self._graph, run.state, Trigger.FAIL)
        self._event(run, "WORKFLOW_FAILED", message)

    def tick(self, run_id: str) -> WorkflowExecution:
        if run_id in self._active:
            raise ValueError("A run cannot be dispatched recursively")
        # Phase 1 — claim, in one short transaction: validate the run,
        # stamp the in_flight token and persist the step-start event.
        # The store's write lock is released when this block exits.
        token: str | None = None
        with self._edit(run_id, lock=True) as run:
            if run.paused:
                return self.get(run_id)
            if run.in_flight is not None:
                raise ValueError("Interrupted dispatch requires explicit recover() before retry")
            kind = kind_of(self._graph, run.state.stage)
            if kind in _TERMINAL_KINDS:
                raise InvalidTransition(run.state.stage, Trigger.COMPLETE.value)
            if kind == StageKind.REVIEW:
                self._sync_approval(run)
                token = ai_stage(self).claim(run)
            elif kind != StageKind.ESCALATED and (
                run.retry_at is None or self._now() >= run.retry_at
            ):
                run.retry_at = None
                run.in_flight = self._new_id()
                token = run.in_flight
                # Record the step start before dispatching: the
                # claim is saved when the block exits, so the run's
                # log shows what the agent is doing while a long
                # step (e.g. a minutes-long model call) is still in
                # flight, not only after it finishes.
                self._announce_step_start(run)
        if token is None:
            return self.get(run_id)
        # Phase 2 — execute with NO store transaction held. The agent
        # call (a model request; potentially minutes) works on the
        # claimed snapshot while other runs and writers keep using the
        # store. Correctness no longer relies on this process's
        # _active guard: the in_flight token and the row version do.
        claimed = run.snapshot()
        pre_dispatch = claimed.snapshot()
        review_result: AgentResult | None = None
        exceeded = (
            budget_exceeded_message(claimed, self._budget) if self._budget is not None else None
        )
        if exceeded is not None:
            # The budget is checked BEFORE dispatch: an over-budget
            # run stops here and the model is never called again.
            fail_or_block_budget(self, claimed, exceeded)
        else:
            self._active.add(run_id)
            try:
                with self._bind_workflow(self._catalog.for_run_definition(claimed.definition)):
                    review_result = dispatch_claimed(self, claimed)
            finally:
                self._active.remove(run_id)
        # Phase 3 — commit, in one short transaction: the claim token
        # must still own the run. If it does not (a recover(), or a
        # version-guarded save elsewhere), this dispatch's outcome is
        # stale: drop it and fail loudly instead of overwriting.
        with (
            self._store.transaction() if self._store else nullcontext(),
            self._bind_workflow(self._catalog.for_run_definition(claimed.definition)),
        ):
            stored = self._load(run_id)
            _verify_and_sync_claim(stored, claimed, token)
            apply_review_result(self, claimed, review_result)
            if claimed._pending_approval is not None:
                # The deferred approval request, created here so it
                # commits (or rolls back) together with the checkpoint
                # that references it.
                spec = claimed._pending_approval
                claimed._pending_approval = None
                service, policy = self._approval_dependencies()
                failure: (
                    tuple[
                        str,
                        str,
                        Literal["VALIDATION", "INTEGRATION"],
                    ]
                    | None
                ) = None
                try:
                    approval = service.request(
                        spec, ai_stage(self).policy_for(claimed, spec, policy), self._now()
                    )
                except ApprovalError:
                    failure = (
                        "VALIDATION_FAILED",
                        "Approval request could not be created",
                        "VALIDATION",
                    )
                except Exception:
                    failure = (
                        "INTEGRATION_UNAVAILABLE",
                        "Approval repository could not create the request",
                        "INTEGRATION",
                    )
                if failure is None:
                    claimed.approval_id = approval.id
                else:
                    # The step's application is rejected as a whole,
                    # exactly as when the request was made during the
                    # dispatch: nothing the step produced is published.
                    claimed.artifacts = pre_dispatch.artifacts
                    claimed.artifact_history = pre_dispatch.artifact_history
                    claimed.state = pre_dispatch.state
                    claimed.feedback = pre_dispatch.feedback
                    claimed.retry_attempts = pre_dispatch.retry_attempts
                    self._fail(claimed, *failure)
            if claimed.state.stage != stored.state.stage:
                evt = (
                    "WORKFLOW_COMPLETED"
                    if claimed.state.stage == "COMPLETED"
                    else "WORKFLOW_STAGE_CHANGED"
                )
                self._event(claimed, evt, "Workflow stage changed")
            finalize_terminal_run(self._graph, self._definition, claimed, self._now())
            claimed.in_flight = None
            claimed.touch(self._now())
            if self._store:
                self._store.save_execution(claimed)
            self._runs[run_id] = claimed
        return self.get(run_id)

    def _dispatch(self, run: WorkflowExecution) -> None:
        """Prepare, execute and apply one step.

        Preparation and application mutate only the (claimed) run copy
        they are handed; the execute call between them is the one part
        allowed to take real time, and tick() runs it outside any
        store transaction.
        """
        prepared = self._prepare_dispatch(run)
        if prepared is None:
            return
        step, agent_id, execute, request = prepared
        try:
            result = _execute_step_with_hooks(self, run.id, step, (execute, request))
        except Exception:
            self._fail(
                run,
                "AGENT_EXECUTION_FAILED",
                "Agent raised outside its result contract",
                "AGENT",
            )
            if run.teams_report_status is None:
                send_terminal_teams_report(self, run, self._teams_reporter)
            return
        self._apply_result(run, step, agent_id, request, result)
        if run.teams_report_status is None:
            send_terminal_teams_report(self, run, self._teams_reporter)

    def _prepare_dispatch(
        self,
        run: WorkflowExecution,
    ) -> (
        tuple[
            WorkflowStepDef,
            str,
            Callable[[AgentRequest], AgentResult],
            AgentRequest,
        ]
        | None
    ):
        """Resolve the step's executor and build its AgentRequest.

        Returns None when preparation itself settles the run (the
        failure has already been recorded on it via _fail).
        """
        step = self._step(run)
        if (
            self._code_loop is not None
            and step.agent_type == "implement"
            and not self._select_item(run, step)
        ):
            return None
        if step.action is not None and step.agent_type is None:
            execute = self._actions.get(step.action)
            if execute is None:
                self._fail(
                    run,
                    "INTEGRATION_UNAVAILABLE",
                    "Workflow action has no handler",
                    "INTEGRATION",
                )
                return None
            agent_id = "action:" + step.action
        else:
            if step.type != "AGENT" or step.agent_type is None or step.action is not None:
                self._fail(
                    run,
                    "INTEGRATION_UNAVAILABLE",
                    "Workflow step type is unsupported",
                    "INTEGRATION",
                )
                return None
            try:
                agent = self._registry.for_type(step.agent_type)
            except KeyError:
                self._fail(run, "AGENT_NOT_REGISTERED", "No agent registered for step", "AGENT")
                return None
            metadata = agent.get_metadata()
            if metadata.status != "IDLE":
                self._fail(run, "AGENT_EXECUTION_FAILED", "Agent is not available", "AGENT")
                return None
            agent_id = metadata.id
            execute = agent.execute
        if any(kind not in run.artifacts for kind in step.consumes):
            self._fail(
                run,
                "VALIDATION_FAILED",
                "Required upstream artifact is missing",
                "VALIDATION",
            )
            return None
        types = list(step.consumes)
        if step.id == FIX_STEP:
            from asf.orchestrator.ci_feedback import append_fix_reports

            append_fix_reports(run, types)
        if step.agent_type == "review" and "TEST_REPORT" in run.artifacts:
            # A re-review after a fix can see the latest test report:
            # the review prompt tails it, and the configured
            # skip-when-tests-pass fast path keys off it. The first
            # review (no report exists yet) is unaffected.
            types.append("TEST_REPORT")
        if run.feedback:
            types.extend(kind for kind in step.produces if kind not in types)
        types = append_preseeded_types(step.agent_type, types, run.artifacts)
        artifacts = [run.artifacts[kind] for kind in types if kind in run.artifacts]
        attempt = run.attempts.get(step.id, 0) + 1
        inputs = deepcopy(run.inputs.get(step.id, {}))
        if self._code_loop is not None and step.agent_type in (
            "implement",
            "review",
            "test",
            "fix",
        ):
            base_inputs = run.inputs.get(code_steps(self._definition)["implement"].id, {})
            inputs["ref"] = base_inputs.get("ref")
            inputs["taskItemId"] = run.task_order[run.item_index]
            if "language" in base_inputs:
                inputs.setdefault("language", base_inputs["language"])
        _attach_test_step_inputs(step, run, inputs)
        if step.id == FIX_STEP:
            prepare_fix_step_inputs(run, agent_id, inputs)
        request_metadata = self._step_request_metadata(run, step, attempt)
        effective_timeout = _effective_step_timeout(step, run)
        if effective_timeout is not None:
            # The step's configured timeout becomes a live deadline:
            # BaseAgent turns it into per-call remaining time for the
            # gateway instead of the timeout only being checked after
            # the agent returns.
            request_metadata["stepTimeoutSeconds"] = effective_timeout
        request = AgentRequest(
            request_id=run.in_flight or self._new_id(),
            task_id=run.task_id,
            project_id=run.project_id,
            workflow_id=self._definition.id,
            agent_id=agent_id,
            input=inputs,
            context=deepcopy(run.context),
            artifacts=deepcopy(artifacts),
            feedback=deepcopy(request_feedback(run.feedback, step.produces, artifacts)),
            metadata=request_metadata,
        )
        run.attempts[step.id] = attempt
        return step, agent_id, execute, request

    def _step_request_metadata(
        self, run: WorkflowExecution, step: WorkflowStepDef, attempt: int
    ) -> dict[str, Any]:
        metadata = ci_push_metadata(run, step, attempt)
        budget_meta = run_budget_metadata(self._budget, run.results)
        if budget_meta is not None:
            metadata["runBudget"] = budget_meta
        if step.id == FIX_STEP and self._code_loop is not None:
            tier_at = self._code_loop.escalate_model_tier_from_attempt
            fix_attempt = max(1, int(run.state.revisions.get(FIX_STEP, 1)))
            if tier_at is not None and fix_attempt >= tier_at:
                metadata["modelTier"] = "complex"
        return metadata

    def _apply_result(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        agent_id: str,
        request: AgentRequest,
        result: AgentResult,
    ) -> None:
        """Validate one execution result and apply it to the run."""
        if (
            not isinstance(result, AgentResult)
            or result.request_id != request.request_id
            or result.agent_id != agent_id
        ):
            self._fail(run, "VALIDATION_FAILED", "Agent result identity is invalid", "VALIDATION")
            return
        run.results.append(result.model_copy(deep=True))
        record_pushed_commit(run, step, result, self._now())
        for event in result.events:
            run.observations.append(Observation(id=event.id, event=event.model_copy(deep=True)))
        run.observations.append(
            Observation(
                id=result.request_id + ":metrics",
                result=result.model_copy(deep=True),
            )
        )
        if result.status == "CANCELLED":
            run.state = apply(self._graph, run.state, Trigger.CANCEL)
            return
        if result.status != "SUCCESS" or result.errors:
            apply_non_success(self, run, step, result)
            return
        if step.timeout is not None and result.metrics.duration_seconds > step.timeout:
            self._fail(run, "WORKFLOW_STEP_TIMEOUT", "Step exceeded configured timeout", "WORKFLOW")
            return
        if (
            sorted(artifact.type for artifact in result.artifacts) != sorted(step.produces)
            or any(artifact.created_by != agent_id for artifact in result.artifacts)
            or len({artifact.id for artifact in result.artifacts}) != len(result.artifacts)
            or any(artifact.id in run.artifact_history for artifact in result.artifacts)
        ):
            self._fail(run, "VALIDATION_FAILED", "Agent output artifacts are invalid", "VALIDATION")
            return
        verdict = result.output.get("verdict") if isinstance(result.output, dict) else None
        expected_verdict = {"review": "APPROVE", "test": "PASS"}.get(step.agent_type or "")
        if self._code_loop is not None and step.agent_type in ("review", "test"):
            apply_quality_result(self, run, step, result)
            return
        if (verdict is not None and verdict not in ("PASS", "APPROVE")) or (
            expected_verdict is not None and verdict != expected_verdict
        ):
            self._fail(
                run,
                "VALIDATION_FAILED",
                "Quality verdict is not passing; automatic Fix routing is not implemented",
                "VALIDATION",
            )
            return
        # Per-task approval skips (context key skipApprovals, chosen
        # when the task was created): a skipped gate is not requested
        # at all and the run advances straight through it below.
        skipped = step.requires_approval and ai_stage(self).gate_skipped(run, step)
        if step.requires_approval and not skipped:
            # Defer the actual request to tick's commit phase: this
            # phase runs without a store transaction, so creating the
            # approval here would orphan a PENDING request whenever
            # the commit then failed. The commit creates it inside
            # its own transaction, atomically with the checkpoint.
            run._pending_approval = ApprovalSpec(
                task_id=run.task_id,
                project_id=run.project_id,
                workflow_id=self._definition.id,
                artifact_id=result.artifacts[0].id,
                type=step.produces[0],
                requested_by="orchestrator",
                metadata={"runId": run.id, "stepId": step.id},
            )
        if not prepare_code_publication(self, run, step, result):
            return
        self._publish_artifacts(run, result)
        run.feedback = []
        run.retry_attempts = 0
        next_state = apply(self._graph, run.state, Trigger.COMPLETE)
        if not run_pre_review_static_gate(self, run, step, result):
            return
        if not maybe_run_post_test_integration(self, run, next_state, skipped=skipped):
            return
        run.state = next_state
        if skipped:
            # Advance through the gate exactly as an approval would
            # (REVIEW -> APPROVED -> next step), leaving an audit
            # event instead of an approval record.
            run.state = apply(self._graph, run.state, Trigger.APPROVED)
            run.state = apply(self._graph, run.state, Trigger.ADVANCE)
            self._event(
                run,
                "APPROVAL_SKIPPED",
                f"{step.name} approval skipped (task setting)",
                metadata={"stepId": step.id},
            )
        self._event(run, "WORKFLOW_ADVANCED", "Workflow step completed")

    def _publish_artifacts(self, run: WorkflowExecution, result: AgentResult) -> None:
        for artifact in result.artifacts:
            run.artifacts[artifact.type] = artifact.model_copy(deep=True)
            run.artifact_history[artifact.id] = artifact.model_copy(deep=True)

    def _select_item(self, run: WorkflowExecution, step: WorkflowStepDef) -> bool:
        if run.task_order:
            return True
        try:
            ordered = ordered_task_ids(run.artifacts["TASK"])
            if self._code_loop is not None and not self._code_loop.all_task_items:
                chosen = run.inputs.get(step.id, {}).get("taskItemId")
                if chosen not in ordered:
                    raise ValueError("Selected task item is unknown")
                ordered = [chosen]
            ref = run.inputs.get(step.id, {}).get("ref")
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("A base ref is required for code execution")
        except (KeyError, ValueError, TypeError):
            self._fail(
                run,
                "VALIDATION_FAILED",
                "Invalid TASK dependency graph or code base ref",
                "VALIDATION",
            )
            return False
        run.task_order = ordered
        return True

    def _linked_output(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        result: AgentResult,
    ) -> bool:
        artifact = result.artifacts[0]
        item_id = run.task_order[run.item_index]
        base_inputs = run.inputs.get(code_steps(self._definition)["implement"].id, {})
        expected = {"taskItemId": item_id, "baseRef": base_inputs.get("ref")}
        for kind in ("SPEC", "PLAN", "TASK"):
            upstream = run.artifacts.get(kind)
            if upstream is not None:
                expected[kind.lower() + "ArtifactId"] = upstream.id
                expected[kind.lower() + "Version"] = upstream.version
        code = run.artifacts.get("CODE")
        if step.agent_type in ("review", "test") and code is not None:
            expected.update(codeArtifactId=code.id, codeVersion=code.version)
            wrapper = "review" if step.agent_type == "review" else "report"
            payload = artifact.content.get(wrapper) if isinstance(artifact.content, dict) else None
            output = result.output if isinstance(result.output, dict) else {}
            if not isinstance(payload, dict) or payload.get("verdict") != output.get("verdict"):
                self._fail(run, "VALIDATION_FAILED", "Inconsistent quality artifact", "VALIDATION")
                return False
        if any(artifact.metadata.get(key) != value for key, value in expected.items()):
            self._fail(run, "VALIDATION_FAILED", "Stale code-chain artifact links", "VALIDATION")
            return False
        if (
            step.agent_type == "fix"
            and code is not None
            and (
                not code.version.isdecimal()
                or artifact.version != str(int(code.version) + 1)
                or artifact.metadata.get("revisionOf") != code.id
            )
        ):
            self._fail(
                run,
                "VALIDATION_FAILED",
                "Invalid replacement CODE revision",
                "VALIDATION",
            )
            return False
        return True

    def _request_fix(self, run: WorkflowExecution) -> None:
        from asf.orchestrator.fix_budget import handle_fix_budget_exhausted

        run.state = apply(self._graph, run.state, Trigger.REQUEST_CHANGES)
        run.state = apply(self._graph, run.state, Trigger.REVISE)
        used = run.state.revisions.get(FIX_STEP, 0)
        budget = self._graph.max_revisions.get(FIX_STEP, used)
        if run.state.stage == ESCALATED_STAGE:
            handle_fix_budget_exhausted(self, run, used, budget)
        else:
            self._event(
                run,
                "CODE_FIX_REQUESTED",
                f"Review/Test requested changes — fix {used}/{budget}",
            )

    def _next_item(self, run: WorkflowExecution) -> bool:
        item_id = run.task_order[run.item_index]
        run.item_results[item_id] = {
            kind: run.artifacts[kind].model_copy(deep=True)
            for kind in ("CODE", "CODE_REVIEW", "TEST_REPORT")
            if kind in run.artifacts
        }
        if run.item_index + 1 == len(run.task_order):
            return False
        run.item_index += 1
        for kind in ("CODE", "CODE_REVIEW", "TEST_REPORT"):
            run.artifacts.pop(kind, None)
        revisions = dict(run.state.revisions)
        revisions.pop(FIX_STEP, None)
        run.state = RunState(stage=run.state.stage, revisions=revisions)
        run.state = apply(self._graph, run.state, Trigger.ADVANCE)
        self._event(
            run,
            "TASK_ITEM_ADVANCED",
            "Task item verified; next dependency-ready item selected",
        )
        return True

    def _effective_retry_policy(self, step: WorkflowStepDef) -> Any:
        if step.retry_policy is not None:
            return step.retry_policy
        if self._code_loop is not None and self._code_loop.fix_retry_policy is not None:
            return self._code_loop.fix_retry_policy
        return DEFAULT_TRANSPORT_RETRY_POLICY

    def _retry(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        result: AgentResult,
    ) -> bool:
        policy = self._effective_retry_policy(step)
        run.retry_attempts += 1
        if policy is None or _retry_disallowed(policy, run, result):
            return False
        # Clock-driven scheduling: tick never sleeps or calls the provider before due time.
        delay = compute_retry_delay_seconds(policy, run.retry_attempts, result.errors)
        run.retry_at = self._now() + timedelta(seconds=delay)
        self._event(run, "WORKFLOW_RETRY_SCHEDULED", "Retryable step failure scheduled")
        return True

    def _approval_dependencies(self) -> tuple[ApprovalService, ApprovalPolicy]:
        if self._approvals is None or self._approval_policy is None:
            raise ValueError("Approval dependencies are not configured")
        return self._approvals, self._approval_policy

    def _sync_approval(self, run: WorkflowExecution) -> None:
        service, _ = self._approval_dependencies()
        if run.approval_id is None:
            raise ValueError("Review stage is missing its approval request")
        request = service.get(run.approval_id)
        now = self._now()
        if (
            request.status == "PENDING"
            and request.expires_at is not None
            and request.expires_at <= now
        ):
            service.expire_due(now)
            request = service.get(run.approval_id)
        if request.status == "PENDING":
            return
        if request.status == "APPROVED":
            run.state = apply(self._graph, run.state, Trigger.APPROVED)
            run.state = apply(self._graph, run.state, Trigger.ADVANCE)
            run.approval_id = None
        elif request.status in ("REJECTED", "CHANGES_REQUESTED"):
            run.feedback = service.feedback_for(request.id)
            run.state = apply(self._graph, run.state, Trigger.REJECTED)
            run.state = apply(self._graph, run.state, Trigger.REVISE)
            run.approval_id = None
        elif request.status == "CANCELLED":
            run.state = apply(self._graph, run.state, Trigger.CANCEL)
        else:
            self._fail(run, "APPROVAL_EXPIRED", "Approval request expired", "APPROVAL")

    def pending_approval(self, run_id: str) -> ApprovalRequest:
        """Return the current pending approval without exposing repository internals."""
        run = self.get(run_id)
        if run.approval_id is None:
            raise ApprovalError("NOT_FOUND", "Workflow has no pending approval")
        service, _ = self._approval_dependencies()
        request = service.get(run.approval_id)
        if request.status != "PENDING":
            raise ApprovalError("APPROVAL_ALREADY_DECIDED", "Approval is no longer pending")
        if request.expires_at is not None and request.expires_at <= self._now():
            raise ApprovalError("APPROVAL_EXPIRED", "Approval request has expired")
        return request

    def decide(
        self,
        run_id: str,
        *,
        reviewer: str,
        decision: Literal["APPROVED", "REJECTED", "REQUEST_CHANGES"],
        comment: str = "",
        expected_approval_id: str | None = None,
    ) -> WorkflowExecution:
        if run_id in self._active:
            raise ValueError("A running dispatch cannot be changed recursively")
        expired: ApprovalError | None = None
        with self._edit(run_id) as run:
            if expected_approval_id is not None and run.approval_id != expected_approval_id:
                raise ApprovalError(
                    "APPROVAL_ALREADY_DECIDED",
                    "Card does not refer to the current approval",
                )
            if run.in_flight is not None:
                raise ValueError("Interrupted dispatch requires recovery")
            try:
                self._decide(run, reviewer=reviewer, decision=decision, comment=comment)
            except ApprovalError as error:
                if error.code != "APPROVAL_EXPIRED":
                    raise
                self._sync_approval(run)
                expired = error
        if expired is not None:
            raise expired
        return self.get(run_id)

    def _decide(
        self,
        run: WorkflowExecution,
        *,
        reviewer: str,
        decision: Literal["APPROVED", "REJECTED", "REQUEST_CHANGES"],
        comment: str,
    ) -> None:
        if kind_of(self._graph, run.state.stage) != StageKind.REVIEW or run.approval_id is None:
            raise InvalidTransition(run.state.stage, decision)
        service, _ = self._approval_dependencies()
        service.decide(
            ApprovalDecision(
                approval_id=run.approval_id,
                reviewer=reviewer,
                decision=decision,
                comment=comment,
                created_at=self._now(),
            )
        )
        self._sync_approval(run)
        self._event(run, "APPROVAL_DECIDED", "Approval decision processed")

    def cancel(self, run_id: str) -> WorkflowExecution:
        if run_id in self._active:
            raise ValueError("A running dispatch cannot be changed recursively")
        with self._edit(run_id) as run:
            if run.in_flight is not None:
                raise ValueError("Interrupted dispatch requires recovery")
            self._cancel(run)
        return self.get(run_id)

    def _cancel(self, run: WorkflowExecution) -> None:
        if Trigger.CANCEL.value not in allowed_triggers(self._graph, run.state.stage):
            raise InvalidTransition(run.state.stage, Trigger.CANCEL.value)
        if run.approval_id is not None:
            service, _ = self._approval_dependencies()
            if service.get(run.approval_id).status == "PENDING":
                service.cancel(run.approval_id, self._now())
        run.state = apply(self._graph, run.state, Trigger.CANCEL)
        run.retry_at = None
        self._event(run, "WORKFLOW_CANCELLED", "Workflow execution cancelled")

    def resume(self, run_id: str, *, reason: str, operator: str = "operator") -> WorkflowExecution:
        if not reason.strip():
            raise ValueError("An explicit operator reason is required")
        if run_id in self._active:
            raise ValueError("A running dispatch cannot be resumed")
        with self._edit(run_id) as run:
            if kind_of(self._graph, run.state.stage) != StageKind.ESCALATED:
                raise InvalidTransition(run.state.stage, Trigger.RESUME.value)
            run.state = apply(self._graph, run.state, Trigger.RESUME)
            # RESUME resets the state-machine budget; the next Fix uses its first slot.
            if run.state.stage == FIX_STAGE:
                if self._code_loop is None or self._code_loop.max_fixes == 0:
                    raise ValueError("A zero Fix budget cannot be resumed")
                run.state = RunState(
                    stage=run.state.stage,
                    revisions={**run.state.revisions, FIX_STEP: 1},
                )
            run.retry_attempts = 0
            run.recovery_notes.append(reason)
            self._event(
                run,
                "WORKFLOW_RESUMED",
                "Operator resumed an escalated execution",
                metadata={
                    "reason": reason,
                    "operator": operator,
                    "beforeArtifactIds": list(run.artifact_history.keys()),
                },
            )
        return self.get(run_id)

    def resume_failed(self, run_id: str) -> WorkflowExecution:
        """Fork a FAILED run into a new execution that re-runs the failed step."""
        from asf.orchestrator.run_lifecycle import resume_failed_execution

        return resume_failed_execution(self, run_id)

    def _failed_stage(self, run: WorkflowExecution) -> str:
        from asf.orchestrator.resume_compat import failed_stage_of

        return failed_stage_of(self._definition, self._graph, run)

    def recover(
        self,
        run_id: str,
        *,
        reason: str,
        retry_interrupted: bool = False,
        operator: str = "operator",
    ) -> WorkflowExecution:
        if run_id in self._active or not reason.strip():
            raise ValueError("Recovery requires an inactive run and an operator reason")
        with self._edit(run_id) as run:
            if run.in_flight is None:
                raise ValueError("No interrupted dispatch to recover")
            run.in_flight = None
            run.recovery_notes.append(reason)
            if retry_interrupted:
                self._event(
                    run,
                    "WORKFLOW_RECOVERED",
                    "Operator accepted possible duplicate external execution",
                    metadata={"reason": reason, "operator": operator},
                )
            else:
                self._fail(
                    run,
                    "AGENT_EXECUTION_FAILED",
                    "Interrupted dispatch not replayed",
                    "AGENT",
                )
        return self.get(run_id)

    def fail_run(
        self, run_id: str, *, reason: str, operator: str = "operator"
    ) -> WorkflowExecution:
        """Fail a live run under operator control.

        For runs that will never move again on their own — an
        escalation the operator gives up on, a stalled run whose
        step is lost — so the failure is recorded (and resumable
        via resume_failed) instead of the run lingering forever.
        Terminal runs refuse. An interrupted dispatch marker is
        cleared first: the operator's decision supersedes it.
        """
        if not reason.strip():
            raise ValueError("An explicit operator reason is required")
        if run_id in self._active:
            raise ValueError("A running dispatch cannot be failed by an operator")
        with self._edit(run_id) as run:
            kind = kind_of(self._graph, run.state.stage)
            if kind in _TERMINAL_KINDS:
                raise InvalidTransition(run.state.stage, Trigger.FAIL.value)
            run.in_flight = None
            run.recovery_notes.append(reason)
            self._event(
                run,
                "RUN_FAILED_BY_OPERATOR",
                f"Operator failed the run: {reason}",
                metadata={"reason": reason, "operator": operator},
            )
            self._fail(run, "OPERATOR_FAILED", f"Failed by operator: {reason}", "WORKFLOW")
        return self.get(run_id)

    def set_paused(
        self, run_id: str, paused: bool, *, reason: str = "", operator: str = "operator"
    ) -> WorkflowExecution:
        """Set or clear the operator pause flag, with an audit event.

        Pausing never interrupts a step mid-flight: tick() stops
        claiming new steps, so the run parks at the next step
        boundary. Terminal runs refuse a pause (nothing to pause);
        clearing a pause is always allowed on a live run.
        """
        if run_id in self._active:
            raise ValueError("A running dispatch cannot be (un)paused")
        with self._edit(run_id) as run:
            kind = kind_of(self._graph, run.state.stage)
            if kind in _TERMINAL_KINDS:
                raise InvalidTransition(run.state.stage, "PAUSE")
            if run.paused == paused:
                return self.get(run_id)
            run.paused = paused
            self._event(
                run,
                "RUN_PAUSED" if paused else "RUN_CONTINUED",
                "Operator paused the run" if paused else "Operator continued the run",
                metadata={"reason": reason, "operator": operator},
            )
        return self.get(run_id)

    def flush_observations(self, run_id: str) -> WorkflowExecution:
        if run_id in self._active:
            raise ValueError("Cannot deliver observations during dispatch")
        self._active.add(run_id)
        try:
            return self._deliver_observations(run_id)
        finally:
            self._active.remove(run_id)

    def _deliver_observations(self, run_id: str) -> WorkflowExecution:
        # Delivery is at-least-once. Consumers deduplicate by
        # event.id/request_id. All pending observations are published
        # first, then the delivered marks are persisted in ONE edit —
        # the old shape re-saved the entire execution once per
        # observation, which made a run with N observations cost N
        # full serializations. On a publish failure, exactly the
        # observations delivered so far are marked before raising, so
        # the failed one (and everything after it) stays pending.
        pending = [
            observation
            for observation in self.get(run_id, copy=False).observations
            if not observation.delivered
            and not (observation.event is not None and self._events is None)
            and not (observation.result is not None and self._metrics is None)
        ]
        delivered: list[str] = []
        failed = False
        for observation in pending:
            try:
                if observation.event is not None and self._events is not None:
                    self._events.publish(observation.event)
                if observation.result is not None and self._metrics is not None:
                    self._metrics.record(
                        observation.result.agent_id,
                        observation.result,
                        run_id=run_id,
                    )
            except Exception:
                failed = True
                break
            delivered.append(observation.id)
        if delivered:
            with self._edit(run_id) as run:
                by_id = {item.id: item for item in run.observations}
                for observation_id in delivered:
                    stored = by_id.get(observation_id)
                    if stored is not None:
                        stored.delivered = True
        if failed:
            raise RuntimeError(
                "Observation delivery failed; record remains pending",
            )
        return self.get(run_id)


def _effective_step_timeout(step: WorkflowStepDef, run: WorkflowExecution) -> int | None:
    if step.agent_type != "test":
        return step.timeout
    project = run.context.get("project")
    if not isinstance(project, dict):
        return step.timeout
    step_cfg = project.get("testStepTimeoutSeconds")
    needed = step_cfg if type(step_cfg) is int and step_cfg > 0 else _sum_command_timeouts(project)
    return needed or None if step.timeout is None else max(step.timeout, needed)


def _verify_and_sync_claim(
    stored: WorkflowExecution, claimed: WorkflowExecution, token: str
) -> None:
    """Verify claim ownership and sync TEST_PROGRESS heartbeats committed during dispatch."""
    if stored.in_flight != token:
        raise ConcurrentModificationError(
            f"Run '{stored.id}' changed hands while its dispatch"
            " executed; the dispatch result was discarded",
        )
    claimed.version = stored.version
    seen_ids = {obs.id for obs in claimed.observations}
    for obs in stored.observations:
        if obs.id not in seen_ids and obs.event and obs.event.event_type == "TEST_PROGRESS":
            claimed.observations.append(obs)
            seen_ids.add(obs.id)


def _sum_command_timeouts(project: dict[str, Any]) -> int:
    cmds = project.get("testCommands")
    if not isinstance(cmds, list):
        return 0
    return sum(c.get("timeoutSeconds", 300) if isinstance(c, dict) else 300 for c in cmds)


def _execute_step_with_hooks(
    engine: Orchestrator,
    run_id: str,
    step: WorkflowStepDef,
    call: tuple[Any, AgentRequest],
) -> AgentResult:
    execute, request = call
    if step.agent_type != "test":
        return execute(request)  # type: ignore[no-any-return]
    cancel_event = get_cancel_signal(run_id)

    def _on_progress(payload: dict[str, Any]) -> None:
        idx, total = payload.get("commandIndex", 1), payload.get("commandTotal", 1)
        el, to = int(payload.get("elapsedSeconds", 0)), int(payload.get("timeoutSeconds", 0))
        msg = (
            f"Running tests · {el // 60}:{el % 60:02d} / "
            f"{to // 60}:{to % 60:02d} · command {idx}/{total}"
        )
        with contextlib.suppress(Exception), engine._edit(run_id) as live:
            engine._event(live, "TEST_PROGRESS", msg, metadata=payload)

    token = ACTIVE_TEST_HOOKS.set(ProgressContext(callback=_on_progress, cancel_event=cancel_event))
    try:
        return execute(request)  # type: ignore[no-any-return]
    finally:
        ACTIVE_TEST_HOOKS.reset(token)
        clear_cancel_signal(run_id)


def _attach_test_step_inputs(
    step: WorkflowStepDef, run: WorkflowExecution, inputs: dict[str, Any]
) -> None:
    if step.agent_type != "test":
        return
    if run.context.get("_pendingFullTests"):
        inputs.setdefault("testStage", "full")
        return
    report_art = run.artifacts.get("TEST_REPORT")
    content = report_art.content if report_art is not None else None
    report = content.get("report") if isinstance(content, dict) else None
    if isinstance(report, dict) and report.get("verdict") == "FAIL":
        failed_nodes = report.get("failedNodes")
        if isinstance(failed_nodes, list) and failed_nodes:
            inputs.setdefault("previousFailedNodes", list(failed_nodes))


def _retry_disallowed(policy: Any, run: WorkflowExecution, result: AgentResult) -> bool:
    if result.status != "FAILED" or not result.errors or run.retry_attempts >= policy.max_attempts:
        return True
    if any(not error.retryable for error in result.errors):
        return True
    if _code_disallowed(policy, result.errors):
        return True
    return run.retry_attempts > 1 and any(
        error.code == "COMMAND_TIMEOUT" for error in result.errors
    )


def _code_disallowed(policy: Any, errors: list[Any]) -> bool:
    if policy.retry_on is None:
        return False
    return any(error.code not in policy.retry_on for error in errors)
