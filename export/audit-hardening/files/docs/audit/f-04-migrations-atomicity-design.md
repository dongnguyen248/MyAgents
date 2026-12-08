# F-04 — Migration atomicity for the MariaDB store (design only, not implemented)

Status: **approved 2026-11-27 — implementation not started** (the owner answered the §6
questions in §7). No code in this round: F-01/F-02 shipped in the previous round; this document is
the plan for the migration race.

## 1. Re-verification against the current code

Read `src/asf/storage/mariadb.py` on the working tree:

| Claim from `findings.md` | Verified? | Evidence |
|---|---|---|
| Migrations run one statement at a time with no lock | **Yes** | `_migrate()` (l.393-415) loops `for version, statements in _MIGRATIONS`, `cursor.execute(statement)` per statement, then `INSERT INTO schema_migrations(version) VALUES (%s)` |
| Two processes opening the store can race | **Yes** | Nothing serialises `_migrate()`; `__init__` calls it per process (l.281). Both can read the same `SELECT version FROM schema_migrations` snapshot before either inserts |
| A duplicate primary key is possible | **Yes** | `schema_migrations.version INT PRIMARY KEY`, plain `INSERT`. The loser of the race gets `mysql.connector.errors.IntegrityError` (1062), which is not caught anywhere → `MariaDbExecutionStore()` raises at construction |
| No transaction surrounds a migration | **Yes** | The store's cursor runs in autocommit; `transaction()` exists but `_migrate` does not use it, and DDL in MariaDB commits implicitly anyway |
| Half-applied migrations are tolerated | **Partly** | Statements use `IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS`, so a crash between two statements is usually retryable — but not all statements are idempotent: migration 3 includes `UPDATE ... SET stage = ...` backfills whose effect depends on the row state, and a re-run re-touches every row |

So the finding stands as written; the observable failure is a **startup exception**, not data
corruption (the data path is protected by `version` optimistic locking, which is separate).

## 2. Options

### A — Advisory lock around the whole migration block (recommended)

```sql
SELECT GET_LOCK('asf_migrations', 30)   -- wait up to 30 s for the other process
... run migrations ...
SELECT RELEASE_LOCK('asf_migrations')   -- in a finally
```

- MariaDB's `GET_LOCK` is per-connection and released when the connection drops, so a crashed
  migrator cannot wedge the next start beyond the timeout.
- The lock is server-wide (not per-schema), so two *different* databases on one server serialise
  too — acceptable here (one schema per server in practice); if that matters, use
  `GET_LOCK(CONCAT('asf_migrations:', DATABASE()), 30)`.
- Needs a dedicated connection that stays open for the whole block; the store's thread-local
  connection qualifies, but the lock must not be taken inside a transaction that is later rolled
  back without releasing.
- `GET_LOCK` is a MySQL/MariaDB extension: it does not exist in SQLite or the in-memory store.
  The in-memory store has no migrations, so nothing to port, but the helper must live in the
  MariaDB module only.

### B — `INSERT ... ON DUPLICATE KEY UPDATE` on the version row

Cheap (one line), and it removes the duplicate-key exception. It does **not** prevent two
processes from running the same DDL concurrently, and the loser can still observe a table
half-way through the winner's multi-statement migration (e.g. the backfill UPDATE in migration 3
running twice). Useful as a belt-and-braces addition to A, not as the primary mechanism.

### C — Transaction per migration

Does not work as the primary mechanism: MariaDB commits DDL implicitly, so a transaction cannot
roll back a `CREATE TABLE`/`ALTER TABLE`. It only gives atomicity for the data backfills
(migration 3's `UPDATE`), which is a real but narrow benefit.

### Recommendation

**A + B**: advisory lock for exclusion, `ON DUPLICATE KEY UPDATE` so a retry after a partial run
cannot fail on the version row. Keep each migration's statements idempotent (they already are)
and re-check migration 3's backfill for re-runnability.

## 3. Shape of the change (when approved)

- `_migrate()` becomes: acquire lock → read applied set → apply pending versions → insert version
  rows with `ON DUPLICATE KEY UPDATE applied_at = applied_at` → release lock in `finally`.
- New module-level constants: `MIGRATION_LOCK_NAME`, `MIGRATION_LOCK_TIMEOUT_SECONDS = 30`
  (no magic numbers, per AGENTS.md).
- If `GET_LOCK` returns 0 (timeout), raise a clear `RuntimeError` naming the other holder:
  the operator must know another process is migrating, not see a generic connect error.
- `_migrate` is currently 22 lines; the locked version must be split (`_acquire_lock`,
  `_apply_pending`, `_release_lock`) to stay under the 30-line rule.
- File touched: `src/asf/storage/mariadb.py` only. Estimated **+45/-10 lines**.

## 4. Test plan

| Test | Needs a real server? | Assertion |
|---|---|---|
| `tests/unit/test_mariadb_migration_race.py` with a fake cursor | No | the statement order is `GET_LOCK` → DDL → `INSERT ... ON DUPLICATE` → `RELEASE_LOCK`, and the lock is released when a migration raises |
| Two concurrent `MariaDbExecutionStore()` constructions | **Yes** — MariaDB 10.11+ with the same schema | both succeed, `SELECT version FROM schema_migrations` equals the head version once, no 1060/1062 error in either log |
| Kill the migrator mid-run (SIGKILL between statements) | **Yes** | the next start re-runs from the same version and completes; `GET_LOCK` is free |
| Lock timeout | Yes (or fake) | a second process held at `GET_LOCK` for > timeout raises the named error, not `IntegrityError` |

`tests/unit/test_mariadb_store.py` (fake-connection style) is the existing pattern; the race
tests need a live server and belong in `tests/integration/` behind the usual skip marker
(whatever the repo uses for `ASF_TEST_MARIADB_*`) — to be confirmed with the owner.

## 5. Rollback

- Reverting the module restores today's behaviour exactly (no schema change, no data migration).
- The advisory lock leaves no trace: no table, no row. A database migrated by the new code is
  readable by the old code unchanged.
- If the lock name is later changed, old and new processes would not exclude each other — keep
  the name stable and treat it as part of the schema contract.

## 6. Questions for the owner

1. **Scope of the lock name**: per database (`asf_migrations:<db>`) or per server
   (`asf_migrations`)? Per database is safer for shared dev servers; per server needs one less
   substitution.
2. **Timeout value** for `GET_LOCK`: 30 s proposed. Some deployments start several workers at
   once on a cold database; 30 s covers that, 5 s would surface failures faster.
3. **Integration test gate**: is there an existing MariaDB test convention in this repo
   (a `ASF_TEST_MARIADB`-style environment variable and a skip marker) I should plug into, or do
   you want the race test to stay a manual script under `docs/`?
4. **Failure policy on lock timeout**: fail the store open (proposed, explicit) or retry a few
   times before failing?

## 7. Approval record (2026-11-27)

Status: **approved — implementation not started** (still needs a real MariaDB to accept it).

Owner decisions, answering §6 in order:

1. **Lock name**: **per database** — `asf_migrations:<database>` (§2 option A). Two databases on
   one shared server must not block each other.
2. **Timeout**: **30 s**, as proposed.
3. **Failure policy on timeout**: **fail the store open** with a **named error** (a dedicated
   exception type carrying the database name), and **no retry** — a retry hides a wedged migration
   behind a slower failure.
4. **Integration test gate**: environment variable plus marker with auto-skip when absent,
   following the repository convention (`requires_mariadb` in `pyproject.toml`, `ASF_MARIADB_*` in
   `MariaDbConfig.from_env`), plus an explicit opt-in such as `ASF_TEST_MARIADB=1` so the
   schema-mutating race test never runs against a developer's own database by accident.
