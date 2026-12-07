# Research: Deterministic Pre-Review Gate (P0.2)

**Feature**: `016-pre-review-static-gate`  
**Date**: 2026-12-07

---

## 1. Orchestrator Insertion Point, `ReviewAgent` Context & `resume_failed`

- **Transition from code generation to review**:
  - `src/asf/orchestrator/engine.py:734-748` (`_apply_result`): After `ImplementAgent` or `FixAgent` succeeds (`step.agent_type in ("implement", "fix")`), `_linked_output` (`:735`) and `handle_repeated_fix_changeset` (`:737`) run, prior `CODE_REVIEW`/`TEST_REPORT` are popped (`:739-740`), `self._publish_artifacts(run, result)` publishes `CODE` (`:741`), and `apply(self._graph, run.state, Trigger.COMPLETE)` (`:744`) transitions to `steps["review"].stage` (`REVIEWING`, `src/asf/orchestrator/code_loop.py:110`).
- **How `ReviewAgent` is skipped & `FixAgent` receives `CODE_REVIEW`**:
  - `src/asf/orchestrator/engine.py:836-850` (`_request_fix`): Calls `Trigger.REQUEST_CHANGES` then `Trigger.REVISE` → `REWORK` → `CODE_FIX` (within `max_fixes` at `code_loop.py:89,105-106`) or `CODE_FIX_ESCALATED`.
  - **Design Gap (E1 — `Trigger.REQUEST_CHANGES` edges)**: `code_loop.py:103-104` only allows `REQUEST_CHANGES` from `review` and `test` stages. Running the static gate in `_apply_result` after `apply(Trigger.COMPLETE)` moves `run.state` to `REVIEWING` allows calling `_request_fix(run)` with zero `StageGraph` changes and without dispatching `ReviewAgent`.
- **Synthetic `CODE_REVIEW` compatibility with `FixAgent`**:
  - `src/asf/agents/fix/agent.py:150-183` & `:226-229`: `FixAgent._check` accepts any `CODE_REVIEW` artifact whose `metadata` matches `codeArtifactId == code.id`, `codeVersion == code.version`, and `taskItemId == request.input["taskItemId"]` with a unique `artifact.id`; `FixAgent._findings` converts it via `tail_artifact_for_prompt`. `FixAgent` does NOT require `created_by == "agent-review"`, so `created_by="static-gate"` works out of the box and lets the dashboard distinguish gate findings from LLM `ReviewAgent` (`"agent-review"`).
- **How `ReviewAgent` receives `run.context`**:
  - `src/asf/orchestrator/engine.py:640`: `_prepare_dispatch` constructs `AgentRequest(..., context=deepcopy(run.context), ...)`. Thus `ReviewAgent` receives `run.context` directly. Stale passed-checks notes are prevented by keying `_staticGatePassed` on `(codeArtifactId, codeVersion)`, clearing it when a new `CODE` is published, and clearing it in `run_lifecycle._build_resumed_run`.
- **Sync execution in `_apply_result` & crash behavior (Design Gap E4)**:
  - `tick()` (`engine.py:401-424`) runs `_dispatch` / `_apply_result` in Phase 2 outside any store transaction, so a synchronous static gate (default `totalTimeoutSeconds = 120`) adds at most `120s` to `tick()` without holding DB locks.
  - If the process crashes mid-gate before Phase 3 commits, `run.in_flight` stays set; `recover()` re-runs `IMPLEMENTING`/`CODE_FIX`. If a run commits `REVIEWING` without gate execution, `ReviewAgent` runs normally (fail-open; documented in rollout/known-issues).
- **`resume_failed` after `STATIC_GATE_CONFIG_TAMPERED` (D2)**:
  - `src/asf/orchestrator/run_lifecycle.py:209-230` & `src/asf/orchestrator/resume_compat.py:38-52`: `failed_stage_of` picks the last live stage (`IMPLEMENTING` or `CODE_FIX`) from `WORKFLOW_STARTED`/`WORKFLOW_STAGE_CHANGED`. By failing **before** advancing `run.state` to `REVIEWING` (and storing the `CODE_REVIEW` tamper artifact in `run.artifact_history` + clearing the tampered `CODE` on `_build_resumed_run` for `IMPLEMENTING`, or keeping `previousFixError` context for `CODE_FIX`), `resume_failed` will re-run `IMPLEMENTING`/`CODE_FIX` rather than repeating or passing the blocked `ChangeSet`.

---

## 2. `SandboxPort` Injection, Worktree Reuse & Write-Tool Safety

- **Injecting `SandboxPort` (D1, Design Gap E2)**:
  - `src/asf/orchestrator/engine.py:116-138` does not accept `SandboxPort` (`RealPreflight` holds one in `preflight_port.py:212`). Adding `configure_static_gate(sandbox: SandboxPort | None)` (default `None`) preserves all existing callers. If `staticChecks` is configured without a sandbox, the runner logs a redacted warning and records `staticGate.skipped = 1` (`reason="no_sandbox"`).
- **Direct-mode write safety (`src/asf/tools/local.py:1062-1086`, Design Gap E5)**:
  - `WorkspaceSandbox._run_direct` applies changes directly to `journal.root` using `RunJournal` undo. If a misconfigured command writes files (e.g. `ruff format` without `--check`, `prettier --write`, `eslint --fix`), it could mutate the run tree.
  - Mitigation: reject autofix flags at config load (`project.py`), warn on config load for write-capable formatter commands without check-only flags, and execute static checks on a disposable copy/worktree without ever writing back to the run's working tree.
- **Pre-existing violations & base-ref caching**:
  - Post-`ChangeSet` runs all configured checks in one pass. For file-scoped checks with violations on `operation == "modify"` files, re-run ONLY those checks on `base ref` (empty `ChangeSet`) scoped to those files, matching by `(path, code, normalized_line_text)` (line-number independent). `operation == "create"` files have no pre-existing violations; tools with `--baseline` (e.g. `check_code_structure.py --baseline`) use their native baseline. Base-ref results are cached by `(base_ref, file_content_sha256, check_name)` so refs never mix.
  - **Cost**: 1–2 local CLI runs (~50–500ms) vs. 1 LLM `ReviewAgent` call (seconds + token cost).

---

## 3. Constants, Diagnostics & Existing Utilities

- **Canonical constants location (`src/asf/common/constants/`)**:
  - Verified directory contents: `artifacts.py`, `errors.py`, `limits.py`, `llm.py`, `map_delivery.py`, `paths.py`.
  - Place `MAX_STATIC_FINDINGS = 20`, `MAX_STATIC_FINDING_CHARS = 4000`, `DEFAULT_STATIC_GATE_TIMEOUT_SECONDS = 120`, `DEFAULT_VIOLATION_EXIT_CODES = (1,)` in `limits.py`; `DEFAULT_PROTECTED_CONFIG_PATHS` and `FORBIDDEN_AUTOFIX_FLAGS` in `paths.py`; `STATIC_GATE_CONFIG_TAMPERED` in `errors.py`.
- **`fix_diagnostics.py` (`E3`)**:
  - `src/asf/orchestrator/fix_diagnostics.py:156-167, 228-235`: `has_repeated_changeset` compares byte-identical `CODE` artifacts; `failure_signature` parses `TEST_REPORT` only. Add `static_violation_signature(review_artifact)` and `is_unchanged_static_failure(run, review_artifact)` to detect repeated identical `static-gate` violation sets (`AC10`/`SC-005`).
- **`paths.py` vs. `static-gate-config`**:
  - `src/asf/agents/_shared/paths.py:30-40`: `ALWAYS_DENIED_PATTERNS` omits `pyproject.toml`, `ruff.toml`, `mypy.ini`, `.code-structure-baseline.json`, and `projects/*.yaml`. Config tamper protection runs **before** any static-check command in both `enforce` (hard fail `STATIC_GATE_CONFIG_TAMPERED`, artifact saved, no LLM repair) and `observe` (recorded without executing checks on the tampered tree).
- **`tsc` exit-code semantics (verified against TypeScript `ExitStatus` enum)**:
  - `0` = `Success` (no diagnostics)
  - `1` = `DiagnosticsPresent_OutputsSkipped` (type errors with `--noEmit` / `noEmitOnError: true`)
  - `2` = `DiagnosticsPresent_OutputsGenerated` (type errors when emit was not skipped, e.g. `noEmitOnError: false`)
  - `3` / `4` = `InvalidProject_OutputsSkipped` / `ProjectReferenceCycle_OutputsSkipped` (invalid project/config → `infra_failure`).
  - Therefore `tsc` configurations declare `violationExitCodes: [1, 2]`, whereas `ruff` and `mypy` declare `[1]`.
- **Reuse from `015`**:
  - `SyntaxDiagnostic` & `inspect_changeset_syntax` (`syntax_check.py:73-80`), `format_numbered_window` (`line_window.py:40-90`), `redact_text` (`security.py`), `tail_text` (`report_tail.py:27-51`), `emit_syntax_gate` pattern (`map_emit.py:118-154`), and `resume_compat.py`.
