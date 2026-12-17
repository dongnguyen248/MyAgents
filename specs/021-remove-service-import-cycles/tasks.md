---

description: "Task list for removing runtime import cycles in asf.api.service"
---

# Tasks: Remove Service Package Runtime Import Cycles

**Input**: Design documents from `/specs/021-remove-service-import-cycles/`  
**Prerequisites**: `plan.md` (required), `spec.md` (required), `research.md`, `data-model.md`, `quickstart.md`

**Organization**: Tasks are grouped by user story and follow test-first governance (`.specify/memory/constitution.md` Principle X): write failing behavior-locking tests first, extract the leaf shared module, rewire imports, and verify all static and runtime gates.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: User Story (`US1`, `US2`)

---

## Phase 1: Setup & Behavior-Locking Tests

**Purpose**: Lock the required cycle-free import behavior and backward-compatibility guarantees before modifying `src/asf/api/service/`.

- [x] T001 Create `tests/unit/test_service_import_cycles.py` with tests asserting: (1) zero AST/import cycles between `src/asf/api/service/__init__.py` and sibling submodules, (2) zero `# noqa: E402` comments in `src/asf/api/service/__init__.py`, (3) fresh-subprocess imports of `commands`, `driver`, `queries`, `queue`, `discovery_watch`, `escalation_ops`, `now_activity` before `asf.api.service` succeed with exit code 0, and (4) all public/shared symbols re-exported from `asf.api.service` preserve identity with `asf.api.service._shared` and `logger.name == "asf.api.service"`
- [x] T002 Run `pytest -q tests/unit/test_service_import_cycles.py` and confirm the new cycle/`E402` assertions fail before refactoring

---

## Phase 2: Foundational Leaf Module

**Purpose**: Create the dependency-light leaf module that owns shared service types, exceptions, constants, logger, and pure formatting helpers.

- [x] T003 Create `src/asf/api/service/_shared.py` containing `logger`, `MetricsProtocol`, `ProjectExistsError`, `ProjectNotFoundError`, `ProjectConflictError`, `_PROJECT_ID_PATTERN`, `COMPLEX_REQUIREMENT_CHARS`, `SPLIT_REQUIREMENT_CHARS`, `_EPOCH`, status/step mapping constants, `_ZERO_AGENT_METRICS`, `_EMPTY_OVERVIEW`, `_DECISIONS`, `_iso`, `_parse_iso`, and `_camelize` with zero imports from `asf.api.service.*`

**Checkpoint**: `src/asf/api/service/_shared.py` imports cleanly in isolation with zero sibling dependencies.

---

## Phase 3: User Story 1 - Order-Independent Package & Submodule Imports (Priority: P1) 🎯 MVP

**Goal**: Eliminate all runtime circular imports between `src/asf/api/service/__init__.py` and its submodules so imports sit at the top of `__init__.py` with zero `# noqa: E402` suppressions.

**Independent Test**: Run `pytest -q tests/unit/test_service_import_cycles.py` (subprocess order-independent import checks, AST cycle check, and `E402` check).

- [x] T004 [P] [US1] Update `src/asf/api/service/commands.py` to import shared symbols from `asf.api.service._shared` instead of `asf.api.service`
- [x] T005 [P] [US1] Update `src/asf/api/service/driver.py` to import `_TERMINAL_STAGES` and `logger` from `asf.api.service._shared` instead of `asf.api.service`
- [x] T006 [P] [US1] Update `src/asf/api/service/queries.py` to import shared symbols from `asf.api.service._shared` and import `now_activity` / `run_selection` directly from `asf.api.service.now_activity` and `asf.api.service.run_selection` instead of `asf.api.service`
- [x] T007 [P] [US1] Update `src/asf/api/service/escalation_ops.py` to import `ProjectNotFoundError` from `asf.api.service._shared` instead of `asf.api.service`
- [x] T008 [P] [US1] Update `src/asf/api/service/now_activity.py` to import `_iso` from `asf.api.service._shared` instead of `asf.api.service`, and update `src/asf/api/service/discovery_watch.py` to import `logger` from `asf.api.service._shared` (verified `src/asf/api/service/queue.py` has no root import)
- [x] T009 [US1] Update `src/asf/api/service/__init__.py` to import shared symbols from `asf.api.service._shared`, move `approval_settings_view`, `CommandsMixin`, `DiscoveryWatchMixin`, `DriverMixin`, and `QueriesMixin` imports to the top of the file, and remove all `# noqa: E402` suppressions (depends on T003–T008)
- [x] T010 [US1] Run `pytest -q tests/unit/test_service_import_cycles.py` and confirm all order-independent import, cycle-free, and zero-`E402` checks pass

**Checkpoint**: User Story 1 is complete; all `asf.api.service` submodules import cleanly in any order with zero cycles and zero `# noqa: E402`.

---

## Phase 4: User Story 2 - Backward-Compatible Public Imports & Test Patching (Priority: P1)

**Goal**: Verify every existing import path from `asf.api.service` and every monkeypatch target across unit and integration tests resolves identically with zero behavior changes.

**Independent Test**: Run `pytest -q tests/unit/test_service_import_cycles.py` re-export identity checks plus `tests/unit/test_map_routes.py`, `tests/unit/test_api_service.py`, and `tests/unit/test_api_demo.py`.

- [x] T011 [US2] Verify re-exports in `src/asf/api/service/__init__.py` (`__all__`, shared constants, exceptions, `MetricsProtocol`, `logger`, `_iso`, `_parse_iso`, `_camelize`) match original object identities and pass `tests/unit/test_service_import_cycles.py`
- [x] T012 [US2] Run targeted service & patching tests (`tests/unit/test_api_service.py`, `tests/unit/test_api_demo.py`, `tests/unit/test_map_routes.py`, `tests/unit/test_workflow_status_truthful.py`) and confirm 0 failures

**Checkpoint**: User Stories 1 and 2 both pass independently with full backward compatibility.

---

## Phase 5: Polish & Full Verification Gates

**Purpose**: Confirm all repository static and full test gates pass with zero regressions.

- [x] T013 Run `ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, and `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`
- [x] T014 Run `pytest -q tests/unit tests/integration --ignore=tests/unit/test_branch_integration.py` and confirm 0 failures without committing or pushing

---

## Dependencies & Execution Order

- **Phase 1 (T001–T002)** → **Phase 2 (T003)** → **Phase 3 (T004–T008 in parallel, then T009–T010)** → **Phase 4 (T011–T012)** → **Phase 5 (T013–T014)**.
- **MVP Scope**: Completing Phases 1–3 (`T001`–`T010`) eliminates all runtime import cycles and `# noqa: E402` suppressions; Phases 4–5 confirm full compatibility and gate compliance.
