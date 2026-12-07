# Tasks: Deterministic Pre-Review Gate (P0.2)

**Input**: Design documents from `specs/016-pre-review-static-gate/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/internal-static-gate.md`, `quickstart.md`)  
**Rule**: Two-stage test-first per checkpoint (Stage A: write tests, STOP & wait for user to confirm FAIL on feature assertion; Stage B: implement). AI NEVER runs `pytest`, `ruff`, `mypy`, `bandit`, or `check_code_structure.py` directly; every checkpoint ends with `LỆNH CẦN CHẠY` + checkpoint mutation checks. Do NOT tick `[X]` until user confirms pass.

> [!WARNING]
> **Deployment / Merge Caution (CP2 vs CP4)**: **DO NOT deploy Checkpoint 2 to real/production environments before Checkpoint 4 completes**, because `observe` in Checkpoint 2 does not yet have persistent `staticGate` telemetry. Recommended: merge Checkpoints 2, 3, and 4 together as one release (or add minimal `staticGate` persistence in `observe` if Checkpoint 2 must ship standalone).

---

## Known Pre-Existing Flaky / Race Tests (from `015-pre-apply-syntax-gate/known-issues.md`)

- `tests/integration/test_preflight_wiring_r1.py::test_preflight_checks_the_endpoint_the_first_agent_will_use`: Pre-existing race under `pytest-xdist` CPU load (`_drive_worker` background thread vs. synchronous `service._drive(run.id)` entering `Orchestrator.tick(run_id)` concurrently → `ValueError: A run cannot be dispatched recursively`, ~6.7%–10% fail rate under parallel load, passes 8/8 in isolation). Do not confuse with `016` regressions.

---

## Checkpoint 1 — Pure Modules (`static_gate_parser.py`, `static_gate.py`, Constants)

**Goal**: Independently mergeable pure parsing, exit-code classification, pre-existing violation filtering, safe argv building, tamper detection, and finding construction (`mode` disabled when unconfigured).  
**Stage A Note**: Pure-module tests failing at pytest collection with `ModuleNotFoundError` because `static_gate_parser.py` / `static_gate.py` do not exist yet is **acceptable** in Checkpoint 1 (matching `015`).

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T001 [P] [US3] Write unit tests for exit-code classification (`0`→`passed`, violation exit parsed `ruff concise`/`ruff json`/`mypy`/`tsc` exit `1` & `2`/`generic`, violation exit unparseable→bounded redacted tail finding, other non-zero e.g. `tsc` exit `3`/`4`→`infra_failure`, `timed_out`→`timeout`) in `tests/unit/test_static_gate_parser.py`
- [X] T002 [P] [US1] Write **separate** unit tests for pre-existing violation filtering AND base-ref cache key `(base_ref, file_sha256, check_name)` (base-ref unchanged violations ignored → `passed`; 1 new violation added alongside existing → only 1 finding; `--baseline` tool uses native baseline; distinct `base_ref` keys never collide) in `tests/unit/test_static_gate_parser.py`
- [X] T003 [P] [US3] Write **separate** unit tests for dangerous filenames (`-`, `--config=`, `../`, absolute path, symlink escape, shell metacharacters), `--` argument separation, and autofix flag rejection (`--fix`, `--write`, `--in-place`, `-i`, `--unsafe-fixes`) in `tests/unit/test_static_gate_security.py`
- [X] T004 [P] [US3] Write **separate** unit tests for multi-line PEM & token secret redaction across static-gate findings, tail excerpts, and logs in `tests/unit/test_static_gate_security.py`
- [X] T005 [P] [US3] Write **separate** unit tests for tamper detection running **before** tool execution (default configs + command-referenced scripts/`package.json`/`tsconfig*`/ESLint configs + additive `protectedConfigPaths` cannot shrink defaults) in `tests/unit/test_static_gate_security.py`
- [X] T006 [P] [US1] Write unit tests for `CODE_REVIEW` finding builder (`<= 20` violations, `<= 4000` chars, `"N other violations omitted"`, `line_window.py` numbered excerpts) in `tests/unit/test_static_gate_parser.py`
- [X] T007 List `LỆNH CẦN CHẠY` with exact expected Stage A FAIL per test (`ModuleNotFoundError` acceptable at collection for new pure modules) and STOP for user run

### Stage B — Implementation

- [X] T008 Add canonical constants (`MAX_STATIC_FINDINGS`, `MAX_STATIC_FINDING_CHARS`, `DEFAULT_STATIC_GATE_TIMEOUT_SECONDS`, `DEFAULT_VIOLATION_EXIT_CODES`, `DEFAULT_PROTECTED_CONFIG_PATHS`, `FORBIDDEN_AUTOFIX_FLAGS`, `STATIC_GATE_CONFIG_TAMPERED`) in `src/asf/common/constants/limits.py`, `src/asf/common/constants/paths.py`, and `src/asf/common/constants/errors.py` (all 3 files verified present)
- [X] T009 Implement pure parsers (`ruff`, `mypy`, `tsc`, generic), exit-code classifier, and base-ref pre-existing violation filter + `(base_ref, file_sha256, check_name)` cache key helpers in `src/asf/orchestrator/static_gate_parser.py`
- [X] T010 Implement `StaticCheckSpec`, `StaticGateConfig`, `StaticViolation`, `StaticCheckOutcome`, `StaticGateStats`, safe argv builder, tamper detector, and `CODE_REVIEW` finding builder in `src/asf/orchestrator/static_gate.py`
- [X] T011 Verify unchanged behavior when `staticChecks` is absent + list `LỆNH CẦN CHẠY` for Checkpoint 1 verification (`pytest`, `ruff`, `mypy`, `bandit`, `check_code_structure.py`) + populate CP1 rows in Traceability Matrix
- [X] T046 Update `specs/016-pre-review-static-gate/mutation-checks.md` for CP1 and run Checkpoint 1 1-line mutations (user runs after checking `git diff`, restores via `git restore` post-commit)

---

## Checkpoint 2 — Project Config + Orchestrator Hook (`off` & `observe`, Pre-Existing Base-Ref Filter, Write Isolation)

**Goal**: Project YAML validation, `configure_static_gate(sandbox)`, orchestrator hook after `Trigger.COMPLETE` running `off`/`observe` with base-ref pre-existing filtering + cache, write-tool isolation, without blocking `ReviewAgent` or changing prompts/goldens.  
**Stage A Note**: From Checkpoint 2 onward, integration tests MUST collect cleanly and FAIL at **feature assertions**, never at setup/stub/API errors.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T012 [P] [US2] Write project config validation tests (`staticChecks`, explicit `violationExitCodes` per tool e.g. `tsc` `[1, 2]`, `staticGate.mode` defaulting to `observe` when `staticChecks` declared, autofix-flag ban, write-tool warning on `ruff format` without `--check` / `prettier --write`, additive `protectedConfigPaths`) in `tests/unit/test_static_gate_config.py`
- [X] T013 [P] [US2] Write **separate** test for golden prompt zero-diff (`tests/unit/test_prompt_goldens.py` / `tests/golden/prompts/review.txt`) and unchanged `ReviewAgent` prompt when `staticChecks` is absent or `mode: off` in `tests/integration/test_pre_review_static_gate.py`
- [X] T014 [P] [US2] Write `observe` mode test (runs checks, records `observed`/`observedViolations`, does NOT block or alter `ReviewAgent` prompt, checks tamper **before** tool execution) in `tests/integration/test_pre_review_static_gate.py`
- [X] T042 [P] [US1] Write **separate** `observe` integration tests for base-ref pre-existing violation filtering & cross-ref cache isolation (pre-existing violations only → `observedViolations == 0`; 1 new violation added → `observedViolations == 1`; cache isolated across `main` vs `feature-x`) in `tests/integration/test_pre_review_static_gate.py`
- [X] T043 [P] [US3] Write **separate** test verifying write-capable tools (`ruff format` without `--check`, `prettier --write`) run on a disposable copy and NEVER write back to the run's working tree in `tests/integration/test_pre_review_static_gate.py`
- [X] T015 [P] [US1] Write gate precedence & exclusion tests (blocked by secret/syntax gate → static gate never runs; `SyntaxDiagnostic` files in `observe` excluded; delete-only/`excludePaths` do not pass deleted files; all excluded → `skipped`; `no_sandbox` → `skipped` + redacted warning) in `tests/integration/test_pre_review_static_gate.py`
- [X] T016 List `LỆNH CẦN CHẠY` with exact expected Stage A FAIL/PASS per test (feature assertions only) and STOP for user run

### Stage B — Implementation

- [X] T017 Implement `StaticCheckSettings`, `StaticGateSettings`, `static_gate_of`, write-tool warning, and `ProjectProfile` validation in `src/asf/configuration/project.py`
- [X] T018 Implement `configure_static_gate(sandbox)` and `src/asf/orchestrator/static_gate_runner.py` (`off`/`observe` modes, `no_sandbox` warning+skip, isolated disposable copy/worktree execution, base-ref pre-existing violation filter + `(base_ref, file_sha256, check_name)` cache, `SyntaxDiagnostic` exclusion) hooked after `Trigger.COMPLETE` in `src/asf/orchestrator/engine.py`
- [X] T019 Verify unchanged behavior when `staticChecks` is absent + list `LỆNH CẦN CHẠY` for Checkpoint 2 verification + populate CP2 rows in Traceability Matrix
- [X] T047 Update `specs/016-pre-review-static-gate/mutation-checks.md` for CP2 and run Checkpoint 2 1-line mutations

---

## Checkpoint 3 — `enforce` Mode, `FixAgent` Routing, `no-progress`, Crash Recovery & Tamper Hard-Block

**Goal**: Full `enforce` gating: skip `ReviewAgent`, route `CODE_REVIEW` (`created_by="static-gate"`) to `FixAgent` via `max_fixes` / `CODE_FIX_ESCALATED`, `fix_diagnostics` no-progress, `(codeArtifactId, codeVersion)`-scoped `ReviewAgent` passed note, `STATIC_GATE_CONFIG_TAMPERED` hard-block, and crash fail-open.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T020 [P] [US1] Write **separate** test verifying `enforce` violations skip `ReviewAgent` and produce synthetic `CODE_REVIEW` (`created_by="static-gate"`) passing `_linked_output` and usable by `FixAgent` (`line_window` context) in `tests/integration/test_pre_review_static_gate.py`
- [X] T044 [P] [US1] Write **separate** test verifying `CODE_REVIEW` artifact has `created_by="static-gate"` (distinct from `"agent-review"`) so dashboard/store consumers distinguish gate findings from `ReviewAgent` in `tests/integration/test_pre_review_static_gate.py`
- [X] T021 [P] [US1] Write tests for `max_fixes` counting, `CODE_FIX_ESCALATED` on exhaustion, and `fix_diagnostics` no-progress termination on repeated identical static violations in `tests/integration/test_pre_review_static_gate.py` and `tests/unit/test_fix_diagnostics.py`
- [X] T022 [P] [US1] Write `enforce` integration tests for pre-existing base-ref violations (unchanged → `passed=1`, `ReviewAgent` runs; +1 new violation → only 1 finding to `FixAgent`) in `tests/integration/test_pre_review_static_gate.py`
- [X] T023 [P] [US2] Write **separate** test verifying `ReviewAgent` passed-checks note is keyed by `(codeArtifactId, codeVersion)` and NEVER leaks to a new `CODE` or across `resume_failed` in `tests/integration/test_pre_review_static_gate.py`
- [X] T024 [P] [US3] Write **separate** tests for `STATIC_GATE_CONFIG_TAMPERED` hard-fail (no LLM repair, artifact saved, `resume_failed` does not repeat blocked `ChangeSet`), mixed `violations + infra_failure` (`blockedReview`), and total timeout in `tests/integration/test_pre_review_static_gate.py`
- [X] T045 [P] [US3] Write **separate** test for process crash mid-sync gate followed by `recover()` / resume into `REVIEWING` without gate execution (intentional fail-open, no crash, warning logged) in `tests/integration/test_pre_review_static_gate.py`
- [X] T025 List `LỆNH CẦN CHẠY` with exact expected Stage A FAIL per test and STOP for user run

### Stage B — Implementation

- [X] T026 Implement `static_violation_signature` and `is_unchanged_static_failure` in `src/asf/orchestrator/fix_diagnostics.py`
- [X] T027 Implement `enforce` routing in `src/asf/orchestrator/static_gate_runner.py` and `src/asf/orchestrator/engine.py` (`CODE_REVIEW` publication with `created_by="static-gate"`, `_request_fix`, `STATIC_GATE_CONFIG_TAMPERED` hard-fail, `src/asf/orchestrator/run_lifecycle.py` cleanup on `resume_failed`)
- [X] T028 Update `src/asf/agents/review/prompts.py` to emit passed-checks note ONLY when `_staticGatePassed` matches `(code.id, code.version)`
- [X] T029 Verify unchanged behavior when `staticChecks` is absent + list `LỆNH CẦN CHẠY` for Checkpoint 3 verification + populate CP3 rows in Traceability Matrix
- [X] T048 Update `specs/016-pre-review-static-gate/mutation-checks.md` for CP3 and run Checkpoint 3 1-line mutations

---

## Checkpoint 4 — Telemetry (`try / finally`), `MapEvent` & `resume_compat`

**Goal**: Deterministic `try / finally` counter invariant across all exits including `Exception`/`CancelledError`, `staticGate` persistence, `MapEvent` gate pulses, and `resume_compat` for historical runs.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T030 [P] [US4] Write **separate** test asserting `checked == passed + blockedReview + infraFailures + observed + skipped` across EVERY branch including `Exception` and `asyncio.CancelledError` via `caplog.records[i].static_gate` in `tests/integration/test_pre_review_static_gate.py`
- [X] T031 [P] [US4] Write **separate** test for persisted `staticGate` (`reviewCallsSaved`, `staticGateFixRounds`, `perCheck`, `durationMs`) and `MapEvent` (`type="gate"`, `station="gates"`, counts-only) in `tests/integration/test_pre_review_static_gate.py` and `tests/unit/test_map_tap.py`
- [X] T032 [P] [US4] Write `resume_compat` backward-compatibility tests for historical runs lacking `staticGate` or having `null` / wrong-type `staticGate` in `tests/unit/test_resume_failed_compat_b1.py`
- [X] T033 List `LỆNH CẦN CHẠY` with exact expected Stage A FAIL/PASS per test and STOP for user run

### Stage B — Implementation

- [X] T034 Implement `try / finally` invariant accounting, `extra={"static_gate": ...}` structured logging, and `staticGate` persistence in `src/asf/orchestrator/static_gate_runner.py`
- [X] T035 Implement `emit_static_gate` in `src/asf/agents/_shared/map_emit.py` and verify `resume_compat` tolerance in `src/asf/orchestrator/resume_compat.py`
- [X] T036 Verify unchanged behavior when `staticChecks` is absent + list `LỆNH CẦN CHẠY` for Checkpoint 4 verification + populate CP4 rows in Traceability Matrix
- [X] T049 Update `specs/016-pre-review-static-gate/mutation-checks.md` for CP4 and run Checkpoint 4 1-line mutations

---

## Checkpoint 5 — Documentation, Rollout & Full Verification

- [X] T037 [P] Add commented `staticGate` and `staticChecks` (with explicit `violationExitCodes`, e.g. `ruff: [1]`, `mypy: [1]`, `tsc: [1, 2]`) example configuration in `docs/projects/myagent.example.yaml`
- [X] T038 [P] Finalize `specs/016-pre-review-static-gate/quickstart.md` and create `specs/016-pre-review-static-gate/rollout.md` (default `observe`, warning not to deploy CP2 without CP4 telemetry, criteria to switch to `enforce`, read-only MariaDB/SQLite queries, quick disable / `excludePaths`, sync `_apply_result` crash fail-open behavior)
- [X] T039 [P] Finalize `specs/016-pre-review-static-gate/mutation-checks.md` consolidating all CP1–CP4 1-line mutations with `git diff` + `git restore` recovery instructions
- [X] T040 Audit and verify all FR-001..FR-010 & SC-001..SC-007 rows in the Traceability Matrix below have zero missing coverage
- [X] T041 Verify unchanged behavior when `staticChecks` is absent + list final `LỆNH CẦN CHẠY` for full repository verification (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure.py`, `gitleaks`, `pytest -n auto --dist loadscope -q`)

---

## Traceability Matrix (`FR-001..FR-010` & `SC-001..SC-007`)

*(Populated incrementally at the end of each checkpoint: T011 → CP1, T019 → CP2, T029 → CP3, T036 → CP4, T040 → final audit.)*

| Spec ID | Requirement / Criterion | Verifying Task(s) | Exact Test (`file::test`) *(filled per checkpoint)* | Implementation sai nào lọt qua |
|---|---|---|---|---|
| **FR-001** | Optional `staticChecks`, explicit `violationExitCodes`, `mode` (absent=off, declared without mode=`observe`), `excludePaths`, additive `protectedConfigPaths`, total timeout | T012, T013 | `test_static_gate_config.py::test_static_gate_*`, `test_static_checks_*`, `test_protected_config_paths_cannot_shrink_defaults_in_config` | Config validator accepting autofix flags or shrinking defaults |
| **FR-002** | Runs after `015`/secret checks & before `ReviewAgent`; `SyntaxDiagnostic` excluded; all excluded → `skipped` | T015 | `test_pre_review_static_gate.py::test_static_gate_skipped_when_blocked_by_secret_gate`, `test_static_gate_excludes_syntax_diagnostic_files_in_observe`, `test_static_gate_delete_only_and_exclude_paths_skip_when_no_candidate_files` | Running static gate when `SyntaxDiagnostic` exists in `observe` |
| **FR-003** | Sequential `SandboxPort` execution, total timeout, disposable copy/worktree (no write-back), config-only commands | T014, T015, T024, T043 | `test_pre_review_static_gate.py::test_observe_mode_runs_checks_records_telemetry_without_blocking_review`, `test_write_capable_tool_runs_in_isolated_sandbox_without_mutating_run_tree`, `test_static_checks_without_sandbox_logs_warning_and_skips`, `test_enforce_total_timeout_marks_remaining_checks_timeout` | Mutating run tree on write-tool or passing deleted paths |
| **FR-004** | Exit-code classification (`0`, violation exit parsed/tail, `tsc` `1` & `2`, other non-zero `infra_failure`, `timeout`) | T001 | `test_static_gate_parser.py::test_classify_and_parse_tool_outputs`, `test_ruff_json_malformed_or_incomplete_items_never_crash` | Classifying unparseable violation exit or `tsc` exit `2` as `infra_failure` |
| **FR-005** | `infra_failure` isolation + pre-existing violation filtering + base-ref cache + mixed `violations`+`infra_failure` | T001, T002, T022, T024, T042 | `test_static_gate_parser.py::test_pre_existing_violations_on_base_ref_ignored`, `test_one_new_violation_added_only_returns_new_finding`, `test_base_ref_cache_key_isolated_across_refs`; `test_pre_review_static_gate.py::test_observe_pre_existing_*`, `test_enforce_pre_existing_base_ref_violations_pass_and_one_new_routes_one_finding`, `test_enforce_mixed_violations_and_infra_failure_blocks_review` | Counting base-ref violations or colliding cache across refs |
| **FR-006** | `enforce` skips `ReviewAgent`, caps 20/4000, `line_window`, `created_by="static-gate"`, `max_fixes`, `CODE_FIX_ESCALATED`, `fix_diagnostics` | T006, T020, T021, T044 | `test_static_gate_parser.py::test_build_static_review_artifact_*`; `test_pre_review_static_gate.py::test_enforce_violations_skip_review_and_route_to_fix_with_line_window`, `test_static_gate_code_review_artifact_has_distinct_created_by`, `test_enforce_counts_max_fixes_and_escalates`, `test_enforce_repeated_static_violations_trigger_no_progress`; `test_fix_diagnostics.py::test_static_violation_signature_and_unchanged_static_failure` | Calling `ReviewAgent` or looping infinitely on identical violations |
| **FR-007** | Passed-checks note in `ReviewAgent` prompt (`enforce` only, keyed by `(codeArtifactId, codeVersion)`); golden zero-diff | T013, T014, T023 | `test_pre_review_static_gate.py::test_no_static_checks_and_off_mode_unchanged_and_golden_matches`, `test_enforce_passed_note_scoped_to_code_version_and_cleared_on_new_code` | Leaking stale passed note to new `CODE` or changing `off`/`observe` |
| **FR-008** | Secret redaction (`redact_text`) & bounded output across all channels (incl. multi-line PEM) | T003, T004 | `test_static_gate_security.py::test_static_gate_redacts_secrets_across_findings_and_tail`, `test_safe_check_argv_*`, `test_validate_static_check_command_rejects_autofix_flags` | Unredacted secret in tail finding or log |
| **FR-009** | Hard-block config tamper (`STATIC_GATE_CONFIG_TAMPERED`, no LLM repair, checked before tools, `resume_failed` safe) | T005, T014, T024 | `test_static_gate_security.py::test_detect_protected_config_tamper_*`, `test_protected_config_paths_cannot_shrink_defaults`; `test_pre_review_static_gate.py::test_observe_mode_checks_tamper_before_running_tools`, `test_enforce_tamper_hard_fails_without_llm_repair_and_resume_safe` | Running `mypy` plugin / `package.json` script before tamper check |
| **FR-010** | `try / finally` invariant (`checked == passed + blockedReview + infraFailures + observed + skipped`), `MapEvent`, `resume_compat`, crash fail-open | T030, T031, T032, T045 | `test_pre_review_static_gate.py::test_static_gate_invariant_all_branches_and_cancel`, `test_static_gate_persisted_telemetry_and_map_event`, `test_crash_mid_gate_recovers_into_reviewing_fail_open`; `test_map_tap.py::test_emit_static_gate_emits_counts_only_gate_pulse`; `test_resume_failed_compat_b1.py::test_resume_failed_compat_without_static_gate_and_with_null_wrong_type` | Missing `failed`/`skipped` update on `CancelledError` or breaking `resume_failed` |
| **SC-001** | 100% unconfigured / `off` zero-diff | T013 | `test_pre_review_static_gate.py::test_no_static_checks_and_off_mode_unchanged_and_golden_matches` | Any diff in `tests/golden/` |
| **SC-002** | 100% `enforce` violations skip `ReviewAgent` & route `source="static-gate"` to `FixAgent` | T020, T044 | `test_pre_review_static_gate.py::test_enforce_violations_skip_review_and_route_to_fix_with_line_window`, `test_static_gate_code_review_artifact_has_distinct_created_by` | `ReviewAgent` still invoked |
| **SC-003** | 100% infra/timeout failures isolated without findings | T001, T024, T045 | `test_static_gate_parser.py::test_classify_and_parse_tool_outputs[other-nonzero-infra|timed-out]`; `test_pre_review_static_gate.py::test_enforce_mixed_violations_and_infra_failure_blocks_review`, `test_enforce_total_timeout_marks_remaining_checks_timeout`, `test_crash_mid_gate_recovers_into_reviewing_fail_open` | Creating `FixAgent` findings on missing tool |
| **SC-004** | 0 unredacted secrets on any channel | T004 | `test_static_gate_security.py::test_static_gate_redacts_secrets_across_findings_and_tail` | Secret leaking in finding/prompt/log/telemetry |
| **SC-005** | Repeated violations trigger `fix_diagnostics` no-progress | T021 | `test_pre_review_static_gate.py::test_enforce_repeated_static_violations_trigger_no_progress`, `test_fix_diagnostics.py::test_static_violation_signature_and_unchanged_static_failure` | Repeating identical fix until `max_fixes` |
| **SC-006** | Pre-existing violations ignored; 1 new violation → 1 finding | T002, T022, T042 | `test_static_gate_parser.py::test_pre_existing_violations_on_base_ref_ignored`, `test_one_new_violation_added_only_returns_new_finding`; `test_pre_review_static_gate.py::test_observe_pre_existing_*`, `test_enforce_pre_existing_base_ref_violations_pass_and_one_new_routes_one_finding` | Reporting pre-existing base-ref errors |
| **SC-007** | Exit-code taxonomy (`violations` tail vs `infra_failure` vs `timeout`, `tsc` `1`/`2`) | T001 | `test_static_gate_parser.py::test_classify_and_parse_tool_outputs`, `test_ruff_json_malformed_or_incomplete_items_never_crash` | Misclassifying unparseable violation exit as `infra_failure` |
