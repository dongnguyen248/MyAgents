# Verification report

## 0. Update — remediation Step 0 baseline (2026-11-27)

This section supersedes the "BLOCKED" status of V4–V6 below. Read it before the original
table: the audit could not run any gate; with a rebuilt toolchain, four of the five gates now
run, and only the test suite stays blocked.

Environment: Linux sandbox, working branch `arena/de2d2118-myagents`, HEAD `a2eed49`
(a clone containing a single commit). Every command below was executed exactly as shown; the
result column is the real output, not an expectation.

## 1. Summary table

| # | Check | Command | Result | Status |
|---|---|---|---|---|
| V1 | Interpreter | `python3 -V` | `Python 3.11.2` | INFO |
| V2 | Syntax compile of `src/` | in-process `py_compile` over all 259 files | 259 checked, **3 failures** (3.12-only syntax) | FAIL (expected by `requires-python >=3.12`) |
| V3 | Code-structure ratchet | `python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json` | `0 violation(s), 198 total measured`, exit 0 | **PASS** |
| V4 | Test collection | `pytest tests/unit -q --co` (venv, `PYTHONPATH=src`) | `1230 tests collected, 112 errors` | BLOCKED |
| V5 | Test execution | `pytest tests/unit -q --continue-on-collection-errors` | `2 skipped, 1340 errors` (0 tests executed) | BLOCKED |
| V6 | Targeted approval tests | `pytest tests/unit/test_approval_{service,models,policy}.py` | collection error in `engine.py:44` → `fix_diagnostics.py:222` | BLOCKED |
| V7 | Secret scan (gitleaks) | `gitleaks git --redact .` | binary not present | **NOT RUN** |
| V8 | Secret pattern grep | `grep -E 'sk-…\|ghp_…\|AKIA…\|xox[baprs]-\|PRIVATE KEY'` over changed docs | no match | PASS (weak, see note) |
| V9 | Lint | `ruff check …` | not installed | **NOT RUN** |
| V10 | Format | `ruff format --check …` | not installed | **NOT RUN** |
| V11 | Types | `mypy src` | not installed | **NOT RUN** |
| V12 | SAST | `bandit -c .bandit -r src -q` | not installed | **NOT RUN** |
| V13 | Markdown lint | `markdownlint-cli2` | not installed, no config, no CI step | **NOT RUN** |
| V14 | Dashboard build/tests | `npm ci && npm run build && npm test` | `apps/dashboard/node_modules` absent (0 entries); `npm ci` needs the full lockfile install | **NOT RUN** |
| V15 | Live MariaDB behaviour | — | no MariaDB server in this sandbox | **NOT RUN** |
| V16 | Git state | `git status --porcelain \| wc -l`, `git log --oneline -3` | 542 pending entries; one commit (`a2eed49`) | INFO |

## 2. Detail

### V2 — Syntax compile

```
checked 259 files; failures: 3
  src/asf/agents/loading.py -> line 78
  src/asf/api/agent_connections.py -> line 80
  src/asf/orchestrator/fix_diagnostics.py -> line 222
```

Errors: PEP 695 type-parameter syntax (`def _load_prompt_pair[T](...)`) in `loading.py` and
`agent_connections.py`; PEP 701 (backslash inside an f-string expression) in
`fix_diagnostics.py`. `pyproject.toml` declares `requires-python = ">=3.12"`, and CI pins
3.12, so the code is consistent with its contract; the failure is environmental.

### V3 — Code-structure ratchet (the one meaningful static gate I could run)

```
$ python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json
0 violation(s), 198 total measured
exit=0
```

The script is stdlib-only (`ast` + `json`), which is why it runs on 3.11. It re-measured 198
existing violations against a baseline of 222 entries and found **no new or worsened**
violation. This is the only automated quality gate that could be executed here.

### V4–V6 — Tests are blocked by the interpreter, not by the code

```
$ PYTHONPATH=src /tmp/auditvenv/bin/python -m pytest tests/unit -q --co
1230 tests collected, 112 errors in 10.78s

$ ... pytest tests/unit -q --continue-on-collection-errors
2 skipped, 1340 errors in 69.07s (0:01:09)
```

Error histogram (from the collection output): 110 `SyntaxError` (82 from
`fix_diagnostics.py:222`, 27 from `loading.py:78`, 1 from `harness/harness2/recursion.py:198`),
2 `ModuleNotFoundError`. Because `asf.orchestrator.engine` imports `fix_diagnostics` at module
level (`engine.py:44`), every test that touches the orchestrator — which is nearly all of them,
including the approval tests — fails at import.

Setup used: a throw-away venv at `/tmp/auditvenv` (outside the repository) with
`pydantic 2.14.4, pyyaml, jsonschema, pytest 9.2.0, pytest-timeout, fastapi, httpx, pymysql`
installed from the public index. The venv was removed after the run; nothing was added to the
project's dependency files.

**Interpretation**: this is *not* evidence that tests fail. It is evidence that the suite
cannot be executed on 3.11. On 3.12 (CI's job `python`) the same suite is the project's
existing gate; I could not reproduce that here, so no test result is claimed anywhere in this
audit.

### V7–V13 — Static security and lint gates

- `gitleaks`: not installed (`command -v gitleaks` → empty). CI runs it (`secrets-scan` job,
  pinned 8.30.1). **Not run here.**
- Pattern grep over the files I touched in this audit: a heuristic only. It cannot see git
  history, does no entropy analysis, and does not read `.gitleaks.toml`. **Not equivalent to
  gitleaks.**
- `ruff`, `mypy`, `bandit`, `markdownlint`: none installed; the project pins them in the
  `dev` extra and CI enforces them. **Not run here.**

### V14 — Dashboard

`apps/dashboard/node_modules` has 0 entries, so `npm run build` / `npm test` need a
`npm ci` install first (node 22 in CI). I did not install it: it is a large dependency tree and
the audit does not require it. **Not run.**

### V15 — Database behaviour

Findings F-03 (payload growth) and F-04 (migration race) are code-reading conclusions. No
MariaDB instance was available, so neither was reproduced against a real server. Both are
labelled with that limitation in `findings.md`.

### V16 — Working tree

`git status --porcelain` reports 542 entries in this clone, and `git log --oneline -3` shows a
single commit (`a2eed49`). This clone is not a full history of the project; anything about
history or blame is therefore out of scope for this audit.

## 3. Coverage and limitations (explicit)

| Area | Depth | Notes |
|---|---|---|
| `src/asf/orchestrator/` (6.7 kLOC) | Deep on `engine.py` dispatch, `quality_routing.py`, `fix_diagnostics.py`, `run_lifecycle.py`, `gate_ops.py`, `code_loop.py`; light on `ci_push_state.py`, `ai_review*.py`, `preflight_port.py` (read at signature level only) | Findings F-03, F-07 come from here |
| `src/asf/api/` (12.2 kLOC) | Route table and middleware read line by line; `model_settings.py` persistence read; `service/queries.py` activity path read; the rest of `queries.py` (1 282 lines) and `demo.py` (1 126 lines) only skimmed | Findings F-01, F-02, F-05, F-06 |
| `src/asf/storage/` | `mariadb.py` read in full for schema/migrations/transactions | F-03, F-04 |
| `src/asf/tools/` | `local.py` (env, spawn, timeout), `local_process.py` (cancellation, rlimits), `changeset_apply.py` (path safety) read in depth | Clean; sandbox strengths documented |
| `src/asf/agents/` (12.8 kLOC) | `artifact_review/verdict.py` stagnation logic read; the 8 agent implementations and `_shared/*` were **not** audited line by line | Possible stale findings |
| `harness/`, `evaluation/` | Not audited | Out of scope for this pass |
| `apps/dashboard/src` (72 TS + 51 TSX files) | Not audited | Needs a separate frontend pass |
| `contracts/`, `workflow-definitions/` | Schemas and the workflow definition inspected for structure only | |
| Tests | 256 files / 67 kLOC — read for layout and helpers, not audited | Cannot execute here |

## 4. What would be needed for full verification

1. Python 3.12 interpreter + `pip install -e ".[dev,api,mariadb]"` → run
   `pytest -q -m "not windows_smoke"` (CI parity) and `ruff`/`mypy`/`bandit`.
2. A MariaDB 10.11+ instance (or `docker compose`) to reproduce F-03 and F-04, and to run
   `tests/unit/test_mariadb_store.py`.
3. `npm ci` in `apps/dashboard` for the frontend pass.
4. `gitleaks 8.30.1` (the CI pin) for a real secret scan including history.

## 5. Remediation Step 0 — baseline capture (2026-11-27)

Attempted on the same checkout (`arena/de2d2118-myagents`), same branch, no source change.

### 5.1 Python 3.12 could not be provisioned — blocked upstream

| Attempt | Command | Result |
|---|---|---|
| Native | `python3 -V`, `command -v python3.12 python3.13 uv pipx` | `Python 3.11.2`; no 3.12/3.13, no uv, no pyenv/conda/docker/podman |
| uv bootstrap | `python3 -m venv /tmp/boot && /tmp/boot/bin/pip install uv` | `uv 0.13.13` installed from PyPI |
| Managed interpreter | `uv python install 3.12` | `error: Failed to install cpython-3.12.16 … invalid peer certificate: UnknownIssuer` |
| Same, with the sandbox CA | `SSL_CERT_FILE=/usr/local/share/ca-certificates/e2b-ca.crt uv python install 3.12` | `tls handshake eof` |
| Direct fetch of the release asset | `curl -I -L https://github.com/astral-sh/python-build-standalone/releases/download/...` | `302` to `objects.githubusercontent.com`, then `curl: (35) SSL_ERROR_SYSCALL` |

Root cause: GitHub release assets redirect to `objects.githubusercontent.com`, which this
sandbox's network policy does not allow (only `github.com`, `codeload.github.com`,
`api.github.com`, `registry.npmjs.org`, `pypi.org`, `files.pythonhosted.org` are reachable).
No container runtime is available either. **No Python 3.12 could be installed here.**

### 5.2 What was then run — a Python 3.11 venv with the pinned tools

`/tmp/v311` (outside the repository), created with
`python3 -m venv` + `pip install pydantic pyyaml "jsonschema[format]" pytest pytest-timeout
pytest-cov pytest-xdist fastapi httpx pymysql ruff mypy bandit types-PyYAML`.
Versions installed: **ruff 0.17.6** (repo pins 0.17.4), **mypy 2.4.1** (matches pin),
**bandit 1.9.4** (matches pin), pytest 9.2.0.

| Gate | Command | Result | Status |
|---|---|---|---|
| Code-structure ratchet | `python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json` | `0 violation(s), 198 total measured`, exit 0 | **PASS** |
| Ruff lint | `/tmp/v311/bin/ruff check src tests harness` | `All checks passed!`, exit 0 | **PASS** |
| Ruff format | `/tmp/v311/bin/ruff format --check src tests harness` | `625 files already formatted` | **PASS** |
| Mypy | `/tmp/v311/bin/mypy src` | `Success: no issues found in 259 source files` | **PASS** |
| Bandit | `/tmp/v311/bin/bandit -c .bandit -r src -q` | exit 0, no findings; one informational note: `nosec encountered (B105) … src/asf/evaluation/service.py:34` | **PASS** (with note) |
| Tests | `PYTHONPATH=src /tmp/v311/bin/python -m pytest tests/unit -q` | collection fails: `1230 tests collected, 112 errors`, every file blocked | **BLOCKED** |

Caveats that matter:

- `mypy` parses with its own parser targeting `python_version = "3.12"` from `pyproject.toml`,
  so its success is meaningful for the type layer even on a 3.11 interpreter.
- `ruff` and `bandit` are source-level tools; their pass is equally independent of the
  interpreter used to launch them.
- The test suite is **not** runnable on 3.11: `tests/unit/conftest.py` imports
  `asf.models.map_tap`, whose import chain reaches `asf.orchestrator.engine` →
  `asf.orchestrator.fix_diagnostics`, and `fix_diagnostics.py:222` uses PEP 701 f-string
  syntax that 3.11 cannot parse. Per-file runs confirm it (`test_contracts.py` → 39 errors,
  `test_approval_models.py` → 12, `test_workflow_definition.py` → 31).
- No test passed or failed, so this run says **nothing** about test correctness. The CI job
  `python` (3.12) remains the only place the suite has actually executed.

### 5.3 Pre-existing failures

None can be listed: the suite never executed. Any statement about failing tests would be an
invention. Outstanding: provision 3.12 (a machine with network access to GitHub release
assets, a container runtime, or a pre-installed interpreter) and re-run
`pytest -q -m "not windows_smoke"` to obtain the true baseline.

### 5.4 Reproducing this baseline

```bash
python3 -m venv /tmp/v311
/tmp/v311/bin/pip install pydantic pyyaml "jsonschema[format]" pytest pytest-timeout \
    pytest-cov pytest-xdist fastapi httpx pymysql ruff mypy bandit types-PyYAML
python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json
/tmp/v311/bin/ruff check src tests harness
/tmp/v311/bin/ruff format --check src tests harness
/tmp/v311/bin/mypy src
/tmp/v311/bin/bandit -c .bandit -r src -q
PYTHONPATH=src /tmp/v311/bin/python -m pytest tests/unit -q   # blocked on 3.11
```

## 6. Remediation Step 1 — API trust boundary (2026-11-27)

Scope: F-01 + F-02 only, under the five decisions recorded in
`docs/audit/api-trust-boundary-design.md` §6. F-03 is not started.

### 6.1 What changed

| File | Change |
|---|---|
| `src/asf/api/auth.py` (new) | `GuardPolicy`, `install_api_guard`, `header_token`, `token_matches`, `read_or_create_token_file`, `_enforce_private`, `resolve_operator_token`, `prepare_operator_token` |
| `src/asf/api/server_config.py` (new) | `server_run_options(port)` — loopback bind + `access_log=False`; the token travels in a URL on the two SSE paths, so an access log would persist it |
| `src/asf/api/app.py` | `create_app(service, *, guard=None)` installs the guard **before** `CORSMiddleware`, so CORS stays outermost and preflight never reaches the guard |
| `src/asf/api/demo.py` | resolves a token before `uvicorn.run` (env, else generated `0600` file), prints the banner line, serves with `server_run_options` |
| `src/asf/api/sandbox_diagnostics.py` | reuses `header_token`/`token_matches`; observed codes stay 401 (missing) / 403 (invalid) |
| `apps/dashboard/src/services/api/httpApi.ts` | Bearer header on both `fetch` sites; `?token=` on the two `EventSource` URLs |
| `tests/unit/test_api_auth.py` (new) | the §4 cases of the design plus map-route coverage, preflight, CORS on 400/401/403, `?token=` rejected off-path, token-file modes |
| `apps/dashboard/README.md`, `apps/dashboard/.env.example`, `docs/RUNBOOK.md` | `VITE_OPERATOR_TOKEN` step |

### 6.2 What was actually run here (Python 3.11.2)

| Gate | Command | Result |
|---|---|---|
| Structure ratchet | `python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json` | `0 violation(s), 198 total measured`, exit 0 |
| Lint | `/tmp/v311/bin/ruff check src tests harness` | All checks passed |
| Format | `/tmp/v311/bin/ruff format --check src tests harness` | 628 files already formatted |
| Types | `/tmp/v311/bin/mypy src` | Success, 261 source files |
| SAST | `/tmp/v311/bin/bandit -c .bandit -r src -q` | exit 0; the three PEP 695 files parse-fail on 3.11 (pre-existing), one `nosec B105` note |
| Guard probe | scripted `TestClient` over a synthetic `FastAPI` app loading `auth.py` by path | 40/40 checks pass |

The probe is not a substitute for the repo suite: it exercises `auth.py` and `server_config.py`
directly, because importing `asf.api.app` on 3.11 dies in `fix_diagnostics.py:222` (PEP 701
f-string) before any test runs.

### 6.3 Not verified here — must be checked on 3.12

1. `pytest tests/unit/test_api_auth.py -q`
2. `pytest tests/integration/test_diagnostics_security_v4.py -q`
3. `pytest tests/unit tests/integration -q`

Until (1)–(3) are green on the operator's machine, F-01/F-02 stay "implemented, not accepted".

### 6.4 Dashboard client (run here, dependencies installed with `npm ci` — lockfile untouched)

| Check | Command | Result |
|---|---|---|
| Types | `npx tsc --noEmit` | exit 0 |
| Lint | `npx eslint src` | exit 0 |
| Format | `npx prettier --check src/services/api/httpApi.ts` | clean (12 other files were already unformatted before this change) |
| Unit tests | `npm test` | 164/164 pass |
| Build | `npm run build` | 185 modules, built in 2.08 s |

The first attempt failed 5 of the 164 tests with `Cannot read properties of undefined (reading
'VITE_OPERATOR_TOKEN')`: `node --experimental-strip-types` does not provide `import.meta.env`,
which the runner only tolerated because nothing read it there before. Fixed by reading it
through an optional `env?.` access; the suite is green afterwards.

Still **not** run: the manual browser pass (start the demo, set `VITE_OPERATOR_TOKEN`, watch the
activity feed and live map stream, press one mutating action). That needs a 3.12 interpreter on
the operator's machine.

### 6.5 Remaining risks

- **Access log**: only `demo.py` is pinned to `access_log=False` via `server_run_options`; a
  custom embedder that calls `uvicorn.run(create_app(service), ...)` itself must do the same.
- **Token in shell history**: `ASF_OPERATOR_TOKEN=... python -m asf.api.demo` writes the token
  to shell history; the generated-file path avoids that.
- **`?token=` breadth**: limited by path allowlist, but any future proxy that logs full URLs
  in front of the API would capture it. There is no such proxy in the repo today.
- **Old dashboard tab**: rotating the token (delete the file, restart) breaks open tabs until
  they reload with the new value.
- **Teams demo** (`integrations/teams/demo.py`) has its own app and was not touched; it was not
  in scope for F-01/F-02 as reported.

## 7. Round 2 — F-05, F-07, F-06 implemented; F-03, F-04 designed (2026-11-27)

### 7.1 Acceptance of round 1 (F-01/F-02)

The operator ran the three commands on Python 3.12 and reported **all green**; the number of
tests was not included in the report, so this document does not quote one. The manual dashboard
pass (backend + `VITE_OPERATOR_TOKEN`, activity feed, live map, one mutating action) was also
reported as done and working. F-01 and F-02 are therefore **done** rather than "implemented".

### 7.2 `access_log` sweep — every place that serves HTTP

| Site | Uses `server_run_options`? | `access_log` |
|---|---|---|
| `src/asf/api/demo.py:1121` — `uvicorn.run(...)` for the dashboard API | **yes** (guard + `access_log=False`) | off |
| `asf serve` (`src/asf/cli/__init__.py:31-37`) | delegates to `asf.api.demo.main()` | off (same path) |
| `start.ps1` | launches `python -m asf.api.demo` | off (same path) |
| `src/asf/integrations/teams/demo.py:213` | **no** — but passes `access_log=False` inline and is a *different* app (`asf.integrations.teams.workflow.create_app`, no query-token streams) | off |
| `tests/**` (`TestClient`, `ThreadingHTTPServer` fixtures) | n/a — no server is served | n/a |
| `harness/`, `scripts/`, `.github/workflows/` | none found (grep for uvicorn/hypercorn/gunicorn/waitress/aiohttp/`http.server`) | n/a |

No third entry point serves the ASF dashboard API. The Teams demo is a separate application; it
already disables the access log and has **no operator guard at all** — out of scope for F-01/F-02,
flagged here so it is not forgotten.

### 7.3 What changed

| File | Change |
|---|---|
| `src/asf/common/private_file.py` (new, 94 lines) | `write_private_text` (created with `os.open(..., 0o600)`), `enforce_private` (POSIX chmod / Windows DACL, moved out of `hosting_tokens.py`) |
| `src/asf/api/model_settings.py` | `_persist` writes through the helper; a loose file is tightened when loaded |
| `src/asf/api/hosting_tokens.py` | its three private helpers replaced by the shared ones (behaviour unchanged) |
| `src/asf/api/auth.py` | same helpers instead of a local copy of the 0600 logic |
| `src/asf/common/observer_report.py` (new, 68 lines) | one WARNING per distinct (site, subject, exception type), counted, re-reported every 100 |
| `src/asf/tools/changeset_apply.py` | four DEBUG sites → counted WARNING (make/start/end/reject observer) |
| `src/asf/tools/changeset_observer.py` | `_notify`'s silent drop of a map observer's exception, and the diff-queue scheduler's, → counted WARNING |
| `src/asf/tools/local_process.py` | dispatch / worker / map-callback DEBUG sites → counted WARNING |
| `src/asf/api/service/activity_order.py` (new, 34 lines) | `activity_source_id`, `newest_first` (`heapq.nlargest`, documented equal to the old full sort) |
| `src/asf/api/service/queries.py` | `list_activity` filters on events and materialises views only for the survivors; metrics-event read reports instead of `pass` |
| `tests/unit/test_model_settings_permissions.py` (new) | 0600 on write, loose file tightened on load and on save, content preserved, hosting tokens still 0600 |
| `tests/unit/test_observer_failure_surfaces.py` (new) | one WARNING, apply completes, repeats counted, 100th re-reported, queued observer isolated |
| `tests/unit/test_activity_pagination.py` (new) | 14 old-vs-new equivalence cases, tie order, limit>count, dedupe, view-count |
| `docs/audit/f-03-execution-payload-design.md` (new, tier L) | schema, write/read path, lazy data migration, measurement SQL, 9-scenario acceptance, rollback, sizes, open questions |
| `docs/audit/f-04-migrations-atomicity-design.md` (new) | `GET_LOCK` + `ON DUPLICATE KEY UPDATE`, DDL-autocommit risk, live-server test plan, rollback, open questions |

### 7.4 What was actually run here (Python 3.11.2)

| Check | Command | Result |
|---|---|---|
| Structure ratchet | `python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json` | `0 violation(s), 197 total measured` |
| Lint | `/tmp/v311/bin/ruff check src tests harness` | All checks passed |
| Format | `/tmp/v311/bin/ruff format --check src tests harness` | 631 files already formatted |
| Types | `/tmp/v311/bin/mypy src` | Success, 262 source files |
| SAST | `/tmp/v311/bin/bandit -c .bandit -r src -q` | exit 0 |
| F-07 tests | `pytest tests/unit/test_observer_failure_surfaces.py` (copy outside `tests/`, 3.11) | **4 passed** |
| F-05 helper probe | `private_file` imported by path | fresh file `0600`, loose `0644` → `0600`, content preserved |
| F-06 logic probe | the new `list_activity` body over stubs, 14 criteria | **14/14 identical to the old query**, views built only for the survivors |

Not runnable here, by construction: `test_model_settings_permissions.py` and
`test_activity_pagination.py` import `asf.api.*`, and `asf/api/agent_connections.py:80` uses
PEP 695 (`type Profile = ...`) — the module cannot even be parsed on 3.11. The probes above cover
the same logic without the package import chain, but they are **not** the pytest modules.

Ratchet note: `queries.py` gained lines and initially broke its grandfathered 1229-line entry; the
ordering helpers were moved to their own module and two docstrings trimmed, so the entry is back
under its baseline without touching the baseline file.

### 7.5 Operator acceptance commands (3.12)

```bash
pytest tests/unit/test_model_settings_permissions.py -q
pytest tests/unit/test_observer_failure_surfaces.py -q
pytest tests/unit/test_activity_pagination.py -q
pytest tests/unit tests/integration -q
```

F-05, F-06 and F-07 stay "implemented, not accepted" until these are green. The 5th case for
F-06's original acceptance criterion (a store-level query serving `limit` from SQL) cannot pass
before F-03; it is tracked there.

### 7.6 Remaining risks introduced in this round

- **F-06 is a partial fix**: `_runs()` still loads every run, so latency on a large MariaDB store
  is unchanged until F-03's tables exist. The change cuts the view/sort cost, not the load.
- **Log volume**: the reporter is process-local and resets on restart; a failure that recurs once
  per start still logs once per start. Intended (operator should see it), but worth knowing.
- **`private_file` now also runs `chmod` on every model-settings load**, so a read-only data dir
  would raise where it previously did not. `ModelSettings.__init__` does not catch it — if that
  matters for container images with a read-only `/data`, the call needs a guard (open question).
  **Closed in §8.1 (A3)**: the load path now warns once per file and starts normally.
- **Windows DACL path is untested here** (no Windows in the sandbox); it is the same code
  `hosting_tokens.py` already shipped, just relocated.

## 8. Round 3 — F-12 read guard, project-folder validation, F-13 recorded (2026-11-27)

### 8.1 What changed

| Item | Change | Files |
|---|---|---|
| A1 (F-12) | Repository reads obey the always-denied list and never follow symlinks: `read_file`, `list_tree` and `read_base_file` raise `DeniedPathError(RepositoryError)`; the no-follow reader is `_safe_open.read_contained_nofollow_bytes`; denied paths and symlinks are absent from the tree | `src/asf/tools/ports.py`, `src/asf/tools/repository_read.py` (new), `src/asf/tools/local.py` |
| A1 (caller) | A task file on the denied list fails the step as `REPOSITORY_PATH_DENIED` (non-retryable, `REJECTED`) and any other refused read as `REPOSITORY_ERROR`; no new gateway error code, no file content in the message | `src/asf/agents/implement/agent.py` |
| A2 | `create_project` / `update_project` refuse a `repository.path` that is missing, a file, relative, unreadable, the filesystem root or the user's home — `ValueError` → HTTP 422; projects without a path are untouched | `src/asf/api/service/profile_checks.py` (new), `src/asf/api/service/commands.py` |
| A3 | Loading `ModelSettings` from a read-only data directory logs one warning per file instead of raising; writing still raises | `src/asf/common/private_file.py`, `src/asf/api/model_settings.py` |
| B | F-12 and F-13 recorded; F-03/F-04 marked approved with the owner's answers (no implementation) | `docs/audit/findings.md`, `remediation-plan.md`, `f-03-…-design.md`, `f-04-…-design.md` |
| C | One E2E test: real git folder → `create_project(path=…)` → scripted code loop → implement reads an existing file → change set lands in the run's worktree, project folder untouched | `tests/integration/test_e2e_implement_reads_real_file.py` (new) |

Tests added/changed: `tests/unit/test_repository_read_guard.py` (new, 10 cases),
`tests/unit/test_implement_denied_expected_files.py` (new, 3 cases),
`tests/unit/test_project_path_validation.py` (new, 12 functions / 13 cases),
`tests/unit/test_model_settings_permissions.py` (one case appended),
`tests/unit/test_api_service.py` (**one existing test edited**: `test_project_view_exposes_workspace_fields`
used the non-existent `/srv/proj-3`, now `str(tmp_path)` — a fake absolute path cannot survive A2).

The ratchet stayed at baseline by moving the new code into new modules
(`repository_read.py`, `profile_checks.py`) instead of growing `local.py` and `commands.py` past
their baseline entries (960 and 781 code lines).

### 8.2 What was actually run here (Python 3.11.2, `/tmp/v311`)

| Command | Result |
|---|---|
| `python scripts/check_code_structure.py --baseline .code-structure-baseline.json` | `0 violation(s), 197 total measured`, exit 0 — baseline file untouched (`git diff` shows only the earlier round's shrink) |
| `ruff check src tests harness` | `All checks passed!` |
| `ruff format --check src tests harness` | `640 files already formatted` |
| `mypy src` | `Success: no issues found in 266 source files` |
| `bandit -c .bandit -r src -q` | exit 0; one pre-existing `nosec` note on `src/asf/evaluation/service.py:34` |
| `pytest tests/unit/test_repository_read_guard.py` (copied outside the repo tree so the 3.12-only `tests/conftest.py` import chain is not pulled in) | **10 passed** |

Scratch probes (not repository tests, run with `PYTHONPATH=src` on 3.11): the
`read_file`/`list_tree`/`read_base_file` matrix (denied, symlink-out, symlink-in, missing, normal),
the A2 path matrix (blank, absent, missing, file, relative, root, home, valid) and the A3
warning-once behaviour (two loads of an unreadable-mode file → one WARNING, no exception, mode
unchanged).

### 8.3 Not verified here — needs the operator's 3.12 machine

Everything below imports `asf.api.*` / `asf.orchestrator.*`, which cannot be collected on 3.11
(F-09), so **none of these numbers exist yet**:

```bash
pytest tests/unit/test_implement_denied_expected_files.py -q     # 3 cases
pytest tests/unit/test_project_path_validation.py -q             # 13 cases (12 + one parametrized pair)
pytest tests/unit/test_repository_read_guard.py -q               # same 10 cases, inside the real tree
pytest tests/unit/test_model_settings_permissions.py -q          # existing 5 + the new read-only case
pytest tests/integration/test_e2e_implement_reads_real_file.py -q # 1 case, marked slow + git
pytest tests/unit tests/integration -q
```

The E2E test is the one most likely to need a nudge: it asserts (a) the run reaches `COMPLETED`
with the first six workflow steps, (b) the implement prompt contains
`<<<FILE: calculator.py>>>` and the original body, (c) `worktrees/p1/<run-id>/calculator.py` holds
the implemented body, (d) the project folder still holds the original body with a clean
`git status`. If (a) fails, the workflow definition's step names/approvals have shifted; if (c)
fails, the worktree root moved.

### 8.4 Risks and gaps recorded, not fixed

- **Non-local repositories have no deny filter.** Only `LocalRepository` reads a disk folder;
  `InMemoryRepository` (fakes/tests) and any future git-API-backed adapter would need the same
  rule. `WorkspaceRepository` simply delegates.
- **`repomap` swallows a refused read** (`except Exception: continue`). Deliberate for a map, but it
  means a repository-map failure is not a signal.
- **`ensure_allowed` runs before `resolve_within`**, so a denied *and* escaping path reports the
  deny reason first. The path in the message comes from `check_denied_paths` and is not redacted
  (a path is not a secret; the content never appears).
- **A2 is create/update-only.** A stored project whose folder disappeared still loads; the run then
  fails at the sandbox with the existing "working directory" error, and `read_file` reports
  `FileNotFoundInRepository`. No re-validation on load, by design. **Consequence to decide on**: an
  update merges the stored profile, so editing *any* field of a project whose folder vanished
  returns 422 until the operator fixes or clears the path. Visible rather than silent — a decision
  question, not a defect.
- **Refusing `$HOME` is a policy choice.** An operator who deliberately runs ASF as a user whose
  home *is* the projects root would be blocked — flagged as a decision question, not a bug report.
- **Windows**: the symlink branch of `is_listable`/`read_contained_nofollow_bytes` is untested here
  (no Windows in the sandbox); the no-follow reader itself is pre-existing code used by
  `provenance.py`.

### 8.5 F-03 / F-04 status

Approved on paper only (spec **016** for F-03): no schema, no migration, no store code in this
round. Their acceptance still needs a real MariaDB and the auto-skipping marker described in the
approval records.
