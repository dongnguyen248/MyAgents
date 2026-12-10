# Smart Fix Retry & Operator Escalation

This guide documents the smart retry, failure triage, regression rollback, and operator escalation controls for the `Run tests <-> Fix code` loop in `Feature Development` (`src/asf/orchestrator/code_loop.py`, `src/asf/orchestrator/fix_budget.py`, `src/asf/orchestrator/test_triage.py`, `src/asf/orchestrator/handoff_report.py`, `src/asf/orchestrator/operator_actions.py`).

## Configuration (`CodeLoopPolicy`)

| Field | Default | Description |
|---|---:|---|
| `max_fixes` | `3` | Base fix budget before dynamic extension checks apply. |
| `hard_cap_fixes` | `6` | Maximum fix attempts allowed automatically when making `PROGRESS`. |
| `stalled_stop_after` | `2` | Stop early (`FIX_NO_PROGRESS`) after this many consecutive `STALLED` attempts. |
| `rollback_on_regression` | `True` | Restore `run.artifacts["CODE"]` to the best prior snapshot on `REGRESSION`. |
| `flaky_retest_count` | `1` | Rerun count when failure fingerprint matches a previously passing signature without code changes. |
| `triage_llm_enabled` | `False` | Run LLM triage on every failure (default uses heuristic triage only). |
| `triage_llm_on_first_stall` | `True` | Run 1 short LLM triage call on the first `STALLED` attempt. |
| `escalate_model_tier_from_attempt` | `3` | Upgrade `modelTier` to `"complex"` from this attempt onward (`None` disables). |

To disable dynamic budget extension and keep a strict fixed cap, set `hard_cap_fixes` equal to `max_fixes` (for example, `hard_cap_fixes: 3` when `max_fixes: 3`).

## Escalation Reasons

- `FIX_NO_PROGRESS`: Consecutive `STALLED` attempts reached `stalled_stop_after` or collection error repeated without progress.
- `TEST_ISSUE`: Flaky test confirmed (failed then passed on rerun without code changes).
- `SPEC_OR_PLAN_ISSUE`: Triage identified a specification or plan mismatch rather than a code bug.
- `ENV_FAILURE`: Missing Python module, interpreter error, or environment failure (no fix budget burned).
- `TEST_TIMEOUT`: Test command exceeded its timeout (no fix budget burned).
- Budget / Hard Cap Exhausted: Reached `max_fixes` without `PROGRESS`, or reached `hard_cap_fixes`.

## Operator APIs & Audit Trail

- `POST /runs/{run_id}/escalation/resume`
  - Body: `{ "reason": "...", "guidance": "...", "extraFixes": 2 }` (`extraFixes` 1–20, default 2).
  - Preserves `_fixAttempts` and `revisions["fixing"]`, increments `_extraFixBudget`, stores `_operatorGuidance`, and resumes execution.
- `POST /runs/{run_id}/escalation/rewind`
  - Body: `{ "targetStage": "IMPLEMENTING" | "PLAN", "reason": "..." }`.
  - Creates a new child run inheriting `SPEC` (and `PLAN` when rewinding to `IMPLEMENTING`), sets `parentRunId` and `rewindReason`, and keeps the escalated run as history.
- `POST /runs/{run_id}/escalation/skip-tests`
  - Restricted to `NO_TESTS` or `TEST_ISSUE` escalations with a mandatory `reason`.

All operator actions (`resume`, `rewind`, `skip`, `cancel`, `approve`) emit a `WORKFLOW_OPERATOR_ACTION` event on `run.observations`.

## Operator Runbook

1. **Read the Handoff Report** in the Escalated panel (`rootCauseHypothesis`, `attemptsTimeline`, `topFiles`).
2. **Making `PROGRESS` at cap**: Provide targeted `guidance` and `extraFixes` (e.g. `2`), then click **Grant extra fixes & resume**.
3. **Confirmed `TEST_ISSUE` (flaky)**: Use **Retest** or **Skip tests** with a documented reason.
4. **Confirmed `SPEC_OR_PLAN_ISSUE` or wrong implementation direction**: Use **Rewind to Implement** or **Rewind to Write plan**.
