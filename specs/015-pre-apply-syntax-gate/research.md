# Research: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

**Date**: 2026-12-07  
**Branch**: `015-pre-apply-syntax-gate`

## 1. Where Post-Edit Final Content Is Ready

- **Finding**: In both `ImplementAgent._parse_reply()` (`src/asf/agents/implement/agent.py`) and `FixAgent._validate_replacement()` (`src/asf/agents/fix/agent.py`), `parse_edit_blocks()` (`src/asf/tools/edit_blocks.py`) and `compose_replacement()` (`src/asf/agents/fix/compose.py`) have **already** materialized the complete post-edit file content inside `ChangeSet.changes[i].content` for every `"create"` and `"modify"` operation (`"delete"` has `content=None`).
- **Decision**: Extract `{c.path: c.content for c in changeset.changes if c.operation in ("create", "modify") and c.content is not None}` directly inside `validate_changeset()` (`src/asf/agents/_shared/codegen.py`) and pass it to `check_changeset_syntax(files)` as a pure function with zero side effects.
- **Alternatives considered**: Checking syntax inside `parse_edit_blocks()` — rejected because JSON `ChangeSet` replies bypass `parse_edit_blocks()` and `FixAgent` composes edits onto `previous_changeset` afterwards via `compose_replacement()`.

## 2. False-Positive Reduction & Syntax Parsers

- **Repo Survey (observed 2026-12-07)**:
  - Found JSONC/config files in repo: `.vscode/settings.json`, `apps/dashboard/tsconfig.json` (plus `.vscode/settings.json` in local worktrees).
  - Found Helm template YAML files in repo: **0** (`**/templates/*.yaml`, `**/templates/*.yml`, `**/templates/**/*.yaml`, `**/templates/**/*.yml` returned no matches).
- **Dependencies**: `pyproject.toml` already declares `pyyaml>=6` in `[project].dependencies` (and `types-PyYAML==6.0.12.20261103` in `dev`). Python stdlib provides `ast` and `json`. **Zero new dependencies.**
- **Decisions**:
  - **`.py`**: `ast.parse(content, filename=path)` — empty/whitespace-only is valid; `SyntaxError` yields `(lineno or 1, offset, msg)`.
  - **`.json`**:
    - Skip JSONC paths defined by named constants: `tsconfig*.json`, `jsconfig*.json`, and any file inside `.vscode/` (e.g., `.vscode/settings.json`, `sub/.vscode/tasks.json`) because JSONC allows comments and trailing commas.
    - Strip leading UTF-8 BOM (`\ufeff`) before calling `json.loads`. Empty/whitespace-only after BOM stripping raises `JSONDecodeError` → produces a `SyntaxDiagnostic`.
  - **`.yaml` / `.yml`**:
    - Parser lives in `src/asf/tools/yaml_syntax.py` (outside `src/asf/agents/**`) because `tests/unit/test_agent_rules.py` (`tests/unit/purity.py`) forbids `import yaml` directly inside `src/asf/agents/`.
    - Skip Helm template paths matching `templates/**/*.yaml` / `templates/**/*.yml` (e.g., `templates/` or `*/templates/` path segment) because Helm Go templates (`{{ ... }}`) are not standalone YAML.
    - Use a custom `yaml.SafeLoader` subclass (`_PermissiveSafeLoader`) that registers a multi-constructor for unknown tags (`!Ref`, `!include`, `!Sub`, `!GetAtt`, etc.) to construct plain scalar/sequence/mapping data **without executing arbitrary objects**, while rejecting all `tag:yaml.org,2002:python*` tags (`python/name`, `python/module`, `python/object`, `python/object/apply`, `python/object/new`).
    - Enforce `MAX_YAML_CONSTRUCT_NODES = 1_000_000` (tracking expanded subtree weights across aliases) and `MAX_YAML_ALIAS_DEPTH = 8`. Exceeding these bounds, or hitting `RecursionError` / `MemoryError` in YAML, returns `status="skipped"` (`reason="resource_limit"`) with a redacted `WARNING` log, **without** creating a `SyntaxDiagnostic` or triggering repair.
    - Consume `loader.check_data()` / `loader.get_data()` completely so multi-document streams (`---`) are validated across every document. Empty/whitespace-only yields 0 documents → valid (`status="ok"`).
  - **Extreme `.py` / `.json` `RecursionError` / `MemoryError`**: Unlike YAML (where alias expansion can trigger resource limits on valid-syntax graphs), extreme nesting in `.py` or `.json` reflects malformed/unparseable generated code, so `RecursionError` / `MemoryError` / `ValueError` there still produces a redacted `SyntaxDiagnostic` (`status="syntax_error"`, `line=1`, `column=None`) instead of silently skipping.

## 3. Redaction & Per-Line Truncation Order

- **Multi-line secret redaction**: `security.redact_text` MUST run on the **full file content (or contiguous raw excerpt)** **BEFORE** splitting into lines and prepending line numbers (`045 | ...`), so multi-line secrets such as PEM private key blocks (`-----BEGIN ... PRIVATE KEY-----` ... `-----END ... PRIVATE KEY-----`) are caught and redacted across line boundaries.
- **Per-line truncation**: After line splitting, each line in the window is truncated to at most `200` characters (`MAX_WINDOW_LINE_CHARS = 200`) centered around `column` (or from offset 0 if `column is None`) with `"…"` markers **before** counting toward `max_chars = 4000`, preventing a single 10,000-char minified line from exhausting the budget and hiding other diagnostics.

## 4. Base Content for Repair Calls & `SEARCH/REPLACE` Semantics

- **Finding from `repair.py`, `implement/agent.py`, and `fix/agent.py`**:
  - `_repair_request()` builds `[...original_request.messages, assistant: bad_reply[:8000], user: rejection_message]`.
  - On the repair turn, `call.parse(response)` parses the reply against **`run.existing_files`** (in `ImplementAgent`) or **`run.effective_existing`** (in `FixAgent`) — i.e., the **ORIGINAL base state** before the rejected reply was applied, NOT the broken post-edit content!
  - Therefore, a `FILE:` `SEARCH` block written against the broken post-edit excerpt would fail `parse_edit_blocks` with a `SEARCH mismatch`.
- **Decision**:
  - In the syntax-repair prompt, explicitly state that the numbered error context is **read-only** for locating the bug, and the model MUST emit its fix against the **original base files** (e.g., corrected `CREATE:` block for new files, or `FILE:` `SEARCH/REPLACE` matching the original file content, or full corrected file in `json` format) — never copying line-number prefixes.
  - Keep `expected_files` unchanged so repair may also touch files outside the failing file list if a cross-file edit is needed.

## 5. Precedence & Combined Validation Issues + Separate Repair Budget

- **Precedence when a `ChangeSet` has multiple issue types**:
  1. **Secrets (`changeset_secret_issues`)**: Always rejected immediately via `invalid_response` — NEVER repaired.
  2. **Denied paths (`deniedPaths` in `validate_changeset`)**: Security/policy boundary violation — handled via the existing rejection/error flow **without** triggering syntax repair.
  3. **`syntaxIssues` + other repairable `validate_changeset` issues** (`outOfScopePaths`, `missingPaths`, `existingPaths`, `contentIssues`): If `deniedPaths` is empty and `syntaxIssues` is present, combine `syntaxIssues` (with context windows) and any other repairable issues into **ONE** repair call so the model fixes all repairable problems in a single turn.
- **Dedicated Budget**: Syntax repair ALWAYS has a dedicated budget of `1` per `ChangeSet` inside `run_code_generation()`, independent of `CodeLoopPolicy.max_fixes` AND even when `call.repair_attempts == 0` (`ImplementSettings.repair_attempts=0` or `FixSettings.repair_attempts=0`).

## 6. Telemetry Purity & Cross-Run KPI Persistence

- **Pure validators**: `check_changeset_syntax()` and `validate_changeset()` remain pure with zero side effects.
- **Accounting in `run_code_generation()`**: `checked`, `detected`, `repaired`, `failed`, and `check_duration_ms` are tracked exclusively in `run_code_generation()` using `try / finally` so `detected == repaired + failed` holds even if `call_model` raises (`ModelGatewayError`, timeout, `CancelledError`) or `call.parse` fails.
- **Cross-run persistence**: Surveyed `src/asf/orchestrator/execution.py`, `src/asf/contracts/models.py`, `src/asf/orchestrator/run_report.py`, and `src/asf/agents/_shared/map_emit.py`. `AgentResult.output` and `AgentResult.errors[].details` are persisted per run in SQLite/MariaDB (`WorkflowExecution.results`). Attaching optional `syntaxGate` metrics there (plus optional `MapEvent` gate pulse via `map_emit` with `station="gates"`) persists KPI data across runs and restarts without process-local global state.
