# Known Issues: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

**Date**: 2026-12-07

## `tests/integration/test_preflight_wiring_r1.py` — Pre-Existing Flaky Race (`ValueError: A run cannot be dispatched recursively`)

### Git Diff Verification
- `git diff master --stat -- src/asf/orchestrator/engine.py tests/integration/test_preflight_wiring_r1.py`: empty (neither file was modified by `015-pre-apply-syntax-gate`).

### Observed Frequency
- **30x Stress Run Under Parallel Load (`test_preflight_checks_the_endpoint_the_first_agent_will_use` alongside `pytest tests/unit -n auto -q`)**:
  - **`master` (`8553b51`, clean detached worktree `MyAgents-master-check`)**: `27 passed, 3 failed` (**3/30 fail rate = 10%**)
  - **Current branch (`015-pre-apply-syntax-gate`, Checkpoint 2)**: `28 passed, 2 failed` (**2/30 fail rate = 6.7%**)
- **Full-Suite (`pytest -n auto --dist loadscope -q`, 3-run sample)**:
  - **`master` (`8553b51`)**: `0/3` failed (`2970 passed, 14 skipped, 481 subtests passed` × 3)
  - **Current branch (`015-pre-apply-syntax-gate`, Checkpoint 2)**: `1/3` failed (Run 1 & Run 3: `3047 passed, 14 skipped, 485 subtests passed`; Run 2: `2 failed, 3045 passed`; `8/8 passed` when run in isolation).

### Root Cause (Pre-Existing Test Race on `master`, Unrelated to `015-pre-apply-syntax-gate`)
- In `tests/integration/test_preflight_wiring_r1.py`, `test_preflight_checks_the_endpoint_the_first_agent_will_use` calls `run = service.start_run(...)` — which spawns a background `_drive_worker(run.id)` thread — and immediately calls `service._drive(run.id)` synchronously on the next line.
- Under `pytest-xdist` / CPU contention, the background worker thread and the synchronous `service._drive(run.id)` call enter `Orchestrator.tick(run_id)` (`src/asf/orchestrator/engine.py:366`) concurrently, raising `ValueError("A run cannot be dispatched recursively")` before `gateway` is called.
- **Status**: Left unmodified in `015-pre-apply-syntax-gate` (out of feature scope); candidate for a separate test-synchronization fix.
