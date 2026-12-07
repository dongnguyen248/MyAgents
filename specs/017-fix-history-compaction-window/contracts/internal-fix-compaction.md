# Internal Contracts: Fix History Compaction & Numbered Error Window (`017`)

## 1. `FixAgent` Prompt Payload (`src/asf/agents/fix/prompts.py`)
- `"baseFiles"`: `dict[str, str]` — Unnumbered raw file contents for `File content for SEARCH/REPLACE` (never contains line-number prefixes).
- `"attemptHistory"` *(omitted when empty)*: `list[str]` — Deterministic 1–2 line summaries of older attempts, bounded by `MAX_FIX_HISTORY_CHARS`, oldest dropped first with `"... (N earlier attempt(s) omitted)"`.
- `"errorContext"` *(omitted when empty)*:
  ```json
  {
    "label": "Error context (read-only, numbered)",
    "windows": {
      "src/a.py:42": "017 | ...\n042 | assert x == 1\n..."
    }
  }
  ```

## 2. `BLOCKS_FORMAT_INSTRUCTIONS` (`src/asf/tools/edit_blocks.py`)
- Must explicitly state that line-number prefixes shown in `Error context (read-only, numbered)` (e.g. `042 | `) must NEVER be copied into `SEARCH` or `REPLACE` blocks; only raw code from `baseFiles` / the target file is copied.

## 3. Telemetry (`AgentResult.output["fixPromptMetrics"]`)
- Counts-only keys: `fix_prompt_chars`, `fix_prompt_chars_uncompacted`, `fix_history_chars`, `fix_history_compacted_rounds`. Zero raw code or secrets.
