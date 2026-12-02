# Quickstart Validation Guide: 013-task-branch-merge-flow

## Prerequisites
- Python `.venv` active (`pytest`, `ruff`, `mypy`, `bandit`, `scripts/check_code_structure.py`)
- Node 22+ in `apps/dashboard` (`npm run build`, `npm test`, `npx eslint src`)
- Isolated temporary Git repositories with a local bare `origin` remote and fake hosting/Teams HTTP transports (no live GitHub/GitLab/Teams calls or paid LLMs required).

## Validation Scenarios

1. **Branch Discovery & Stale-Switch Guard**:
   - Call `GET /projects/{id}/branches` on a temp Git repo (`master` + `feature-x`), detached `HEAD`, and non-Git folder.
   - Verify `TaskForm` renders `<select>` with `currentBranch` pre-selected and discards delayed responses from an earlier project selection.
2. **Working Branch Lifecycle (`asf/<task-slug>-<run-id>`)**:
   - Start run -> creates `asf/<task-slug>-<run-id>` from `targetBranch`; Resume -> reuses existing branch; Retry -> creates new run ID & new branch without overwriting.
3. **Full Gate Order & Failure Isolation**:
   - Local test fail -> stops before push/CI/merge.
   - Working branch push fail -> `PUSH_WORKING_BRANCH_FAILED`, no CI, no merge.
   - CI `0` checks or still `pending` at timeout -> `CI_GATE_MISSING` / `CI_TIMEOUT`, no merge.
   - `targetBranch` drifts during CI -> merges `targetBranch` into working branch, re-runs tests + push + CI, then merges verified SHA into `targetBranch` and pushes `targetBranch` (no PR/MR, no force push).
   - Conflict / dirty tree -> `MERGE_CONFLICT` / `DIRTY_WORKTREE`, target untouched.
   - Merge ok + target push rejected (branch protection / divergence) -> `PUSH_TARGET_FAILED` (no rollback, reports unpushed local merge).
4. **Teams Report & Post-Merge Delivery Failure**:
   - Verify `What / Why / How / Risk` Teams card includes branches, commit SHA, and step statuses with secrets/paths redacted.
   - Simulate Teams webhook HTTP 500 after `merge_target` + `push_target` succeed -> run ends `COMPLETED_WITH_WARNINGS` with `teamsReportStatus = FAILED` and no rollback.

## Quality Gates
```powershell
.\.venv\Scripts\pytest.exe tests/unit/test_branch_integration.py tests/integration/test_branch_ci_merge_flow.py -q
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\ruff.exe check src tests harness
.\.venv\Scripts\ruff.exe format --check src tests harness
.\.venv\Scripts\mypy.exe src --platform linux
.\.venv\Scripts\bandit.exe -c .bandit -r src -q
.\.venv\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
gitleaks git --redact .
npm --prefix apps\dashboard run build
npm --prefix apps\dashboard test
```

## Verification Results

- `.\.venv\Scripts\pytest.exe tests\unit\test_fix_agent.py tests\unit\test_tools_worktree.py tests\integration\test_branch_ci_merge_flow.py -q`: `102 passed` (includes dirty-worktree `FixAgent` base snapshot & no-op rejection tests, plus non-mocked `GitWorktreeWorkspace` branch registration / resume / retry integration test).
- `.\.venv\Scripts\pytest.exe tests\unit\test_branch_integration.py tests\integration\test_branch_ci_merge_flow.py -q`: `19 passed` (includes `ERR_DIRTY_WORKTREE` and `ERR_TARGET_NOT_CHECKED_OUT` main-repo guards).
- `.\.venv\Scripts\pytest.exe tests\unit\test_tools_local.py tests\unit\test_api_demo.py tests\unit\test_test_agent.py -q`: `134 passed` (includes `PYTHONPATH` worktree `src` isolation, `TEST_REPORT.content["text"]` diagnostics, and fixed CRLF / demo project tests).
- `.\.venv\Scripts\ruff.exe check src tests harness`: `All checks passed!`
- `.\.venv\Scripts\ruff.exe format --check src tests harness`: `533 files already formatted`
- `.\.venv\Scripts\mypy.exe src --platform linux`: `Success: no issues found in 230 source files`
- `.\.venv\Scripts\bandit.exe -c .bandit -r src -q`: `0` issues
- `gitleaks git --redact .`: `no leaks found` (473 commits scanned)
- `npm --prefix apps\dashboard test`: `139 pass, 0 fail`
- `.\.venv\Scripts\python.exe scripts\check_code_structure.py --baseline .code-structure-baseline.json`: `19` pre-existing violations (`commands.py`, `queries.py`, `engine.py`, `graph.py`, `local.py`, `worktree.py`); `0` violations in `fix/agent.py`, `fix/compose.py`, `test/agent.py`, `branch_integration.py`, `ci_push_state.py`, `api/demo.py`.
