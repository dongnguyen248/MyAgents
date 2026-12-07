# Feature Specification: Pre-Apply Syntax Gate

**Feature Branch**: `015-pre-apply-syntax-gate`

**Created**: 2026-12-07

**Status**: Draft

**Input**: User description: "Pre-Apply Syntax Gate: chặn lỗi cú pháp ngay khi ChangeSet được sinh ra, trước khi phát hành CODE artifact."

## Clarifications

### Session 2026-12-07

- Q: Does the syntax-gate repair attempt consume the downstream fix-loop retry budget? → A: No. The syntax gate has a separate budget of at most 1 repair attempt per change set, tracked independently from the downstream fix-loop budget and recorded separately in telemetry.
- Q: How should empty or whitespace-only files be treated per target format? → A: Empty or whitespace-only `.py`, `.yaml`, and `.yml` files are syntactically valid; empty or whitespace-only `.json` files are syntactically invalid and produce a diagnostic.
- Q: What happens if the repair call itself fails (provider/API error, timeout, or unparseable output)? → A: Treat the repair as failed, increment the `failed` counter, route through the existing error-handling flow, and do not retry.
- Q: Must a repaired change set also pass all existing pre-apply checks? → A: Yes. After repair, the change set must pass all existing validation checks (denied paths, NUL bytes, UTF-8, size limits, and secret scanning) in addition to syntax validation.
- Q: What are the bounds and truncation rules for repair prompts? → A: Each context window covers 5 lines before and 5 lines after the failing line (~10 lines); at most 5 diagnostics (ordered by file path, then line number) are included; total context-window payload is capped at 4,000 characters; any omitted diagnostics are noted explicitly (e.g., "N other errors omitted").
- Q: How are multi-document YAML files and newer-than-runtime Python syntax handled? → A: Multi-document YAML (`---`) is supported and valid when all documents are valid; Python syntax newer than the active runtime parser is reported as a syntax error (known limitation).
- Q: What is the exact semantic definition and invariant of the telemetry counters? → A: `detected` counts change sets with ≥1 syntax error on initial check; `repaired` counts `detected` change sets that pass both syntax and all existing checks after repair; `failed` counts `detected` change sets that still have syntax/validation errors after repair or whose repair call fails. Invariant: `detected = repaired + failed`.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Immediate Syntax Detection on Generated Change Sets (Priority: P1)

When a code-generation or fix step produces a set of file changes containing Python (`.py`), JSON (`.json`), or YAML (`.yaml`, `.yml`) files, the system validates the syntax of each modified or newly created file's post-edit content before accepting or publishing the code artifact.

**Why this priority**: Catching trivial syntax errors (missing colons, missing commas, invalid indentation) immediately at zero model cost prevents wasted downstream review calls, isolated sandbox executions, and extra fix cycles.

**Independent Test**: Submit a generated change set containing a malformed Python, JSON, or YAML file (and a valid non-target file such as Markdown) and verify that only the malformed target files produce structured syntax diagnostics with path, line, optional column, and message, while deleted files and non-target extensions are ignored.

**Acceptance Scenarios**:

1. **Given** a change set with a modified or created `.py` file containing a syntax error, **When** pre-apply validation runs on the post-edit file content, **Then** the system detects the error and produces a structured diagnostic containing the file path, line number, column number (when available), and error message.
2. **Given** a change set with a modified or created `.json`, `.yaml`, or `.yml` file containing a syntax error, **When** pre-apply validation runs on the post-edit file content, **Then** the system detects the error and produces a structured diagnostic with file path, line number, column number (when available), and error message.
3. **Given** a change set where all `.py`, `.json`, `.yaml`, and `.yml` files are syntactically valid, **When** pre-apply validation runs, **Then** no syntax diagnostics are emitted, no repair attempt is triggered, and the change set proceeds normally.
4. **Given** a change set containing deleted files or files with other extensions (such as `.tsx`, `.java`, or `.md`), **When** pre-apply validation runs, **Then** deleted files and unsupported extensions are skipped without blocking the change set.

---

### User Story 2 - Single Bounded Repair Attempt with Redacted Line-Numbered Context (Priority: P2)

When at least one syntax error is detected in a change set, the system performs at most one automated repair attempt, supplying the model with the structured error message and a bounded, line-numbered, secret-redacted read-only context window around the failing line.

**Why this priority**: Giving the model one targeted, well-framed opportunity to fix a minor typo recovers most syntax mistakes immediately without incurring a full review-test-fix cycle, while capping at one attempt prevents infinite loops and runaway cost.

**Independent Test**: Provide a change set with a syntax error containing a synthetic secret nearby, trigger the repair flow, and verify that exactly one repair attempt is made with a ~10-line numbered read-only window (secrets redacted), that a successful fix publishes a valid change set, and that a still-broken repair fails cleanly via the existing error path.

**Acceptance Scenarios**:

1. **Given** a change set with one or more syntax errors, **When** the gate triggers repair, **Then** the system issues at most one repair request containing each error's message and a ~10-line read-only context window around the error line with line-number prefixes (e.g., `045 | ...`) and an explicit instruction not to copy line prefixes into code.
2. **Given** the repair attempt resolves all syntax errors in the resulting post-edit content, **When** pre-apply validation re-checks the repaired change set, **Then** the change set is accepted and published normally.
3. **Given** the repair attempt still leaves at least one syntax error, **When** pre-apply validation re-checks the repaired change set, **Then** no second syntax repair attempt is made; the change set is rejected with a clear failure reason and routed through the existing error-handling flow.
4. **Given** the failing file content contains sensitive tokens or secrets near the error line, **When** error messages and context windows are constructed, **Then** all secrets are redacted before leaving the validator or reaching the model prompt or logs.

---

### User Story 3 - Measurable Syntax Gate Telemetry (Priority: P3)

The system records counters for change sets with syntax errors detected, change sets successfully repaired on the first attempt, and change sets that still fail after the single repair attempt, enabling before/after KPI comparison.

**Why this priority**: Quantitative telemetry verifies that the gate reduces downstream wasted cycles and measures repair effectiveness over time.

**Independent Test**: Run scenarios covering clean change sets, repaired change sets, and unrecovered change sets, then inspect the recorded telemetry counters to confirm accurate counts.

**Acceptance Scenarios**:

1. **Given** runs that encounter syntax errors, succeed after repair, or fail after repair, **When** validation completes, **Then** the system increments the corresponding detection, repair-success, and repair-failure counters.

---

### Edge Cases

- **Empty or whitespace-only files**: When an edit produces an empty or whitespace-only `.py`, `.yaml`, or `.yml` file, syntax validation treats it as syntactically valid; when it produces an empty or whitespace-only `.json` file, syntax validation reports a structured syntax diagnostic (consistent with JSON rules, subject to existing non-empty content checks).
- **Multi-document YAML**: A `.yaml` or `.yml` file containing multiple YAML documents separated by `---` is valid if and only if every document in the stream is syntactically valid; an error in any document produces a diagnostic at that document's failing line/column.
- **Boundary line numbers**: When a syntax error occurs near line 1 or the end of a file, the 5-lines-before / 5-lines-after context window clamps cleanly to valid file line bounds without out-of-range errors.
- **Missing column numbers**: When a parser reports an error without a column number (such as certain YAML or EOF errors), the structured diagnostic leaves `column` as omitted/null while preserving file path, line number, and message.
- **Multiple diagnostics & truncation**: When a change set has more than 5 syntax diagnostics across one or more files, diagnostics are sorted deterministically by file path then line number, at most 5 are included (within the 4,000-character total context budget), and omitted items are explicitly noted in the repair prompt (e.g., `"N lỗi khác bị lược bỏ"` / `"N other errors omitted"`).
- **Repair call execution failure**: If the single repair call itself fails due to an API error, timeout, or unparseable model output, the gate records `failed`, does not retry, and routes the failure through the existing error-handling flow.
- **Secrets in diagnostics or context**: Both the error message and every line of each context window are redacted before serialization, logging, or prompting.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST validate syntax on the post-edit final content of every created or modified file in a change set whose extension is `.py`, `.json`, `.yaml`, or `.yml` before publishing the code artifact.
- **FR-002**: System MUST skip deleted files and files with any extension outside `.py`, `.json`, `.yaml`, and `.yml` without blocking them.
- **FR-003**: System MUST report each syntax failure as a structured diagnostic containing the relative file path, 1-based line number, optional column number, and error message.
- **FR-004**: System MUST perform syntax validation deterministically without invoking any language model or spawning heavy external processes.
- **FR-005**: When at least one syntax error is detected, the system MUST trigger at most one automated repair attempt using a dedicated syntax-gate budget of 1 per change set, independent of the downstream fix-loop retry budget and tracked separately in telemetry.
- **FR-006**: The repair prompt MUST include up to 5 structured syntax diagnostics (ordered by file path, then line number), each with a bounded read-only context window of 5 lines before and 5 lines after the failing line formatted with line-number prefixes (e.g., `045 | ...`) and an explicit instruction prohibiting copying line prefixes into generated code. The combined context-window section MUST NOT exceed 4,000 characters, and any diagnostics omitted due to count or character limits MUST be explicitly noted (e.g., `"N lỗi khác bị lược bỏ"` / `"N other errors omitted"`).
- **FR-007**: System MUST re-validate the repaired change set's post-edit content after the single repair attempt; if any syntax error remains, or if the repair call itself fails (API error, timeout, or unparseable output), the system MUST mark the repair as failed, reject the change set with a clear diagnostic reason, and follow the existing failure-handling flow without retrying syntax repair again.
- **FR-008**: System MUST redact all secrets from syntax error messages, context windows, and emitted logs before any prompt, log entry, or artifact is produced.
- **FR-009**: System MUST record measurable counters for every change set reaching the gate: `detected` (change sets with ≥1 syntax error on initial check), `repaired` (`detected` change sets passing both syntax and all existing validation checks after repair), and `failed` (`detected` change sets failing syntax or existing validation after repair, or whose repair call failed), preserving the invariant `detected = repaired + failed`.
- **FR-010**: System MUST preserve existing external API and artifact schemas without breaking historical runs.
- **FR-011**: System MUST validate that any repaired change set passes ALL existing pre-apply validation checks (denied paths, NUL-byte rejection, UTF-8 validity, file/change-set size limits, and secret scanning) in addition to syntax validation before accepting or publishing the change set.
- **FR-012**: System MUST support multi-document YAML streams (`---`), treating a `.yaml` or `.yml` file as valid only when every document in the stream is syntactically valid.

### Key Entities

- **SyntaxDiagnostic**: Represents a single syntax error on a post-edit file, capturing `path`, `line`, optional `column`, and redacted `message`.
- **ContextWindow**: A bounded, line-numbered, secret-redacted read-only excerpt (~10 lines) around a failing line for targeted repair.
- **SyntaxGateMetrics**: Counters tracking `detected`, `repaired`, and `failed` change sets for KPI evaluation, satisfying `detected = repaired + failed`.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of malformed `.py`, `.json`, `.yaml`, and `.yml` files in generated change sets are detected prior to code artifact publication, with accurate file path and line attribution.
- **SC-002**: 0% of syntactically valid change sets incur any repair attempt or blocking error from the syntax gate.
- **SC-003**: Syntax validation of a typical source or configuration file completes in under 10 milliseconds per file.
- **SC-004**: Every change set encountering syntax errors triggers at most 1 repair attempt, eliminating multi-turn syntax loops and reducing wasted downstream review/sandbox cycles.
- **SC-005**: 0 unredacted secrets appear in syntax diagnostics, repair context windows, or logs.

## Assumptions

- Advanced linting, type checking, and code-structure enforcement (planned separately as P0.2) are out of scope for this feature.
- Syntax validation for other languages (such as TypeScript, Java, or Markdown) is out of scope for this version and passes through unchanged.
- Existing API and artifact schemas remain unchanged; any internal diagnostic fields or telemetry counters are additive and optional.
- **Known limitation (Python version)**: Python syntax constructs newer than the active runtime's Python parser version are reported as syntax errors according to the runtime parser's result.
