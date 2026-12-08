# F-03 — Split the execution payload into append-only tables (design only, tier L)

Status: **approved 2026-11-27 — implementation not started** (the owner answered the §11
questions in §12; the spec is **016**). No code in this round: this is the largest item in
`remediation-plan.md`, and by the repo's own tiering it is **tier L** (schema change + checkpoint
format + store behaviour), so it gets its own spec before anyone writes code.

## 1. Re-verification against the current code

| Claim from `findings.md` | Verified? | Evidence |
|---|---|---|
| One row carries the whole run | **Yes** | `executions.payload LONGTEXT NOT NULL` (migration 1, `mariadb.py` l.47-51); `WorkflowExecution` holds `artifacts`, `artifact_history`, `observations`, `results`, `errors`, `feedback`, `item_results` (`orchestrator/execution.py` l.30-75) |
| Every tick rewrites the whole payload | **Yes** | `save_execution` (l.454-490) does `payload = run.model_dump_json()` then `UPDATE executions SET payload = %s ...` |
| The code knows this is dangerous | **Yes** | `_check_payload_size` (l.298-322) warns once per run at 50 % of `@@max_allowed_packet` and says "the structural fix is splitting observations and artifact history into append-only tables — proposed, not yet built" |
| Growth is monotonic | **Mostly yes** | `observations.append(...)` in `engine.py:248,676,677,1230`, `ai_review_apply.py:133-134`; `artifact_history[id] = ...` in `engine.py:765`, `ci_feedback.py:113`, `fix_diagnostics.py:498`. Nothing trims them. `Observation.delivered` is mutated in place (`engine.py:1192-1198`), so the log is append-**mostly** |
| Failure mode is a hard save failure | **Yes** | Past the cap the `UPDATE` raises; the run then cannot checkpoint and the orchestrator loses the step |

Note one correction to the audit's wording: the payload is not *only* observations — the biggest
single contributors are artifact contents (`Artifact.content: Any`, carrying `CODE.json` and test
output) and `item_results` for split tasks. The design below therefore separates three things,
not two.

## 2. Goals and non-goals

**Goals**
- A tick's write size is O(new data), not O(run history).
- Resume after a crash reads a complete run, including history written before the change.
- No change to `WorkflowExecution`, the REST/SSE payloads, or the Teams integration.
- Rolling out must not require downtime beyond the migration itself.

**Non-goals**
- Retention/pruning policy for old observations (separate decision, see §8).
- Changing what the API returns for `GET /runs/{id}` (the assembled run must be identical).
- SQLite/in-memory parity: the in-memory store keeps its current shape.

## 3. Schema (new migration 4)

```sql
CREATE TABLE IF NOT EXISTS execution_observations (
    run_id     VARCHAR(64)  NOT NULL,
    seq        INT          NOT NULL,
    obs_id     VARCHAR(64)  NOT NULL,
    delivered  TINYINT(1)   NOT NULL DEFAULT 0,
    payload    LONGTEXT     NOT NULL,
    created_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, seq),
    UNIQUE KEY uk_obs_id (run_id, obs_id),
    KEY idx_obs_run_delivered (run_id, delivered),
    CONSTRAINT fk_obs_run FOREIGN KEY (run_id) REFERENCES executions (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS execution_artifact_history (
    run_id      VARCHAR(64)  NOT NULL,
    artifact_id VARCHAR(191) NOT NULL,
    payload     LONGTEXT     NOT NULL,
    updated_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
                                ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, artifact_id),
    CONSTRAINT fk_artifact_run FOREIGN KEY (run_id) REFERENCES executions (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE executions
    ADD COLUMN IF NOT EXISTS observations_stored INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS artifacts_stored    INT NOT NULL DEFAULT 0;
```

- `seq` is the index in `run.observations` at the moment of the first write; the list is append-
  only except for `delivered`, which the store updates in place by `(run_id, obs_id)`.
- `payload` holds `Observation.model_dump_json()` / `Artifact.model_dump_json()` — the same JSON
  the parent payload carried, so nothing re-validates differently.
- `executions.payload` keeps every other field and serialises `observations` / `artifact_history`
  as `[]` / `{}`. `WorkflowExecution` has `extra="forbid"`, which is about unknown keys, so empty
  collections are legal — **no model change is required**.
- `item_results` (split tasks) stays in the payload in this design; it is bounded by the split
  count and is the next candidate if the numbers say so (§7 measuring).

## 4. Write path — `save_execution`

One transaction (the existing `transaction()` context manager, which also carries the
`version` guard):

1. `UPDATE executions SET payload = <core>, version = version + 1, ... WHERE id = %s AND version = %s`
   — `core` is the run minus the two collections, so its size is stable across ticks.
2. New observations: `INSERT INTO execution_observations (run_id, seq, obs_id, delivered, payload)`
   for indices `observations_stored .. len-1` (`INSERT IGNORE` on the unique key as a belt).
3. Changed observations: for each id in the run whose `delivered` differs from the stored value,
   `UPDATE ... SET delivered = %s, payload = %s WHERE run_id = %s AND obs_id = %s`. In practice
   this is the handful the engine just marked; the engine can pass them, or the store can compare
   against the rows it loaded.
4. Artifacts: `INSERT ... ON DUPLICATE KEY UPDATE payload = VALUES(payload)` for the ids that are
   new or changed since the copy was loaded (the store keeps the loaded digest per id in a
   per-connection map, so unchanged artifacts are not rewritten).
5. Update `observations_stored` / `artifacts_stored`.
6. Commit (the `transaction()` block), or roll back on `ConcurrentModificationError` — which now
   also covers the log rows, so a lost update cannot leave orphan observations.

Cost per tick: one row of constant size + the delta. The 200-round run that motivated the finding
writes ~1 row per event instead of a 5 MB blob per tick.

## 5. Read path — `get_execution` / `list_executions`

- `get_execution`: `SELECT payload, version, observations_stored, artifacts_stored` then
  `SELECT payload FROM execution_observations WHERE run_id = %s ORDER BY seq` and the same for
  artifacts; assemble, set `version`.
- **Dual read for old rows**: if `observations_stored = 0` and the payload still contains a
  non-empty `observations` list, use it as-is (that is a pre-migration row). Same for
  `artifact_history`.
- **Upgrade on write**: the first `save_execution` of a legacy row writes its inline collections to
  the log tables and then stores the core payload (§4 order: insert log rows first, then the
  UPDATE, so a crash leaves the old row intact and the insert is retried by `INSERT IGNORE`).
- `list_executions` (per project) needs the same assembly; use one extra query
  `WHERE run_id IN (%s, ...)` per batch of ≤ 100 runs rather than N+1.

## 6. Data migration for existing runs

**Recommendation: lazy (dual read + upgrade on write), not an eager SQL backfill.**

- Eager SQL would have to parse JSON inside MariaDB (`JSON_EXTRACT` on a LONGTEXT that is not a
  JSON column), re-serialise, and rewrite a row that may be 100 MB — in one transaction, on a
  live database, with no way to test the result except by reading it back. The risk is worse than
  the problem it solves.
- Consequence: **old runs stay large until they are next saved**. A run that finished months ago
  never gets smaller. If the operator wants the space back, ship a separate offline script
  (`scripts/mariadb_split_executions.py`, dry-run by default) that walks runs ordered by
  `LENGTH(payload)` and performs the same split one row at a time with a `--limit` flag.
- **Runs in flight at migration time** are ordinary rows: the migration adds empty tables and two
  counters; the next tick of each live run performs the upgrade-on-write. Nothing needs to be
  stopped, and the old code would still read those rows until the moment they are split.

## 7. Measuring the real size (before/after, on the operator's server)

```sql
-- total and largest payloads, plus the two collections once they exist
SELECT COUNT(*) AS runs, SUM(LENGTH(payload)) AS bytes,
       MAX(LENGTH(payload)) AS largest
FROM executions
ORDER BY NULL;

SELECT id, LENGTH(payload) AS bytes FROM executions ORDER BY bytes DESC LIMIT 20;

SELECT run_id, COUNT(*) AS rows_, SUM(LENGTH(payload)) AS bytes
FROM execution_observations GROUP BY run_id ORDER BY bytes DESC LIMIT 20;

SELECT run_id, COUNT(*) AS arts, SUM(LENGTH(payload)) AS bytes
FROM execution_artifact_history GROUP BY run_id ORDER BY bytes DESC LIMIT 20;

SELECT @@max_allowed_packet;
```

Application-side, keep `_check_payload_size` as the canary and add, at DEBUG, `run_id`, core size,
observations appended this tick, artifacts upserted this tick. Acceptance target: **a synthetic
run with 200 fix rounds and 5 MB of test output checkpoints successfully against
`max_allowed_packet = 4 MB`**, its largest single write below ~1 MB, and `get_execution` returns a
`WorkflowExecution` equal to the one the engine holds (compare `model_dump()` in a test).

## 8. Acceptance plan on a real MariaDB

| # | Scenario | Expected |
|---|---|---|
| 1 | Fresh database, migration 4 | tables + counters exist, `schema_migrations` has 4, empty run store works |
| 2 | Database at version 3 with 3 legacy runs (one 20 MB) | old code path still reads them; `/runs/{id}` identical before/after the upgrade |
| 3 | Legacy run is resumed | first save splits it; second read returns the same `WorkflowExecution` |
| 4 | 200-round synthetic run, 4 MB packet cap | checkpoints succeed end to end; no `_check_payload_size` warning |
| 5 | Two writers on one run | loser still raises `ConcurrentModificationError`, and **no** observation rows from the failed writer are left behind |
| 6 | Crash between the log inserts and the core UPDATE | the run reads as before (old payload intact); next save retries with `INSERT IGNORE` |
| 7 | `delivered` marks | a marked observation is persisted as delivered and is not re-emitted after restart |
| 8 | `GET /runs/{id}`, `/activity`, map SSE on a split run | byte-identical to a pre-migration run with the same events |
| 9 | Delete a run (`ON DELETE CASCADE`) | no orphan observation/artifact rows |

Items 1-3, 5-9 need a live server; the repo has no MariaDB integration harness today (to be
confirmed, see §10).

## 9. Affected files and size estimate

| File | Change | Est. |
|---|---|---|
| `src/asf/storage/mariadb.py` | migration 4, write path, dual read, upgrade-on-write, counters | **+260 / -90** (file is 580 lines today → likely needs a split, e.g. `mariadb_executions.py`, to stay near the ratchet) |
| `src/asf/storage/execution_log.py` (new) | serialise/assemble the two collections + digest bookkeeping, so `mariadb.py` keeps only SQL | +120 |
| `src/asf/orchestrator/ports.py` | docstring only (no new methods; behaviour must stay invisible to callers) | +5 |
| `src/asf/storage/memory.py` | nothing, or a comment that the in-memory store keeps everything inline | +2 |
| `src/asf/orchestrator/engine.py` | none if the store detects deltas; +10-20 if the engine must pass "these are new" explicitly | 0 … +20 |
| `scripts/mariadb_split_executions.py` (new, optional) | offline backfill with `--dry-run` / `--limit` | +90 |
| `tests/unit/test_mariadb_payload_growth.py` | fake-cursor assertions on the write path (§4 order, guard, `INSERT IGNORE`) | +180 |
| `tests/unit/test_mariadb_roundtrip.py` | dual read + upgrade on write + equality of assembled runs | +150 |
| `tests/integration/test_mariadb_split_live.py` | scenarios 1-9 behind the (to be confirmed) live-server marker | +220 |
| `docs/audit/findings.md`, `remediation-plan.md` | status + measured numbers | +20 |

Total ≈ 1000-1100 lines, one schema migration, one optional script. This is why it is tier L and
why it should be its own spec rather than a step inside an audit round.

## 10. Rollback

- The schema change is additive; nothing else reads the new tables.
- **Rolling back the code alone is not safe once rows have been split**: the old code would read
  an empty `observations` list. Therefore the change ships with
  `scripts/mariadb_reinline_logs.py` (reads the two tables, writes the collections back into
  `payload`, verifies `model_validate_json`, then drops the rows in a second, explicit step).
  Rollback procedure: stop the backend → run the script with `--verify-only`, then for real →
  redeploy the previous version. Test that procedure on a copy before the change ships.
- Keep the new tables for a soak period after rollback (they are inert); dropping them is a
  separate, deliberate step.
- `max_allowed_packet` is unchanged by this design — the point is to stop approaching it, not to
  raise it.

## 11. Questions for the owner

1. **Spec number**: does F-03 get spec 016 (`013`, `014` exist, `015` is taken)? Or do you want a
   different number/name for the schema work?
2. **Retention**: do observations get pruned (e.g. keep the last N per run, or 30 days) once they
   live in their own table? The API today returns everything; pruning changes `/runs/{id}`.
3. **Legacy payloads**: is lazy upgrade-on-write acceptable (old finished runs stay large), or do
   you want the offline backfill script run on your database as part of acceptance?
4. **`item_results`**: leave it in the payload for now (proposed — it is bounded by split count),
   or include it in the split?
5. **Live MariaDB in verification**: is there a test server I may target for scenarios 1-9, and is
   there an existing environment-variable/marker convention I should follow? Without one, the
   acceptance plan stays manual and I will report it as "not executed here".
6. **Read-side caps**: may `get_execution` cap the observations it loads (e.g. newest 5 000) with
   an explicit `historyTruncated` flag in the API, or must a resumed run always get the full
   history?

## 12. Approval record (2026-11-27)

Status: **approved — implementation not started.** F-03 stays out of the current round; the code
below is the agreed target, not a description of the running system.

Owner decisions, answering §11 in order:

1. **Spec number**: spec **016**, as proposed.
2. **Retention and deletion**: **none at this step.** Observations and artifact history are kept
   exactly as they are — no pruning, no TTL, no delete path. Revisit only after the sizes in §7
   have been measured on a real database.
3. **Legacy payloads**: **lazy upgrade-on-write** *and* the offline backfill script. The script is
   written in the same change but **not run by us**; the owner runs it (`--dry-run` first) when a
   database and a backup exist.
4. **`item_results`**: stays inside the payload for now; measure it in §7 before deciding.
5. **Read-side cap**: the cap lives **only in the `GET /runs/{id}` API response** and ships with a
   `historyTruncated` flag. It must never truncate what the engine reads when resuming — verified
   against the current code below. Recommended starting point: the most recent 500 observations
   and 200 artifacts in the response body, both configurable at the constants level.
6. **Live MariaDB acceptance**: an environment variable plus a pytest marker that **auto-skips when
   it is absent**, following the convention this repository already has (the `requires_mariadb`
   marker declared in `pyproject.toml`, and `ASF_MARIADB_*` read by `MariaDbConfig.from_env`), with
   an explicit opt-in variable (proposed `ASF_TEST_MARIADB=1`) so a developer's own server is never
   touched by a schema-mutating test by accident.

**Why the cap is API-only (re-verified 2026-11-27)**: the resume and dispatch paths read the
collections themselves — `engine.py:696` (`artifact.id in run.artifact_history`, re-dispatch
dedupe), `:765` (publishing), `:1046` (`beforeArtifactIds` in escalation metadata), `:463`
(checkpoint restore), and the observation delivery bookkeeping at `:1171`, `:1194` and
`:1227-1230`. A store-level cap would therefore change engine behaviour and could drop or re-emit
events after a restart. `queries.py` already assembles the API views (`:490`, `:567`, `:577`,
`:910`, `:981`), which is where both the cap and the flag belong.

Still open for the implementation round: whether `/activity` also reports `historyTruncated`, or
only `/runs/{id}`; and the exact cap values once §7 has real measurements.
