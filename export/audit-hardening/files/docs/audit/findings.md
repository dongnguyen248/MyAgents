# Findings

Audit date: 2026-11-27 (branch `arena/de2d2118-myagents`, HEAD `a2eed49`).
Severity: CRITICAL / HIGH / MEDIUM / LOW / INFO. Confidence: High / Medium / Low.

No CRITICAL finding was confirmed. 14 findings: 3 HIGH, 6 MEDIUM, 3 LOW, 2 INFO.

Every finding below was read from the code in this checkout. Where a claim could not be
reproduced at runtime (no Python 3.12 interpreter, no MariaDB, no `node_modules`), the
finding says so and stays classified as a code-level risk rather than an observed failure.

---

## F-01 — The dashboard API has no authentication or authorization

- **Severity**: HIGH · **Confidence**: High
- **Module**: `src/asf/api/`
- **Evidence**:
  - `src/asf/api/app.py:219-228` — `create_app()` builds the `FastAPI` app and adds exactly
    one middleware, `CORSMiddleware`. No `Depends(...)`, no `Security(...)`, no auth
    middleware, no API-key check anywhere in the file.
  - Route table contains 39 state-changing/reading routes in `app.py` alone, plus
    `src/asf/api/escalation_routes.py` (6), `src/asf/api/map_routes.py` (2),
    `src/asf/api/sandbox_diagnostics.py` (1). None of them declares a security dependency.
  - Destructive/privileged routes: `POST /approvals/{approval_id}/decision` (`app.py:344`),
    `POST /runs/{run_id}/escalation/approve` (`app.py:138`), `DELETE /projects/{project_id}`
    (`app.py:329`), `PUT /settings/model` (`app.py:388`), `POST /runs` (`app.py:427`).
- **Reproduction scenario**: with the backend running (`python -m asf.api.demo`, bound to
  `127.0.0.1`), any local process or any local user account can run
  `curl -X POST http://127.0.0.1:PORT/runs/<id>/escalation/approve` and approve a human
  gate, or `curl -X PUT http://127.0.0.1:PORT/settings/model -d '{"provider":"custom",
  "baseUrl":"http://attacker"}'` to redirect every agent's model traffic. No credential is
  required at any point.
- **Root cause**: the trust model is "loopback only, one operator". It is enforced only by
  the bind address (`src/asf/api/demo.py:1117` `host="127.0.0.1"`, `start.ps1:24`) and by a
  CORS allowlist of two `localhost` origins (`app.py:224-226`). Binding is configuration, not
  an access control.
- **Impact**: on a shared workstation (or any machine where a lower-privileged process runs)
  the approval gates, model settings — including the provider API key — and run lifecycle
  are exposed. The gates are the platform's only defence against an agent's changes reaching
  a branch, so bypassing them defeats the design's stated purpose.
- **Recommended solution**: add a shared-secret/token dependency on the mutating routes (or
  on all routes), generated at first start and stored beside the settings file; keep the
  loopback bind as defence in depth. If a full authn layer is out of scope, at minimum add a
  startup-generated token that the dashboard sends in a header and that `start.ps1` prints.
- **Suggested verification test**: `tests/unit/test_api_auth.py` — start the app with the
  auth dependency enabled, assert 401 without the header and 200 with it on
  `/settings/model`, `/approvals/{id}/decision`, `/runs/{id}/escalation/approve`.
- **Status (2026-11-27)**: **DONE — pytest 3.12 xanh (chủ dự án xác nhận, số test không nêu);
  manual dashboard pass đã làm, OK**. `src/asf/api/auth.py` (`install_api_guard`, `GuardPolicy`,
  `token_matches`) is installed inside `create_app` before `CORSMiddleware`; the demo resolves a
  token before `uvicorn.run` (`ASF_OPERATOR_TOKEN`, else a generated `0600` file) and prints it.
  Posture B, `/docs` + `/openapi.json` + `/redoc` behind the token, no disable switch. In-sandbox
  evidence: guard behaviour on a synthetic FastAPI app (40/40 checks, 3.11), ruff/format/mypy/
  bandit/ratchet green, dashboard `tsc`/`eslint`/`npm test` (164/164)/`npm run build` green; the
  real suite and the browser pass ran on the operator's 3.12 machine —
  `docs/audit/verification-report.md` §6.

---

## F-02 — No Host/Origin validation; body-less POST routes are cross-site callable

- **Severity**: MEDIUM · **Confidence**: Medium (code-level); not executed
- **Module**: `src/asf/api/app.py`
- **Evidence**:
  - CORS is the only origin control (`app.py:222-228`): `allow_origins` is a two-entry
    `localhost` allowlist. CORS governs whether a browser may *read* a response; it does not
    stop a "simple" cross-site request from being sent.
  - Routes that mutate state and take no body at all: `POST /runs/{run_id}/tick`
    (`app.py:441`), `/cancel` (`:450`), `/retry` (`:459`), `/resume` (`:468`), `/drive`
    (`:506`). A cross-site `<form method="POST">` or `fetch(..., {mode:'no-cors'})` with
    `text/plain` reaches these without a preflight.
  - No `TrustedHostMiddleware` and no manual `Host`/`Origin` check in the app factory.
- **Reproduction scenario**: operator visits an attacker page while the backend runs; the page
  posts to `http://127.0.0.1:PORT/runs/<known-id>/cancel`. The browser sends it (simple
  request), the server executes the state change, and the page cannot read the reply — the
  side effect still happened. DNS rebinding additionally defeats the "read" restriction,
  because the browser then treats the API as same-origin and no `Host` check rejects it.
- **Root cause**: the origin/host threat model was not implemented; only the CORS response
  headers were configured.
- **Impact**: an unattended dashboard session can be steered (cancel/resume/retry runs, spend
  model budget) by a malicious web page. Combined with F-01 it needs no credential.
- **Recommended solution**: add `TrustedHostMiddleware` restricted to `127.0.0.1`/`localhost`
  and reject requests whose `Origin` is present and not in the allowlist, for POST/PUT/DELETE.
- **Suggested verification test**: `tests/unit/test_api_host_guard.py` — assert 400/403 for
  `Host: evil.example` and for `Origin: https://evil.example` on `POST /runs/{id}/cancel`.
- **Status (2026-11-27)**: **DONE — pytest 3.12 xanh (chủ dự án xác nhận), manual dashboard pass
  đã làm, OK**, shipped with F-01 in the same guard (`src/asf/api/auth.py`): `Host` outside the
  loopback allowlist → 400, foreign `Origin` or `Sec-Fetch-Site: cross-site` on an unsafe method
  → 403 (missing `Origin` is allowed, so non-browser clients keep working). Deviation from the
  recommendation above: a hand-written middleware instead of `TrustedHostMiddleware`, because the
  host and origin checks must share one rejection shape and sit under the same CORS layer. The
  cases live in `tests/unit/test_api_auth.py` rather than a separate `test_api_host_guard.py` —
  one module per middleware, not per symptom. In-sandbox evidence: 400/403/401 shapes and CORS
  headers on the synthetic app probe.

---

## F-03 — One execution row holds the whole run, and it grows without bound

- **Severity**: HIGH · **Confidence**: High (code + the module's own warning)
- **Module**: `src/asf/storage/mariadb.py`, `src/asf/orchestrator/engine.py`
- **Evidence**:
  - `mariadb.py:295-320` (`_check_payload_size`) documents the failure mode verbatim: "A
    single execution payload holds every artifact (including CODE text and test output) plus
    all observations and results, so a long run grows it monotonically; past
    `max_allowed_packet` the save itself fails. The structural fix is splitting observations
    and artifact history into append-only tables — proposed, not yet built."
  - The only mitigation is a one-time `logger.warning` at 50 % of the cap
    (`mariadb.py:311-320`); nothing prevents crossing it.
  - `save_execution` re-serialises and writes the whole payload on every checkpoint
    (`mariadb.py:454-490`), so cost per tick is O(total run size), not O(delta).
  - The payload is built from `WorkflowExecution.model_dump_json()` (`mariadb.py:437`, `:456`),
    which includes `artifacts`, `artifact_history` and `observations` (see `engine.py`
    `_event`, `_publish_artifacts`).
- **Reproduction scenario**: a long code-loop run (many fix rounds, large test output) passes
  half the server's `max_allowed_packet` (16 MB default, 64 MB in recent MariaDB). The next
  `save_execution` raises an OperationalError from the server; the tick transaction rolls
  back (`mariadb.py:417-433`) and the run cannot persist further progress. Nothing in the
  code path degrades gracefully (no truncation, no archival, no 413-style surfaced error).
- **Root cause**: the checkpoint format is a single JSON document per run; growth is
  additive and unbounded by design.
- **Impact**: a long-lived run becomes unsavable — effectively a data-loss/availability
  failure for exactly the most expensive runs. Also a write-amplification cost on every tick.
- **Recommended solution**: implement the split the docstring already proposes: append-only
  `observations` and `artifact_history` tables keyed by `(run_id, sequence)`, keeping the
  `executions` payload to the current state plus artifact ids. Interim mitigation: cap
  observation count per run, truncate stored test output, and surface the 50 % warning in the
  dashboard instead of only the log.
- **Suggested verification test**: `tests/unit/test_mariadb_payload_growth.py` — build a run
  whose payload exceeds a small `max_allowed_packet` stub and assert the documented behaviour
  (currently: save failure; target: save succeeds because history is out-of-row).
- **Status (2026-11-27)**: **design written, not implemented — awaiting approval.**
  `docs/audit/f-03-execution-payload-design.md` (tier L): schema for `execution_observations`
  and `execution_artifact_history` plus two counters on `executions`; write path that appends the
  delta and updates only the `delivered` marks; dual read + upgrade-on-write so pre-migration rows
  and in-flight runs keep working; lazy data migration (no eager SQL JSON surgery) plus an
  optional offline script; size-measurement SQL; a 9-scenario acceptance matrix on a real server;
  a rollback that needs the re-inline script; and affected files with size estimates (~1 000-1 100
  lines). Re-verified against the code first: `save_execution` does write the whole
  `model_dump_json()` per tick, and `Observation.delivered` is mutated in place, so the log is
  append-*mostly* — the design accounts for that. Open questions are listed in its §11.

---

## F-04 — Schema migrations are neither transactional nor locked

- **Severity**: MEDIUM · **Confidence**: High (code-level); not executed
- **Module**: `src/asf/storage/mariadb.py`
- **Evidence**:
  - `mariadb.py:363` — connections are opened with `autocommit=True`.
  - `mariadb.py:393-413` (`_migrate`) issues `CREATE TABLE`, the DDL of each migration, and
    then `INSERT INTO schema_migrations(version) VALUES (%s)` — each statement commits on its
    own. There is no `self.transaction()` wrapper, no `SELECT ... FOR UPDATE`, no
    `INSERT IGNORE`, and no advisory lock (`GET_LOCK`).
  - `_migrate()` is called from `MariaDbExecutionStore.__init__` (`mariadb.py:281`), i.e. on
    every process that opens the store.
- **Reproduction scenario**: two processes construct the store at the same time (API process
  plus a freshly started worker, or two API workers). Both read `schema_migrations` and see
  version 3 missing; both run the same `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements
  (idempotent, so they succeed) and then both insert version 3. The second insert raises a
  duplicate-key error inside `__init__`, so that process fails to start with a raw driver
  error. A crash between the DDL and the insert leaves the schema applied but unrecorded.
- **Root cause**: migrations rely on statement idempotency but not on an atomic or serialised
  version record.
- **Impact**: intermittent startup failure when two store owners start together; the failure
  message comes from PyMySQL, not from the platform, so it is hard to diagnose.
- **Recommended solution**: wrap each migration in a transaction (DDL in InnoDB is
  transactional per statement only, so additionally take `GET_LOCK('asf_migrations', 30)`
  around the whole loop) and use `INSERT ... ON DUPLICATE KEY UPDATE version = version`.
- **Suggested verification test**: `tests/unit/test_mariadb_migration_race.py` with a fake
  cursor that returns the pre-migration version set twice, asserting the second `__init__`
  does not raise.
- **Status (2026-11-27)**: **design written, not implemented — awaiting approval.**
  `docs/audit/f-04-migrations-atomicity-design.md`. Re-verified first: `_migrate()` takes no lock,
  loops statements in autocommit and inserts the version row with a plain `INSERT`, so the loser
  of a startup race gets error 1062 and the store constructor raises. Recommended fix is
  `GET_LOCK` around the block (with a named timeout error) **plus** `ON DUPLICATE KEY UPDATE` on
  the version row; a transaction alone cannot help because MariaDB commits DDL implicitly.
  Test plan separates fake-cursor unit tests from the two-process race, which needs a live
  server; rollback is a pure revert (no schema change, no data). Open questions in its §6.

---

## F-05 — Provider API keys are persisted in plaintext with default file permissions

- **Severity**: MEDIUM · **Confidence**: High
- **Module**: `src/asf/api/model_settings.py`, `src/asf/api/demo.py`
- **Evidence**:
  - `model_settings.py:379-388` (`_persist`) builds `record = dict(self._data)` — which
    includes `apiKey` (`model_settings.py:120`) — and writes `json.dumps(record)` with
    `self._path.write_text(...)`. No `os.chmod`, no keyring, no encryption.
  - The path is `<data_dir>/<MODEL_SETTINGS_FILENAME>` or `ASF_MODEL_SETTINGS_FILE`
    (`demo.py:777-781`).
  - The read-side is careful: `public()` exposes only `keyConfigured` and a last-4 hint
    (`model_settings.py:252-262`), and `stored_connections` keeps full profile secrets
    (`agent_connections.py:357`) in the same file.
- **Reproduction scenario**: on a multi-user machine, another local account reads the file
  (`0644` by default from `write_text`) and obtains the provider key plus any per-agent
  connection keys. The API never leaks the key, but the file does.
- **Root cause**: secrets are stored as ordinary JSON in the data directory.
- **Impact**: credential disclosure → cost abuse on the operator's provider account.
- **Recommended solution**: `os.chmod(path, 0o600)` after write (best effort, POSIX), and move
  keys to the OS keyring or to an environment variable reference instead of inline storage.
- **Suggested verification test**: `tests/unit/test_model_settings_permissions.py` — save a
  key on POSIX and assert `stat().st_mode & 0o077 == 0`.
- **Status (2026-11-27)**: **implemented, chờ nghiệm thu pytest 3.12**. The write now goes through
  `asf.common.private_file.write_private_text`, which creates the file with `os.open(..., 0o600)`
  (no window where the key is readable) and tightens an existing file's mode; `ModelSettings`
  also tightens the mode when it *loads* a loose file, so a pre-existing `0644` file is fixed on
  the next start even if nobody saves again. The helper is the one `hosting_tokens.py` already
  had (its Windows DACL code moved there rather than being duplicated) and `auth.py` now uses it
  too. File format and read path are unchanged; `public()` still exposes only `keyConfigured` +
  last-4. Verified here: helper behaviour on POSIX (fresh file `0600`, loose file tightened,
  content preserved); the pytest module cannot run on 3.11 because `model_settings` imports
  `agent_connections`, which uses PEP 695 syntax.
- **Follow-up proposal (not done, needs a decision)**: the key is still **plaintext at rest**;
  mode bits only stop other local accounts. Moving it to the OS keyring (no dependency-free
  option; `keyring` is a new dependency) or to an env-var reference (the file then holds a
  variable name, and `ASF_*` env vars are already scrubbed from sandboxes) are the two honest
  options. Trade-off: keyring breaks headless/service installs and adds a dependency; env-var
  reference breaks the dashboard's "paste a key" flow, which would have to write the variable
  somewhere anyway. Recommendation: keep the file, keep `0600`, and treat full-disk encryption as
  the operator's responsibility.

---

## F-06 — `GET /activity` materialises every run and every observation before applying `limit`

- **Severity**: MEDIUM · **Confidence**: High
- **Module**: `src/asf/api/service/queries.py`
- **Evidence**:
  - `queries.py:1225-1263` (`list_activity`): `for run in self._runs():` iterates all runs and
    all their `run.observations`; events are collected into a dict, sorted in full
    (`sorted(events.values(), key=...timestamp)`), mapped through `_activity_view` for every
    event, then filtered in Python and finally sliced by `criteria["limit"]` at line 1261.
  - The route accepts `limit` as a query parameter (`app.py:358-364`) but the work happens
    before the slice.
- **Reproduction scenario**: with a store holding N runs × M observations, one dashboard poll
  costs O(N·M) deserialisation (`_runs()` loads executions from the store) plus a full sort of
  every event, even for `?limit=50`. Because the dashboard polls `/activity` for its feed,
  this scales with total history rather than with the requested page.
- **Root cause**: filtering and pagination live in Python after loading the full history; the
  store has no activity query.
- **Impact**: dashboard latency and memory grow with accumulated history; on the MariaDB store
  every poll reads all execution payloads (compounding with F-03's payload size).
- **Recommended solution**: add a store-level activity query (indexed `updated_at` desc, limit
  applied in SQL) or cache the derived feed with an incremental cursor; at minimum apply
  `limit` while collecting and skip full `sorted()` when a limit is set.
- **Suggested verification test**: `tests/unit/test_activity_pagination.py` — a fake service
  with 1 000 runs asserts `list_activity({"limit": 20})` touches at most 20 runs.
- **Status (2026-11-27)**: **partly implemented, chờ nghiệm thu pytest 3.12** — and the part that
  is not done is the part the recommendation names. Shipped: filters (`agentId`, `taskId`,
  `projectId`) now run on the events instead of on the assembled views, ordering uses
  `heapq.nlargest` (documented equal to `sorted(..., reverse=True)[:n]`, tie order included), and
  `_activity_view` — the expensive half — is called only for the rows that survive the limit.
  Moved to `asf/api/service/activity_order.py` with `QueriesMixin.list_activity` reduced to
  collection + filters + limit. **Not done**: the *store-level* query. Activity events live
  inside `executions.payload`, so no SQL `ORDER BY ... LIMIT` can serve this without the F-03
  schema; `_runs()` still loads every run. Consequently the audit's proposed test ("1 000 runs,
  `limit=20`, touches at most 20 runs") is **not** satisfied by this change — a store query that
  does satisfy it is blocked on F-03 (design: `docs/audit/f-03-execution-payload-design.md`).
  Verified here: 14 old-vs-new equivalence cases + tie-order + limit>count + metrics merge, on a
  probe that runs the same code path with stubs (the real test module needs 3.12).

---

## F-07 — Observer and notification failures are swallowed at debug level

- **Severity**: MEDIUM · **Confidence**: High
- **Module**: `src/asf/tools/changeset_apply.py`, `src/asf/tools/local_process.py`,
  `src/asf/api/service/queries.py`
- **Evidence**: 110 `except Exception` sites in `src/asf` (grep count), of which these are
  representative and reachable on the write path:
  - `changeset_apply.py:113-119` (`_reject_observer`) — a rejection callback that raises is
    logged at DEBUG and dropped.
  - `local_process.py:45-73` (`_NotificationQueue.dispatch` / `_process`) — "Command
    notification unavailable" and "Command observer failed" are DEBUG-only; the queue is
    bounded at `_MAX_COMMAND_NOTIFICATIONS = 1024`, and `put_nowait` failing is silent.
  - `queries.py:1239-1240` — metrics event collection wrapped in `except Exception: pass`
    (`# nosec B110`).
- **Reproduction scenario**: a map/observer callback raises inside a long run; file-application
  observations simply stop appearing in the live map and in `artifact_history`, with no
  warning event and no failed check — the run completes "green" with missing telemetry.
- **Root cause**: observability callbacks are treated as best-effort and are not surfaced
  when they break.
- **Impact**: silent loss of audit/telemetry data; also hides real bugs in observers, since
  nothing counts the failures.
- **Recommended solution**: count and emit a bounded warning event (once per run per observer)
  when a callback fails, and expose the counter on `/metrics/overview`.
- **Suggested verification test**: `tests/unit/test_observer_failure_surfaces.py` — raise from
  an observer and assert a `WORKFLOW_OBSERVER_FAILED` (or equivalent) event is recorded once.
- **Status (2026-11-27)**: **implemented, chờ nghiệm thu pytest 3.12**, with one deviation from
  the recommendation above: the failure is logged, not turned into a run event, and the counter is
  process-local rather than exposed on `/metrics/overview` (a metrics surface change is a wider
  contract change than this round should carry — proposed as a follow-up).
  `asf.common.observer_report.report_observer_failure` logs one WARNING per distinct
  (site, subject, exception type), then counts and re-reports every 100; isolation is unchanged,
  so a failing observer never breaks a tick. Wired at `changeset_apply` (make/start/end/reject
  observers), `changeset_observer` (`_notify` — the map callback the audit's reproduction scenario
  hits — and the diff-queue scheduler), `local_process` (dispatch/worker/map-callback) and the
  metrics-event collection in `queries._activity_events`. Only site, subject label, run id when the caller has one and the
  exception *type* are logged — never the exception text or an observer payload. **Run id is not
  in scope at any of those sites** today, so `subject` carries a static label; threading the id
  through would need a contextvar set by the orchestrator (follow-up).
  Verified here: `tests/unit/test_observer_failure_surfaces.py` runs on 3.11 — **4/4 pass**
  (failing map observer → exactly one WARNING, apply completes; repeats counted; 100th repeat
  re-reported; queued observer → one WARNING, no exception).

---

## F-08 — Documented code-structure limits are exceeded in the largest modules

- **Severity**: LOW · **Confidence**: High
- **Module**: repository-wide
- **Evidence**: `AGENTS.md` requires "Max 500 lines per file", "Max 300 lines per class".
  Current sizes (measured with `wc -l` in this checkout):
  `src/asf/orchestrator/engine.py` 1 302, `src/asf/api/service/queries.py` 1 282,
  `src/asf/api/demo.py` 1 126, `src/asf/tools/local.py` 1 086,
  `src/asf/api/service/commands.py` 841, `src/asf/storage/mariadb.py` 580.
  `.code-structure-baseline.json` records `engine.py` `file-lines` measured **1237** against a
  500 limit, and class `Orchestrator` `class-lines` 1232 against 300 — i.e. the debt is
  accepted by the ratchet, and the file has since grown by ~65 lines.
- **Reproduction scenario**: not a runtime defect; it is the reason review of
  `engine.py`/`queries.py` is expensive and why the tiering rules needed a separate section.
- **Root cause**: the ratchet baseline accepts pre-existing violations; files that are
  touched often (engine, queries) keep growing because the baseline is refreshed rather than
  reduced.
- **Impact**: maintainability and review cost; higher regression risk on the densest logic in
  the system (dispatch, state transitions, queries).
- **Recommended solution**: split `queries.py` by resource (runs / approvals / activity /
  metrics) and extract engine collaborators already named in docstrings (claim, apply,
  lifecycle) into modules; ratchet the baseline down per wave as the ruff per-file-ignores
  comments already promise.
- **Suggested verification test**: the existing ratchet — `python3
  scripts/check_code_structure.py --baseline .code-structure-baseline.json` — must keep
  reporting 0 new violations while the baseline entries shrink.

---

## F-09 — Three source files require Python 3.12 syntax, so no sub-3.12 environment can even import them

- **Severity**: INFO · **Confidence**: High
- **Module**: `src/asf/agents/loading.py`, `src/asf/api/agent_connections.py`,
  `src/asf/orchestrator/fix_diagnostics.py`
- **Evidence**: compiling every file under `src/` with Python 3.11.2 (this sandbox) fails on
  exactly three files:
  - `agents/loading.py:78` — `def _load_prompt_pair[T](...)` (PEP 695 generics);
  - `orchestrator/fix_diagnostics.py:222` — f-string containing a backslash (PEP 701);
  - `api/agent_connections.py:80` — same PEP 695 pattern.
  `pyproject.toml` declares `requires-python = ">=3.12"` and CI pins `python-version: "3.12"`
  (`.github/workflows/ci.yml`, job `python`), so this is consistent with the declared
  contract — but it means any tooling or sandbox running 3.11 fails at import time.
- **Reproduction scenario**: `python3 -m pytest tests/unit` on 3.11 → 1230 tests collected,
  112 collection errors, all `SyntaxError` from these three modules (see
  `verification-report.md`).
- **Root cause**: intentional use of 3.12-only syntax with a correct `requires-python`; the
  risk is environmental, not a code defect.
- **Impact**: developers/agents on 3.11 get a wall of import errors rather than a clear
  "requires 3.12" message.
- **Recommended solution**: guard the import path with an explicit interpreter check in
  `src/asf/__init__.py` (`if sys.version_info < (3, 12): raise RuntimeError(...)`), so the
  failure names the real cause.
- **Suggested verification test**: `tests/unit/test_interpreter_guard.py` asserting the
  message on a simulated old version.

---

## F-10 — An untracked patch file sits in the working tree root

- **Severity**: INFO · **Confidence**: High
- **Module**: repository root
- **Evidence**: `git status --porcelain` reports `?? muse2api-clipped-prompt.patch` (the
  working tree has 542 pending entries in this clone). The file is not tracked and contains a
  prompt patch from unrelated work.
- **Impact**: risk of an accidental `git add -A` commit; noise in the working tree.
- **Recommended solution**: delete it or move it outside the repository; add `*.patch` to
  `.gitignore` only if the team wants that policy.
- **Suggested verification test**: `git status --porcelain` no longer lists it.

---

## F-11 — Artifact-review stagnation can be missed when a finding's location shifts

- **Severity**: LOW · **Confidence**: Low · **Type**: potential risk, not confirmed
- **Module**: `src/asf/agents/artifact_review/verdict.py`
- **Evidence**: `detect_stagnation` (`verdict.py:144-163`) counts a round as progress only when
  the blocking finding ids shrank (`previous_ids <= current_ids`). Ids are kept stable by
  `merge_findings`, which matches a re-reported finding on `(category, normalized location)`
  (`verdict.py:103-130`); a re-report whose `location` text shifted (line number moved, path
  spelled differently) gets a fresh id, so the subset test is false and the round is not
  flagged as stagnation.
- **Reproduction scenario**: not executed. Would need two review rounds where the same
  category of problem is reported at a shifted location; the round limit still bounds the loop,
  so the cost is extra rounds rather than an infinite loop.
- **Root cause**: identity of a finding is textual (category + location string), not structural.
- **Impact**: an extra review round (model cost, latency) instead of an early escalation.
- **Recommended solution**: match on category + file (ignore the line suffix) or on a stable
  code anchor, and add a "same category, moved location" merge path.
- **Suggested verification test**: a unit test feeding two `RoundOutcome`s with the same
  category and a shifted location, asserting `detect_stagnation` is true.

---

## F-12 — Sensitive files are readable by the code agents, and reads follow symlinks

- **Severity**: HIGH · **Confidence**: High
- **Module**: `src/asf/tools/local.py`, `src/asf/agents/implement/agent.py`,
  `src/asf/agents/_shared/{paths,repomap}.py`
- **Evidence** (as found in this checkout, before the fix in *Status* below):
  - The always-denied list existed only as a *write* rule: `.pem`/`.key` extensions and the
    `.env` basename prefix plus nine path patterns (`agents/_shared/paths.py:22-43`), applied by
    `check_denied_paths` (`paths.py:99-140`) from the change-set validator. No reader called it.
  - `LocalRepository.read_file` (`tools/local.py:189-200` before this round) resolved the path
    with `resolve_within` and then called `Path.read_bytes()`. `resolve()` follows symlinks, so a
    link inside the project pointing at `~/.ssh/id_rsa`, at `/etc/passwd` or at the project's own
    `.env` was read as if it were an ordinary project file.
  - `LocalRepository.list_tree` (`local.py:177-187`) walked the folder and filtered only
    `_IGNORED_DIRS`, so `.env`, `*.pem` and lock files were listed to the agents (and therefore
    to the model, via the repository map).
  - `ImplementAgent._read_existing_files` (`implement/agent.py:302-320`) reads every path in the
    task item's `expectedFiles`, and `prompts.py:276-280` embeds each one verbatim as
    `<<<FILE: path>>> … <<<END FILE: path>>>`. A requirement or task that names `.env` therefore
    sent the whole file - every key in it - to the configured model provider. Nothing stopped it:
    the read succeeded, so no error path ran and no gate saw the contents.
  - `read_base_file` (`local.py:208-218`) reads through `git show HEAD:path`, i.e. it bypasses the
    working tree, so a filter applied only at `read_file` would still have returned a *committed*
    `.env`.
  - `agents/_shared/repomap.py:292-330` wraps its reads in a bare `except Exception: continue`, so
    a refused read there disappears silently (acceptable for a map, noted so nobody relies on it
    as a signal).
- **Reproduction scenario**: the sandbox environment strips `ASF_*` variables, so operators keep
  third-party keys (provider, database, registry) in a project `.env`. A REQUIREMENT that mentions
  "configuration", or a prompt-injected artifact, yields a task item with
  `expectedFiles: [".env"]`; the implement step reads it and the prompt containing the keys goes to
  the provider. No approval gate reviews file contents, only the change set.
- **Root cause**: the deny list was written as a rule about what an agent may *write* and never
  restated as a rule about what it may *see*, although the prompt is the wider channel: a write is
  reviewed and diffed, a read is not.
- **Impact**: secrets and CI configuration in the project folder reach the model provider, and are
  also copied into stored artifacts and activity metadata (only error messages are redacted and
  cut to 300 characters). Rated HIGH rather than CRITICAL: it needs a project folder holding a
  denied file plus a task naming it, and it grants no code execution by itself.
- **Recommended solution** (implemented this round): apply `check_denied_paths` to `read_file`,
  `list_tree` and `read_base_file`; read through `read_contained_nofollow_bytes` so symlinks are
  never followed; raise a typed `DeniedPathError(RepositoryError)`; convert it in the code agents
  into an explicit failure. Deliberately **not** a new gateway error code:
  `ALLOWED_GATEWAY_ERROR_CODES` is a closed contract.
- **Suggested verification test**: `tests/unit/test_repository_read_guard.py` (denied on read,
  absent from the tree, symlink escaping the root refused, in-root symlink to `.env` refused,
  normal file unchanged, `read_base_file` refusal) and
  `tests/unit/test_implement_denied_expected_files.py` (`expectedFiles: [".env"]` fails clearly,
  model never called).
- **Status (2026-11-27)**: **implemented, waiting for pytest 3.12 acceptance.** Changes:
  `tools/ports.py` (`DeniedPathError`), `tools/local.py` (`read_file`, `list_tree`,
  `read_base_file`, new `_read_failure`), `agents/implement/agent.py` (`REPOSITORY_PATH_DENIED`
  for a denied task file, `REPOSITORY_ERROR` for any other refused read, both non-retryable).
  In-sandbox evidence: `tests/unit/test_repository_read_guard.py` 10/10 on Python 3.11 (run
  outside the 3.12-only `tests/conftest.py` import chain), plus the suites listed in
  `verification-report.md` §8. Not verified here: the whole `tests/` tree needs 3.12.

---

## F-13 — The Teams integration demo serves an unauthenticated app with logging switched off

- **Severity**: MEDIUM · **Confidence**: High
- **Module**: `src/asf/integrations/teams/demo.py:213`, `src/asf/integrations/teams/workflow.py:185`
- **Evidence**: `python -m asf.integrations.teams.demo` builds a second FastAPI app
  (`create_app(workflow, run.id)`) and serves it with
  `uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)`. The F-01 guard is
  installed only from `asf.api.app.create_app` (`install_api_guard`, `api/app.py:227`), which this
  entry point does not use, so the app has no token check. `access_log=False` also removes the
  only record of who called it.
- **Reproduction scenario**: while the demo is running, any local process can post to its Teams
  approval endpoints and approve or reject the demo run's gates; nothing is logged.
- **Impact**: a demo-only approval channel is open on loopback, and an operator reviewing an
  incident would find no access log. No platform data is reachable through that app.
- **Proposal** (not implemented): install the F-01 guard in that app too (token from
  `ASF_OPERATOR_TOKEN`, refuse to start without one), or, if the demo must stay
  credential-free, keep the random-port bind and log every request (`access_log=True`).
- **Status (2026-11-27)**: **recorded as a finding, deliberately not fixed in this round**
  (operator-run, loopback-only demo entry point; the real API is guarded since F-01).

---

## F-14 — Project files are read outside the repository port (direct filesystem access)

- **Severity**: LOW · **Confidence**: High · **Type**: gap in the F-12 read guard, not an observed leak
- **Raised by**: owner question 4 of the round-9 report ("is there any path that reads a project file
  without going through `LocalRepository.read_file` / `list_tree` / `read_base_file`?"). Verified
  against the current working tree on 2026-11-27.
- **Answer**: yes — five sites. None of them sends file *content* to the model provider today; they
  are recorded because F-12's invariant ("a denied file is not read") does not hold for them, and
  the first one is the only place that reads arbitrary project *source* outside the port.

| Site | What it reads | Does content leave the process? |
|---|---|---|
| `src/asf/agents/test/agent.py:429-433` → `src/asf/agents/test/selection.py:169-176, 200, 229` | derives a root from `sandbox._root` (project folder or run worktree) or `repositoryPath`, then `rglob("test_*.py")` / `rglob("*.py")` and `read_text()` on every match to AST-parse imports | No: parsed for imports only |
| `src/asf/orchestrator/ci_failure.py:171-191` (same helpers, via `CiContextFacts.repo_root`) | identical walk over `src/` and the changed test files | No — and `repo_root` is **never populated** in production (`ci_feedback.py:293` builds `CiContextFacts` without it), so this is latent |
| `src/asf/tools/provenance.py:113-131` (`_inspect_entry`) | every entry `git status --porcelain` reports as dirty, through `read_contained_nofollow_bytes` — symlink-safe, but with **no** deny list | No: only a sha256 digest is kept |
| `src/asf/tools/journal.py:136-150` (`_read_original`), `:225-229` (`_current_state`) | the file ASF is about to overwrite, and the file it wrote, to detect operator edits | Content is **persisted** (base64) in the undo-journal file under the data dir; it never reaches a prompt, and the journal only covers paths ASF itself wrote (already constrained by the change-set guard) |
| `src/asf/integrations/hosting/pre_push_check.py:72-87` | every changed file in a worktree before a push, as a secret scanner | No — and it *must* read `.env`-like files: that is the check's purpose |

- **Why it matters despite "no content leaves"**: `selection.py` walks and parses arbitrary project
  files with `Path.read_text()`, so it also follows a symlinked `*.py` file and ignores the
  `.env`/`*.pem`/`*.key`/lock-file deny list. A project that keeps a credential in `settings.py`
  or `conftest.py` has that file read into backend memory on every test-selection round. If a
  future change ever puts "the file we parsed" into an event, artifact or prompt, F-12 reopens.
- **What is *not* a bypass (checked)**: `WorkspaceRepository` delegates to the bound delegate's
  `read_file`/`list_tree`/`read_base_file` (so it inherits the F-12 guard); `repomap` reads only
  paths `list_tree` returned; `changeset_apply` does not read existing content; every `git diff`
  call in the tree uses `--name-only` (no content); `read_base_file` is the only `git show`, and it
  is guarded; the remaining `read_text`/`open` sites under `src/asf` read configuration, prompt
  assets, rule files or the data directory, never `repository.path`.
- **Recommended solution** (not implemented): give the TestAgent the `RepositoryPort` (it already
  receives the sandbox) and do the selection walk through `list_tree(prefix="tests/")` +
  `read_file`, or, if that is too wide a change, apply `check_denied_paths` and skip symlinks
  before every read in `selection.py`. Apply the same rule to `provenance._inspect_entry` (a
  denied path can simply be skipped from the dirty digest) and to the journal's
  `_read_original` (refuse to journal a denied path — the write is refused anyway).
- **Suggested verification test**: a project folder with `.env` and a symlinked `secret.py`;
  assert `select_impacted_commands` reads neither, and that `git_snapshot_provenance` still
  returns a digest for the ordinary dirty files.
- **Status (2026-11-27)**: **recorded only — no code changed** (owner's round-10 instruction was
  "verify, do not fix").

---

## Confirmed-clean areas (checked, no defect found)

These were inspected specifically because they are the highest-consequence code paths.

| Area | File(s) | What was checked | Result |
|---|---|---|---|
| Checkpoint concurrency | `orchestrator/engine.py:364-482`, `storage/mariadb.py:454-490` | claim token, `FOR UPDATE` claim phase, optimistic `version` guard, stale-dispatch discard | Three-phase tick with token verification and optimistic locking; a lost race raises `ConcurrentModificationError` instead of overwriting |
| Changeset path safety | `tools/changeset_apply.py:29-45` | absolute paths, `..`, Windows drive, symlink escape | `resolve_within` rejects absolute/drive paths and re-checks `is_relative_to` after `resolve()` |
| Sandbox environment | `tools/local.py:246-300` | secret leakage into LLM-written test commands | `ASF_*` variables are dropped from every source; allowlist enforced with a name regex; `HOME`/`TMPDIR` redirected to a per-run temp dir |
| Command execution | `tools/local.py:479-545`, `tools/local_process.py:308-333` | shell injection, output flooding, process-tree kill | `shell=False`, capped readers per stream, new process group / `CREATE_NEW_PROCESS_GROUP`, rlimits via `preexec_fn`, terminate-then-kill with grace |
| Redaction of surfaced text | `orchestrator/quality_routing.py:154-190` | evidence quoted to operators | Test command lines and timeout metadata are passed through `redact_text` before being stored in events |
| Code-structure ratchet | `scripts/check_code_structure.py` | new violations vs baseline | Executed: `0 violation(s), 198 total measured`, exit 0 |
