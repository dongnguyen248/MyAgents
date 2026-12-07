# Data Model: Deterministic Pre-Review Gate (P0.2)

**Feature**: `016-pre-review-static-gate`

---

## 1. Configuration Entities (`src/asf/configuration/project.py`, `src/asf/orchestrator/static_gate.py`)

### `StaticCheckSpec` (frozen dataclass)
- `name: str` — Unique non-blank identifier (`"ruff"`, `"mypy"`, `"structure"`).
- `command: CommandSpec` — Command (`argv`, `timeout_seconds`, `output_limit_bytes`, `stage="gate"`). Must not contain `FORBIDDEN_AUTOFIX_FLAGS` (`--fix`, `--write`, `--in-place`, `-i`, `--unsafe-fixes`).
- `violation_exit_codes: tuple[int, ...] = (1,)` — Exit codes classified as `violations` (default `(1,)`).
- `file_scoped: bool = True` — Whether changed file paths are passed after `--` (or substituted via `{files}`).

### `StaticGateConfig` (frozen dataclass)
- `mode: Literal["off", "observe", "enforce"] = "observe"` — Active mode when `staticChecks` is declared (disabled completely when `staticChecks` is absent).
- `checks: tuple[StaticCheckSpec, ...] = ()` — Ordered checks run sequentially.
- `exclude_paths: tuple[str, ...] = ()` — Glob patterns excluded from file-scoped checks.
- `protected_config_paths: tuple[str, ...] = ()` — Additive protected config globs (cannot shrink defaults or command-referenced paths).
- `total_timeout_seconds: int = 120` — Total wall-clock budget across all sequential checks (`DEFAULT_STATIC_GATE_TIMEOUT_SECONDS`).

---

## 2. Outcome & Violation Entities (`src/asf/orchestrator/static_gate.py`)

### `StaticViolation` (frozen dataclass)
- `check_name: str`
- `path: str | None` — Relative POSIX path (`None` for unparseable tail finding).
- `line: int | None` — 1-based line number (`None` when unavailable).
- `column: int | None` — 1-based column number (`None` when unavailable).
- `code: str` — Rule/error code (e.g. `"F401"`, `"E501"`, `"static-gate-config"`, or `""`).
- `message: str` — Single-line secret-redacted description.
- `source: Literal["static-gate", "static-gate-config"] = "static-gate"`

### `StaticCheckOutcome` (frozen dataclass)
- `name: str`
- `status: Literal["passed", "violations", "infra_failure", "timeout"]`
- `duration_ms: float`
- `exit_code: int | None`
- `violations: tuple[StaticViolation, ...] = ()`
- `tail: str = ""` — Bounded, redacted output excerpt via `report_tail.tail_text`.

### `StaticGateStats` (dataclass, serialized camelCase as `staticGate`)
- `mode: Literal["off", "observe", "enforce"]`
- `checked: int = 0`
- `passed: int = 0`
- `blocked_review: int = 0` (`blockedReview`)
- `observed: int = 0`
- `observed_violations: int = 0` (`observedViolations`)
- `infra_failures: int = 0` (`infraFailures`)
- `skipped: int = 0`
- `skip_reason: str = ""` (`skipReason`, e.g. `""`, `"no_sandbox"`, `"all_files_excluded"`)
- `review_calls_saved: int = 0` (`reviewCallsSaved`)
- `static_gate_fix_rounds: int = 0` (`staticGateFixRounds`)
- `per_check: tuple[dict[str, Any], ...] = ()` (`perCheck`: `[{"name", "status", "durationMs"}]`)
- **Invariant** (enforced via `try / finally`): `checked == passed + blocked_review + infra_failures + observed + skipped`.

---

## 3. Execution Flow

```text
[CODE published (Implement / Fix); clear stale _staticGatePassed]
   │
   ├─ staticChecks absent or mode == "off" ──► [Normal REVIEWING] (zero-diff prompt)
   │
   ▼ checks configured (mode: observe | enforce)
[1. Check Protected Config Paths BEFORE running any tool]
   │
   ├─ tampered? ─► enforce: save CODE_REVIEW (created_by="static-gate", source="static-gate-config"),
   │                        fail run (STATIC_GATE_CONFIG_TAMPERED), NO LLM repair
   │               observe: record observedViolations=1, skip tool execution, proceed to REVIEWING
   │
   ▼ NO tamper
[2. Sandbox configured?]
   │
   ├─ None? ──► log redacted warning + [skipped=1, skipReason="no_sandbox"] ──► [Normal REVIEWING]
   │
   ▼ Sandbox available
[3. Filter candidate files: create/modify − excludePaths − SyntaxDiagnostic files]
   │
   ├─ 0 candidate files? ──► [skipped=1, skipReason="all_files_excluded"] ──► [Normal REVIEWING]
   │
   ▼ >=1 candidate files
[4. Run checks sequentially in isolated copy/worktree (total_timeout_seconds)]
   │
   ├─ Filter pre-existing violations via base-ref cache (base_ref, file_sha256, check_name)
   │
   ├─ mode == "observe" ──► [observed=1, observedViolations if >=1] ──► [Normal REVIEWING]
   │
   └─ mode == "enforce":
        ├─ any violations? ──► [blockedReview=1, reviewCallsSaved+=1]
        │                       ├─ build CODE_REVIEW (created_by="static-gate", <=20, <=4000 chars, line_window)
        │                       ├─ fix_diagnostics no-progress -> CODE_FIX_ESCALATED
        │                       └─ else _request_fix -> CODE_FIX (counts toward max_fixes)
        ├─ else any infra/timeout? ──► [infraFailures=1] ──► [REVIEWING] (no passed note)
        └─ else all passed ──► [passed=1] ──► set _staticGatePassed=(code_id, code_ver, checks) ──► [REVIEWING]
```
