# Implementation Plan: Deterministic Pre-Review Gate (P0.2)

**Branch**: `016-pre-review-static-gate` | **Date**: 2026-12-07 | **Spec**: [spec.md](spec.md)  
**Input**: Feature specification from `specs/016-pre-review-static-gate/spec.md`

---

## Summary

Insert a deterministic, sandbox-executed Pre-Review Static Gate (`P0.2`) between `ImplementAgent`/`FixAgent` (`CODE` publication) and `ReviewAgent` (`REVIEWING`) inside `Orchestrator`. Reuses `015-pre-apply-syntax-gate` (`SyntaxDiagnostic`, `line_window.py`, `redact_text`, `map_emit.py`, `resume_compat`) and existing `SandboxPort` / `report_tail` / `fix_diagnostics` / `max_fixes` infrastructure. When `staticChecks` is absent or `mode: off`, behavior and `tests/golden/` prompts are 100% unchanged.

---

## Technical Context

**Language/Version**: Python 3.12+ (matches `pyproject.toml`)  
**Primary Dependencies**: Standard library (`json`, `re`, `posixpath`, `fnmatch`, `hashlib`, `time`) + existing `pydantic`, `SandboxPort`, `line_window`, `report_tail`, `security`, `fix_diagnostics` (**0 new dependencies**)  
**Storage**: `WorkflowExecution.results` / `run.context` / `run.artifact_history` (`resume_compat` additive optional dict)  
**Testing**: `pytest` (two-stage test-first: Stage A failing feature tests → Stage B implementation)  
**Target Platform**: Windows & Linux (`LocalSandbox`, `WorkspaceSandbox`)  
**Constraints**: Functions `<= 30` lines and `<= 4` parameters, files `<= 500` lines, zero new `.code-structure-baseline.json` violations, `mypy --strict` on `asf.orchestrator.*`, zero-diff on `tests/golden/` when `staticChecks` is absent.

---

## Constitution Check

*GATE: Checked pre-design and re-checked post-design against `.specify/memory/constitution.md` (v1.2.0).*

| Principle | Compliance & Enforcement |
|---|---|
| **I. Code Structure** | Pure parsing/filtering/finding builders separated into `static_gate_parser.py` and `static_gate.py`; orchestrator I/O in `static_gate_runner.py`. All functions `<= 30` lines, `<= 4` params, files `<= 500` lines. |
| **II. Security First** | Protected config tamper check runs **before** any tool executes (`STATIC_GATE_CONFIG_TAMPERED` hard-fail in `enforce`; no execution on tampered tree in `observe`). Untrusted `ChangeSet` paths validated via `validate_relative_path`, leading `"-"` rejected, passed after `"--"` with `shell=False`. Autofix flags banned at config load; static checks run on an isolated copy/worktree without writing back. All output redacted via `security.redact_text`. |
| **III. Verification Gates** | Must pass `ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure.py`, `gitleaks`, and `pytest` (run by user per session rule). |
| **IV. Git & PR Discipline** | No unsolicited commits/pushes; follow PR template when ready. |
| **V. No Hardcoding & Shared Constants** | Canonical constants placed in `src/asf/common/constants/limits.py` (`MAX_STATIC_FINDINGS = 20`, `MAX_STATIC_FINDING_CHARS = 4000`, `DEFAULT_STATIC_GATE_TIMEOUT_SECONDS = 120`, `DEFAULT_VIOLATION_EXIT_CODES = (1,)`), `paths.py` (`DEFAULT_PROTECTED_CONFIG_PATHS`, `FORBIDDEN_AUTOFIX_FLAGS`), and `errors.py` (`STATIC_GATE_CONFIG_TAMPERED`). |
| **VI. Deterministic-First ($0 > $0.01)** | Runs deterministic linters/typecheckers/structure checks before LLM `ReviewAgent`, skipping `ReviewAgent` on violations. |
| **VII. Single-Shot & Bounded Isolation** | Executed inside `SandboxPort` on isolated copy/worktree with per-check and `totalTimeoutSeconds = 120` budget; `ReviewAgent` and `FixAgent` remain single-shot. |
| **VIII. Offline & Human-Gated** | No automatic modification of prompts, rules, or project configs by agents. |
| **IX. Dependency Minimalism** | Zero new dependencies added. |
| **X. Test-First & Telemetry** | Two-stage test-first (`Stage A` → `Stage B`), `try / finally` accounting enforcing `checked == passed + blockedReview + infraFailures + observed + skipped`. |
| **XI. Backward Compatibility** | Additive optional `staticGate` telemetry; `resume_compat` handles absent, `None`, or malformed `staticGate` fields and clears tampered `CODE`/stale `_staticGatePassed` on `resume_failed`; `tests/golden/` zero-diff when unconfigured. |

---

## Project Structure & Architecture

### Source Modules
- `src/asf/common/constants/{limits,paths,errors}.py` *(modified)*: Canonical constants for bounds, default timeout, protected config paths, autofix-flag blocklist, and `STATIC_GATE_CONFIG_TAMPERED`.
- `src/asf/orchestrator/static_gate_parser.py` *(new, pure)*:
  - Parsers for `ruff` (`concise` / `json`), `mypy`, `tsc`, and generic `path:line(:col)?: (code )?message`.
  - Exit-code classifier (`0` → `passed`; in `violation_exit_codes` → `violations` with structured items or redacted `report_tail` fallback; other non-zero → `infra_failure`; `timed_out` → `timeout`).
  - Pre-existing violation filter: re-run affected checks on `base ref` only for modified files with violations, subtracting matches by `(path, code, normalized_line_text)` (line-number independent); new files treat all violations as new; `--baseline` tools use their own baseline. Base-ref cache keyed by `(base_ref, file_content_sha256, check_name)`.
- `src/asf/orchestrator/static_gate.py` *(new, pure)*:
  - `StaticCheckSpec`, `StaticGateConfig`, `StaticViolation`, `StaticCheckOutcome`, `StaticGateStats`.
  - Safe argument builder (validates relative paths, rejects leading `"-"`, inserts `"--"` before file arguments, rejects symlinks escaping root).
  - Protected config tamper detector (runs **before** tool execution): default set ∪ command-referenced files ∪ additive `protectedConfigPaths`.
  - Finding builder (`<= 20` violations, `<= 4000` chars, `"N other violations omitted"`, `line_window.format_numbered_window`) producing `CODE_REVIEW` artifact (`created_by="static-gate"`, full `_linked_output` metadata).
- `src/asf/orchestrator/static_gate_runner.py` *(new, orchestration I/O)*:
  - Runs checks sequentially via `SandboxPort` (on disposable copy/worktree, never writing back to run tree) with `totalTimeoutSeconds` and `try / finally` invariant accounting, structured logging (`extra={"static_gate": ...}`), and `emit_static_gate` (`MapEvent` `station="gates"`).
  - If `staticChecks` configured without `SandboxPort` (`D1`): logs redacted warning, sets `skipped=1, skipReason="no_sandbox"`, continues to `REVIEWING`.
  - Hooks into `Orchestrator._apply_result` (`src/asf/orchestrator/engine.py`) after `ImplementAgent`/`FixAgent` publishes `CODE`:
    - Clears stale `_staticGatePassed`.
    - `static-gate-config` tamper (`D2`) at `enforce`: stores `CODE_REVIEW` artifact (`created_by="static-gate"`) in `run.artifact_history`, fails run (`STATIC_GATE_CONFIG_TAMPERED`) before advancing to `REVIEWING`, no LLM repair; `resume_failed` clears tampered `CODE` / attaches context so humans fix config outside agent flow and resume cleanly.
    - `enforce` violations: checks `fix_diagnostics.is_unchanged_static_failure`, advances to `REVIEWING` and immediately calls `_request_fix(run)` (counts toward `max_fixes` → `CODE_FIX_ESCALATED`, **skips `ReviewAgent`**).
    - `enforce` all-passed: sets `run.context["_staticGatePassed"]` keyed by `(code.id, code.version)`.
    - `observe` / `skipped` / `infra_failure`: proceeds to `REVIEWING` with unchanged `ReviewAgent` prompt.
- `src/asf/configuration/project.py` *(modified)*: Validates `staticChecks`, `staticGate`, autofix-flag ban (plus warning for write-capable formatters without check mode), and additive `protectedConfigPaths`.
- `src/asf/orchestrator/fix_diagnostics.py`, `src/asf/orchestrator/run_lifecycle.py`, `src/asf/agents/review/prompts.py`, `src/asf/agents/_shared/map_emit.py`, `docs/projects/myagent.example.yaml` *(modified)*.

---

## Test Plan (Two-Stage Test-First)

Every scenario below maps to a dedicated test function with a 1-line mutation check verifying it catches real defects:

| Group | Test Cases | Stage A Result | 1-Line Mutation Catch |
|---|---|---|---|
| **a. Zero-diff** | `test_no_static_checks_zero_diff_and_golden_unchanged`, `test_static_gate_off_mode_unchanged`, `test_static_gate_observe_does_not_block_or_change_prompt` | Absent/`off`: **PASS**; `observe`: **FAIL** | Always appending passed-checks note in `review/prompts.py` fails `off`/absent. |
| **b. Enforce & Fix Loop** | `test_enforce_violations_skip_review_and_route_to_fix_with_line_window`, `test_synthetic_code_review_passes_linked_output_and_fix_agent`, `test_enforce_counts_max_fixes_and_escalates`, `test_enforce_repeated_static_violations_trigger_no_progress` | **FAIL** | Calling `ReviewAgent` instead of `_request_fix` or omitting `codeArtifactId` fails. |
| **c. Pre-existing & Cache** | `test_pre_existing_violations_unchanged_pass_to_review`, `test_one_new_violation_added_only_reports_new_finding`, `test_base_ref_cache_isolated_across_refs` | **FAIL** | Dropping `base_ref` from cache key or skipping base-ref diff fails. |
| **d. Exit-Code & Mixed** | `test_exit_code_zero_passed`, `test_violation_exit_code_parsed_ruff_mypy_tsc_generic`, `test_violation_exit_code_unparseable_falls_back_to_tail`, `test_other_nonzero_exit_code_is_infra_failure`, `test_sandbox_timeout_is_infra_timeout`, `test_missing_tool_is_infra_failure`, `test_mixed_violations_and_infra_blocks_review`, `test_total_timeout_marks_remaining_checks_timeout` | **FAIL** | Treating unparseable violation exit as `infra_failure` or vice versa fails. |
| **e. Telemetry & Resume** | `test_static_gate_invariant_all_branches_and_cancel`, `test_static_gate_persisted_and_map_event_emitted`, `test_static_checks_without_sandbox_logs_warning_and_skips`, `test_resume_compat_without_or_with_null_wrong_type_static_gate` | Invariant/no-sandbox: **FAIL**; `resume_compat`: **PASS** | Removing `finally` accounting or skipping `no_sandbox` warning fails. |
| **f. Security & Redaction** | `test_rejects_leading_dash_traversal_abs_symlink_and_shell_chars`, `test_rejects_autofix_flags_in_config`, `test_redacts_single_and_multiline_secrets_across_all_channels` | **FAIL** | Removing `redact_text` or leading-dash check fails. |
| **g. Tamper & Resume** | `test_tamper_checked_before_any_tool_runs_in_enforce_and_observe`, `test_blocks_default_and_referenced_configs_in_enforce_without_llm_repair`, `test_protected_config_paths_cannot_shrink_defaults`, `test_resume_failed_after_tamper_does_not_repeat_blocked_changeset` | **FAIL** | Running `SandboxPort.run` before tamper check or keeping tampered `CODE` fails. |
| **h. Precedence & Stale Note** | `test_skipped_when_blocked_by_secret_or_syntax_gate`, `test_excludes_syntax_diagnostic_files_even_in_observe`, `test_all_files_excluded_records_skipped_and_keeps_review_prompt`, `test_passed_note_cleared_on_new_code_and_resume` | **FAIL** | Not clearing `_staticGatePassed` on new `CODE` leaks stale note. |
| **i. Delete & Exclude** | `test_delete_only_changeset_and_exclude_paths_do_not_pass_deleted_files` | **FAIL** | Passing deleted paths to `CommandSpec` fails. |
| **j. Cost/Perf Metric** | `test_static_gate_records_per_check_duration_and_review_calls_saved` | **FAIL** | Omitting `durationMs` or `reviewCallsSaved` fails. |

---

## Decisions Needed from User

**None.** All architectural and policy decisions (`D1`, `D2`, and items 1–9) are resolved. Ready for `/speckit-tasks`.
