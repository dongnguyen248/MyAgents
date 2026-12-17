# Data Model: Remove Service Package Runtime Import Cycles

**Feature**: `021-remove-service-import-cycles`  
**Date**: 2026-12-17

No persistent data models, database tables, API contracts, or workflow schemas are added or modified by this refactor.

## Module Dependency Structure

- **Leaf Shared Module (`src/asf/api/service/_shared.py`)**:
  - Owns `logger`, `MetricsProtocol`, `ProjectExistsError`, `ProjectNotFoundError`, `ProjectConflictError`, `_PROJECT_ID_PATTERN`, `COMPLEX_REQUIREMENT_CHARS`, `SPLIT_REQUIREMENT_CHARS`, `_EPOCH`, status/step mapping constants, `_ZERO_AGENT_METRICS`, `_EMPTY_OVERVIEW`, `_DECISIONS`, `_iso`, `_parse_iso`, `_camelize`.
  - Depends only on Python standard library and `asf.contracts.models.ActivityEvent`. Has **0** imports from `asf.api.service.*`.
- **Service Submodules (`commands.py`, `driver.py`, `queries.py`, `escalation_ops.py`, `now_activity.py`)**:
  - Import shared definitions from `asf.api.service._shared` and sibling submodules directly (`asf.api.service.now_activity`, `asf.api.service.run_selection`) without importing `asf.api.service` (`__init__.py`).
- **Package Entrypoint (`src/asf/api/service/__init__.py`)**:
  - Imports shared symbols from `asf.api.service._shared` and mixins (`CommandsMixin`, `DriverMixin`, `QueriesMixin`, `DiscoveryWatchMixin`, `approval_settings_view`) at the top of the file with 0 `# noqa: E402` suppressions.
  - Exposes `FactoryService` and re-exports all existing symbols (`__all__` plus shared helpers/constants).
