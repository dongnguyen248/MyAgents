# Research & Codebase Evidence: 010 — Configurable Target Branch and CI-Gated Auto-Merge

**Date**: 2026-11-30  
**Purpose**: Verified codebase observations supporting `specs/010-target-branch-and-automerge/spec.md` (kept separate so `spec.md` remains free of implementation details).

## Observed Current Behavior in Codebase

1. **Base / Target Branch Handling**:
   - `src/asf/integrations/hosting/actions.py` (`_code_changeset`): derives `base_branch` from `code.metadata.get("baseRef") or "main"`.
   - `src/asf/configuration/project.py` (`ProjectProfile`): has no dedicated target-branch, auto-merge, no-CI-merge, merge-strategy, CI-timeout, or source-branch-deletion settings.
2. **CI Pipeline Evaluation**:
   - `src/asf/integrations/hosting/gitlab.py` & `src/asf/integrations/hosting/github.py` (`pipeline_status`): queries the latest pipeline or commit check-runs for the branch (`ref=branch` / `commits/{branch}/check-runs`), without filtering strictly by pushed commit head or per-project timeout/poll settings.
   - `workflow-definitions/software-development.yaml`: hardcodes retry policy for `ci` (`maxAttempts: 120`, `backoffSeconds: 30`) and `merge` (`maxAttempts: 120`, `backoffSeconds: 60`).
3. **Merge Step & Missing Auto-Merge**:
   - `src/asf/integrations/hosting/ports.py` (`HostingProvider`): defines `push_changeset`, `open_change_request`, `change_request`, and `pipeline_status`, with no merge method.
   - `src/asf/integrations/hosting/actions.py` (`await_merge`): only polls `MERGE_PENDING` while open, succeeds when already `merged`, and fails with `CHANGE_REQUEST_CLOSED` if closed unmerged.
