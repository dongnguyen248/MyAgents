# Feature Specification: Configurable Target Branch and CI-Gated Auto-Merge

**Feature Branch**: `010-target-branch-and-automerge`

**Created**: 2026-11-30

**Status**: Draft

**Input**: User description: "Allow each project to specify its target branch (such as develop or main), run the remote CI gate on GitLab or GitHub, and automatically merge the change request into the target branch when CI succeeds."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Per-Project Target Branch as Base and Merge Target (Priority: P1)

A team lead configures each project with its intended target branch (for example `develop` or `main`). Every new task run branches from that configured target branch as its base branch and opens its change request targeting that same branch. If no custom target branch is configured, the platform uses the project's default branch as established in Feature 009.

**Why this priority**: Teams frequently integrate agent work into `develop` rather than directly into `main`; both the run's starting base branch and its change request target must match the project's integration branch.

**Independent Test**: Configure a project's target branch as `develop`, start and complete a task run, and verify that the isolated run branch starts from `develop` and the opened change request targets `develop`.

**Acceptance Scenarios**:

1. **Given** a project configured with target branch `develop` that exists on the remote host, **When** a task run starts and later opens a change request, **Then** the run uses `develop` as its base branch and targets `develop` in the change request.
2. **Given** a project without a custom target branch configured, **When** a task run starts and opens a change request, **Then** it falls back to the project's default branch (`main`).
3. **Given** a project configured with a target branch that does not exist on the remote host, **When** a user attempts to start a run, **Then** the system fails early before implementation begins (`failed`) with a clear configuration error.
4. **Given** an active run that started with target branch `develop` and auto-merge disabled, **When** the project configuration is edited mid-run to `main` and auto-merge enabled, **Then** the active run continues using its captured start-time settings (`develop` and auto-merge disabled).

---

### User Story 2 - CI-Gated Auto-Merge on Success (Priority: P1)

When a project has auto-merge explicitly enabled and the latest remote CI pipeline on the run's exact pushed commit head finishes with a passing status, the platform automatically merges the change request into the configured target branch using the project's configured merge strategy and transitions the run to `completed`. With `squash` strategy (default), the individual passing checkpoints from Feature 009 remain on the run branch while the target branch receives a single squash commit carrying the full Feature 011 report.

**Why this priority**: Closing the autonomous loop without manual intervention—only after remote CI passes—is the primary value of this feature.

**Independent Test**: Enable auto-merge on a project with a passing remote CI pipeline on the pushed commit head, run through CI and merge steps, and verify the change request is merged automatically and the run ends in `completed`.

**Acceptance Scenarios**:

1. **Given** a project with auto-merge enabled and the latest CI pipeline on the run's pushed commit head passing, **When** the merge step executes, **Then** the platform merges the change request into the configured target branch using the configured merge strategy and transitions the run to `completed`.
2. **Given** a project with auto-merge disabled (default for all projects), **When** the CI pipeline passes, **Then** the platform keeps the change request open and places the run in `pending human merge` state until a human merges it.
3. **Given** a change request that a human already merged manually before the merge step runs, **When** the merge step checks the change request, **Then** it records `merged manually` and transitions the run to `completed`.

---

### User Story 3 - Fail-Closed Safety When CI Gate Fails, Times Out, or Merge Is Blocked (Priority: P1)

If the CI pipeline fails, is cancelled/skipped, times out, is missing when required, or the remote host rejects the merge (due to conflicts, missing approvals, branch protection, or insufficient permissions), the platform never forces a merge. The change request remains open, the source run branch is kept (and is never pruned by Feature 009's retention timer while the change request is open), and the run transitions to `blocked` with a clear reason so it can resume once the external condition is resolved.

**Why this priority**: Autonomous merging must strictly respect repository quality gates and branch protection rules without bypassing or hiding failures.

**Independent Test**: Run scenarios where CI fails, CI times out, CI is missing with no-CI merge disallowed, or branch protection blocks merge; verify zero merge calls succeed and the run enters `blocked` with the exact reason.

**Acceptance Scenarios**:

1. **Given** a project with auto-merge enabled where the latest CI pipeline on the pushed commit fails, **When** the CI step evaluates the pipeline, **Then** the run transitions to `blocked` (CI failure) and never attempts to merge.
2. **Given** a project with auto-merge enabled and no CI pipeline on the pushed commit while the allow-merge-without-remote-CI setting is disabled (default), **When** the merge gate checks readiness, **Then** the platform refuses to merge and transitions the run to `blocked`.
3. **Given** a CI pipeline that exceeds the project's configured maximum wait timeout, **When** polling stops, **Then** the platform does not merge and transitions the run to `blocked` with a timeout reason.
4. **Given** a passing CI pipeline where the remote host rejects the merge (conflict, missing required approval, branch protection, or insufficient permission), **When** auto-merge is attempted, **Then** the change request stays open, the source run branch is kept, and the run transitions to `blocked` with the blocking reason.

---

### Edge Cases

- What happens when multiple CI pipelines exist for the same pushed commit head? Only pipelines matching the run's exact pushed commit head are evaluated, and the newest pipeline determines the CI status.
- What happens when a CI pipeline is cancelled or skipped on the remote host? It is treated as not passing; auto-merge is blocked and the run transitions to `blocked`.
- What happens when the configured target branch is deleted or renamed on the remote host mid-run? Push or merge detects the missing target branch and transitions the run to `blocked` (or `failed` if before change request creation) with a clear error.
- What happens when a change request is manually closed without merging? The merge step stops cleanly without retrying, records `closed without merging`, keeps the source run branch subject to Feature 009's 7-day retention policy, and transitions the run to `failed`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST allow each project profile to configure a target branch (such as `develop` or `main`), defaulting to the project's default branch (`main`) when unset, and MUST use that branch as both the run's base branch and the change request's target branch.
- **FR-002**: System MUST verify before starting a hosted run that the configured target branch exists on the remote host, failing early (`failed`) with a clear error if it does not exist.
- **FR-003**: System MUST snapshot the project's target branch, auto-merge setting, allow-merge-without-remote-CI setting, merge strategy, CI timeout/poll settings, and delete-source-branch-on-merge setting at run start so mid-run profile edits do not alter an active run.
- **FR-004**: System MUST default the auto-merge setting to disabled (opt-in only) for all projects, both new and existing.
- **FR-005**: System MUST provide a per-project allow-merge-without-remote-CI setting, defaulting to disabled (forbidden).
- **FR-006**: System MUST evaluate CI status strictly against the run's exact pushed commit head, using the newest pipeline when multiple pipelines exist for that commit, and MUST allow configuring CI wait timeout and polling interval per project (default: 60-minute max wait, 30-second poll interval); on timeout, the system MUST NOT merge and MUST transition the run to `blocked`.
- **FR-007**: System MUST support configuring the merge strategy per project (`squash`, `merge commit`, or `rebase`), defaulting to `squash`; with `squash`, individual checkpoints from Feature 009 remain on the run branch while the target branch receives one squash commit carrying the full Feature 011 report.
- **FR-008**: System MUST record the merge-step **Merge Outcome** and map it to the authoritative **Run State** defined in Feature 009 (`Unified Run States`) as shown below, and MUST never force-merge:

| Merge Outcome | Run State (per Feature 009) | Change Request | Source Run Branch |
| :--- | :--- | :--- | :--- |
| `merged automatically` | `completed` | `merged` | Kept by default (deleted only if configured) |
| `merged manually` | `completed` | `merged` | Kept by default (deleted only if configured) |
| `pending human merge` | `pending human merge` | `open` | Kept (never auto-pruned while open) |
| `blocked` (CI failed, CI timed out, CI missing when disallowed, conflict, missing approval, branch protection, insufficient permission) | `blocked` (with specific reason) | `open` | Kept (never auto-pruned while open) |
| `closed without merging` | `failed` (with closed-unmerged reason) | `closed` | Kept under Feature 009's 7-day retention policy |

- **FR-009**: System MUST provide a per-project delete-source-branch-on-merge setting defaulting to keep (disabled), MUST delete the source run branch only after a successful merge, MUST never auto-prune a source branch belonging to an open change request (`blocked` or `pending human merge`), and MUST subject closed-unmerged branches (`closed without merging`) to Feature 009's 7-day retention policy.
- **FR-010**: System MUST validate before starting a hosted run that the project's hosting credential can read pipelines and—when auto-merge is enabled—has merge permission on the target branch; MUST never bypass branch protection or required approvals; and MUST never expose tokens in logs, error messages, or run details.

### Key Entities

- **Project Integration Policy**: Per-project settings captured at run start: target branch (default `main`), auto-merge setting (default disabled), allow-merge-without-remote-CI setting (default disabled), merge strategy (default `squash`), CI wait timeout and poll interval (defaults 60 minutes / 30 seconds), and delete-source-branch-on-merge setting (default disabled / keep).
- **Merge Outcome**: Result of the merge step (`merged automatically`, `merged manually`, `pending human merge`, `blocked`, or `closed without merging`), mapped to Feature 009's overall Run State.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Every change request opened in verification runs targets the project's configured target branch (or `main` when unset), and the run's isolated branch originates from that same branch.
- **SC-002**: Across all verification runs where CI fails, is cancelled/skipped, times out, or is missing while disallowed, zero merge operations are invoked and every run transitions to `blocked` with the change request left open and source branch kept.
- **SC-003**: Every verification run with auto-merge enabled and a passing CI pipeline on the pushed commit head executes the configured merge strategy, records `merged automatically`, and transitions the run to `completed`.
- **SC-004**: Runs with missing target branches or insufficient merge permissions fail during pre-flight validation before any implementation work begins, with zero token characters exposed.

## Out of Scope

- Automatically fixing failing remote CI pipelines or editing/creating repository CI pipeline definitions.
- Bypassing repository branch protection rules or automatically approving change requests.
- Selecting a run base branch different from the project's configured target branch.
- Formatting commit messages or developer completion summaries (covered by Feature `011-commit-summary-what-why-how-risk`).

## Dependencies

- **Requires**: `009-worktree-branch-sync` (provides isolated run branches, accumulated passing checkpoints, deterministic remote branch pushes, and the authoritative `Unified Run States` table).
- **Integrates with**: `011-commit-summary-what-why-how-risk` (supplies structured commit messages for squash and merge commits).

## Assumptions

- **Observed current behavior (verified against codebase; see `research.md` for module citations)**:
  - Base branch for change requests currently falls back to the default branch (`main`) when unset, with no per-project target branch, auto-merge, no-CI-merge, merge-strategy, or CI-timeout settings.
  - CI status is currently read from the latest pipeline or commit status for the branch without commit-head filtering or per-project timeout/poll configuration.
  - No automatic merge operation or merge strategy currently exists; the merge step only polls until a human merges manually or fails when the change request is closed unmerged.
- **Reasonable defaults chosen (assumptions)**:
  - Default CI wait timeout is 60 minutes with a 30-second polling interval, configurable per project.
  - Default merge strategy is `squash` so each task run lands as a single clean commit on the target branch unless configured to `merge commit` or `rebase`.
  - Default source-branch cleanup policy after merge is `keep` so developers can inspect merged run branches unless they opt into automatic deletion.
  - Auto-merge and allow-merge-without-remote-CI settings both default to disabled (opt-in) to preserve fail-closed safety on all existing and new projects.
