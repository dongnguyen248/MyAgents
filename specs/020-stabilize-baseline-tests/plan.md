# Implementation Plan: Stabilize 34 Baseline Test Failures on Master

**Branch**: `020-stabilize-baseline-tests` | **Date**: 2026-12-16 | **Spec**: [spec.md](./spec.md)  
**Input**: Feature specification from `specs/020-stabilize-baseline-tests/spec.md` and audit from [docs/architecture-audit.md](../../docs/architecture-audit.md)

## Summary

Stabilize all 34 failing tests on `master` (`096e715`) so the repository has a clean, reliable test safety net before starting the import-cycle (`asf.api.service`) and `WorkflowExecution` refactors. Investigation shows **0 real production bugs** and **34 outdated test fixtures / missing test isolations** across 4 groups. All fixes are confined to test files (`tests/unit/`, `tests/integration/`) and `docs/architecture-audit.md`.

## Technical Context

**Language/Version**: Python 3.12 (`E:\develops\JAVA\.venv312\Scripts\python.exe`)  
**Primary Dependencies**: `pydantic>=2`, `pyyaml>=6`, `fastapi`, `pytest==9.2.0` (no new dependencies)  
**Storage**: `InMemoryStore` / `InMemoryApprovalRepository` in unit & integration tests  
**Testing**: `pytest` (`tests/unit`, `tests/integration`, ignoring `tests/unit/test_branch_integration.py` on Windows)  
**Target Platform**: Windows 11 (`win32`), Python 3.12  
**Project Type**: Backend platform (`src/asf/`) + tests (`tests/`)  
**Constraints**: Zero production behavior/API/import/schema/workflow-definition changes; zero deleted/skipped/relaxed tests; must pass `ruff`, `mypy`, `bandit`, `check_code_structure`, and `pytest`.

## Constitution Check

- **I. Code Structure & Readability**: Only test files are modified; all helper functions stay small and under `ruff` / `check_code_structure` limits. PASS.
- **II. Security First**: No secrets, tokens, or security-control changes. PASS.
- **III. Verification Gates Before Completion**: Zero deleted, skipped, or relaxed tests; full `ruff`, `mypy`, `bandit`, `check_code_structure`, and `pytest` verification planned. PASS.
- **IV. Git & PR Discipline**: No unsolicited commit or push. PASS.
- **IX. Dependency Minimalism & Scoped Changes**: Zero new dependencies; strictly scoped to the 34 baseline tests (no architectural refactoring). PASS.
- **X. Test-First & Measurable Telemetry**: Restores existing tests without weakening assertions. PASS.
- **XI. Backward Compatibility & Resume Safety**: Zero changes to `src/asf/`, schemas, or workflow definitions. PASS.

## Real-Bug Approval Table (FR-003)

| Failure Group | Count | Real Production Bug? | Behavior Change Needed? | Maintainer Approval |
|---|---:|---|---|---|
| 1. `Stored workflow definition or execution policy differs` | 16 | No (`outdated test/fixture`) | None | N/A |
| 2. Operator / No-Tests API (`409` / `KeyError`) | 11 | No (`outdated test/fixture`) | None | N/A |
| 3. `Orchestrator._graph` has no setter | 3 | No (`outdated test/fixture`) | None | N/A |
| 4. Singletons (`importorskip`, `adopt_orphans`, `branch_ci_merge_flow`, `preflight_wiring_r1`) | 4 | No (`outdated test/fixture` / `isolated tmp_path`) | None | N/A |

## Planned File Changes

1. `docs/architecture-audit.md` — Created (34-failure inventory and classification).
2. `tests/unit/test_orchestrator.py` — Replace post-init `engine._definition.steps[0] = ...` mutations with a helper that constructs `Orchestrator` with the modified `WorkflowDefinition` (8 failures).
3. `tests/unit/test_orchestrator_operations.py` — Replace post-init `engine._definition.steps[0] = ...` mutations with `Orchestrator` construction using the modified `WorkflowDefinition` (8 failures).
4. `tests/unit/test_no_tests_api.py` — Call `service._invalidate_runs_cache()` after `engine._edit(run.id)` in `_parked_run` and direct-edit blocks (5 failures).
5. `tests/unit/test_operator_controls.py` — Call `service._invalidate_runs_cache()` after `engine._edit(run_id)` in `_force` (6 failures).
6. `tests/unit/test_coverage_s3.py`, `tests/unit/test_test_stages_b3.py`, `tests/unit/test_timeout_escalation_b2.py` — Replace direct `engine._graph = ...` assignment with `WorkflowDefinition` / `WorkflowCatalog` setup (3 failures).
7. `tests/integration/test_direct_concurrency.py` — Add `pytest.importorskip("fastapi", ...)` guard to satisfy `test_optional_extras_packaging.py` (1 failure).
8. `tests/unit/test_run_visibility.py` — Call `service._invalidate_runs_cache()` in `_force_stage` (1 failure).
9. `tests/integration/test_branch_ci_merge_flow.py` — Use an isolated `tmp_path` project without a git repo/remote instead of `next(iter(service.list_projects()))` (1 failure).
10. `tests/integration/test_preflight_wiring_r1.py` — Isolate `projects_dir=tmp_path` so on-disk `projects/myagent.yaml` does not override the test's `_MissingFastapiSandbox` setup (1 failure).

## Complexity Tracking

No constitution violations; no production modules touched or split.
