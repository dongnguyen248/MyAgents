# CI Feedback Loop — 10-Minute Operator Verification Guide

## 1. Prerequisites
1. A test repository on GitHub or GitLab with a minimal CI workflow (e.g. `pytest -q`).
2. Tokens:
   - Read-only verification (`allowRetrigger: false`): GitHub `actions:read`, `checks:read` or GitLab `read_api`.
   - With Retrigger enabled (`allowRetrigger: true`): GitHub `actions:write` or GitLab `api`.
3. Project profile configured with `repository.targetBranch` and `configuration.ci`:
   ```yaml
   configuration:
     ci:
       maxCiFixAttempts: 2
       maxCiRetriggers: 2
       allowRetrigger: false
       autoFixPipelineConfig: false
   ```

## 2. Automated Opt-In Smoke Test
Run against a real test repository (skipped by default):
```powershell
$env:ASF_RUN_SMOKE = "1"
$env:ASF_SMOKE_REPO_OWNER = "<org>"
$env:ASF_SMOKE_REPO_NAME = "<repo>"
$env:ASF_SMOKE_COMMIT_SHA = "<failing-commit-sha>"
$env:GITHUB_TOKEN = "<token>"
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_ci_cassettes_a7.py -k smoke
```

## 3. Manual End-to-End Check (~10 min)
1. Create a task that intentionally breaks a unit test in the test branch.
2. Observe run reaching `TESTING` (passes or skipped local) -> pushes branch -> CI fails on GitHub/GitLab.
3. Verify `CI_REPORT` artifact is created with clickable `pipelineUrl`, `classification: CODE`, and `classificationReason`.
4. Verify run transitions via `CI_FIX` into `CODE_FIX` without burning `max_fixes` review budget, fixes the test, re-pushes, and merges on green CI.
