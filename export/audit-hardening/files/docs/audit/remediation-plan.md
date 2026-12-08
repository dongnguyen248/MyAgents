# Remediation plan

Prioritised from the findings in `findings.md`. Nothing here has been implemented: this audit
is read-only, and no fix should start without the owner's approval.

Ordering rule: **stop the bleeding first** (things that lose data or bypass the safety gates),
then make failures visible, then pay down debt.

## Phase 0 — Unblock verification (do this first, it costs little)

| Task | Why first | Acceptance criteria |
|---|---|---|
| P0-1 Provision a Python 3.12 environment matching CI (`pip install -e ".[dev,api,mariadb]" -c requirements.lock`) | Every remediation below needs a green baseline; today nothing can be verified in a 3.11 sandbox (F-09) | `pytest -q -m "not windows_smoke"` runs; `ruff check`, `mypy src`, `bandit` all execute and their results are recorded |
| P0-2 Add a MariaDB instance for local runs (compose file or `ASF_MARIADB_*` pointing at a dev DB) | F-03/F-04 cannot be reproduced without a server | `tests/unit/test_mariadb_store.py` executes instead of skipping |
| P0-3 Re-run this audit's blocked checks (gitleaks, dashboard build) | Confirms no secret and no frontend breakage before touching code | `gitleaks git --redact .` clean; `npm ci && npm run build && npm test` green |

Dependencies: none. Everything else depends on P0-1.

## Phase 1 — HIGH

### P1-1 API authentication (F-01)

- **Change**: a single FastAPI dependency that requires a bearer token on every route except
  `/health`; token generated at first start, stored `0600` beside the settings file, printed by
  `start.ps1` and injected into the dashboard by the dev proxy.
- **Files**: `src/asf/api/app.py`, `src/asf/api/demo.py`, `apps/dashboard` (header), `start.ps1`.
- **Acceptance**: unauthenticated `POST /settings/model`, `POST /approvals/{id}/decision`,
  `POST /runs/{id}/escalation/approve`, `DELETE /projects/{id}` → 401; authenticated → the
  current behaviour; `/health` stays open.
- **Test**: `tests/unit/test_api_auth.py` (see F-01).
- **Depends on**: P0-1.
- **Status (2026-11-27)** — **DONE: pytest 3.12 xanh (chủ dự án xác nhận), manual dashboard pass OK.**
  Shipped: a guard
  middleware (`src/asf/api/auth.py`) instead of a per-route dependency, installed in
  `create_app` only when a token is configured (posture B); the token comes from
  `ASF_OPERATOR_TOKEN` or a generated `0600` file in the data dir and is printed by
  `python -m asf.api.demo` (`start.ps1` launches that module, so it is covered); the dashboard
  sends it as a Bearer header, plus `?token=` on the two SSE paths only (no dev proxy, no
  `/auth/token` route); `/docs`, `/redoc` and `/openapi.json` are behind the token as well;
  there is no disable switch. Acceptance cases: `tests/unit/test_api_auth.py`.

### P1-2 Split run history out of the execution payload (F-03)

- **Change**: append-only `observations(run_id, seq, …)` and `artifact_history(run_id, seq, …)`
  tables plus a migration; `WorkflowExecution` keeps current state and artifact ids; the store
  assembles a run from the row + the append-only tables on read. Interim (if the split is
  scheduled later): cap observations per run, truncate stored test output to a fixed budget, and
  surface the 50 % warning as a run event rather than a log line.
- **Files**: `src/asf/storage/mariadb.py` (schema, `save_execution`, `get_execution`),
  `src/asf/orchestrator/execution.py`, `engine.py` (artifact publishing).
- **Acceptance**: a run with 200 fix rounds and 5 MB of test output saves successfully at a
  4 MB `max_allowed_packet`; read path returns an identical `WorkflowExecution`; per-tick write
  size no longer grows with history.
- **Test**: `tests/unit/test_mariadb_payload_growth.py`; plus a round-trip equivalence test
  against the JSON-store implementation.
- **Depends on**: P0-2. This is the largest item in the plan; it should be its own spec
  (tier L by the repository's own tiering rules — it touches a schema, a store and the
  checkpoint format).
- **Status (2026-11-27)** — **design written, chưa implement, chờ duyệt**:
  `docs/audit/f-03-execution-payload-design.md`. Verified against the code first (whole
  `model_dump_json()` per tick in `save_execution`; `Observation.delivered` mutated in place, so
  the log is append-mostly). The design adds the two tables + counters, a delta write path in one
  transaction with the version guard, dual read/upgrade-on-write for existing rows, lazy data
  migration plus an optional offline script, measurement SQL, a 9-case live-server acceptance
  matrix and a rollback that needs a re-inline script. Needs its own spec number and the §11
  decisions before any code.

### P1-8 Deny-list on repository reads (F-12)

_(Numbered after P1-1…P1-7; added 2026-11-27.)_

- **Change**: the always-denied list (`.env*`, `*.pem`, `*.key`, `.git/`, lock files) already
  guarded change sets; it now also guards reads. `LocalRepository.read_file`, `list_tree` and
  `read_base_file` apply it, read through the no-follow helper (symlinks are never followed, even
  to an ordinary file inside the project), and raise `DeniedPathError` — a `RepositoryError`
  subclass, deliberately not a new gateway error code. The ImplementAgent turns a denied
  `expectedFiles` entry into `REPOSITORY_PATH_DENIED` (non-retryable, `REJECTED`) and any other
  refused read into `REPOSITORY_ERROR`.
- **Files**: `src/asf/tools/ports.py`, `src/asf/tools/local.py`,
  `src/asf/agents/implement/agent.py`.
- **Acceptance**: `.env` is unreadable and absent from the tree; a symlink out of the project and
  an in-root symlink to `.env` are both refused; an ordinary file behaves exactly as before
  (content, size limit, UTF-8 error); a task naming `.env` fails the step with a message and never
  calls the model.
- **Test**: `tests/unit/test_repository_read_guard.py`,
  `tests/unit/test_implement_denied_expected_files.py`.
- **Depends on**: nothing (independent of P0-1/P0-2).
- **Status (2026-11-27)** — **implemented, waiting for pytest 3.12 acceptance.** Read-guard suite
  10/10 on Python 3.11 in-sandbox; the implement-level suite needs 3.12. Known gaps recorded in
  `verification-report.md` §8: non-local repositories (in-memory fake, git-API-backed) have no
  deny filter, and `repomap` swallows a refused read silently by design.

## Phase 2 — MEDIUM

### P1-3 Host/Origin guard (F-02)

- **Change**: `TrustedHostMiddleware` limited to `127.0.0.1`/`localhost` plus an `Origin`
  rejection on unsafe methods when the header is present and not allowlisted.
- **Acceptance**: `Host: evil.example` → 400; `Origin: https://evil.example` on
  `POST /runs/{id}/cancel` → 403; dashboard traffic unaffected.
- **Test**: `tests/unit/test_api_host_guard.py`. **Depends on**: P1-1 (same middleware stack).
- **Status (2026-11-27)** — **DONE: pytest 3.12 xanh (chủ dự án xác nhận), manual dashboard pass OK.**
  Implemented inside the P1-1 guard.
  The host and origin checks are two branches of one middleware rather than
  `TrustedHostMiddleware` plus a separate filter, so the rejections share a shape and stay
  under a single CORS layer; the cases are in `tests/unit/test_api_auth.py`. `Sec-Fetch-Site:
  cross-site` is rejected as well, and a missing `Origin` is still allowed for CLI clients.

### P1-4 Serialise migrations (F-04)

- **Change**: `GET_LOCK('asf_migrations', 30)` around the migration loop, `INSERT … ON DUPLICATE
  KEY UPDATE` for the version row, and a single transaction per migration where DDL allows.
- **Acceptance**: two concurrent `MariaDbExecutionStore()` constructions both succeed and the
  schema ends at the highest version; a crash mid-loop leaves no version recorded.
- **Test**: `tests/unit/test_mariadb_migration_race.py`. **Depends on**: P0-2.
- **Status (2026-11-27)** — **design written, chưa implement, chờ duyệt**:
  `docs/audit/f-04-migrations-atomicity-design.md`. `GET_LOCK` around the block +
  `ON DUPLICATE KEY UPDATE` on the version row; a transaction alone cannot help because MariaDB
  commits DDL implicitly. Lock timeout raises a named error instead of `IntegrityError`. Rollback
  is a plain revert.

### P1-5 Settings file permissions (F-05)

- **Change**: `os.chmod(path, 0o600)` after persist on POSIX; document the keyring alternative;
  keep the masked public view unchanged.
- **Acceptance**: on Linux/macOS the file mode is `0600`; the API still exposes only
  `keyConfigured` + last-4 hint.
- **Test**: `tests/unit/test_model_settings_permissions.py`. **Depends on**: none.
- **Status (2026-11-27)** — **implemented, chờ nghiệm thu pytest 3.12**. Shipped: a shared
  `asf.common.private_file.write_private_text` (created via `os.open(..., 0o600)`, existing file
  tightened, Windows DACL kept from `hosting_tokens.py`), used by `ModelSettings._persist` and by
  `read_or_create_token_file` in `auth.py`; `ModelSettings` also tightens a loose file on load.
  Format and read path unchanged; keyring/encryption stays a documented follow-up.
  **Follow-up (2026-11-27)**: the load-time tightening goes through
  `asf.common.private_file.enforce_private_when_readable`, so a read-only data directory (container
  image, mounted volume) logs exactly one warning per file and the backend still starts; writing
  keeps the raising path, because a credential written world-readable must not pass silently.

### P1-6 Surface observer failures (F-07)

- **Change**: a counted, once-per-run warning event when an observer/notification callback
  raises, plus a counter on `/metrics/overview`; keep the callbacks non-fatal.
- **Acceptance**: raising from a map observer during a run produces exactly one warning event
  and a non-zero counter; the run still completes.
- **Test**: `tests/unit/test_observer_failure_surfaces.py`. **Depends on**: none.
- **Status (2026-11-27)** — **implemented, chờ nghiệm thu pytest 3.12**, with two deviations:
  a **log** warning (one per distinct site/subject/exception type, repeats counted, re-reported
  every 100) instead of a run event, and no `/metrics/overview` counter yet. Wired in
  `changeset_apply`, `changeset_observer._notify`, `local_process` and the metrics-event read in
  `queries`. The new test module runs on 3.11: 4/4 pass.

### P1-7 Paginate `/activity` at the store (F-06)

- **Change**: a store-level activity query ordered by `updated_at` with the limit applied
  before materialising, or an incremental cache keyed by the newest observation id.
- **Acceptance**: `GET /activity?limit=20` on a 1 000-run store reads no more than ~20 runs
  (instrument the fake store's call count); response shape unchanged.
- **Test**: `tests/unit/test_activity_pagination.py`. **Depends on**: P1-2 if the observation
  table moves (do them in the same wave to avoid touching the same code twice).
- **Status (2026-11-27)** — **partly implemented, chờ nghiệm thu pytest 3.12**. Done: filters on
  events, `heapq.nlargest` instead of a full sort (proven equal to the old order, ties included),
  views built only for the survivors; ordering helpers moved to `asf/api/service/activity_order.py`.
  **Not done**: the store-level query and therefore the "≤ 20 runs read" acceptance above —
  events live inside `executions.payload` until P1-2 lands, so this acceptance criterion is
  formally still open and tracked with F-03.

## Phase 3 — LOW / INFO

### P2-1 Reduce structural debt in the two largest modules (F-08)

- **Change**: split `api/service/queries.py` by resource and extract the engine collaborators
  already implied by its docstrings; ratchet `.code-structure-baseline.json` down per wave.
- **Acceptance**: `python3 scripts/check_code_structure.py --baseline .code-structure-baseline.json`
  still reports 0 violations, and the baseline entry count strictly decreases per wave.
- **Test**: the ratchet itself. **Depends on**: P0-1 (to keep the suite green while moving code).

### P2-2 Fail fast on an old interpreter (F-09)

- **Change**: version check in `src/asf/__init__.py` raising a message naming `>=3.12`.
- **Acceptance**: importing `asf` on 3.11 raises `RuntimeError: ASF requires Python 3.12 or
  newer` instead of a traceback about PEP 695 syntax.
- **Test**: `tests/unit/test_interpreter_guard.py`. **Depends on**: none.

### P2-3 Remove the stray patch file (F-10)

- **Change**: delete `muse2api-clipped-prompt.patch` or move it out of the repository.
- **Acceptance**: `git status --porcelain` no longer lists it.

### P2-4 Teams demo operator guard (F-13)

- **Change** (not implemented, finding only): install the F-01 guard in
  `src/asf/integrations/teams/demo.py` (token from `ASF_OPERATOR_TOKEN`, refuse to start without
  one) or, if that demo must stay credential-free, log every request instead of
  `access_log=False`.
- **Acceptance**: an unauthenticated POST to the demo's approval endpoint returns 401, or every
  request appears in the log.
- **Status (2026-11-27)**: **accepted as a finding, deliberately not fixed** — operator-run,
  loopback-only demo entry point; the platform API itself is guarded since P1-1.

### P2-5 Route the remaining project-file reads through the guard (F-14)

- **Change** (not implemented, finding only): the test-impact selection walk
  (`agents/test/selection.py` via `agents/test/agent.py:429-433`) reads project `*.py` files with
  `Path.read_text()` and ignores the F-12 deny list; `tools/provenance.py:113-131` digests dirty
  files (`git status`) with no deny filter; `tools/journal.py:136-150` keeps a base64 copy of every
  file ASF overwrites. Route the selection walk through `RepositoryPort.list_tree`/`read_file`
  (or apply `check_denied_paths` + skip symlinks before each read), skip denied paths in the
  provenance digest, and refuse to journal a denied path.
- **Acceptance**: `.env` and a symlinked `secret.py` are neither read nor digested by those paths;
  ordinary dirty files still produce the same digest; scoped test selection is unchanged for a
  project without denied files.
- **Status (2026-11-27)**: **recorded only** — verified on request (round-9 question 4), no code
  changed. `pre_push_check.py` keeps reading everything on purpose: it *is* the secret scanner.

## Dependency graph

```
P0-1 (py3.12 env) ──┬── P1-1 ── P1-3
                    ├── P1-2 ── P1-7
                    ├── P1-4   (also needs P0-2)
                    ├── P1-5
                    ├── P1-6
                    └── P2-1
P0-2 (MariaDB) ─────┴── P1-2, P1-4
P2-2, P2-3: independent
P1-8 (F-12): independent, shipped
P2-4 (F-13): independent, not scheduled
```

## Suggested sequence (smallest safe batches)

1. **Batch A** — P0-1 … P0-3 (environment, no code change).
2. **Batch B** — P1-1 + P1-3 (one spec: "API trust boundary"). Both touch the app factory.
3. **Batch C** — P1-5 + P1-6 + P2-3 (small, independent, each with its own test).
4. **Batch D** — P1-4 (store open hardening), then P1-2 + P1-7 in one spec (one schema change,
   one reader).
5. **Batch E** — P2-1 (debt waves), P2-2 whenever convenient.

Tiering note: Batch A/C/E items are tier S under `AGENTS.md` ("Work tiering: S / M / L") if kept
to ≤3 production files and ≤50 lines; Batch B is tier M; Batch D is tier L (schema change,
store format, resume compatibility).

## Re-audit triggers

Re-run the corresponding part of this audit when: the execution payload format changes (P1-2),
auth is introduced (P1-1), or the store migrations change (P1-4). Each of those invalidates a
conclusion in `findings.md`.
