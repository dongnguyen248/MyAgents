# Quickstart & Verification Guide: 009 — Isolated Run Branches and Full-Run Remote Push

## 1. Automated Test Suites

Run Python unit and integration tests inside the virtual environment:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_hosting_actions.py tests/unit/test_hosting_description.py tests/unit/test_hosting_factory.py tests/unit/test_hosting_github.py tests/unit/test_hosting_gitlab.py tests/unit/test_orchestrator_operations.py tests/integration/test_orchestrator_chain.py -q
```

Run Dashboard checks:

```powershell
Push-Location apps/dashboard
npm run build
npm test
npm run lint
Pop-Location
```

## 2. Full Repository Gates (Constitution)

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests harness
.\.venv\Scripts\python.exe -m ruff format --check src tests harness
.\.venv\Scripts\python.exe -m mypy src
.\.venv\Scripts\python.exe -m bandit -c .bandit -r src -q
.\.venv\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
```

## 3. Key End-to-End Verification Scenarios

1. **Isolated Default + Clean Checkout (`SC-001`)**: Create a new git-backed project via `ProjectForm` (defaults to `auto`), leave an uncommitted edit in the primary checkout, complete a run, and verify `git status` in the primary checkout is unchanged.
2. **Multi-Item Sequential Push (`SC-002`)**: Run a 3-item task (modify, delete, rename) and verify the remote branch contains 3 sequential passing commits in order.
3. **Pre-Push Secret / Binary Gate (`FR-013`)**: Include an `.env` file or `>1 MB` / binary file in a later item and verify `0` commits are pushed and the run ends `FAILED`.
4. **Fast-Forward Retry vs Collision (`FR-006`)**: Simulate push failure after 1 commit, retry same run -> succeeds fast-forward; simulate unrelated branch with same name -> fails safely (`FAILED`).
5. **SHA-Matched CI + 2-Min Grace (`FR-017`)**: Return `None` from `pipeline_status(commit_sha=...)` for 60s -> retries; return `UNKNOWN` (`canceled`) -> transitions to `CI_ESCALATED` (`blocked` / `WAITING`).
