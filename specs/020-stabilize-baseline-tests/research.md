# Research: Stabilize 34 Baseline Test Failures (`020-stabilize-baseline-tests`)

See [docs/architecture-audit.md](../../../docs/architecture-audit.md) for the complete 34-failure inventory.

## Findings & Design Decisions

### Decision 1 — Group 1 (16 tests): Construct `Orchestrator` with the modified `WorkflowDefinition`
- **Rationale**: `Orchestrator.__init__` compiles `WorkflowCatalog` and registers contract keys in `_by_contract`. Mutating `engine._definition.steps[0]` in-place after construction leaves `_by_contract` stale, so `_load()` fails `match_contract(run.definition)`. Updating the 16 tests to construct `Orchestrator` with the desired `WorkflowDefinition` (via a small test helper) tests the real public constructor path without touching production code.
- **Alternatives considered**: Making `Orchestrator._definition` mutable or recomputing `_by_contract` on every read — rejected because it weakens immutability and is an architectural change outside spec scope.

### Decision 2 — Group 2 (11 tests) & Singleton #32 (`test_run_visibility.py`): Invalidate `FactoryService` cache in test-only `_force` / `_parked_run` / `_force_stage` helpers
- **Rationale**: Those test helpers bypass `FactoryService` and mutate `engine._edit(run.id)` directly while `FactoryService._runs_cache` is warm. Calling `service._invalidate_runs_cache()` right after `engine._edit(...)` in those test helpers mirrors what `FactoryService._operator_call` does in production.
- **Alternatives considered**: Disabling `_runs_cache` globally in `FactoryService` — rejected because it alters production behavior.

### Decision 3 — Group 3 (3 tests): Replace `engine._graph = ...` with `WorkflowCatalog` / `WorkflowDefinition` construction
- **Rationale**: `_graph` is a read-only `@property` returning `active.graph`. Constructing `Orchestrator` with the intended `WorkflowDefinition` (or binding a compiled workflow in `_catalog` for the test) avoids assigning to a read-only property while keeping assertions identical.
- **Alternatives considered**: Adding a setter on `Orchestrator._graph` — rejected as a production API change outside spec scope.

### Decision 4 — Group 4 (4 singletons)
- **#31 (`test_optional_extras_packaging.py`)**: Add `pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")` (matching sibling integration tests) to `tests/integration/test_direct_concurrency.py`.
- **#33 (`test_branch_ci_merge_flow.py`)**: Register an isolated `tmp_path` project without a git repo/remote instead of `next(iter(service.list_projects()))`.
- **#34 (`test_preflight_wiring_r1.py`)**: Isolate `projects_dir=tmp_path` (or inspect exact preflight/drive interaction) so on-disk `projects/myagent.yaml` does not override the test's `_MissingFastapiSandbox` setup.

### Real Production Bugs Found
- **None (0/34)**: Every failure is caused by test-fixture drift or missing test isolation. No production code behavior changes are required.
