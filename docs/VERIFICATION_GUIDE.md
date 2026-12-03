# 5-Minute Sandbox Python Verification Guide

This guide lets an operator verify that the ASF sandbox uses the project `.venv` (instead of system/Conda Python) and that **Retest** reloads configuration cleanly.

## 1. Run `scripts/doctor.py`

```powershell
.\.venv\Scripts\python.exe scripts/doctor.py --project myagent --projects-dir .\projects
```

Expected JSON output (paths redacted if secret-like; `fastapi`, `httpx`, `pymysql`, `pytest` all `true`):

```json
{
  "projectId": "myagent",
  "configuration": {
    "sandboxPython": "backend"
  },
  "interpreter": "E:\\develops\\JAVA\\MyAgents\\.venv\\Scripts\\python.exe",
  "interpreterSource": "backend",
  "pythonVersion": "3.13.5",
  "modules": {
    "fastapi": true,
    "httpx": true,
    "pymysql": true,
    "pytest": true
  },
  "warnings": []
}
```

If `warnings` mentions Conda/system Python or any module is `false`, set `configuration.sandboxPython: "backend"` (or the absolute path to `.venv\Scripts\python.exe`) in `projects/<id>.yaml`.

## 2. Read the Dashboard `EnvDiagnostics` Card

When a run stops at `*_ESCALATED` with `ENV_FAILURE` or `PROVIDER_UNREACHABLE`:
- **Interpreter**: shows the resolved path plus a source badge (`sandboxPython`, `backend`, or `PATH`).
- **Missing modules**: rendered as warning chips (`badge-warn`) alongside a copyable `pip install -e ".[dev,api,mariadb]" -c requirements.lock` command.
- **Run diagnostics**: clicks `GET /projects/{project_id}/sandbox/diagnostics` to re-probe live without starting a run.
- **Raw output**: collapsed under `<details><summary>Raw output</summary>` in a scrollable monospace block.

## 3. Confirm `.venv` Is Used After **Retest**

After updating `projects/<id>.yaml` and clicking **Retest** (`POST /runs/{run_id}/escalation/retest`), check the run's Activity Feed / observations for:
1. `CONFIG_REFRESHED`: records `before` → `after` for `sandboxPython`.
2. `SANDBOX_PREFLIGHT_OK`: records `metadata.interpreter` pointing to `.venv\Scripts\python.exe` and `metadata.interpreterSource` (`backend` or `sandboxPython`).
