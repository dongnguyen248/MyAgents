---

description: "Task list for WorkflowExecution State Transitions (022-workflow-state-transitions)"
---

# Tasks: WorkflowExecution State Transitions

**Input**: Design documents from `specs/022-workflow-state-transitions/`
**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/state-transition-gateway.md`, `quickstart.md`

**Tests**: Explicitly requested in `spec.md` and `plan.md` (behavior-locking characterization tests first, per-edge/override/escalation-path tests, and AST state-write guard).

**Organization**: Tasks are grouped by user story (P1, P2, P3) and follow the one-module-at-a-time migration with regression `pytest` after each module.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (`[US1]`, `[US2]`, `[US3]`)
- Include exact file paths in descriptions

---

## Phase 1: Setup (Baseline & Verification)

**Purpose**: Confirm clean baseline before writing behavior-locking tests or gateway code

- [X] T001 Run baseline verification (`pytest -q`, `mypy src`, `ruff check src tests harness`) to confirm starting state before any edits

---

## Phase 2: Foundational (Centralized Gateway & Contracts)

**Purpose**: Create the single centralized `WorkflowExecution.state` write module (`StageGraph` remains the single source of truth; no existing modules modified yet)

**⚠️ CRITICAL**: No module migration can begin until `state_transitions.py` is implemented and unit-tested

- [X] T002 Define `OverrideTransition` enum (`CI_FEEDBACK_ESCALATE`, `FIX_BUDGET_EXTEND`, `FIX_STALLED_ESCALATE`, `COMPLETED_DOWNGRADE_TO_WARNINGS`) and `EscalationSpec` dataclass in `src/asf/orchestrator/state_transitions.py`
- [X] T003 Implement `transition`, `apply_override` (with explicit source/target stage preconditions raising `InvalidTransition` naming transition/override, source stage, and target stage without mutating `run.state` or emitting events), `update_revisions`, `restore_state`, and `escalate_run` in `src/asf/orchestrator/state_transitions.py`
- [X] T004 Ensure `InvalidTransition` messages in `src/asf/state_machine/machine.py` (or gateway wrapper) include transition/override name, source stage, and target stage when raised

**Checkpoint**: `src/asf/orchestrator/state_transitions.py` passes `mypy src`, `ruff check`, and `scripts/check_code_structure.py`

---

## Phase 3: User Story 1 - Single-Module Centralization of All `run.state` Writes (Priority: P1) 🎯 MVP

**Goal**: Route all standard `StageGraph` transitions, revision-only updates, and state restores through `src/asf/orchestrator/state_transitions.py` and enforce the AST guard across `src/asf/`

**Independent Test**: Run `pytest tests/unit/test_state_transitions.py tests/unit/test_state_write_guard.py -q` and confirm all `StageGraph` edges, revision updates, and invalid-transition rejections pass

### Tests for User Story 1 (Write FIRST, verify behavior before migrating callers)

- [X] T005 [P] [US1] Write characterization and per-edge transition tests covering all `StageGraph` edges, `update_revisions`, `restore_state`, and `InvalidTransition` rejection (unchanged `run.state`, zero events) in `tests/unit/test_state_transitions.py`
- [X] T006 [P] [US1] Write AST state-write guard scanning `src/asf/` (excluding `src/asf/orchestrator/state_transitions.py`) for direct `.state = ...` assignments and `setattr(..., "state", ...)` in `tests/unit/test_state_write_guard.py` (with an explicit temporary migration allowlist that shrinks to empty as modules migrate)

### Implementation for User Story 1 (One module at a time + regression after each)

- [X] T007 [US1] Migrate `src/asf/orchestrator/blocked.py` to use `state_transitions.transition`, remove from AST guard allowlist, and run regression `pytest`
- [X] T008 [US1] Migrate `src/asf/orchestrator/gate_ops.py` to use `state_transitions.transition`, remove from AST guard allowlist, and run regression `pytest`
- [X] T009 [US1] Migrate `src/asf/orchestrator/operator_actions.py` to use `state_transitions.transition` and `state_transitions.update_revisions`, remove from AST guard allowlist, and run regression `pytest`
- [X] T010 [US1] Migrate `src/asf/orchestrator/static_gate_runner.py` to use `state_transitions`, remove from AST guard allowlist, and run regression `pytest`
- [X] T011 [US1] Migrate `src/asf/orchestrator/test_ops.py` to use `state_transitions`, remove from AST guard allowlist, and run regression `pytest`
- [X] T012 [US1] Migrate `src/asf/api/service/escalation_ops.py` (`edited.state =`) to use `state_transitions.transition`, remove from AST guard allowlist, and run regression `pytest`
- [X] T013 [US1] Migrate `src/asf/orchestrator/engine.py` (all `.state =` sites including `claimed.state = pre_dispatch.state` via `restore_state` and revision updates via `update_revisions`), remove from AST guard allowlist, and run regression `pytest`

**Checkpoint**: All non-override, non-escalation `.state =` writes go through `state_transitions.py`; `US1` tests pass

---

## Phase 4: User Story 2 - Explicitly Declared Override Transitions (Priority: P2)

**Goal**: Lock the 4 existing bypassed stage transitions as behavior-preserving named overrides with explicit preconditions (without treating them as bugs or changing `StageGraph` / `resume_compat`)

**Independent Test**: Run `pytest tests/unit/test_state_overrides.py -q` covering all 4 overrides, permitted source stages, missing target stages, and terminal-stage rejection

### Tests for User Story 2 (Write FIRST, verify behavior before migrating callers)

- [X] T014 [US2] Write behavior-locking tests for all 4 named overrides (`CI_FEEDBACK_ESCALATE`, `FIX_BUDGET_EXTEND`, `FIX_STALLED_ESCALATE`, `COMPLETED_DOWNGRADE_TO_WARNINGS`), including permitted source stages, precondition failure (`InvalidTransition` with unchanged `run.state` and zero events), and terminal-stage rejection tests for `CI_FEEDBACK_ESCALATE` and `FIX_STALLED_ESCALATE` in `tests/unit/test_state_overrides.py`

### Implementation for User Story 2 (One module at a time + regression after each)

- [X] T015 [US2] Migrate `src/asf/orchestrator/ci_feedback.py` (`ci_feedback.py:138` override via `CI_FEEDBACK_ESCALATE` and `transition` calls), remove from AST guard allowlist, and run regression `pytest`
- [X] T016 [US2] Migrate `src/asf/orchestrator/fix_budget.py` (`fix_budget.py:205` via `FIX_BUDGET_EXTEND` and `fix_budget.py:250` via `FIX_STALLED_ESCALATE`), remove from AST guard allowlist, and run regression `pytest`
- [X] T017 [US2] Migrate `src/asf/orchestrator/ci_push_state.py` (`ci_push_state.py:507` via `COMPLETED_DOWNGRADE_TO_WARNINGS`), remove from AST guard allowlist, and run regression `pytest`

**Checkpoint**: All 4 override sites go through `apply_override` with explicit preconditions; `US2` tests pass

---

## Phase 5: User Story 3 - Per-Path Escalation Consistency & Full Transition Test Coverage (Priority: P3)

**Goal**: Consolidate duplicated escalation boilerplate into `escalate_run` while strictly preserving `record_handoff_report` behavior for each of the 15 escalation paths

**Independent Test**: Run `pytest tests/unit/test_escalation_paths.py -q` verifying stage, `WORKFLOW_ESCALATED` event metadata, and `record_handoff_report` call/non-call for all 15 paths

### Tests for User Story 3 (Write FIRST, verify behavior before migrating callers)

- [X] T018 [US3] Write per-path escalation characterization tests covering all 15 paths in the Escalation Path Matrix (asserting target stage, `WORKFLOW_ESCALATED` metadata, and exact `record_handoff_report` behavior) in `tests/unit/test_escalation_paths.py`

### Implementation for User Story 3 (One module at a time + regression after each)

- [X] T019 [US3] Migrate `src/asf/orchestrator/ai_review.py` (`_escalate` revision update via `update_revisions`), remove from AST guard allowlist, and run regression `pytest`
- [X] T020 [US3] Migrate `src/asf/orchestrator/ci_escalation.py` (`escalate_ci`, `_maybe_escalate_fix_invalid`, `_maybe_escalate_integration_unavailable`, and `Trigger.FAIL` via `escalate_run` / `transition`), remove from AST guard allowlist, and run regression `pytest`
- [X] T021 [US3] Migrate `src/asf/orchestrator/fix_diagnostics.py` (`escalate_no_progress` via `escalate_run` with `record_handoff=True`), remove from AST guard allowlist, and run regression `pytest`
- [X] T022 [US3] Migrate `src/asf/orchestrator/preflight_port.py` (`record_preflight_escalation` preserving `suppress(InvalidTransition)` semantics), remove from AST guard allowlist, and run regression `pytest`
- [X] T023 [US3] Migrate `src/asf/orchestrator/quality_routing.py` (all 5 escalation paths with per-path `record_handoff` flags + `_advance_complete_or_integrate`), remove from AST guard allowlist, and run regression `pytest`
- [X] T024 [US3] Migrate `src/asf/orchestrator/sandbox_preflight.py` (`escalate_sandbox_env_preflight` via `escalate_run` with `record_handoff=False`), remove from AST guard allowlist, and run regression `pytest`

**Checkpoint**: All 15 escalation paths consolidated and tested; AST guard allowlist is completely empty

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Final guard enforcement, `InvalidTransition` catch-site audit, and full repository verification gates

- [X] T025 Remove temporary allowlist support from `tests/unit/test_state_write_guard.py` so zero `.state =` or `setattr(..., "state", ...)` writes are permitted anywhere in `src/asf/` outside `src/asf/orchestrator/state_transitions.py`
- [X] T026 Audit all 4 `InvalidTransition` catch/suppress sites (`src/asf/api/demo_selftest.py:85`, `src/asf/api/service/commands.py:631`, `src/asf/api/service/escalation_ops.py:426`, `src/asf/orchestrator/preflight_port.py:330`) and add regression tests confirming new override precondition failures are not silently swallowed
- [X] T027 Verify `git diff` confirms `src/asf/state_machine/graph.py`, `src/asf/orchestrator/resume_compat.py`, `Artifact`, and `AgentRequest` are untouched
- [X] T028 Run full repository verification gates (`ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, `gitleaks git --redact .`, `pytest -q`)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)** → **Phase 2 (Foundational)**: Must complete `state_transitions.py` before migrating any caller.
- **Phase 3 (US1)**, **Phase 4 (US2)**, **Phase 5 (US3)**: Tests (`T005-T006`, `T014`, `T018`) can be written in parallel as characterization suites; module migrations execute one module at a time with regression `pytest` after each step, shrinking the AST guard allowlist until Phase 6 (`T025`) locks it at zero.
- **Phase 6 (Polish)**: Runs after all 16 modules are migrated.

### Parallel Opportunities

- `T005` and `T006` (US1 characterization tests + AST guard) can be written in parallel.
- `T014` (override tests) and `T018` (escalation path tests) can be written in parallel with `T005-T006` before any production module is migrated.

---

## Implementation Strategy

### MVP First (User Story 1 + Foundational)

1. Complete Phase 1 & Phase 2 (`state_transitions.py`).
2. Write characterization tests (`T005`, `T006`) and migrate the 7 non-override, non-escalation modules (`T007-T013`).
3. Validate US1 independently (`pytest tests/unit/test_state_transitions.py tests/unit/test_state_write_guard.py -q`).

### Incremental Delivery

1. US1 (`T007-T013`) → regression pass after each module.
2. US2 (`T014-T017`) → 4 overrides locked and migrated one by one.
3. US3 (`T018-T024`) → 15 escalation paths locked and migrated one by one.
4. Polish (`T025-T028`) → zero-allowlist AST guard + full CI gates.
