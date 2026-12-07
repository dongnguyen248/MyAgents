# Quickstart Validation Guide: Fast-Track Task Dispatch & Direct-Branch Delivery

**Feature**: `018-fast-track-task-dispatch`
**Date**: 2026-12-07

This guide lists the runnable validation scenarios proving all acceptance criteria and constitutional gates pass end-to-end. See [data-model.md](./data-model.md) and [contracts/task-dispatch-contract.md](./contracts/task-dispatch-contract.md) for field definitions.

## Prerequisites

- Python virtual environment active with `pytest`, `ruff`, `mypy`, `bandit`
- Node.js / npm installed for `apps/dashboard`
- Local Git available on `PATH`

## Scenario 1: P0 — Branch Tracking & Delivery Mode Mutual Exclusivity

Verify `await-merge` queries the exact run branch and `pull-request` mode never triggers duplicate post-test local merge/push:

```powershell
pytest -q tests/unit/test_hosting_actions.py tests/integration/test_ci_push_state.py
```

**Expected**:
- `await_merge` uses `request.metadata["branchName"]` (`asf/<task>-<run>`) when present, matching `run_pipeline`.
- Completing `await-merge` in `pull-request` mode transitions straight to `COMPLETED` without calling `push_working_branch` or `merge_and_push_target`.

## Scenario 2: US1 — `quick` and `quick-review` Fast-Track Workflows (0 Planning Calls)

```powershell
pytest -q tests/unit/test_fast_track.py tests/integration/test_quick_workflow.py
```

**Expected**:
- `quick` run executes `implement -> test` (plus `CODE_FIX` loop on test failure) with **0** `spec`/`plan`/`task`/`review` LLM calls.
- `quick-review` run executes `implement -> test -> review`; when tests pass and diff is small, `review` records `skipped: true` with **0** review LLM calls.
- Syntax gate, static gate, and secret scan still execute before test/delivery.

## Scenario 3: US2 — `direct-push` End-to-End (Local Bare Remote)

```powershell
pytest -q tests/integration/test_direct_push.py
```

**Expected**:
- Happy path: clean repo on `master` + bare `origin` remote → no `asf/...` branch created, only task-modified files staged and committed, pushed to `origin/master`, remote SHA verified, run `COMPLETED`.
- Wrong branch at pre-flight: repo on `other-branch` while `targetBranch=master` → fails closed (`ERR_TARGET_NOT_CHECKED_OUT`), repo stays on `other-branch`.
- Dirty working tree at pre-flight: fails closed (`ERR_DIRTY_WORKTREE`) before any edits.
- Test failure / cancellation before commit: `RunJournal` reverts all modified files; `git status --porcelain` is empty.
- Push failure after local commit (diverged remote or rejected hook): local commit is **retained** on `master`, run marked `FAILED` with local commit SHA, and Teams notifier is invoked with redacted failure details.

## Scenario 4: US4 — Queue Priority & Per-Project Direct-Mode Serialization

```powershell
pytest -q tests/unit/test_run_queue.py tests/integration/test_direct_concurrency.py
```

**Expected**:
- Within the same lane, queued runs dispatch in order `CRITICAL > HIGH > MEDIUM > LOW` (FIFO within equal priority).
- Two `direct` / `direct-push` runs on the same project never run concurrently; a concurrent run on a different project starts immediately when a global slot is free.

## Scenario 5: Dashboard UI & Full Repository Verification Gates

```powershell
# Python gates
ruff check src tests harness
ruff format --check src tests harness
mypy src
bandit -c .bandit -r src -q
pytest -q
python scripts/check_code_structure.py --baseline .code-structure-baseline.json

# Secrets scan
gitleaks git --redact .

# Dashboard gates
Push-Location apps/dashboard
npm run build
npm test
npm run lint
npm run format:check
Pop-Location
```

**Expected**: All gates pass with zero new violations, zero baseline growth, and zero regressions on historical run loading/resuming (`tests/unit/test_resume_compat.py`).
