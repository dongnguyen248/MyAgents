# Feature Specification: WorkflowExecution State Transitions

**Feature Branch**: `022-workflow-state-transitions`

**Created**: 2026-12-17

**Status**: Draft

**Input**: User description: "Làm cho việc chuyển trạng thái của WorkflowExecution nhất quán và kiểm tra được. Hiện run.state bị ghi ở 14 module; có 4 chỗ đổi stage không qua StageGraph.apply() (ci_feedback.py:138, fix_budget.py:205 và :250, ci_push_state.py:507); logic escalate lặp ở 5 nơi và không đồng nhất về record_handoff_report. Thành công: mọi đổi stage đi qua một số ít điểm có kiểm tra; các trường hợp override được khai báo rõ ràng; có test cho từng đường chuyển. Giữ nguyên hành vi. Với chỗ không đồng nhất, đánh dấu [NEEDS CLARIFICATION] thay vì tự thống nhất. Ngoài phạm vi: tách module theo community, đổi Artifact/AgentRequest."

**Clarifications Applied**:
- **Q1 (Option A)**: Preserve `record_handoff_report` behavior per escalation path (not just per module). Document the full path-by-path table and test every path; record any suspected missing `record_handoff_report` cases in Follow-ups without changing behavior.
- **Q2 (Option A)**: Keep the 4 bypassed stage transitions as explicitly declared, named override transitions with preconditions and dedicated tests. Preconditions MUST cover all source stages currently permitted by existing code; do not modify `StageGraph` or `resume_compat`.
- **Q3 (Option A)**: Centralize **all** `run.state` writes—including revision-only updates—through one dedicated module, and add an automated check that blocks direct `run.state = ...` assignments anywhere else.

## Clarifications

### Session 2026-12-17

- Q: Should the automated check that blocks direct `run.state = ...` assignments apply only to production code (`src/asf/`), or also to test files (`tests/`)? → A: Production code only (`src/asf/` excluding the centralized state module); `tests/` is exempt for fixture setup, while state-transition behavior tests must exercise the real centralized gateway. The check must use AST inspection and also catch `setattr(run, "state", ...)`.
- Q: For `CI_FEEDBACK_ESCALATE` and `FIX_STALLED_ESCALATE`, should preconditions allow any non-terminal source stage or only specific caller stages? → A: Allow any non-terminal source stage (plus target stage present in graph), on the condition that before applying this restriction, all callers (including resume, retry, and late CI callbacks) are audited with `file:line` references recorded in `spec.md` to verify whether any terminal stage can reach them; if a terminal stage can reach them, do not block it—preserve current behavior, ask the user, and add a terminal-stage test.
- Q: What error type should the centralized state-transition gateway raise when a transition or override precondition is rejected? → A: Raise existing `InvalidTransition` with an error message naming the transition/override, source stage, and target stage. When rejected, `run.state` MUST remain unchanged and no event may be emitted. Audit every `except InvalidTransition` / `suppress(InvalidTransition)` site (listed with `file:line`) to ensure new precondition errors are not silently swallowed.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Single-Module Centralization of All `run.state` Writes (Priority: P1)

As a platform maintainer, I want every write to `WorkflowExecution.state` (`run.state`)—including both stage transitions and revision-only counter updates—to pass through a single centralized state-transition module, enforced by an automated check, so that no module can mutate `run.state` directly or bypass validation.

**Why this priority**: Currently `run.state` is assigned directly across 14 modules, and 4 stage changes bypass `StageGraph.apply()`. Centralizing all writes into one module with an automated guard makes state invariants enforceable by construction.

**Independent Test**: Can be tested by running the automated static/AST check confirming zero direct `run.state = ...` assignments outside the centralized module, and by exercising standard graph transitions and revision updates to confirm identical observable behavior.

**Acceptance Scenarios**:

1. **Given** an active workflow execution in any valid non-terminal stage, **When** a standard trigger or revision update occurs, **Then** `run.state` is updated exclusively through the centralized state-transition module and produces the exact same stage, revision counts, and event/persistence side effects as before.
2. **Given** an attempted stage transition that is not permitted by `StageGraph` and is not a declared override, **When** the transition is requested through the centralized module, **Then** the system rejects the transition with an explicit error rather than mutating `run.state`.
3. **Given** the repository codebase outside the centralized state-transition module, **When** the automated check runs, **Then** any direct assignment to `run.state` outside the centralized module fails the check.

---

### User Story 2 - Explicitly Declared Override Transitions (Priority: P2)

As a platform maintainer, I want the 4 existing stage transitions that currently bypass `StageGraph.apply()` to be declared as named overrides with explicit preconditions covering all currently permitted source stages, without altering `StageGraph` or `resume_compat`, so that every exception to normal graph traversal is explicit, auditable, and tested.

**Why this priority**: The 4 bypass sites (`ci_feedback.py:138`, `fix_budget.py:205`, `fix_budget.py:250`, `ci_push_state.py:507`) currently construct `RunState(...)` directly. Declaring them as named overrides preserves `StageGraph` and `resume_compat` while making every special-case transition explicit and verifiable.

**Independent Test**: Can be tested by exercising each of the 4 named overrides across its permitted source stages (and verifying rejection when preconditions are not met), confirming identical observable outcomes.

**Acceptance Scenarios**:

1. **Given** a workflow execution in a stage permitted by the `CI_FEEDBACK_ESCALATE` override (`ci_feedback.py:138`, when `CI_ESCALATED` exists in `engine._graph.stages`; current code permits any non-terminal source stage when `CI_ESCALATED` is in the graph), **When** CI failure escalation triggers this override, **Then** `run.state` moves to `CI_ESCALATED` with revisions preserved, and `StageGraph` / `resume_compat` remain unchanged.
2. **Given** a workflow execution in a stage permitted by the `FIX_BUDGET_EXTEND` override (`fix_budget.py:205`, when fix budget is exhausted with `PROGRESS` up to `hard_cap`; current code permits `CODE_FIX_ESCALATED` or `CODE_FIX_REWORK`—exact source stage(s) verified against callers during planning), **When** the budget extension override runs, **Then** `run.state` moves to `CODE_FIX` with `revisions[CODE_FIX]` incremented to `used + 1`.
3. **Given** a workflow execution in a stage permitted by the `FIX_STALLED_ESCALATE` override (`fix_budget.py:250`, when `CODE_FIX_ESCALATED` exists in `engine._graph.stages`; current code permits any source stage from which stall escalation is invoked, e.g. `TEST`, `CODE_FIX`, `CODE_FIX_REWORK`), **When** stall escalation triggers this override, **Then** `run.state` moves to `CODE_FIX_ESCALATED` with revisions preserved.
4. **Given** a workflow execution in `COMPLETED` stage whose terminal Teams report fails to send (`ci_push_state.py:507`, `COMPLETED_DOWNGRADE_TO_WARNINGS`), **When** `_should_downgrade_to_warnings` is true, **Then** `run.state` moves from `COMPLETED` to `COMPLETED_WITH_WARNINGS` with revisions preserved.

---

### User Story 3 - Per-Path Escalation Consistency & Full Transition Test Coverage (Priority: P3)

As a platform maintainer, I want duplicated escalation boilerplate consolidated around a shared transition pattern while strictly preserving each escalation path's current `record_handoff_report` behavior, and I want automated tests covering every transition path and every escalation path.

**Why this priority**: Escalation logic (`WORKFLOW_ESCALATED`) is repeated across orchestrator modules with different `record_handoff_report` behavior per path. Preserving per-path behavior avoids unintended side effects while ensuring every path is documented and tested.

**Independent Test**: Can be tested by running the transition and escalation test suites and verifying each graph edge, each named override, and each escalation path's stage, event metadata, and `record_handoff_report` invocation (or non-invocation).

**Acceptance Scenarios**:

1. **Given** any escalation path listed in the Escalation Path Matrix below, **When** that path executes, **Then** its target stage, `WORKFLOW_ESCALATED` event, metadata, and whether `record_handoff_report` is called match the documented behavior for that specific path.
2. **Given** the full set of `StageGraph` edges, the 4 named overrides, and all escalation paths, **When** the test suite runs, **Then** every transition path has at least one automated test verifying valid execution and precondition/invalid-transition enforcement.

#### Escalation Path Matrix (Per-Path Behavior Preserved)

| # | Module & Function | Trigger / Mechanism | Calls `record_handoff_report`? | Target Stage |
|---|---|---|---|---|
| 1 | `ai_review.py` (`_escalate`) | `REQUEST_CHANGES` + revision set to `graph_max` + `_sync_approval` | No | `<STEP>_ESCALATED` |
| 2 | `ci_escalation.py` (`escalate_ci`) | `Trigger.ESCALATE` | No | `CI_ESCALATED` |
| 3 | `ci_escalation.py` (`_maybe_escalate_fix_invalid`) | `Trigger.ESCALATE` (from `CODE_FIX`) | No | `CODE_FIX_ESCALATED` |
| 4 | `ci_escalation.py` (`_maybe_escalate_integration_unavailable`) | `Trigger.ESCALATE` (when edge exists) | No | `<STEP>_ESCALATED` / `CI_ESCALATED` |
| 5 | `ci_feedback.py` (`_escalate_ci_failure`) | Override to `CI_ESCALATED` / `Trigger.ESCALATE` / fallback `_fail` | No | `CI_ESCALATED` (or `FAILED`) |
| 6 | `fix_budget.py` (`_escalate_exhausted`) | Stage already transitioned via `REVISE` (`limit_reached`); emits event | Yes | `CODE_FIX_ESCALATED` (unchanged) |
| 7 | `fix_budget.py` (`escalate_fix_stalled`) | Override to `CODE_FIX_ESCALATED` / `Trigger.ESCALATE` | Yes | `CODE_FIX_ESCALATED` |
| 8 | `fix_diagnostics.py` (`escalate_no_progress`) | `Trigger.ESCALATE` | Yes | `CODE_FIX_ESCALATED` / `TEST_ESCALATED` |
| 9 | `preflight_port.py` (`record_preflight_escalation`) | `Trigger.ESCALATE` (suppresses `InvalidTransition`) | No | `<STEP>_ESCALATED` (if valid) |
| 10 | `quality_routing.py` (`_escalate_flaky_confirmed`) | `Trigger.ESCALATE` | Yes | `TEST_ESCALATED` |
| 11 | `quality_routing.py` (`_escalate_spec_or_plan`) | `Trigger.ESCALATE` | Yes | `TEST_ESCALATED` |
| 12 | `quality_routing.py` (`_route_test_failure`, `is_env` branch) | `Trigger.ESCALATE` | No | `TEST_ESCALATED` |
| 13 | `quality_routing.py` (`_handle_test_timeout`) | `Trigger.ESCALATE` | No | `TEST_ESCALATED` |
| 14 | `quality_routing.py` (`escalate_no_tests`) | `Trigger.ESCALATE` | No | `TEST_ESCALATED` |
| 15 | `sandbox_preflight.py` (`escalate_sandbox_env_preflight`) | `Trigger.ESCALATE` | No | `TEST_ESCALATED` |

### Edge Cases

- What happens when an escalation is triggered from a stage that does not have an `ESCALATE` edge in the active graph (e.g. `ci_feedback.py` fallback to `_fail`, or `preflight_port.py` suppressing `InvalidTransition`)? Existing fallback behavior must be preserved.
- What happens when a `WorkflowExecution` is resumed from persisted state (`resume_compat`)? Persisted stage names, revision counters, `StageGraph`, and workflow definitions must remain 100% backward-compatible.
- What happens when a terminal stage (`COMPLETED`, `FAILED`, `CANCELLED`, `BLOCKED`) receives a non-override trigger? It must be rejected by the centralized transition validator.
- What happens when an override's precondition fails (e.g., wrong source stage or missing target stage in graph)? The override must fail closed by raising `InvalidTransition` (naming the transition/override, source stage, and target stage), leaving `run.state` unchanged and emitting no event.
- Existing `InvalidTransition` catch/suppress sites to audit so new override precondition errors are not silently swallowed:
  - `src/asf/api/demo_selftest.py:85` (`except InvalidTransition:`)
  - `src/asf/api/service/commands.py:631` (`except InvalidTransition as error:`)
  - `src/asf/api/service/escalation_ops.py:426` (`except InvalidTransition as exc:`)
  - `src/asf/orchestrator/preflight_port.py:330` (`with suppress(InvalidTransition):`)
- Caller reachability audit for `CI_FEEDBACK_ESCALATE` and `FIX_STALLED_ESCALATE` (including resume, retry, and late CI callbacks):
  - `CI_FEEDBACK_ESCALATE` (`src/asf/orchestrator/ci_feedback.py:138`, inside `_escalate_ci_failure` at `ci_feedback.py:130`): called only from `ci_feedback.py:167, 185, 221, 225, 233, 236, 253` <- `_route_failure` (`ci_feedback.py:241`) <- `handle_ci_gate_failure` (`ci_feedback.py:308`) <- `_evaluate_ci_gate` (`ci_push_state.py:233`) <- `_push_and_verify_ci` (`ci_push_state.py:258`), which executes during post-test integration on an active non-terminal run. No resume, retry, or late CI callback invokes `handle_ci_gate_failure` on a terminal run. Result: unreachable from terminal stages in production; non-terminal precondition is safe, and a terminal-stage rejection test MUST be added.
  - `FIX_STALLED_ESCALATE` (`src/asf/orchestrator/fix_budget.py:250`, inside `escalate_fix_stalled` at `fix_budget.py:236`): called only from `_route_test_failure` (`quality_routing.py:225`) <- `_route_verdict` (`quality_routing.py:90`) <- `apply_quality_result` (`quality_routing.py:58`) <- `engine.py` active test-step result handling. No resume, retry, or late CI callback invokes `escalate_fix_stalled` on a terminal run. Result: unreachable from terminal stages in production; non-terminal precondition is safe, and a terminal-stage rejection test MUST be added.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: All writes to `WorkflowExecution.state` (`run.state`)—including stage transitions, revision-only updates, and overrides—MUST pass through a single centralized state-transition module.
- **FR-002**: An automated AST-based check MUST scan all production code (`src/asf/` excluding the centralized state-transition module) and fail if any module directly assigns to `run.state` (`run.state = ...`) or mutates it via `setattr(..., "state", ...)`. Test files (`tests/`) are exempt for fixture setup, while state-transition behavior tests MUST exercise the real centralized gateway.
- **FR-003**: The 4 transitions that bypass `StageGraph.apply()` (`ci_feedback.py:138`, `fix_budget.py:205`, `fix_budget.py:250`, `ci_push_state.py:507`) MUST be declared as named overrides with explicit preconditions covering all source stages permitted by current code, without modifying `StageGraph` or `resume_compat`. Before applying a non-terminal-only precondition to `CI_FEEDBACK_ESCALATE` or `FIX_STALLED_ESCALATE`, all callers (including resume, retry, and late CI callbacks) MUST be audited with `file:line` references documented in `spec.md`; if any terminal stage can reach them, current behavior MUST be preserved, the user consulted, and a terminal-stage test added.
- **FR-004**: Observable workflow behavior—including target stages, revision counters, emitted events, error codes, `record_handoff_report` per-path behavior, and `resume_compat`—MUST remain unchanged.
- **FR-005**: Duplicated escalation logic MUST use a shared escalation transition mechanism parameterized per path so each path's `record_handoff_report` behavior is explicitly preserved.
- **FR-006**: Automated tests MUST cover every `StageGraph` transition path, every named override (valid source stages and precondition failures), and every escalation path in the Escalation Path Matrix.
- **FR-007**: Out-of-scope items MUST NOT be modified: splitting modules by graph community and changing `Artifact` or `AgentRequest` are explicitly excluded.
- **FR-008**: When any standard transition or named override precondition is rejected, the centralized gateway MUST raise `InvalidTransition` with a message naming the transition/override, source stage, and target stage, MUST leave `run.state` unchanged, and MUST emit no event. Existing `InvalidTransition` handlers (`demo_selftest.py:85`, `commands.py:631`, `escalation_ops.py:426`, `preflight_port.py:330`) MUST be audited so precondition failures are never silently swallowed.

### Key Entities

- **WorkflowExecution**: Represents a single workflow run, holding its current `RunState` (`stage` and `revisions`), event log, artifacts, and context.
- **StageGraph**: Defines valid stages, directed transition edges, and per-step revision limits; remains unchanged.
- **Named Override Transition**: An explicitly registered exception to `StageGraph.apply()` with a unique name, explicit source-stage/condition preconditions, and dedicated tests.
- **Escalation Path**: A specific workflow escalation route with defined stage transition, `WORKFLOW_ESCALATED` event metadata, and explicit `record_handoff_report` flag.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of `run.state` writes in the codebase reside in the single centralized state-transition module (verified by automated check returning 0 violations outside that module).
- **SC-002**: All 4 named overrides have explicit preconditions covering every currently allowed source stage and pass dedicated unit tests.
- **SC-003**: 100% of `StageGraph` transition paths, named overrides, and all 15 escalation paths in the Escalation Path Matrix have passing automated tests.
- **SC-004**: All repository verification gates (`pytest`, `ruff`, `mypy`, `bandit`, `check_code_structure`) pass with zero regressions and zero changes to `StageGraph` or `resume_compat`.

## Follow-ups (Out of Scope for Behavior-Preserving Refactor)

The following escalation paths currently do **not** call `record_handoff_report`, which may be inconsistent with other code-loop/test escalation paths; per the behavior-preservation constraint, they are **not** changed in this feature and are recorded here for future product/engineering decision:

- `ci_escalation.py` (`_maybe_escalate_fix_invalid`): escalates from `CODE_FIX` to `CODE_FIX_ESCALATED` on `ERR_LLM_INVALID_RESPONSE` / `FIX_NO_PROGRESS` without calling `record_handoff_report` (unlike `fix_diagnostics.py:escalate_no_progress` and `fix_budget.py:escalate_fix_stalled`).
- `quality_routing.py` (`_route_test_failure` `is_env` branch, `_handle_test_timeout`, `escalate_no_tests`): escalate to `TEST_ESCALATED` without calling `record_handoff_report` (unlike `_escalate_flaky_confirmed` and `_escalate_spec_or_plan` in the same module).
- `sandbox_preflight.py` (`escalate_sandbox_env_preflight`): escalates to `TEST_ESCALATED` without calling `record_handoff_report`.
- `ai_review.py` (`_escalate`), `ci_escalation.py` (`escalate_ci`, `_maybe_escalate_integration_unavailable`), `ci_feedback.py` (`_escalate_ci_failure`), `preflight_port.py` (`record_preflight_escalation`): escalate outside the fix/test triage loop without calling `record_handoff_report`.

## Assumptions

- Existing `StageGraph` definitions and `resume_compat` serialization/deserialization logic remain untouched.
- No external state-machine library will be introduced.
- Splitting modules by community and modifying `Artifact` or `AgentRequest` remain out of scope.
