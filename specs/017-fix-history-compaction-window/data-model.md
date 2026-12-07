# Data Model: Fix History Compaction & Numbered Error Window (`017`)

## 1. `FixAttemptRecord` (`src/asf/agents/fix/history.py`, frozen dataclass)
- `attempt: int` — 1-based fix attempt index.
- `modified_files: tuple[str, ...]` — Relative POSIX paths touched in that attempt.
- `failure_kind: str` — Failure category (e.g. `"test_failure"`, `"static_gate"`, `"review"`, `"syntax_gate"`, `"validation"`).
- `primary_error: str` — Single-line redacted summary of the primary error.
- `error_location: tuple[str, int] | None = None` — `(path, line)` if available.
- `error_signature: str = ""` — Deterministic signature used to detect consecutive repetitions.
- `repeated: bool = False` — `True` when `error_signature` matches the immediately preceding attempt.

## 2. `FixContext` Additions (`src/asf/agents/_shared/codegen.py`)
- `attempt_history: tuple[str, ...] = ()` — Compacted 1–2 line summaries of older fix rounds (latest round stays in full fields).
- `error_windows: dict[str, str] = field(default_factory=dict)` — Mapping `"{path}:{line}" -> numbered_excerpt` (`Error context (read-only, numbered)`).

## 3. `FixPromptMetrics` (`AgentResult.output["fixPromptMetrics"]`)
- `fix_prompt_chars: int` — Serialized user prompt character count after compaction.
- `fix_prompt_chars_uncompacted: int` — Estimated uncompacted character count before compaction.
- `fix_history_chars: int` — Rendered character count of `attemptHistory`.
- `fix_history_compacted_rounds: int` — Number of older fix rounds represented in `attempt_history`.
