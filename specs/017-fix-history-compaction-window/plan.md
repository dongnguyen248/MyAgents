# Implementation Plan: Fix History Compaction & Numbered Error Window

**Branch**: `017-fix-history-compaction-window` | **Date**: 2026-12-07 | **Spec**: [spec.md](spec.md)  
**Input**: Feature specification from `specs/017-fix-history-compaction-window/spec.md`

---

## Summary

Compact prior `CODE_FIX` attempts into deterministic, bounded 1–2 line summaries (`FixContext.attempt_history`) while keeping only the latest attempt in full detail, and attach a bounded 40–100 line numbered read-only error window (`Error context (read-only, numbered)`) for `file:line` errors from syntax checks, `staticChecks`, and `pytest` tracebacks—strictly separated from unnumbered `File content for SEARCH/REPLACE` (`baseFiles`) and guarded by explicit instructions in `BLOCKS_FORMAT_INSTRUCTIONS`.

---

## Technical Context

**Language/Version**: Python 3.12+ (matches `pyproject.toml`)  
**Primary Dependencies**: Standard library (`re`, `dataclasses`, `json`) + existing `asf.agents._shared.line_window`, `asf.agents._shared.security`, `asf.agents._shared.paths`, `asf.tools.edit_blocks` (**0 new dependencies**)  
**Testing**: `pytest` (two-stage test-first: Stage A failing feature tests → Stage B implementation)  
**Constraints**: Functions `<= 30` lines and `<= 4` parameters, files `<= 500` lines, zero new `.code-structure-baseline.json` violations, `mypy --strict`, `src/asf/agents/` purity (`test_agent_rules.py` forbids `asf.orchestrator.*` imports and `datetime.now`).

---

## Constitution Check

| Principle | Compliance |
|---|---|
| **I. Code Structure** | Pure compaction/location extraction in `src/asf/agents/fix/history.py`; all functions `<= 30` lines, `<= 4` params. |
| **II. Security First** | All summaries and error windows pass through `redact_text` (and PEM block redaction in `line_window`); `file:line` paths validated via `validate_relative_path` before slicing. |
| **V. Shared Constants** | Bounds (`MAX_FIX_HISTORY_CHARS`, `ERROR_WINDOW_BEFORE`, `ERROR_WINDOW_AFTER`, `MAX_FIX_SUMMARY_FILES`) placed in `src/asf/common/constants/limits.py`. |
| **VI. Deterministic-First** | 100% deterministic code compaction without LLM calls. |
| **IX. Dependency Minimalism** | Zero new dependencies; reuses `line_window.format_numbered_window` and `security.redact_text`. |
| **XI. Backward Compatibility** | `FixContext.attempt_history` and `FixContext.error_windows` default to `()` and `{}`; single-round (`attempt == 1`) fixes with no `file:line` remain unchanged. |

---

## Architecture & Module Plan

1. **Constants (`src/asf/common/constants/limits.py`)**:
   - `MAX_FIX_HISTORY_CHARS: Final[int] = 2000`
   - `MAX_FIX_HISTORY_SUMMARY_FILES: Final[int] = 4`
   - `ERROR_WINDOW_BEFORE: Final[int] = 25`, `ERROR_WINDOW_AFTER: Final[int] = 25` (51-line window centered on `file:line`, within 40–100 lines)
   - `MAX_ERROR_WINDOWS_PER_FIX: Final[int] = 5`
2. **Pure Compaction & Location Extraction (`src/asf/agents/fix/history.py`, new)**:
   - `FixAttemptRecord` (frozen dataclass): `attempt`, `modified_files`, `failure_kind`, `primary_error`, `error_location`, `error_signature`, `repeated`.
   - `summarize_attempt(attempt: FixAttemptRecord) -> str`: deterministic 1–2 line summary with truncated file list (`+N more`), failure kind, primary error (`file:line` if available), `[REPEATED ERROR — previous approach ineffective]` when `repeated=True`, and `redact_text`.
   - `compact_history(attempts: Sequence[FixAttemptRecord | str], max_chars: int = MAX_FIX_HISTORY_CHARS) -> tuple[str, ...]`: drops oldest entries first when exceeding `max_chars`, prepending `... (N earlier attempt(s) omitted)` while guaranteeing total rendered chars `<= max_chars`.
   - `extract_error_locations(artifacts: Sequence[Artifact], previous_error: str | None) -> tuple[tuple[str, int], ...]`: extracts deduplicated `(path, line)` pairs from `CODE_REVIEW` findings (`staticChecks` / `ReviewAgent`), `TEST_REPORT` (`pytest` `File "...", line N` and `path:line:` tracebacks), `syntaxGate` diagnostics, and `previous_error` (`ruff`/`mypy`/`pytest`).
   - `build_error_windows(locations: Sequence[tuple[str, int]], files: Mapping[str, str]) -> dict[str, str]`: validates paths with `validate_relative_path`, reuses `line_window.format_numbered_window(path, content, line, LineSliceOptions(before=ERROR_WINDOW_BEFORE, after=ERROR_WINDOW_AFTER))` (no duplication), returns `{f"{path}:{line}": window.rendered}`.
3. **`FixContext` (`src/asf/agents/_shared/codegen.py`)**:
   - Add `attempt_history: tuple[str, ...] = ()` and `error_windows: dict[str, str] = field(default_factory=dict)`.
4. **Prompt Rendering & Edit Instructions (`src/asf/agents/fix/prompts.py`, `src/asf/tools/edit_blocks.py`)**:
   - Update `BLOCKS_FORMAT_INSTRUCTIONS` in `src/asf/tools/edit_blocks.py` with explicit rule: never copy line-number prefixes from `Error context (read-only, numbered)` into `SEARCH/REPLACE` blocks.
   - Update `src/asf/agents/fix/prompts.py::_payload` to emit `"attemptHistory"` (when non-empty) and `"errorContext": {"label": "Error context (read-only, numbered)", "windows": context.error_windows}` (when non-empty), keeping `"baseFiles"` (`File content for SEARCH/REPLACE`) completely unnumbered.
   - Add `compute_fix_prompt_metrics(...)` returning `fix_prompt_chars`, `fix_prompt_chars_uncompacted`, `fix_history_chars`, `fix_history_compacted_rounds`.
5. **Orchestrator History & FixAgent Wiring (`src/asf/orchestrator/engine.py`, `src/asf/orchestrator/fix_diagnostics.py`, `src/asf/agents/fix/agent.py`)**:
   - In `src/asf/orchestrator/fix_diagnostics.py`, add `build_attempt_history_records(run)` reusing `failure_signature` / `static_violation_signature` / `changeset_fingerprint` to emit structured prior-attempt dicts (excluding the latest full round) into `request.input["attemptHistory"]` during `Orchestrator._prepare_dispatch` (`engine.py`).
   - In `src/asf/agents/fix/agent.py`, accept optional `attemptHistory` in `extra_input`, build `FixContext.attempt_history` + `FixContext.error_windows`, and record `fixPromptMetrics` in `AgentResult.output` and structured logs (counts-only).
