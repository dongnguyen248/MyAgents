# PR Stack & Merge Plan — Round 6 Closure + Operational Fixes

Branch: `feat/round7-closure` (do not push directly to `master`).

## Commit Stack

- `ac157f6` `fix(queue): distinguish QUEUED from STALLED, add slot diagnostics, test-pool offload, and Adopt UI`
- `c1d30c1` `fix(driver): skip post-drive flush when test step is offloaded`
- `6462e31` `fix(driver): re-enqueue before releasing test_active and extract finalize_drive`
- `22776d4` `fix(security): preserve scheme/host/path in URL redaction and sanitize_url`
- `7dd7798` `feat(ci): add allowRetrigger, idempotent retrigger, and safe redirect/streaming log fetch`
- `b8985f8` `feat(ci): complete A4-A8 log normalization, classifier precision, state diagram, cassettes, and CD notes`
- `e0c66b5` `feat(orchestrator): allow resume_failed across compatible definition/policy changes (B1)`
- `c9c35d1` `fix(orchestrator,ui): prevent TEST_PROGRESS lost_race, surface stalled reason, and align LiveMap status (B3)`

---

## Recommended PR Split

### PR 1 — Queue/Slot Visibility, Test-Pool Offload, and `lost_race` Fix (`ac157f6`, `c1d30c1`, `6462e31`, `c9c35d1`)

#### What
- Distinguish `QUEUED` (waiting for a drive slot with queue position) from `STALLED` (no drive/queue/test active).
- Offload `test` steps to a bounded test pool so long test runs do not starve other runs' drive slots.
- Fix `Drive stopped: lost_race` caused by `TEST_PROGRESS` heartbeats bumping `run.version` while `tick()` still held the `in_flight` claim token.
- Surface `lastStopReason`, last heartbeat time, `Adopt` + `Cancel` in `StalledAlert`, fix test-step `quietHint`, and align Live Map status badge with `WorkflowDetail`.

#### Why
Queued runs were misreported as `STALLED`, long test steps blocked all drive slots, and `TEST_PROGRESS` heartbeats triggered `ConcurrentModificationError` (`lost_race`) that discarded `TEST_REPORT` results.

#### How
- `src/asf/api/service/slot_control.py`, `driver.py`, `queries.py`, `queue.py`, `escalation_routes.py`: queue vs stalled, `/diagnostics/slots`, `/runs/{id}/queue/prioritize`, test offload.
- `src/asf/orchestrator/engine.py`: `_verify_and_sync_claim` syncs `stored.version` and `TEST_PROGRESS` observations when `stored.in_flight == token`.
- `apps/dashboard/src/components/workflows/SlotHoldersCard.tsx`, `WorkflowDetailPage.tsx`, `LiveMapPage.tsx`, `MapSidePanel.tsx`, `nowActivity.ts`: UI updates.
- `tests/unit/test_queue_vs_stalled.py`, `tests/unit/test_lost_race_b3.py`, `apps/dashboard/tests/queueSlotUi.test.ts`, `nowActivity.test.ts`.

#### Verification
- Minimal check: `.venv/Scripts/python.exe -m pytest tests/unit/test_queue_vs_stalled.py tests/unit/test_lost_race_b3.py -q` and `npm test` in `apps/dashboard`.

#### Risk & Rollback
- Security impact: none (no new external inputs or auth changes; fail-closed `stored.in_flight != token` check preserved).
- Two-way door: additive slot/queue diagnostics and version-sync guard when `in_flight` token matches; revert commits cleanly without schema migration.

#### Context
- Resolves: Operational issues B2 & B3. Relates to: `None`. ADR/RFC: `None`.

---

### PR 2 — CI Feedback Security, Redaction, Classifier, and Docs (`22776d4`, `7dd7798`, `b8985f8`)

#### What
- Fix URL redaction so `https://host/path` remains clickable while stripping `user:pass@` userinfo, sensitive query keys, and pre-signed query strings (`A1`).
- Add `allowRetrigger: false` default guard, idempotent retrigger, 401/403 non-retryable handling, and API scope documentation (`A2`).
- Replace default redirect following with HTTPS-only, cross-host auth-stripping redirect handler and bounded 8 KiB streaming log tail (`A3`).
- Add CI log normalization, `classificationReason`, transitive impacted-module matching, state machine diagram (`docs/architecture/CI_STATE_MACHINE.md`), anonymized provider cassettes (`A4–A7`), and CD operator decisions (`docs/CD_DESIGN.md`, `A8`).

#### Why
`CI_REPORT.pipelineUrl` was corrupted to `[REDACTED]...`, retrigger lacked an explicit opt-in guard and safe redirect/streaming bounds, and CI logs with ANSI/CR/timestamps reduced classifier precision.

#### How
- `src/asf/agents/_shared/security.py`: `sanitize_url` and `_URL_CREDENTIALS` group-2 span fix.
- `src/asf/integrations/hosting/{http.py,ci_logs.py,github.py,gitlab.py}`, `src/asf/configuration/project.py`.
- `src/asf/orchestrator/{ci_failure.py,ci_feedback.py}`, `src/asf/api/service/review_state.py`.
- `docs/{RUNBOOK.md,CD_DESIGN.md,CI_FEEDBACK_VERIFICATION.md,architecture/CI_STATE_MACHINE.md}`, `docs/projects/myagent.example.yaml`.
- `tests/unit/test_url_redaction_a1.py`, `test_ci_security_redirect_a2_a3.py`, `test_ci_norm_accuracy_a4_a5.py`, `test_ci_state_graph_a6.py`, `test_ci_cassettes_a7.py`.

#### Verification
- Minimal check: `.venv/Scripts/python.exe -m pytest tests/unit/test_url_redaction_a1.py tests/unit/test_ci_security_redirect_a2_a3.py tests/unit/test_ci_norm_accuracy_a4_a5.py tests/unit/test_ci_state_graph_a6.py tests/unit/test_ci_cassettes_a7.py -q`.

#### Risk & Rollback
- Security impact: positive hardening (prevents credential leakage on cross-host redirects, bounds log memory to `CI_LOG_TAIL_BYTES`, gates CI retrigger behind `allowRetrigger: false`).
- Two-way door: additive config key (`allowRetrigger` defaults to `false`) and pure-Python classifier/sanitizer changes; revert commits without data migration.

#### Context
- Resolves: Round 6 closure A1–A8. Relates to: PR 1. ADR/RFC: `None`.

---

### PR 3 — Resume-from-FAILED Compatibility Across Config Changes (`e0c66b5`)

#### What
- Allow `resume_failed` to fork a `FAILED` run when step timeouts or policies changed compatibly, while keeping `_load` strict for live runs.
- Reject incompatible changes (removed failed stage, missing consumed artifacts, changed completed step) with an error suggesting `Run again`.
- Record applied definition/policy diffs in `recovery_notes` and `WORKFLOW_RESUMED` metadata.

#### Why
Operators could not resume a `FAILED` run after increasing a step timeout (e.g. `120 -> 7200`) in project config because `_load` rejected any definition mismatch.

#### How
- `src/asf/orchestrator/resume_compat.py`: `validate_resume_compatibility`, `describe_resume_diffs`, `failed_stage_of`.
- `src/asf/orchestrator/engine.py`, `run_lifecycle.py`: `_load_raw` and `_prepare_resumed_run`.
- `tests/unit/test_resume_failed_compat_b1.py`.

#### Verification
- Minimal check: `.venv/Scripts/python.exe -m pytest tests/unit/test_resume_failed_compat_b1.py -q`.

#### Risk & Rollback
- Security impact: none (read-only inspection of source run; live `_load` remains strict).
- Two-way door: isolated to `resume_failed_execution` and `resume_compat.py`; revert commit cleanly.

#### Context
- Resolves: Operational issue B1. Relates to: PR 1, PR 2. ADR/RFC: `None`.

---

## Operator Pre-Merge Checklist

1. Review `projects/myagent.yaml`: confirm `ciFeedback.allowRetrigger` (keep `false` unless CI retrigger is desired), `execution.maxConcurrentRuns`, and `testCommands` timeouts.
2. Restart the backend and dashboard build (`npm run build` in `apps/dashboard`) so the new code is active.
3. Run `python scripts/doctor.py` to confirm `.venv` (Python 3.13.5), dependencies, and sandbox paths are healthy.
4. Run 1 end-to-end smoke workflow run, verify `SlotHoldersCard`, `WorkflowDetail`, and `LiveMap` show matching status, and verify `TEST_PROGRESS` heartbeats complete without `lost_race`.
