# Data Model: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

## 1. Entities

### `SyntaxDiagnostic` (frozen dataclass, `src/asf/agents/_shared/syntax_check.py`)
- `path: str` — Relative POSIX path of the file in the `ChangeSet`.
- `line: int` — 1-based line number (`>= 1`).
- `column: int | None` — 1-based column number when provided by the parser, else `None`.
- `message: str` — Single-line error description redacted via `security.redact_text`.
- Ordering key: `(path, line, column or 0, message)`.

### `SkippedFile` (frozen dataclass, `src/asf/agents/_shared/syntax_check.py`)
- `path: str` — Relative POSIX path of the file skipped by safety/resource bounds.
- `reason: str` — Machine-readable reason (`"resource_limit"` when YAML hits `MAX_YAML_CONSTRUCT_NODES`, `MAX_YAML_ALIAS_DEPTH`, `RecursionError`, or `MemoryError`).

### `SyntaxCheckResult` (frozen dataclass, `src/asf/agents/_shared/syntax_check.py`)
Three-state outcome of `inspect_changeset_syntax()`:
- `diagnostics: tuple[SyntaxDiagnostic, ...]`
- `skipped: tuple[SkippedFile, ...]`
- `status: Literal["ok", "syntax_error", "skipped"]` — `"syntax_error"` if `diagnostics` is non-empty, else `"skipped"` if `skipped` is non-empty, else `"ok"`. Skipped files do NOT create `SyntaxDiagnostic` entries and do NOT trigger repair; a redacted `WARNING` is logged and counted in telemetry.

### `WindowLimits` (frozen dataclass, `src/asf/agents/_shared/syntax_check.py`)
Parameter object keeping `build_context_windows` at `<= 4` parameters (`PLR0913`):
- `before: int = 5` — Lines before `target_line`.
- `after: int = 5` — Lines after `target_line`.
- `max_diagnostics: int = 5` — Maximum diagnostics rendered in one prompt.
- `max_chars: int = 4000` — Total character budget for the context-windows block.
- `max_line_chars: int = 200` — Maximum characters per line (centered around `column` with `"…"`).

### `LineWindow` (frozen dataclass, `src/asf/agents/_shared/line_window.py`)
- `path: str`
- `start_line: int` — Clamped 1-based start line (`max(1, target_line - before)`).
- `end_line: int` — Clamped 1-based end line (`min(total_lines, target_line + after)`).
- `target_line: int` — Failing 1-based line number.
- `rendered: str` — Read-only block generated from **pre-redacted** file content, lines truncated to `max_line_chars` around `column`, then formatted as `f"{lineno:03d} | {line}"`.

### `ContextWindows` (frozen dataclass, `src/asf/agents/_shared/syntax_check.py`)
- `windows: tuple[tuple[SyntaxDiagnostic, LineWindow], ...]` — Selected diagnostics + windows (`<= limits.max_diagnostics`, total chars `<= limits.max_chars`).
- `omitted_count: int` — Number of diagnostics excluded by `max_diagnostics` or `max_chars` (`>= 0`).
- `rendered_prompt_block: str` — Formatted read-only section instructing the model to target the original base files and NOT copy line-number prefixes, plus `"{omitted_count} other errors omitted"` when `omitted_count > 0`.

### `SyntaxGateStats` (frozen-on-emit dataclass, `src/asf/agents/_shared/repair.py`)
Per-execution KPI record attached optionally (when `mode != "off"`) to `AgentResult.output["syntaxGate"]` and `AgentExecutionError.details["syntaxGate"]` / `ModelGatewayError.details["syntaxGate"]` / `AGENT_EXECUTION_FAILED.details["syntaxGate"]` (persisted in `WorkflowExecution.results`):
- `mode: str` — Active gate mode (`"observe"` or `"enforce"`).
- `checked: int = 0` — `1` when syntax validation ran on the `ChangeSet`.
- `detected: int = 0` — `1` if `>= 1` syntax diagnostic found on `enforce` check, else `0`.
- `repaired: int = 0` — `1` if `detected == 1` and the single repair passed syntax + all `validate_changeset` + secret checks, else `0`.
- `failed: int = 0` — `1` if `detected == 1` and final outcome failed (remaining syntax error, validation/secret failure, repair call exception/timeout, or `CancelledError`), else `0`.
- `syntax_repairs: int = 0` (`syntaxRepairs` in JSON) — `1` when the dedicated 1-call syntax-repair budget (`metadata["syntaxRepair"] = True`) was invoked, else `0`. Distinct from `repaired`: a `deniedPaths` + `syntaxIssues` reply uses the legacy repair flow (`syntaxRepairs=0`), and a failed syntax repair has `syntaxRepairs=1, repaired=0, failed=1`.
- `observed_detected: int = 0` (`observedDetected` in JSON) — `1` if `mode == "observe"` found `>= 1` syntax diagnostic, else `0` (while `detected == 0`).
- `skipped: int = 0` — Count of files skipped due to safety/resource bounds (`resource_limit`).
- `files_checked: int = 0` (`filesChecked` in JSON) — Count of target `.py`/`.json`/`.yaml`/`.yml` files parsed (excluding `excludePaths`).
- `check_duration_ms: float = 0.0` (`checkDurationMs` in JSON) — Measured elapsed time of `inspect_changeset_syntax` in milliseconds.
- **Invariant**: `detected == repaired + failed` enforced via `try / finally` in `run_code_generation()`.

## 2. State Transitions & Precedence

```text
[Post-Edit ChangeSet]
       │
       ├──► secrets or deniedPaths? ──YES──► [Existing Rejection / Error Flow] (NO syntax repair)
       │
       ▼ NO
check_changeset_syntax(post_edit_files)   [pure, checked=1]
       │
       ├── 0 diagnostics ──► [Valid] (detected=0, repaired=0, failed=0)
       │
       └── >=1 diagnostics ──► [detected=1]
                                   │
                                   ▼  try / finally guarantees repaired + failed == 1
                        [Single Syntax Repair Call] (dedicated budget=1, even if repair_attempts=0;
                                                     combines syntaxIssues + other repairable issues;
                                                     targets ORIGINAL base files)
                                   │
                ┌──────────────────┴──────────────────┐
                ▼                                     ▼
     [Call/Parse/Cancel Failed]            [Repaired ChangeSet]
                │                                     │
                ▼                                     ▼
            failed = 1                 secrets + full validate_changeset()
            (re-raise /                (deniedPaths, NUL, UTF-8, size, syntax)
             invalid_response,                        │
             NO retry)                  ┌─────────────┴─────────────┐
                                        ▼                           ▼
                                 [All Checks Pass]          [Any Issue Remains]
                                        │                           │
                                        ▼                           ▼
                                   repaired = 1                 failed = 1
                                   (persist syntaxGate          (raise invalid_response,
                                    in AgentResult.output)       persist syntaxGate in details,
                                                                 NO retry)
```
