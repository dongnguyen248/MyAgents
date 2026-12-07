# Tasks: Fix History Compaction & Numbered Error Window

**Input**: Design documents from `specs/017-fix-history-compaction-window/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/internal-fix-compaction.md`, `quickstart.md`)  
**Rule**: Two-stage test-first per checkpoint (Stage A: write tests, STOP & wait for user to confirm FAIL on feature assertion; Stage B: implement). AI NEVER runs `pytest`, `ruff`, `mypy`, `bandit`, or `check_code_structure.py` directly; do NOT tick `[X]` until user confirms pass.

---

## Checkpoint 1 — Pure Compaction, Location Extraction & Numbered Error Windows

**Goal**: Pure deterministic `summarize_attempt`, `compact_history`, `extract_error_locations`, `build_error_windows` (reusing `line_window.format_numbered_window` and `security.redact_text`), constants in `limits.py`, and backward-compatible `FixContext` fields.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T001 [P] [US1] Write unit tests for `summarize_attempt` (1–2 line deterministic format, truncated file list `+N more`, repeated-error flag, secret redaction) and `compact_history` (oldest dropped first under `max_chars` with omission note) in `tests/unit/test_fix_history.py`
- [X] T002 [P] [US2] Write unit tests for `extract_error_locations` (`pytest` traceback, `ruff`/`mypy`/`tsc`, `syntaxGate` diagnostics) and `build_error_windows` (40–100 line numbered window via `line_window.py`, clamping on short/out-of-bounds files, unsafe path rejection, secret/PEM redaction) in `tests/unit/test_fix_history.py`
- [X] T003 List `LỆNH CẦN CHẠY` with expected Stage A FAIL per test and STOP for user run

### Stage B — Implementation

- [X] T004 Add canonical constants (`MAX_FIX_HISTORY_CHARS`, `MAX_FIX_HISTORY_SUMMARY_FILES`, `ERROR_WINDOW_BEFORE`, `ERROR_WINDOW_AFTER`, `MAX_ERROR_WINDOWS_PER_FIX`) in `src/asf/common/constants/limits.py`
- [X] T005 Add backward-compatible `attempt_history: tuple[str, ...] = ()` and `error_windows: dict[str, str] = field(default_factory=dict)` to `FixContext` in `src/asf/agents/_shared/codegen.py`
- [X] T006 Implement `FixAttemptRecord`, `summarize_attempt`, `compact_history`, `extract_error_locations`, and `build_error_windows` in `src/asf/agents/fix/history.py` (pure, zero `asf.orchestrator.*` imports, zero `datetime.now`)
- [X] T007 List `LỆNH CẦN CHẠY` for Checkpoint 1 verification (`pytest`, `ruff`, `mypy`, `bandit`, `check_code_structure.py`, `test_agent_rules.py`)

---

## Checkpoint 2 — Prompt Rendering, `BLOCKS_FORMAT_INSTRUCTIONS` & `parse_edit_blocks` Round-Trip

**Goal**: Render `attemptHistory` and `"Error context (read-only, numbered)"` separately from unnumbered `baseFiles`, update `BLOCKS_FORMAT_INSTRUCTIONS`, and verify `parse_edit_blocks` round-trip with numbered error windows.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T008 [P] [US1][US2] Write prompt composition snapshot tests (3 rounds = 1 full + 2 compacted summaries; separate `"Error context (read-only, numbered)"` vs unnumbered `baseFiles`; `BLOCKS_FORMAT_INSTRUCTIONS` forbids copying line numbers) in `tests/unit/test_fix_history.py`
- [X] T009 [P] [US2] Write simulated model `SEARCH/REPLACE` round-trip test with numbered error windows in prompt confirming `parse_edit_blocks` matches cleanly without line-number prefixes in `tests/unit/test_fix_history.py`
- [X] T010 List `LỆNH CẦN CHẠY` with expected Stage A FAIL per test and STOP for user run

### Stage B — Implementation

- [X] T011 Update `BLOCKS_FORMAT_INSTRUCTIONS` in `src/asf/tools/edit_blocks.py` to explicitly forbid copying line-number prefixes from `Error context (read-only, numbered)` into `SEARCH/REPLACE` blocks (and review/update `tests/golden/prompts/{fix,implement}.txt`)
- [X] T012 Update `src/asf/agents/fix/prompts.py` (`_payload` and `compute_fix_prompt_metrics`) to render `attemptHistory` and `errorContext` separately from `baseFiles`
- [X] T013 List `LỆNH CẦN CHẠY` for Checkpoint 2 verification (`pytest`, `test_prompt_goldens.py`, `ruff`, `mypy`, `bandit`, `check_code_structure.py`)

---

## Checkpoint 3 — Orchestrator History Propagation, `FixAgent` Wiring & Telemetry

**Goal**: Pass structured prior-attempt records from `Orchestrator._prepare_dispatch` (`engine.py` + `fix_attempt_history.py`) into `FixAgent`, attach numbered error windows and prompt-size metrics (`fix_prompt_chars`, `fix_prompt_chars_uncompacted`, `fix_history_chars`, `fix_history_compacted_rounds`), and verify multi-round `CODE_FIX` end-to-end.

### Stage A — Tests First (STOP & Wait for User Confirmation of Expected FAILs)

- [X] T014 [P] [US1][US3] Write integration test for 3-round `CODE_FIX` verifying `FixAgent` receives 1 full latest round + 2 compacted summaries, `Error context (read-only, numbered)` for `file:line`, and `fixPromptMetrics` before/after character counts in `tests/integration/test_fix_history_compaction.py`
- [X] T015 [P] [US3] Write unit test verifying round-1 `FixAgent` has empty `attempt_history` and records `fixPromptMetrics` without leaking secrets in `tests/unit/test_fix_agent.py`
- [X] T016 List `LỆNH CẦN CHẠY` with expected Stage A FAIL per test and STOP for user run

### Stage B — Implementation

- [X] T017 Implement `build_attempt_history_records(run)` and `prepare_fix_step_inputs(run, agent_id, inputs)` in `src/asf/orchestrator/fix_attempt_history.py` and attach `inputs["attemptHistory"]` for `FIX_STEP` in `src/asf/orchestrator/engine.py`
- [X] T018 Update `src/asf/agents/fix/agent.py` to accept `attemptHistory`, populate `FixContext.attempt_history` + `FixContext.error_windows`, and record `fixPromptMetrics` in `AgentResult.output`
- [X] T019 Populate Traceability Matrix below and list `LỆNH CẦN CHẠY` for Checkpoint 3 & full repository verification
- [X] T020 Update `specs/017-fix-history-compaction-window/quickstart.md` with final verified commands

---

## Traceability Matrix (`FR-001`..`FR-008` & `SC-001`..`SC-006`)

| Spec ID | Requirement / Criterion | Verifying Task(s) | Exact Test (`file::test`) *(filled at T019)* |
|---|---|---|---|
| **FR-001 / FR-002** | Deterministic `attempt_history`, truncated files, failure kind, `file:line`, repeated warning | T001, T014 | `tests/unit/test_fix_history.py::test_summarize_attempt_deterministic_with_location_and_redaction`, `tests/unit/test_fix_history.py::test_summarize_attempt_truncates_many_files_and_flags_repeated_error`, `tests/integration/test_fix_history_compaction.py::test_three_round_fix_compacts_history_and_attaches_numbered_error_window` |
| **FR-003 / SC-001** | Latest round full + older rounds compacted (AC1) | T008, T014 | `tests/unit/test_fix_history.py::test_fix_prompts_renders_compacted_history_and_separate_numbered_error_context`, `tests/integration/test_fix_history_compaction.py::test_three_round_fix_compacts_history_and_attaches_numbered_error_window` |
| **FR-004 / SC-002** | Bounded `attempt_history` dropping oldest with omission note (AC2) | T001, T008 | `tests/unit/test_fix_history.py::test_compact_history_drops_oldest_under_max_chars_with_omission_note`, `tests/unit/test_fix_agent.py::test_fix_agent_rejects_invalid_attempt_history_input` |
| **FR-005 / SC-003** | 40–100 line numbered `Error context (read-only, numbered)` for `file:line` (AC3) | T002, T008, T014 | `tests/unit/test_fix_history.py::test_extract_error_locations_from_pytest_ruff_mypy_and_syntax_gate`, `tests/unit/test_fix_history.py::test_build_error_windows_renders_40_to_100_lines_clamps_short_and_redacts`, `tests/integration/test_fix_history_compaction.py::test_three_round_fix_compacts_history_and_attaches_numbered_error_window` |
| **FR-006 / SC-004** | Separate unnumbered `baseFiles` + `BLOCKS_FORMAT_INSTRUCTIONS` + `parse_edit_blocks` round-trip (AC4) | T008, T009 | `tests/unit/test_fix_history.py::test_fix_prompts_renders_compacted_history_and_separate_numbered_error_context`, `tests/unit/test_fix_history.py::test_parse_edit_blocks_round_trip_with_numbered_error_context_in_prompt`, `tests/unit/test_prompt_goldens.py` |
| **FR-007 / SC-006** | Secret redaction across summaries, windows, and metrics | T001, T002, T015 | `tests/unit/test_fix_history.py::test_summarize_attempt_deterministic_with_location_and_redaction`, `tests/unit/test_fix_history.py::test_build_error_windows_renders_40_to_100_lines_clamps_short_and_redacts`, `tests/unit/test_fix_agent.py::test_fix_round_one_has_empty_attempt_history_and_records_prompt_metrics` |
| **FR-008 / SC-005** | Before/after prompt size metrics (`fixPromptMetrics`, AC5) | T014, T015 | `tests/integration/test_fix_history_compaction.py::test_three_round_fix_compacts_history_and_attaches_numbered_error_window`, `tests/unit/test_fix_agent.py::test_fix_round_one_has_empty_attempt_history_and_records_prompt_metrics` |
