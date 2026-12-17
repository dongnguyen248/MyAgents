# Feature Specification: Remove Service Package Runtime Import Cycles

**Feature Branch**: `021-remove-service-import-cycles`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description: "Loại bỏ 2 vòng import runtime giữa asf/api/service/__init__.py với commands.py và driver.py, để việc sắp xếp lại import không gây ImportError. Thành công: không còn vòng import trong package; bỏ được các \"# noqa: E402\" liên quan; mọi đường import cũ từ asf.api.service vẫn dùng được, kể cả chỗ test đang patch. Ngoài phạm vi: đổi logic nghiệp vụ, đổi tên symbol."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Order-Independent Package & Submodule Imports (Priority: P1)

As a maintainer or automated tool reordering imports in the service package, importing any module inside the service package in any order (package root first or submodule first, or running import-sorting tools) succeeds without raising `ImportError` or relying on late-import placement.

**Why this priority**: Runtime circular imports between the service package entrypoint and its submodules make module initialization fragile and force manual `# noqa: E402` suppressions to keep imports at the bottom of the entrypoint.

**Independent Test**: Import each submodule of the service package directly in a fresh interpreter before importing the package root, and verify zero `ImportError` exceptions and zero `# noqa: E402` suppressions remain in the service package entrypoint.

**Acceptance Scenarios**:

1. **Given** a fresh Python process, **When** `commands`, `driver`, `queries`, `discovery_watch`, or `approval_context` is imported before or alongside the service package root, **Then** initialization completes with no `ImportError` or partially initialized module errors.
2. **Given** standard import ordering at the top of the service package entrypoint, **When** lint and formatting checks run, **Then** no `# noqa: E402` suppressions are needed or present in `src/asf/api/service/__init__.py`.
3. **Given** a dependency-cycle check across the service package, **When** module import edges are inspected, **Then** zero import cycles exist between `asf.api.service` submodules and `asf.api.service.__init__`.

---

### User Story 2 - Backward-Compatible Public Imports & Test Patching (Priority: P1)

As an existing caller or test suite, every existing import path from `asf.api.service` and every monkeypatch target on `asf.api.service` or its submodules continues to resolve to the exact same symbols and affect runtime execution identically.

**Why this priority**: Removing circular imports must not break external callers, internal imports, or existing unit/integration tests that patch symbols on `asf.api.service` or its submodules.

**Independent Test**: Run the full existing test suite and import checks verifying that every symbol previously exported or accessed from `asf.api.service` remains accessible and patchable with unchanged runtime behavior.

**Acceptance Scenarios**:

1. **Given** existing callers importing `FactoryService`, error classes, protocols, or helper symbols from `asf.api.service`, **When** those imports execute, **Then** every symbol resolves under its exact existing name with identical behavior.
2. **Given** existing tests that monkeypatch attributes or collaborators on `asf.api.service` or its submodules, **When** those tests execute, **Then** patching takes effect identically and all tests pass without modifying test expectations.

---

### Edge Cases

- What happens when an automated formatter or import sorter moves all module imports to the top of `src/asf/api/service/__init__.py`? Initialization must remain valid with zero runtime errors.
- What happens when a submodule is imported standalone (e.g., in an isolated unit test) without importing `asf.api.service` first? It must load cleanly without depending on `__init__.py` having already executed.
- What happens when a test patches a shared helper or constant on `asf.api.service` vs on the submodule where a method runs? Behavior must remain consistent with existing test suites.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The service package (`asf.api.service`) MUST have zero runtime import cycles between `__init__.py` and its submodules (`commands.py`, `driver.py`, and sibling service submodules).
- **FR-002**: All imports in `src/asf/api/service/__init__.py` MUST be placed cleanly at standard top-of-file import positions without any `# noqa: E402` suppressions.
- **FR-003**: Every existing import path from `asf.api.service` (including `FactoryService`, `MetricsProtocol`, `ProjectConflictError`, `ProjectExistsError`, `ProjectNotFoundError`, and any internal/test-imported symbols) MUST remain available under the exact same names and module paths.
- **FR-004**: Existing test monkeypatching targets on `asf.api.service` and its submodules MUST continue to work without changing test behavior or relaxing assertions.
- **FR-005**: The refactoring MUST NOT alter business logic, public APIs, data schemas, workflow definitions, or symbol names.
- **FR-006**: All repository quality gates (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure`, and `pytest`) MUST pass with zero new regressions.

### Key Entities *(include if feature involves data)*

- **Service Package Entrypoint (`asf.api.service.__init__`)**: Aggregates and re-exports `FactoryService`, exceptions, protocols, and shared types for external callers.
- **Service Submodules (`commands.py`, `driver.py`, `queries.py`, `discovery_watch.py`, `approval_context.py`)**: Provide cohesive capabilities composed into `FactoryService` without importing back from `__init__.py` at module import time.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Import-graph inspection of `src/asf/api/service/` reports 0 runtime import cycles involving `__init__.py`, `commands.py`, or `driver.py` (down from 2).
- **SC-002**: `src/asf/api/service/__init__.py` contains 0 `# noqa: E402` comments (down from 5).
- **SC-003**: Importing every submodule under `asf.api.service` in a fresh Python process in any order succeeds with 0 `ImportError` failures.
- **SC-004**: 100% of existing unit and integration tests and static quality gates (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure`) pass with zero behavior changes or test relaxations.

## Assumptions

- Shared types, exceptions, protocols, and helper utilities currently defined in `src/asf/api/service/__init__.py` and imported by `commands.py`, `driver.py`, or sibling submodules can live in a dedicated shared submodule within `src/asf/api/service/` and be re-exported from `src/asf/api/service/__init__.py` without changing any public or test-visible import paths.
- Adding new third-party dependencies, renaming symbols, or changing business logic is explicitly out of scope.
