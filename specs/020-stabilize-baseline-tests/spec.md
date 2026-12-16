# Feature Specification: Stabilize 34 Baseline Test Failures on Master

**Feature Branch**: `020-stabilize-baseline-tests`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description: "Xử lý 34 test đang fail trên master 096e715 (xem docs/architecture-audit.md) để có lưới an toàn tin cậy trước khi refactor. Phân loại từng lỗi: test lỗi thời, bug thật, hay do môi trường/Windows. Nhóm chính: 16 lỗi 'Stored workflow definition or execution policy differs', 10 lỗi operator/no-tests, 3 lỗi Orchestrator._graph không có setter, 5 lỗi lẻ. Thành công: mọi lỗi có nguyên nhân gốc được ghi lại; test pass, hoặc còn fail kèm lý do được tôi duyệt. Ngoài phạm vi: refactor kiến trúc. Nếu là bug thật làm đổi hành vi, hỏi tôi trước khi sửa."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Triage and Classify All 34 Baseline Failures (Priority: P1)

As the project maintainer preparing for architectural refactoring, I want every one of the 34 failing tests on `master` (`096e715`) investigated and classified by root cause (`outdated test/fixture`, `real production bug`, or `environment/Windows issue`) before any code changes are made, so that I have full visibility and can approve any behavior-changing fix.

**Why this priority**: Without root-cause classification, fixing tests blindly risks masking real defects or altering intended production behavior in violation of the project constitution.

**Independent Test**: Produce a complete root-cause inventory covering all 34 failures (16 compatibility/policy, 10 operator/no-tests, 3 `_graph` setter, 5 singletons) with evidence (`file:line` and failure reason) and zero unclassified failures.

**Acceptance Scenarios**:

1. **Given** the 34 baseline test failures on `master` (`096e715`), **When** each failure is diagnosed, **Then** every failure is assigned to exactly one category (`outdated test/fixture`, `real bug`, or `environment/Windows`) with documented root cause.
2. **Given** a failure diagnosed as a `real bug` whose fix would change observable production behavior, **When** triage completes, **Then** the maintainer is asked for explicit approval before any production behavior is altered.

---

### User Story 2 - Restore Outdated Test Fixtures & Mocks (Priority: P2)

As the project maintainer, I want tests that fail solely because their fixtures, mocks, or assertions drifted behind previously approved platform changes (such as workflow definition/policy snapshots, read-only `_graph` property, or updated error messages/guards) updated to match current platform contracts without weakening test coverage or deleting/skipping tests.

**Why this priority**: Resolving test-drift failures (especially the 16 definition/policy mismatch tests, 3 `_graph` setter tests, and outdated operator/no-tests fixtures) eliminates noise from the regression suite while keeping all behavioral assertions intact.

**Independent Test**: Run the targeted test modules (`test_orchestrator.py`, `test_orchestrator_operations.py`, `test_operator_controls.py`, `test_no_tests_api.py`, `test_coverage_s3.py`, `test_test_stages_b3.py`, `test_timeout_escalation_b2.py`) and confirm every updated test passes without deleting, skipping, or relaxing assertions.

**Acceptance Scenarios**:

1. **Given** the 16 tests failing with `"Stored workflow definition or execution policy differs"`, **When** their test fixtures are aligned with the current workflow definition and execution policy contract (or any real `resume_compat` drift is approved and fixed), **Then** all 16 tests pass.
2. **Given** the 3 tests failing with `AttributeError: property '_graph' of 'Orchestrator' object has no setter`, **When** those tests are updated to configure or bind the graph through the supported API instead of mutating `_graph` directly, **Then** all 3 tests pass.
3. **Given** the 10 operator/no-tests failures and 5 singleton failures, **When** outdated test expectations/fixtures are repaired (and approved bug fixes applied), **Then** all 34 tests pass or have an explicitly maintainer-approved waiver with documented reason.

---

### User Story 3 - Enforce Full Quality & Regression Gate (Priority: P3)

As the project maintainer, I want the entire test and static verification suite verified after stabilizing the 34 baseline tests, so that the repository has a clean, trustworthy safety net before starting the import-cycle and `WorkflowExecution` refactors.

**Why this priority**: A clean baseline ensures any future failure during refactoring is immediately attributable to the refactor itself.

**Independent Test**: Execute the full verification suite (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure`, and `pytest`) and observe zero unapproved failures and zero new regressions.

**Acceptance Scenarios**:

1. **Given** all stabilization fixes are applied, **When** `pytest` runs on `tests/unit` and `tests/integration` (excluding `tests/unit/test_branch_integration.py` on Windows as configured), **Then** 0 unapproved failures remain.
2. **Given** all changes are complete, **When** all static gates run, **Then** `ruff check`, `ruff format --check`, `mypy src`, `bandit`, and `check_code_structure` all pass with zero new violations.

---

### Edge Cases

- What happens if one of the 16 `"Stored workflow definition or execution policy differs"` failures turns out to be a genuine regression in `resume_compat` rather than stale test setup? It MUST be flagged as a `real bug` and paused for maintainer approval before modifying production code.
- What happens if a singleton failure (e.g. `PUSH_WORKING_BRANCH_FAILED` or Windows path/process behavior) depends on external git remote state or OS-specific environment? Document the environment dependency and propose an isolated test fixture or approved waiver without deleting/skipping the test.
- How are tests protected against silent weakening? Per Constitution Principle III, no test may be deleted, marked `@pytest.mark.skip`, or have its assertions relaxed just to pass.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Every one of the 34 baseline failing tests on `master` (`096e715`) MUST have its root cause investigated and documented in `docs/architecture-audit.md` (and linked from `specs/020-stabilize-baseline-tests/`) across the four groups:
  - 16 tests failing with `"Stored workflow definition or execution policy differs"`
  - 10 tests in operator controls / no-tests API (`test_operator_controls.py`, `test_no_tests_api.py`)
  - 3 tests failing with `AttributeError: property '_graph' of 'Orchestrator' object has no setter`
  - 5 singleton failures (`test_preflight_wiring_r1.py`, `test_optional_extras_packaging.py`, `test_run_visibility.py`, `PUSH_WORKING_BRANCH_FAILED` failure, and the remaining singleton)
- **FR-002**: Each diagnosed failure MUST be classified into one of three categories: `outdated test/fixture`, `real bug`, or `environment/Windows`.
- **FR-003**: Any failure classified as a `real bug` whose fix changes observable production behavior MUST be batched into a single approval table at the end of `/speckit-plan` for explicit maintainer approval before modifying production code.
- **FR-004**: Outdated tests/fixtures MUST be updated to reflect the current intended platform contract, and environment/Windows-dependent test setups MUST be isolated using local `tmp_path` fixtures (no external network/remote dependencies), without deleting, skipping, or relaxing assertions.
- **FR-005**: Architectural refactoring (such as breaking `asf.api.service` import cycles or consolidating `WorkflowExecution` state transitions) is strictly OUT OF SCOPE for this feature.
- **FR-006**: All changes MUST pass `ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, `scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and `pytest`.

### Key Entities *(include if feature involves data)*

- **Baseline Failure Record**: Represents one of the 34 failing tests with its test identifier, failure group, root cause, classification (`outdated test/fixture` | `real bug` | `environment/Windows`), and resolution status (`fixed` | `approved waiver`).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 34/34 baseline failures have a documented root cause and classification before any implementation edits are made.
- **SC-002**: 100% of the 34 baseline tests either pass or have an explicit maintainer-approved reason to remain failing/waived (0 unapproved failures).
- **SC-003**: 0 tests deleted, 0 new skips added, and 0 new regressions introduced across the remaining ~3,302 passing tests.
- **SC-004**: 100% pass rate across `ruff check`, `ruff format --check`, `mypy src`, `bandit`, and `check_code_structure`.

## Assumptions

- Baseline commit is `master` at `096e715` on Python 3.12 (`E:\develops\JAVA\.venv312\Scripts\python.exe`).
- `docs/architecture-audit.md` will be created to record the 34-failure root-cause inventory and linked from `specs/020-stabilize-baseline-tests/`.
- `tests/unit/test_branch_integration.py` remains excluded on Windows per existing verification convention.

## Clarifications

### Session 2026-12-16

- Q: Where should the root-cause classification table for all 34 baseline test failures be recorded? → A: Create `docs/architecture-audit.md` with the 34-failure table and link it from `specs/020-stabilize-baseline-tests/`.
- Q: How should environment- or Windows-dependent test failures be resolved? → A: Fix environment-dependent test setups using isolated local `tmp_path` fixtures so they pass on Windows.
- Q: When multiple baseline failures are diagnosed as real production bugs that would change observable behavior, how should approval be requested? → A: Batch all diagnosed real bugs into one approval table during `/speckit-plan` before any production edits.
