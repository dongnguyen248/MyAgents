# Feature Specification: Fix History Compaction & Numbered Error Window

**Feature Branch**: `017-fix-history-compaction-window`  
**Created**: 2026-12-07  
**Status**: Draft  
**Input**: User description: "Fix History Compaction & Numbered Error Window: nén lịch sử các vòng fix và cung cấp ngữ cảnh lỗi có số dòng cho FixAgent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Deterministic Fix-History Compaction (Priority: P1)

When a task enters multiple `CODE_FIX` rounds (2–3+ rounds), `FixAgent` receives only the most recent failed attempt in full detail while all older attempts are deterministically compacted into 1–2 line summaries inside `FixContext.attempt_history` without invoking an LLM.

**Why this priority**: Unbounded repetition of full diffs, review findings, and error logs across fix rounds bloats prompt size and causes `FixAgent` to repeat failed approaches.

**Independent Test**: Run 3 consecutive fix rounds on a failing task and inspect the prompt sent to `FixAgent` on round 3: it contains 1 full latest round plus 2 deterministic 1–2 line summaries, with total history bounded by the configured character/line cap.

**Acceptance Scenarios**:

1. **Given** a task has completed 3 fix rounds, **When** building the prompt for `FixAgent` on the next round, **Then** only the latest attempt retains full details (`previous_changeset`, `review_findings`, `existing_files`, `previous_error`) and the 2 earlier attempts appear as 1–2 line deterministic summaries (attempt number, modified files list truncated if long, failure kind, primary error with `file:line` if available).
2. **Given** `attempt_history` exceeds the configured history size limit, **When** rendering `FixContext`, **Then** the oldest summaries are dropped first and an explicit omission note indicates how many earlier attempts were omitted so total history stays within the configured cap.
3. **Given** two consecutive attempts share the same error signature (as detected by `fix_diagnostics`), **When** generating the summary for the repeated attempt, **Then** the summary explicitly flags that the error repeated the previous attempt and the prior approach was ineffective.
4. **Given** any attempt summary or error payload contains secrets, **When** `attempt_history` is built, **Then** all secrets are redacted before entering `FixContext` or the prompt.

---

### User Story 2 - Numbered Read-Only Error Context Window & Safe Edit Instructions (Priority: P1)

Whenever an error includes a `file:line` location (from syntax check, `staticChecks`, or `pytest` traceback), `FixAgent` receives a bounded 40–100 line numbered excerpt centered around that line in a dedicated read-only block (`Error context (read-only, numbered)`), kept strictly separate from the unnumbered `File content for SEARCH/REPLACE` block, and `BLOCKS_FORMAT_INSTRUCTIONS` explicitly instructs the model never to copy line-number prefixes into `SEARCH/REPLACE` blocks.

**Why this priority**: Without a local numbered window around `file:line`, `FixAgent` must scan entire long files to locate errors; without strict separation and explicit instructions, models copy line prefixes into `SEARCH` blocks and fail `parse_edit_blocks`.

**Independent Test**: Provide a long file with an error at `file:line` from syntax check, `staticChecks`, or `pytest` traceback; verify the `FixAgent` prompt renders a 40–100 line numbered `Error context (read-only, numbered)` block separate from the unnumbered `File content for SEARCH/REPLACE` block, and a simulated model `SEARCH/REPLACE` reply without line prefixes matches via `parse_edit_blocks`.

**Acceptance Scenarios**:

1. **Given** an error reports a valid `file:line` from syntax check, `staticChecks`, or a `pytest` traceback, **When** building `FixAgent` prompt context, **Then** a 40–100 line numbered excerpt around that line is attached under `Error context (read-only, numbered)`.
2. **Given** the same file is also provided for editing, **When** rendering the prompt, **Then** `Error context (read-only, numbered)` is rendered separately from `File content for SEARCH/REPLACE`, and `File content for SEARCH/REPLACE` contains no line-number prefixes.
3. **Given** `BLOCKS_FORMAT_INSTRUCTIONS` is included in the prompt, **When** a simulated model outputs a `SEARCH/REPLACE` edit block copying only raw code (no line-number prefixes), **Then** `parse_edit_blocks` matches the `SEARCH` block cleanly against the target file.
4. **Given** an error excerpt contains secrets (tokens or multi-line PEM blocks), **When** constructing the numbered error window, **Then** secrets are redacted before rendering.

---

### User Story 3 - Prompt Size Telemetry & Zero-Regression on First Fix Round (Priority: P2)

`FixAgent` records before/after prompt character-count metrics so prompt compaction savings can be measured across rounds, while single-round fixes (1st fix attempt, no prior fix history) keep full context cleanly without spurious history notes.

**Why this priority**: Measurable prompt-size metrics verify compaction effectiveness without altering `max_fixes` escalation semantics.

**Independent Test**: Compare recorded `FixAgent` prompt size metrics on round 3 with compaction enabled vs uncompacted baseline, and verify round 1 produces no empty/misleading prior-attempt summaries.

**Acceptance Scenarios**:

1. **Given** `FixAgent` builds a prompt, **When** executing or logging telemetry for that fix round, **Then** prompt size metrics (character count before and after compaction) are recorded without exposing raw code or secrets.
2. **Given** a task is on its first `CODE_FIX` attempt (`attempt == 1`), **When** `FixContext` is constructed, **Then** `attempt_history` is empty and no prior-attempt omission note is emitted.

---

### Edge Cases

- What happens when `file:line` points beyond the start or end of a file, or the file is shorter than 40 lines? The window clamps safely to valid `[1, total_lines]` bounds.
- What happens when `file:line` points to a path missing from the workspace/changeset or outside allowed workspace paths? No error window is attached for that path (fail-closed, no path traversal).
- What happens when an error has multiple `file:line` locations in one round? Windows are deduplicated/merged or bounded so prompt size remains controlled.
- What happens when a modified-files list in a compacted attempt is very long? The file list is deterministically truncated with an explicit `+N more` indicator.
- What happens when secrets span multiple lines or appear inside traceback/review error messages? Secret redaction runs across the full payload before slicing or formatting.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `FixContext` MUST include an `attempt_history` field containing deterministic 1–2 line summaries of prior fix attempts, generated in code without calling an LLM.
- **FR-002**: Each attempt summary MUST include the attempt number, modified file list (truncated deterministically when exceeding a small display cap), failure kind, primary error (including `file:line` when available), and an explicit repetition warning when two consecutive attempts share the same error signature.
- **FR-003**: Only the most recent failed attempt MUST retain full context (`previous_changeset`, `review_findings`, `existing_files`, `previous_error`); all older attempts MUST appear only as compacted summaries.
- **FR-004**: Total `attempt_history` output MUST obey a configurable size limit (characters/lines); when exceeded, the oldest entries MUST be dropped first with an explicit omission note stating how many earlier attempts were omitted.
- **FR-005**: For errors carrying `file:line` (from syntax check, `staticChecks`, or `pytest` traceback), the system MUST attach a bounded 40–100 line numbered excerpt around the target line inside a dedicated `Error context (read-only, numbered)` block.
- **FR-006**: `Error context (read-only, numbered)` MUST remain strictly separate from `File content for SEARCH/REPLACE` (which MUST remain unnumbered), and `BLOCKS_FORMAT_INSTRUCTIONS` MUST explicitly instruct the model to copy only code content—never line-number prefixes—into `SEARCH/REPLACE` blocks.
- **FR-007**: All attempt summaries, numbered error windows, and prompt-size metrics MUST be redacted for secrets and must not leak sensitive data.
- **FR-008**: The system MUST record `FixAgent` prompt size metrics (characters before/after compaction) to measure compaction impact, without altering `max_fixes` strategy or escalation rules.

### Key Entities

- **`AttemptSummary` / `attempt_history`**: Deterministic, bounded 1–2 line summary of a single past fix attempt (attempt index, truncated modified files, failure category, primary `file:line` error, repetition flag).
- **`ErrorContextWindow`**: Clamped, secret-redacted 40–100 line numbered excerpt anchored at a reported `file:line`, rendered solely under `Error context (read-only, numbered)`.
- **`FixPromptSizeMetrics`**: Character counts before and after history compaction recorded per `FixAgent` invocation.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001 (AC1)**: After 3 fix rounds, the `FixAgent` prompt contains exactly 1 full latest round and 2 deterministic 1–2 line summaries for the earlier rounds.
- **SC-002 (AC2)**: Total rendered `attempt_history` never exceeds the configured character/line limit under any number of prior attempts.
- **SC-003 (AC3)**: Every valid workspace `file:line` error (from syntax check, `staticChecks`, or `pytest` traceback) produces a 40–100 line numbered excerpt inside `Error context (read-only, numbered)` separate from unnumbered `File content for SEARCH/REPLACE`.
- **SC-004 (AC4)**: Simulated model `SEARCH/REPLACE` blocks produced against prompts containing numbered error windows contain zero line-number prefixes and match cleanly via `parse_edit_blocks`.
- **SC-005 (AC5)**: Prompt size metrics (characters before and after compaction) are recorded for every `FixAgent` run, showing measurable reduction on multi-round runs.
- **SC-006**: Zero unredacted secrets appear in any `attempt_history` entry, `Error context (read-only, numbered)` window, or telemetry log.

## Assumptions

- Default numbered error context window spans 40–100 lines around `file:line` (e.g., 25–40 lines before and after, clamped to file boundaries and configurable bounds).
- Default `attempt_history` budget is configurable with a sensible bounded default (e.g., 2000 characters / 20 lines), dropping oldest entries first.
- Error `file:line` extraction reuses existing parsers/redaction/line-window utilities where available, while keeping `FixAgent` under `src/asf/agents/` pure (no I/O, no `datetime.now`, no orchestrator imports).
- `max_fixes` counting and escalation strategy remain unchanged.
