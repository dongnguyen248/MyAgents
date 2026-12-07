# Rollout Guide: Pre-Review Static Gate (`016-pre-review-static-gate`)

## 1. Rollout Policy & Caution
- **Default mode**: When `staticChecks` is absent, the gate is completely off (`zero-diff`). When `staticChecks` is declared without `staticGate.mode`, it defaults to **`observe`**.
- **Telemetry requirement**: Never deploy `observe` without Checkpoint 4 telemetry (`run.context["staticGate"]`, structured `static_gate` logs, and `MapEvent` `station="gates"`).

## 2. Criteria to Promote `observe` → `enforce`
1. At least 10–20 runs in `observe` with `infraFailures == 0` and no unexpected `no_sandbox` skips.
2. Pre-existing base-ref violations are cleanly filtered (`observedViolations == 0` on clean edits).
3. No false-positive tamper blocks (`protectedConfigPaths` covers all repo tool configs).

## 3. Read-Only Telemetry Queries
- **SQLite / MariaDB (`executions` table)**:
  - Inspect recent `staticGate` snapshots from `context_json` (`JSON_EXTRACT(context_json, '$.staticGate')`) for `mode`, `checked`, `passed`, `blockedReview`, `infraFailures`, `observed`, `observedViolations`, `skipped`, `skipReason`, `reviewCallsSaved`, `staticGateFixRounds`.
- **Logs**: Filter structured JSON/log records containing `static_gate` (`checked == passed + blockedReview + infraFailures + observed + skipped`).

## 4. Emergency Disable & Scoping
- **Instant disable**: set `staticGate.mode: off` (or remove `staticChecks`) in `projects/<id>.yaml`.
- **Exclude noisy generated paths**: add globs to `staticGate.excludePaths`.
- **Crash recovery**: if the process crashes mid-sync gate before `ReviewAgent` dispatch, `Orchestrator.recover(..., retry_interrupted=True)` resumes into `REVIEWING` fail-open without re-running the gate.
