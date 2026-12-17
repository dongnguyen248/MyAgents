# Research: Remove Service Package Runtime Import Cycles

**Feature**: `021-remove-service-import-cycles`  
**Date**: 2026-12-17

## Findings from Codebase Inspection

### 1. Root Cause of Runtime Import Cycles
Inspection of `src/asf/api/service/` revealed that `__init__.py` defines shared types, exceptions, constants, logger, and helper functions (`lines 42-240`) and then imports the four `FactoryService` mixins and `approval_settings_view` at `lines 244-248` using `# noqa: E402` suppressions:
- `src/asf/api/service/approval_context.py` (`approval_settings_view`)
- `src/asf/api/service/commands.py` (`CommandsMixin`)
- `src/asf/api/service/discovery_watch.py` (`DiscoveryWatchMixin`)
- `src/asf/api/service/driver.py` (`DriverMixin`)
- `src/asf/api/service/queries.py` (`QueriesMixin`)

Five submodules import back from `asf.api.service` (`__init__.py`):
1. `commands.py` (`lines 26-37`): `_DECISIONS`, `_PROJECT_ID_PATTERN`, `_TERMINAL_STAGES`, `COMPLEX_REQUIREMENT_CHARS`, `SPLIT_REQUIREMENT_CHARS`, `MetricsProtocol`, `ProjectConflictError`, `ProjectExistsError`, `ProjectNotFoundError`, `_iso`.
2. `driver.py` (`lines 22-25`): `_TERMINAL_STAGES`, `logger`.
3. `queries.py` (`lines 18-38`): `_AGENT_STATUS_MAP`, `_APPROVAL_STEP_IDS`, `_APPROVAL_TYPES`, `_DASHBOARD_STEP_IDS`, `_EMPTY_OVERVIEW`, `_EPOCH`, `_PRIORITIES`, `_RESULT_STATUS_MAP`, `_STEP_ID_BY_STAGE`, `_STEP_ID_BY_STEP_ID`, `_TASK_STATUSES`, `_TERMINAL_STAGES`, `_WORKFLOW_TYPES`, `_ZERO_AGENT_METRICS`, `MetricsProtocol`, `_camelize`, `_iso`, `now_activity`, `run_selection`.
4. `escalation_ops.py` (`line 54`): lazy `from asf.api.service import ProjectNotFoundError`.
5. `now_activity.py` (`line 45`): `from asf.api.service import _iso`.

### 2. Design Decision: Extract Leaf Module `src/asf/api/service/_shared.py`
- **Decision**: Move the shared definitions currently at `src/asf/api/service/__init__.py:42-240` into `src/asf/api/service/_shared.py`, update `commands.py`, `driver.py`, `queries.py`, `escalation_ops.py`, and `now_activity.py` to import from `asf.api.service._shared` (and update `queries.py` to import directly from `asf.api.service.now_activity` and `asf.api.service.run_selection` rather than `from asf.api.service import now_activity, run_selection`), and re-export all shared symbols at the top of `src/asf/api/service/__init__.py` alongside the mixin imports without `# noqa: E402`.
- **Rationale**:
  - `_shared.py` matches the repository's existing internal-module naming convention (`src/asf/agents/_shared/`).
  - `_shared.py` has zero imports from `asf.api.service.*`, guaranteeing a strict DAG (`__init__.py` -> mixins -> `_shared.py`).
  - Moving `~198` lines out of `src/asf/api/service/__init__.py` (currently 643 lines) also brings `__init__.py` below the 500-line file limit in `check_code_structure.py`.
  - Every public and internal symbol previously importable from `asf.api.service` remains re-exported identically.
- **Alternatives Considered**:
  1. *Lazy imports inside methods*: Would still leave `escalation_ops.py`-style workarounds and prevent top-level type checking/clean module boundaries. Rejected.
  2. *Merging mixins back into `__init__.py`*: Would recreate a >3,000-line monolith violating file/class size limits. Rejected.

### 3. Test Patching & Compatibility Check
- `batch_search` across `tests/` for `(setattr|patch)\([^)]*asf\.api\.service` found only `tests/unit/test_map_routes.py` patching `asf.api.service.map_publisher._file_trust.release`, which is unaffected.
- Re-exporting all shared symbols in `asf.api.service/__init__.py` ensures any caller or test importing from `asf.api.service` resolves the exact same class/function/constant objects.
