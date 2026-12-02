# Research & Codebase Evidence: 011 — Structured Commit Summary and Developer Completion Report

**Date**: 2026-11-30  
**Purpose**: Verified codebase observations supporting `specs/011-commit-summary-what-why-how-risk/spec.md` (kept separate so `spec.md` remains free of implementation details).

## Observed Current Behavior in Codebase

1. **Change Request Description vs. Commit Message**:
   - `src/asf/integrations/hosting/description.py` (`render_description`, `validate_description`, `change_request_description`): already builds and validates the 6-section change request description (`## What`, `## Why`, `## How`, `## Verification`, `## Risk & Rollback`, `## Context`), including grouping >20 files and flagging sensitive path segments.
   - `src/asf/integrations/hosting/actions.py` (`run_pipeline`): passes only a single-line commit message `f"{title} (task {request.task_id})"` to `push_changeset`.
   - `src/asf/api/demo.py` (`_WorkspaceBindingAgent._commit_after_passing_tests`): commits local passing test checkpoints with a brief item/artifact message (`asf: task item ... (tests passed)`).
2. **Secret Scanning & Redaction**:
   - `src/asf/agents/_shared/security.py`: provides `scan_secrets` and `redact_text` for secret detection and redaction.
