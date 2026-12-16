# Tasks: Stabilize 34 Baseline Test Failures on Master

**Input**: Design documents from `/specs/020-stabilize-baseline-tests/`  
**Prerequisites**: `plan.md` (required), `spec.md` (required), `research.md`, `data-model.md`, `quickstart.md`

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: User Story (`US1`, `US2`, `US3`)

## Phase 1: Setup & Triage (User Story 1 — Priority: P1)

- [x] T001 [US1] Record full 34-failure baseline inventory and classification (`outdated test/fixture`, `real bug`, `environment/Windows`) in `docs/architecture-audit.md`
- [x] T002 [US1] Verify 0 real production bugs require behavior approval in `specs/020-stabilize-baseline-tests/plan.md`

---

## Phase 2: Restore Outdated Test Fixtures & Mocks (User Story 2 — Priority: P2)

### Group 1 — `"Stored workflow definition or execution policy differs"` (16 failures)
- [x] T003 [P] [US2] Update `tests/unit/test_orchestrator.py` to construct `Orchestrator` with modified `WorkflowDefinition` instead of mutating `engine._definition.steps[0]` in-place (8 tests)
- [x] T004 [P] [US2] Update `tests/unit/test_orchestrator_operations.py` to construct `Orchestrator` with modified `WorkflowDefinition` instead of mutating `engine._definition.steps[0]` in-place (8 tests)

### Group 2 — Operator / No-Tests API Cache Drift (11 failures)
- [x] T005 [P] [US2] Call `service._invalidate_runs_cache()` after direct `engine._edit(...)` in `tests/unit/test_no_tests_api.py` (5 tests)
- [x] T006 [P] [US2] Call `service._invalidate_runs_cache()` after direct `engine._edit(...)` in `_force` in `tests/unit/test_operator_controls.py` (6 tests)

### Group 3 — Read-Only `Orchestrator._graph` Property (3 failures)
- [x] T007 [P] [US2] Replace direct `engine._graph = ...` assignment in `tests/unit/test_coverage_s3.py`
- [x] T008 [P] [US2] Replace direct `engine._graph = ...` assignment in `tests/unit/test_test_stages_b3.py`
- [x] T009 [P] [US2] Replace direct `engine._graph = ...` assignment in `tests/unit/test_timeout_escalation_b2.py`

### Group 4 — Singletons (4 failures)
- [x] T010 [P] [US2] Add `pytest.importorskip("fastapi", ...)` guard in `tests/integration/test_direct_concurrency.py` (fixes `tests/unit/test_optional_extras_packaging.py`)
- [x] T011 [P] [US2] Call `service._invalidate_runs_cache()` in `_force_stage` in `tests/unit/test_run_visibility.py`
- [x] T012 [P] [US2] Isolate `test_production_wiring_in_build_demo_wires_integration_and_fails_closed` in `tests/integration/test_branch_ci_merge_flow.py` with a `tmp_path` project without git repo/remote
- [x] T013 [P] [US2] Isolate `test_preflight_blocks_missing_fastapi_with_zero_model_calls` in `tests/integration/test_preflight_wiring_r1.py` from on-disk `projects/myagent.yaml`

---

## Phase 3: Full Quality & Regression Gate (User Story 3 — Priority: P3)

- [x] T014 [US3] Run targeted `pytest` across all 11 stabilized test files and confirm 0 failures
- [x] T015 [US3] Run static gates (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure`)
- [x] T016 [US3] Run full `pytest -q tests/unit tests/integration --ignore=tests/unit/test_branch_integration.py` and confirm 0 unapproved failures
