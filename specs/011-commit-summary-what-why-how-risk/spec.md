# Feature Specification: Structured Commit Summary and Developer Completion Report

**Feature Branch**: `011-commit-summary-what-why-how-risk`

**Created**: 2026-11-30

**Status**: Draft

**Input**: User description: "Report to the developer what was done and fixed via commit messages and run completion summaries using the format: What, Why, How, and Risk."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Structured Commit Messages Following What / Why / How / Risk (Priority: P1)

When the platform pushes a completed run branch or merges it into the target branch, the summary commit carries a concise subject line and structured `What`, `Why`, `How`, and `Risk` sections generated from the same verified run facts as the change request description. Individual task-item checkpoint commits on the run branch keep concise item subjects, while the final summary commit carries the full report.

**Why this priority**: Developers reviewing git history on the target or run branch need a complete, truthful explanation of what changed, why it was needed, how it was verified, and what risks remain without opening external pages.

**Independent Test**: Complete a task run that pushes and merges, inspect the resulting commit history, and verify the summary commit contains a concise subject and populated `What`, `Why`, `How`, and `Risk` sections matching the run's recorded facts.

**Acceptance Scenarios**:

1. **Given** a run with multiple passing task items, **When** the run pushes to the remote branch, **Then** each intermediate checkpoint commit has a clear item subject and the final summary commit includes `What`, `Why`, `How`, and `Risk` sections for the entire run.
2. **Given** a project using `squash` or `merge commit` strategy in Feature 010, **When** the change request is merged, **Then** the resulting squash or merge commit message carries the full `What`, `Why`, `How`, and `Risk` summary (while under `squash`, individual checkpoints remain only on the run branch).
3. **Given** a project using `rebase` merge strategy where the host replays individual commits without creating a merge commit, **When** the change request is merged, **Then** all intermediate checkpoint commits with their short item subjects also land on the target branch and only the final replayed run commit carries the full `What`, `Why`, `How`, and `Risk` report.
4. **Given** a run where tests were explicitly skipped by an operator, **When** the report is generated, **Then** the skipped-test details (item and reason) appear in both the `How` section and the `Risk` section.

---

### User Story 2 - Developer Completion Report in UI and API Run Output (Priority: P1)

After a run finishes, the developer can read the complete structured `What / Why / How / Risk` report—alongside the run branch, last pushed commit identifier, change request link, CI pipeline status, and merge outcome—in both the platform dashboard UI and the run summary API response.

*Priority note*: Elevated to P1 alongside US1 because surfacing the structured completion report in both UI and API is mandatory for developer visibility, matching FR-006.

**Why this priority**: Gives developers a single authoritative place in the platform to review what the agent team accomplished and its merge status.

**Independent Test**: Complete runs in hosted mode, local-only mode, and non-git direct mode, then inspect the dashboard run view and API run output to verify all structured report fields are present and accurate.

**Acceptance Scenarios**:

1. **Given** a completed hosted run, **When** the developer views the run's final output in the UI or via the API, **Then** it displays `What`, `Why`, `How`, `Risk`, run branch, last pushed commit identifier, change request link, CI pipeline status, and merge outcome.
2. **Given** a completed local-only or non-git direct-mode run without remote hosting, **When** the run finishes, **Then** the UI and API display the `What`, `Why`, `How`, and `Risk` completion report for the local changes and explicitly display `"not applicable"` for change request link, CI pipeline status, and merge outcome (and `"not applicable"` for run branch and commit identifier when no git commits exist).
3. **Given** a run that produced zero net changes, or ended in `failed` or `cancelled` (per Feature 009's `Unified Run States`), **When** the developer views the run output, **Then** no remote commit report is created and the run output displays a concise local status/failure summary instead.

---

### Edge Cases

- What happens when a run modifies more than 20 files or exceeds the commit body length limit? The `How` section groups files by top-level directory/area to stay concise and within the 4,000-character body limit.
- What happens when a run modifies security-sensitive paths (such as `auth`, `token`, `permission`, `secret`, or environment configuration)? The `Risk` section explicitly flags the affected security-sensitive areas for review rather than reporting low/no risk.
- What happens if generated report text contains placeholders (`TODO`, `TBD`) or an empty required section? The system regenerates the report once; if still invalid, it falls back to a deterministic template populated strictly from verified run facts (never pushing unvalidated placeholders).
- What happens if secret detection flags a value in the generated report—even after using the fallback template? The system redacts the matched secret with a safe marker and records a warning in run details; if the secret cannot be safely redacted or unsafe content remains, the system blocks the push and transitions the run to `failed` with a security-validation reason.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST generate both the 4-section commit message (`What`, `Why`, `How`, `Risk`) and the 6-section change request description (`What`, `Why`, `How`, `Verification`, `Risk & Rollback`, `Context`) from one shared set of verified run facts so overlapping sections never contradict each other; verification facts (`Verification` in change requests) MUST appear inside the `How` section (test commands run or operator skips) and `Risk` section (skip/security notes) of the commit message.
- **FR-002**: System MUST keep concise task-item subjects on individual passing checkpoint commits from Feature 009 and place the full `What / Why / How / Risk` report on the final summary commit of the run.
- **FR-003**: System MUST apply the full `What / Why / How / Risk` summary to the squash or merge commit message when Feature 010 merges with `squash` or `merge commit` strategy; when `rebase` strategy is used (known limitation: no merge commit is created and intermediate checkpoint subjects also appear on the target branch), the final replayed commit on the run branch MUST carry the full summary.
- **FR-004**: System MUST record any operator-approved test skip (item and reason) in both the `How` section and the `Risk` section of the commit message and completion report.
- **FR-005**: System MUST enforce anti-fabrication validation: every file path in `How` and every test command or operator skip in `How`/`Verification` MUST match the run's recorded artifacts and test log, and any mismatched claim MUST be stripped or replaced with the recorded fact.
- **FR-006**: System MUST expose the structured completion report (`What`, `Why`, `How`, `Risk`, run branch, last pushed commit identifier, change request link, CI pipeline status, and merge outcome) in both the dashboard run detail UI and the run summary API output, displaying `"not applicable"` for hosting/git fields that do not apply (local-only, direct, or non-git runs).
- **FR-007**: System MUST validate generated report text before commit or display: if placeholders (`TODO`/`TBD`) or empty sections are detected, regenerate once and otherwise use a deterministic fact-only fallback template; if secrets are detected (including in the fallback template), redact them and record a warning, and if redaction fails or unsafe content remains, block the push and transition the run to `failed`.
- **FR-008**: System MUST handle non-standard outcomes cleanly: zero-change runs produce no commit and display `"No changes to report"`; `failed` or `cancelled` runs (per Feature 009's `Unified Run States`) produce no remote commit and display a local failure/cancellation summary in run details; local-only non-git direct-mode runs still generate the `What / Why / How / Risk` summary in UI and API output.

### Key Entities

- **Run Completion Report**: Single verified summary object derived from run artifacts, test logs, operator skips, sensitive-path checks, and hosting/merge outcomes, rendered into commit messages, change request descriptions, UI views, and API responses.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Automated cross-checks between generated reports and recorded run data show zero mismatched file paths, zero unrecorded test commands, and zero contradictions between commit messages and change request descriptions.
- **SC-002**: Every pushed summary commit and squash/merge commit contains a subject within 72 characters, a body within 4,000 characters, and non-empty `What`, `Why`, `How`, and `Risk` sections.
- **SC-003**: Every generated report passes placeholder and secret-redaction checks before being committed or exposed in the UI/API, and unredactable secrets block push with run state `failed`.
- **SC-004**: Developers inspecting a completed run in either the dashboard UI or the API response see all required completion report fields (with `"not applicable"` where hosting/git does not apply) without reading raw execution logs.

## Out of Scope

- Generating repository-wide changelogs or release notes across multiple runs.
- Multi-language or localized report translation (reports are generated in English).
- Rewriting or amending commit history that has already been pushed to a remote host.

## Dependencies

- **Hard dependency**: `009-worktree-branch-sync` (provides passing checkpoints, accumulated file changes, test/skip records, pushed branch/commit metadata, and the authoritative `Unified Run States` table).
- **Merge-strategy integration**: `010-target-branch-and-automerge` (supplies merge strategy and CI/merge outcomes for squash and merge commits). If `010` is not yet implemented, `011` still applies the full `What / Why / How / Risk` format to the final run summary commit on push and to the UI/API completion report.

## Assumptions

- **Observed current behavior (verified against codebase; see `research.md` for module citations)**:
  - Change request descriptions already implement and validate the 6-section format (`What`, `Why`, `How`, `Verification`, `Risk & Rollback`, `Context`).
  - Remote commit messages currently use only a single-line title and task identifier, and local passing test commits use a brief item/artifact line, with no structured `What / Why / How / Risk` body.
  - Secret scanning and redaction capabilities already exist in the platform.
- **Reasonable defaults chosen (assumptions)**:
  - Subject line maximum length is 72 characters; total commit body maximum length is 4,000 characters.
  - Files in `How` are grouped by top-level directory/area when more than 20 files are changed.
  - Report language is English.
  - Default security-sensitive path keywords flagging review in `Risk` are: `auth`, `token`, `permission`, `secret`, `env` (environment configuration), `credential`, `crypto`, `password`, `security`, and `session`.
  - Missing hosting/git fields in local-only or non-git direct-mode runs display `"not applicable"` rather than hiding fields.
