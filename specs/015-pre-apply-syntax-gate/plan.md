# Implementation Plan: Pre-Apply Syntax Gate

**Branch**: `015-pre-apply-syntax-gate` | **Date**: 2026-12-07 | **Spec**: [spec.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/spec.md)

**Input**: Feature specification from `/specs/015-pre-apply-syntax-gate/spec.md`

## Summary

Add a deterministic, zero-LLM, sub-10ms **Pre-Apply Syntax Gate** inside `validate_changeset()` (`src/asf/agents/_shared/codegen.py`) using a pure-Python module `src/asf/agents/_shared/syntax_check.py` (`.py` via `ast.parse`, `.json` via `json.loads` with BOM strip & JSONC exclusions, `.yaml`/`.yml` via custom `_PermissiveSafeLoader` + `yaml.safe_load_all` & Helm template exclusions) and a shared line-numbered window formatter `src/asf/agents/_shared/line_window.py` (whole-text redaction before line splitting + 200-char per-line truncation around `column`, reusable by P0.3). When `syntaxIssues` are detected (and no `deniedPaths`/secret violations exist), `run_code_generation()` (`src/asf/agents/_shared/repair.py`) executes **at most 1 repair call** on a dedicated budget independent of `CodeLoopPolicy.max_fixes` and `call.repair_attempts` (even when `repair_attempts == 0`), instructing the model to fix against the **original base files** using read-only numbered windows (capped by `WindowLimits`: 5 diagnostics, 4,000 chars, `"N other errors omitted"`). `try / finally` accounting in `run_code_generation()` guarantees `detected == repaired + failed`, and `SyntaxGateStats` is persisted per run in `WorkflowExecution.results` via optional `AgentResult.output["syntaxGate"]` / error details (plus optional `MapEvent` gate pulse).

## Technical Context

**Language/Version**: Python 3.12 (`requires-python = ">=3.12"` in `pyproject.toml`)  
**Primary Dependencies**: Python stdlib (`ast`, `json`, `fnmatch`, `time`, `dataclasses`) + `pyyaml>=6` (already declared in `pyproject.toml` `[project].dependencies` and `types-PyYAML` in `dev`; **no new dependencies**)  
**Storage**: Persisted per run in existing SQLite/MariaDB `WorkflowExecution.results` via optional `AgentResult.output["syntaxGate"]` and `PlatformError.details["syntaxGate"]` (plus optional `MapEvent` gate pulse via `map_emit.py`) — **no in-process-only counter** and **no DB schema migration**  
**Testing**: `pytest` (unit + integration with mock `ModelGateway` for `blocks` & `json`, exception/timeout branches, plus median multi-run timing check for SC-003)  
**Target Platform**: Cross-platform (Windows + Linux CI)  
**Project Type**: Backend agent platform (`src/asf/`)  
**Performance Goals**: `< 10ms` median per typical source/config file (`ast.parse` / `json.loads` / `yaml.safe_load_all`, zero subprocesses)  
**Constraints**: Functions `<= 30` code lines (`check_code_structure.py`), `<= 4` parameters (`PLR0913`, using `WindowLimits` / `LineSliceOptions`), strict `ruff` + `mypy src`, whole-content `security.redact_text` before line splitting, zero API/artifact schema breaks  
**Scale/Scope**: Applies to every `ImplementAgent` and `FixAgent` `ChangeSet` containing `.py`, `.json`, `.yaml`, or `.yml` files

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Compliance | Notes |
|---|---|---|
| **I. Code Structure & Readability** | PASS | `WindowLimits` and `LineSliceOptions` dataclasses keep all functions `<= 4` params (`PLR0913`) and `<= 30` lines (`check_code_structure.py`). |
| **II. Security First** | PASS | Whole-content `security.redact_text` runs BEFORE line splitting (catches multi-line PEM keys); `_PermissiveSafeLoader` inherits `yaml.SafeLoader` without executing tags; `deniedPaths`/secrets fail before repair. |
| **III. Verification Gates** | PASS | Plan includes `ruff`, `mypy src`, `bandit`, `check_code_structure.py`, unit/integration `pytest` (`blocks` + `json`, exception branches, median perf check). |
| **IV. Git & PR Discipline** | N/A | Governs commit/PR execution phase (`Conventional Commits`, explicit `git add`, 6-section PR template); no git mutations occur during planning. |
| **V. No Hardcoding & Shared Constants** | PASS | `SUPPORTED_SYNTAX_EXTENSIONS`, `JSONC_SKIP_FILENAMES`, `JSONC_SKIP_DIR`, `HELM_TEMPLATE_DIR`, `MAX_WINDOW_LINE_CHARS`, `WindowLimits` defaults are named constants. |
| **VI. Deterministic-First ($0 > $0.01)** | PASS | 100% deterministic in-process parsing before `ReviewAgent` / `TestAgent`. |
| **VII. Single-Shot Contracted Agents** | PASS | Preserves single-shot `ImplementAgent`/`FixAgent` with bounded 1-attempt syntax repair targeting original base files. |
| **VIII. Offline & Human-Gated (D2)** | PASS | No runtime self-modification of prompts/config. |
| **IX. Dependency Minimalism** | PASS | Zero new dependencies (`ast`, `json` stdlib; `pyyaml>=6` already in `pyproject.toml`). |
| **X. Test-First & Measurable Telemetry** | PASS | `run_code_generation()` tracks `checked`, `detected`, `repaired`, `failed`, `check_duration_ms` via `try / finally`, persisted in `WorkflowExecution.results` (`AgentResult.output` / error details). |
| **XI. Backward Compatibility** | PASS | `validate_changeset()` only adds `"syntaxIssues"` when non-empty; `AgentResult.output["syntaxGate"]` is additive/optional; `resume_compat` unchanged. |

*Post-Design Re-Check (after Phase 1)*: All 10 applicable principles **PASS** (Principle IV **N/A** for planning); zero violations or exceptions required.

## Project Structure

### Documentation (this feature)

```text
specs/015-pre-apply-syntax-gate/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── internal-syntax-gate.md
└── checklists/
    └── requirements.md
```

### Source Code (repository root)

```text
src/asf/agents/_shared/
├── line_window.py          # NEW: LineSliceOptions, LineWindow, format_numbered_window (whole-text redact + 200-char line trim)
├── syntax_check.py         # NEW: SyntaxDiagnostic, WindowLimits, ContextWindows, check_changeset_syntax, build_context_windows
├── codegen.py              # MODIFY: pure validate_changeset() adds syntaxIssues when non-empty
└── repair.py               # MODIFY: SyntaxGateStats, try/finally invariant, separate 1-call budget, merged repairable issues, base-file prompt

src/asf/tools/
├── edit_blocks.py          # MODIFY (if needed): clarify read-only numbered-line rule in BLOCKS_FORMAT_INSTRUCTIONS
└── yaml_syntax.py          # NEW: _PermissiveSafeLoader, MAX_YAML_CONSTRUCT_NODES=1_000_000, MAX_YAML_ALIAS_DEPTH=8, 3-state check_yaml_syntax (outside agents/ per test_agent_rules.py purity guard)

src/asf/agents/implement/
└── agent.py                # MODIFY: attach optional syntaxGate stats to output/error details + optional MapEvent pulse

src/asf/agents/fix/
└── agent.py                # MODIFY: attach optional syntaxGate stats to output/error details + optional MapEvent pulse

tests/unit/
├── test_line_window.py     # NEW: clamping, line prefixes, multi-line PEM redaction, 10k-char minified line trim
└── test_syntax_check.py    # NEW: .py/.json(BOM,JSONC)/.yaml(multi-doc,!Ref,Helm), empty files, Python version, missing col, sorting, median <10ms

tests/integration/
└── test_syntax_gate_repair.py  # NEW: mock-LLM (blocks & json), repair_attempts=0, budget isolation, deniedPath/secret precedence, exception/timeout try/finally invariant, cross-run persistence
```

**Structure Decision**: Extend `src/asf/agents/_shared/` with two focused pure modules (`line_window.py` and `syntax_check.py`), keeping side-effectful telemetry accounting inside `repair.py` and persisting `syntaxGate` stats in `WorkflowExecution.results` via `ImplementAgent`/`FixAgent`.

## Complexity Tracking

No Constitution violations; table omitted.

## Key Risks & Mitigations

1. **Where post-edit content is available**: Confirmed `ChangeSet.changes` already holds full post-edit `content` for `"create"`/`"modify"` before `validate_changeset()` in both `ImplementAgent` and `FixAgent`.
2. **`SEARCH/REPLACE` base mismatch on repair**: Confirmed `call.parse` matches `SEARCH` against `run.existing_files` (original base), NOT the broken reply. Prompt explicitly instructs model to target original base files (verified by both `blocks` and `json` integration tests).
3. **False positives on JSONC & Helm/custom YAML tags**: Mitigated via BOM stripping, `tsconfig*.json`/`jsconfig*.json`/`.vscode/` skip list, Helm `templates/**/*.yaml|yml` skip, and `_PermissiveSafeLoader`.
4. **Minified lines & multi-line secrets**: Mitigated via whole-text `security.redact_text` BEFORE line splitting and 200-char per-line truncation BEFORE 4,000-char budgeting.
5. **Non-Python `.py` templates & YAML missing `column`**: `.py.j2` skipped; `SyntaxDiagnostic.column` is `int | None` with `line` defaulting to `1` if `problem_mark` is absent.
