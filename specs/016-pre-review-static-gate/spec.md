# Feature Specification: Deterministic Pre-Review Gate (P0.2)

**Feature Branch**: `016-pre-review-static-gate`  
**Created**: 2026-12-07  
**Status**: Draft  
**Input**: User description: "Deterministic Pre-Review Gate (P0.2): chạy các công cụ kiểm tra tĩnh do project khai báo ngay sau khi ChangeSet hợp lệ cú pháp và TRƯỚC khi gọi ReviewAgent; nếu vi phạm thì bỏ qua ReviewAgent và chuyển vi phạm thành findings có cấu trúc cho FixAgent."

---

## Clarifications

### Session 2026-12-07
- **Q1 (Config Tampering / AC8)**: `pyproject.toml`, `ruff.toml`, `mypy.ini`, `.code-structure-baseline.json`, and `projects/*.yaml` are not covered by the existing always-denied path list. In `mode: enforce`, a `ChangeSet` touching any protected config path (default list above, configurable/extensible per project) is **blocked** immediately with a finding of `source="static-gate-config"`, without triggering LLM repair for it.
- **Q2 (Counter Invariant)**: `checked = passed + blockedReview + infraFailures + observed` (every `ChangeSet` entering the static gate falls into exactly one bucket). In `enforce`: any `violations` (including partial `pass` + `violations`) → `blockedReview=1`; no `violations` and `>= 1` `infra_failure`/`timeout` → `infraFailures=1`; all checks `passed` → `passed=1`. In `observe`: every checked `ChangeSet` → `observed=1` (while `observedViolations` counts runs where `>= 1` violation was observed).
- **Q3 (Mixed `violations` + `infra_failure`)**: In `enforce`, if some checks report `violations` and others report `infra_failure`/`timeout`, the gate classifies the run as **`blockedReview`** (blocking `ReviewAgent` and routing the real code violations to `FixAgent`), while still recording the broken check's status as `infra_failure`/`timeout` in `perCheck`.
- **Q4 (Finding Bounds & Timeout)**: Findings routed to `FixAgent` are capped at **20 violations** and **4000 characters**; excess violations are summarized with `"N other violations omitted"`.
- **Q5 (Fix Budget & Escalation)**: Fix iterations triggered by `static-gate` findings count against the existing `max_fixes` budget; exhausting `max_fixes` transitions to the existing `CODE_FIX_ESCALATED` state.
- **Q6 (Default Mode)**: Absent `staticChecks` = completely disabled (0 checks run). Declared `staticChecks` without an explicit `mode` = defaults to **`observe`** (consistent with feature `015` rollout policy).
- **Q7 (Execution Order & Total Timeout)**: Checks run **sequentially** in declared order across **all** declared checks to aggregate violations up to the finding cap, bounded by a configurable **total gate timeout** (per-project). If total timeout expires, unstarted/running checks record `timeout` (infra) while already-collected violations still block in `enforce`.
- **Q8 (Pre-Existing Violations)**: The gate MUST only block and route to `FixAgent` violations **introduced by the current `ChangeSet`**; pre-existing violations on the base ref MUST NOT count. Behaviorally, post-`ChangeSet` results are compared against the base ref (or filtered to changed line regions for line-reporting tools); tools with a built-in baseline mechanism (e.g., `--baseline`) use that mechanism.
- **Q9 (Exit-Code Classification)**: Each check declares violation exit codes (default `[1]`). `0` = `passed`; an exit code in the violation set with parseable output = `violations` (structured findings); an exit code in the violation set with unparseable output = `violations` (NOT `infra_failure`) with a bounded, redacted tail finding (no `path`/`line`); any other non-zero exit code (or missing tool/sandbox error) = `infra_failure`; exceeded timeout = `timeout`.
- **Q10 (Extended Gate Protection)**: At `enforce`, protected paths include the default config set (`pyproject.toml`, `ruff.toml`, `mypy.ini`, `.code-structure-baseline.json`, `projects/*.yaml`) **plus** every file directly referenced by a `staticChecks` command (scripts, tool configs, `package.json` for `npm run`, `tsconfig*`, ESLint configs). `protectedConfigPaths` may **extend** this set but CANNOT shrink it. Modifying any protected file is a hard block (`source="static-gate-config"`, no LLM repair); humans update these files outside the agent flow.
- **Q11 (Syntax Gate `015` Interaction & `skipped` Invariant)**: Files with a `SyntaxDiagnostic` (even when `syntaxGate` is in `observe` mode) MUST NOT enter static-gate checks. If all candidate files are excluded (by `SyntaxDiagnostic`, `excludePaths`, or delete-only `ChangeSet`), the gate records **`skipped=1`** (neither `passed` nor `blockedReview`) and continues to `ReviewAgent` with an unchanged prompt. Updated invariant: **`checked = passed + blockedReview + infraFailures + observed + skipped`**.
- **Q12 (`reviewCallsSaved` & Net-Value Metric)**: `reviewCallsSaved` equals the number of `ChangeSet`s where `ReviewAgent` was skipped (`blockedReview`) in `enforce`. Telemetry also tracks `staticGateFixRounds` (the number of `CODE_FIX` rounds caused by `static-gate` findings) as the inverse metric to evaluate net gate value.

---

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Configured Static Gate Blocks Violations Before ReviewAgent (Priority: P1)

When a project configures `staticChecks` with `mode: enforce`, the orchestrator runs those deterministic checks inside the sandbox on the post-edit `ChangeSet` immediately after secret/denied-path and Pre-Apply Syntax Gate (`015`) checks pass, and **before** invoking `ReviewAgent`. If any check reports code violations, `ReviewAgent` is skipped and the parsed violations are converted into structured `CODE_REVIEW` findings (`source="static-gate"`) with line-numbered context so `FixAgent` can repair them within the normal `CODE_FIX` / `max_fixes` loop (with `fix_diagnostics` no-progress protection).

**Why this priority**: Eliminates wasted LLM review tokens and attention dilution on deterministic lint, formatting, typing, and code-structure issues (AC2, AC7, AC10).

**Independent Test**: Run a workflow where `ImplementAgent` produces a syntactically valid `ChangeSet` containing a lint/type violation, verify `ReviewAgent` is never called, `FixAgent` receives structured findings with `source="static-gate"` and numbered line windows, and repeated identical violations trigger no-progress detection.

**Acceptance Scenarios**:

1. **Given** a project with `staticChecks` configured and `mode: enforce`, **When** `ImplementAgent` produces a `ChangeSet` that passes secret/denied-path and syntax checks but fails a static check with parseable violations, **Then** `ReviewAgent` is NOT invoked, structured findings (`source="static-gate"`, `path`, `line`, optional `column`, `code`, `message`) are routed to `FixAgent` using `line_window.py`, and the attempt counts toward `max_fixes`.
2. **Given** `FixAgent` produces a replacement `ChangeSet` that repeats the exact same static violation set as the previous attempt, **When** the static gate evaluates it, **Then** the existing `fix_diagnostics` no-progress mechanism detects the repeated violations and prevents infinite fix loops (AC10).
3. **Given** a `ChangeSet` fails secret/denied-path checks or Pre-Apply Syntax Gate (`015`), **When** the step completes or fails at those earlier gates, **Then** `staticChecks` MUST NOT run (AC7).
4. **Given** a base-ref file already has pre-existing static violations and a `ChangeSet` modifies it without introducing any new violation, **When** `staticChecks` evaluates the `ChangeSet` in `enforce`, **Then** the gate passes (`passed=1`) and `ReviewAgent` is invoked.
5. **Given** a base-ref file has pre-existing static violations and a `ChangeSet` adds exactly 1 new violation, **When** `staticChecks` evaluates the `ChangeSet` in `enforce`, **Then** only that 1 newly introduced violation is converted into a `FixAgent` finding.

---

### User Story 2 - Clean Static Checks Pass & Scope ReviewAgent Prompt (Priority: P1)

When all configured `staticChecks` pass in `mode: enforce`, `ReviewAgent` is invoked as usual with a concise note in its prompt listing which static checks already passed and instructing it not to re-review lint/formatting/typing/structure. When a project does **not** declare `staticChecks` (or sets `mode: off`), behavior, `ReviewAgent` prompts, and `tests/golden/` prompts remain byte-for-byte unchanged.

**Why this priority**: Preserves 100% backward compatibility and zero regression for unconfigured projects while focusing `ReviewAgent` on logic, edge cases, security, and architecture when checks pass (AC1, AC3, AC6).

**Independent Test**: Compare `ReviewAgent` prompts and `tests/golden/` outputs with `staticChecks` absent/`off` vs. `enforce` + passing checks.

**Acceptance Scenarios**:

1. **Given** a project without `staticChecks` configuration (or `mode: off`), **When** a workflow runs through `ImplementAgent` → `ReviewAgent`, **Then** no static checks execute, no `staticGate` note is added to `ReviewAgent`'s prompt, and golden prompts remain zero-diff (AC1, AC6).
2. **Given** a project with `staticChecks` and `mode: enforce` where all configured checks pass, **When** `ReviewAgent` is invoked, **Then** its prompt includes a short summary of passed checks and instructs it to skip lint/type/structure review (AC3).
3. **Given** a project with `staticChecks` and `mode: observe`, **When** checks run (whether passing or reporting violations), **Then** `ReviewAgent` is STILL invoked with an unchanged prompt and telemetry records `observedViolations` without blocking (AC6).

---

### User Story 3 - Strict Infrastructure Failure Isolation, Redaction & Tamper Protection (Priority: P2)

Static-gate execution strictly separates agent code violations (`violations`) from tool/environment failures (`infra_failure`, `timeout`). Infrastructure failures (missing binary, sandbox failure, timeout, unparseable output format) MUST NOT become `FixAgent` findings or fail the `ChangeSet`; they are recorded in telemetry/diagnostics and execution continues to `ReviewAgent` (functional fail-open). All tool outputs are secret-redacted (`security.redact_text`) and bounded (`report_tail`) across findings, prompts, logs, artifacts, and telemetry. Agents cannot disable the gate by modifying static-check or linter configuration files.

**Why this priority**: Prevents false blame on agents for missing local tools, prevents secret leakage via linter output, and protects gate integrity (AC4, AC5, AC8).

**Independent Test**: Simulate missing executable, sandbox timeout, secret-bearing linter output, and a `ChangeSet` modifying `pyproject.toml`/`ruff.toml` or `projects/*.yaml`.

**Acceptance Scenarios**:

1. **Given** a configured static check fails due to missing tool, sandbox error, non-zero exit code outside the declared violation exit-code set, or timeout, **When** the gate evaluates the outcome, **Then** the check status is `infra_failure` or `timeout`, no findings are sent to `FixAgent`, the `ChangeSet` is not blocked, and execution proceeds to `ReviewAgent` without adding a "passed" note for the failed check (AC4).
2. **Given** a configured static check exits with a code in its declared violation exit-code set (default `[1]`) and its output cannot be parsed into structured violations, **When** evaluated in `enforce`, **Then** the check status is `violations` (not `infra_failure`) and produces a single bounded, secret-redacted tail finding without `path`/`line`.
3. **Given** a static check emits output containing secret-shaped strings or excessive lines, **When** the output is converted into findings, prompts, logs, artifacts, or telemetry, **Then** secrets are redacted via `security.redact_text` and long tails are bounded via `report_tail` (AC5).
4. **Given** an agent `ChangeSet` attempts to alter any default protected config file (`pyproject.toml`, `ruff.toml`, `mypy.ini`, `.code-structure-baseline.json`, `projects/*.yaml`), any file directly referenced by a `staticChecks` command (e.g., script, `package.json`, `tsconfig*`, ESLint config), or any project-added `protectedConfigPaths` entry in `mode: enforce`, **When** evaluated, **Then** the gate hard-blocks the `ChangeSet` immediately with a finding of `source="static-gate-config"`, skips `ReviewAgent`, and does NOT trigger LLM repair (humans update protected files outside the agent workflow).

---

### User Story 4 - Measurable Telemetry, Persistence & Resume Safety (Priority: P2)

Every gate evaluation emits deterministic `staticGate` telemetry (`mode`, `checked`, `passed`, `blockedReview`, `observed`, `observedViolations`, `infraFailures`, `perCheck`, `reviewCallsSaved`) via `try / finally` accounting, persisted optionally on run results/errors without breaking historical runs (`resume_compat`), and emitted as a counts-only `MapEvent` (`type="gate"`, `station="gates"`) via `map_emit.py`.

**Why this priority**: Enables measuring LLM review calls saved (`reviewCallsSaved`) and monitoring rollout health safely (AC9).

**Independent Test**: Inspect persisted `WorkflowExecution.results`, `MapEvent` stream, and resume a historical run lacking `staticGate`.

**Acceptance Scenarios**:

1. **Given** a workflow runs with `staticChecks` enabled (`observe` or `enforce`), **When** the gate finishes (pass, block, infra failure, skipped, or exception), **Then** `staticGate` telemetry satisfies `checked == passed + blockedReview + infraFailures + observed + skipped`, records `perCheck` (`name`, `status`, `durationMs`), `reviewCallsSaved` (`blockedReview` in `enforce`), and `staticGateFixRounds`, and emits a `MapEvent` on `station="gates"` without raw file content or secrets (AC9).
2. **Given** a historical run saved without `staticGate` fields (or with `null`/unexpected types), **When** `resume_failed` loads and resumes it, **Then** resume succeeds without error (AC9).

---

### Edge Cases

- **Mixed check outcomes in `enforce` mode**: If one check reports `violations` and another reports `infra_failure`/`timeout`, the gate still blocks `ReviewAgent` (`blockedReview=1`) and routes the real violations to `FixAgent`, while recording the broken check as `infra_failure`/`timeout` in `perCheck`.
- **Partial `pass` + `violations`**: Treated as `blockedReview=1` in `enforce` (not `passed`); all declared checks still run sequentially unless the total gate timeout expires.
- **Total gate timeout exceeded**: Remaining checks are marked `timeout` (infra); in `enforce`, any violations already collected still block `ReviewAgent`.
- **Files with `SyntaxDiagnostic` (from `015`)**: Excluded from static checks even when `syntaxGate` is in `observe` mode; if all candidate files are excluded (due to `SyntaxDiagnostic`, `excludePaths`, or delete-only `ChangeSet`), the gate records `skipped=1` and proceeds to `ReviewAgent` with an unchanged prompt.
- **Unparseable violation output vs. infra exit code**: An exit code in the violation set (default `[1]`) with unparseable output becomes a `violations` tail finding (bounded, redacted, no `path`/`line`); any non-zero exit code outside the violation set becomes `infra_failure`.
- **Exhausted `max_fixes`**: Repeated static-gate fix rounds count against `max_fixes` and transition to `CODE_FIX_ESCALATED` when exhausted.
- **Historical run compatibility**: Runs without `staticChecks` or `staticGate` telemetry fields resume cleanly under `resume_compat`.

---

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST support optional `staticChecks` configuration per project (using the existing `CommandSpec` structure plus optional violation exit codes defaulting to `[1]`), `mode` (`off | observe | enforce`), `excludePaths` (glob patterns), optional `protectedConfigPaths` (additive only), and optional total gate timeout. Absent `staticChecks` MUST disable the gate completely; declared `staticChecks` without an explicit `mode` MUST default to `observe`.
- **FR-002**: System MUST execute `staticChecks` only **after** secret/denied-path checks and Pre-Apply Syntax Gate (`015`) pass, and **before** `ReviewAgent` is invoked. Files with any `SyntaxDiagnostic` (even in `syntaxGate` `observe` mode) MUST be excluded; if all candidate files are excluded, the gate MUST record `skipped=1` and proceed without modifying `ReviewAgent` prompts.
- **FR-003**: System MUST run declared checks sequentially in configured order through `SandboxPort` on the post-`ChangeSet` tree, bounded by a configurable total gate timeout, scoping to created/modified files (excluding deleted files, `SyntaxDiagnostic` files, and `excludePaths`) when the tool supports file arguments; commands MUST come exclusively from project configuration, never from agent output.
- **FR-004**: System MUST classify each check outcome strictly by exit code and timeout into `passed` (`exit_code == 0`), `violations` (`exit_code` in declared violation exit codes: structured findings when parseable, or a bounded redacted tail finding without `path`/`line` when unparseable), `infra_failure` (any other non-zero exit code, missing tool, or sandbox error), or `timeout`.
- **FR-005**: System MUST isolate `infra_failure` and `timeout` from agent code violations: infrastructure failures MUST NOT generate `FixAgent` findings or fail the `ChangeSet`. When no `violations` exist alongside `infra_failure`/`timeout`, execution proceeds to `ReviewAgent`; when `violations` coexist with `infra_failure`/`timeout` in `enforce`, the `violations` still block `ReviewAgent` while the broken check records `infra_failure`/`timeout`. System MUST report only newly introduced violations (comparing against the base ref, filtering by changed line regions, or using the tool's baseline mechanism), ignoring pre-existing violations.
- **FR-006**: In `mode: enforce`, when new violations are detected, system MUST skip `ReviewAgent`, convert violations (capped at **20 violations** and **4000 characters**, appending an omission count when exceeded) into `CODE_REVIEW` findings (`source="static-gate"`) using `line_window.py` for numbered read-only error context, route to `FixAgent` counting toward the existing `CODE_FIX` / `max_fixes` budget (escalating via `CODE_FIX_ESCALATED` when exhausted), and engage `fix_diagnostics` no-progress detection on repeated identical violations.
- **FR-007**: In `mode: enforce`, when all configured checks pass, system MUST invoke `ReviewAgent` with a short prompt note listing passed checks and directing `ReviewAgent` not to re-review lint/type/structure; when `staticChecks` is absent, `mode: off`, `mode: observe`, or `skipped`, `ReviewAgent` prompts and golden prompts MUST remain unchanged.
- **FR-008**: System MUST redact secrets (`security.redact_text`) and bound output length across all static-gate findings, prompts, logs, artifacts, and telemetry.
- **FR-009**: In `mode: enforce`, system MUST hard-block `ChangeSet`s modifying any default protected config file (`pyproject.toml`, `ruff.toml`, `mypy.ini`, `.code-structure-baseline.json`, `projects/*.yaml`), any file directly referenced by a `staticChecks` command, or any project-added `protectedConfigPaths` entry (projects cannot shrink the default/referenced set) with a finding of `source="static-gate-config"`, without triggering LLM repair.
- **FR-010**: System MUST record `staticGate` telemetry (`mode`, `checked`, `passed`, `blockedReview`, `observed`, `observedViolations`, `infraFailures`, `skipped`, `perCheck`, `reviewCallsSaved`, `staticGateFixRounds`) via `try / finally` accounting enforcing `checked == passed + blockedReview + infraFailures + observed + skipped`, emit counts-only `MapEvent` (`type="gate"`, `station="gates"`), and preserve `resume_compat`.

### Key Entities

- **`StaticCheckSpec` / `StaticGateConfig`**: Project-level configuration (`mode: off | observe | enforce`, `excludePaths`, additive `protectedConfigPaths`, total timeout, list of named `CommandSpec` checks with violation exit codes).
- **`StaticCheckOutcome`**: Per-check result (`name`, `status: passed | violations | infra_failure | timeout`, `durationMs`, structured violations, redacted bounded tail).
- **`StaticGateStats`**: Per-run telemetry counters (`mode`, `checked`, `passed`, `blockedReview`, `observed`, `observedViolations`, `infraFailures`, `skipped`, `perCheck`, `reviewCallsSaved`, `staticGateFixRounds`), persisted optionally on run results/errors.

---

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of projects without `staticChecks` (or `mode: off`) exhibit zero behavioral change, zero `ReviewAgent` prompt change, and zero diff in `tests/golden/`.
- **SC-002**: 100% of `enforce` runs with deterministic static violations skip `ReviewAgent` (`reviewCallsSaved >= 1`) and supply structured `source="static-gate"` findings to `FixAgent`.
- **SC-003**: 100% of simulated tool-missing, sandbox-error, and timeout failures classify as `infra_failure`/`timeout` without creating `FixAgent` findings or failing the run.
- **SC-004**: 0 unredacted secrets appear in static-gate findings, prompts, logs, artifacts, or telemetry.
- **SC-005**: Repeated identical static violations across `CODE_FIX` iterations trigger `fix_diagnostics` no-progress termination rather than looping indefinitely.
- **SC-006**: 100% of pre-existing base-ref violations are ignored when the `ChangeSet` introduces no new violations (`passed=1`, `ReviewAgent` runs), and when 1 new violation is added alongside pre-existing ones, only that 1 new violation becomes a finding.
- **SC-007**: 100% of violation-exit-code runs with unparseable output produce a bounded, redacted `violations` tail finding (not `infra_failure`), while non-zero exit codes outside the violation set classify as `infra_failure` and timeouts classify as `timeout`.

---

## Assumptions

- Feature `015-pre-apply-syntax-gate` (`SyntaxDiagnostic`, `line_window.py`, `redact_text`, `map_emit.py`, `resume_compat`) is already present and will be reused directly without reimplementation.
- No new third-party dependencies are needed; parsing of tool outputs and `CommandSpec` execution use standard library and existing `SandboxPort` / `report_tail` / `fix_diagnostics` infrastructure.
- Temporary default when a project does not declare `staticChecks` is completely disabled (`off` / no checks).
