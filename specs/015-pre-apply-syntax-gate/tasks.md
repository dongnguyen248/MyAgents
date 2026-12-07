---

description: "Task list for Pre-Apply Syntax Gate (015-pre-apply-syntax-gate)"
---

# Tasks: Pre-Apply Syntax Gate

**Input**: Design documents from `specs/015-pre-apply-syntax-gate/`  
**Prerequisites**: [plan.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/plan.md), [spec.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/spec.md), [research.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/research.md), [data-model.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/data-model.md), [internal-syntax-gate.md](file:///e:/develops/JAVA/MyAgents/specs/015-pre-apply-syntax-gate/contracts/internal-syntax-gate.md)

**Tests**: MANDATORY (Test-First per Constitution X). Every implementation group has failing test tasks written BEFORE the corresponding implementation tasks.

**Organization**: Grouped by Foundational + User Stories (`US1`, `US2`, `US3`) and structured around 3 independently mergeable checkpoints:
1. **Checkpoint 1**: `syntax_check.py` + `line_window.py` + unit tests + gate checks
2. **Checkpoint 2**: `validate_changeset()` integration (`codegen.py`) + `_issue_line` (`repair.py`) + rollout config + tests + gate checks
3. **Checkpoint 3**: dedicated 1-call `repair.py` + `ImplementAgent`/`FixAgent` + telemetry persistence + `MapEvent` + integration tests + gate checks

## Format: `[ID] [P?] [Story?] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story label (`[US1]`, `[US2]`, `[US3]`) — used only in User Story phases

---

## Phase 1: Setup & Baseline KPI

**Purpose**: Verify baseline dependencies and capture pre-feature KPI metrics before enabling the gate.

- [X] T001 Verify `pyyaml>=6` and `types-PyYAML` are declared in `pyproject.toml` and importable in `.venv` without adding new dependencies
- [X] T030 Run a read-only script against historical runs in local storage (`data/`) to count `CODE` artifacts with syntax errors that leaked to `TestAgent` and `CODE_FIX` cycles caused by syntax errors, saving the baseline report to `specs/015-pre-apply-syntax-gate/baseline.md`

---

## Phase 2: Foundational — Shared Line-Numbered Window Helper (`line_window.py`)

**Purpose**: Pure, dependency-light line-window formatter shared by `syntax_check.py` (US2) and future P0.3 (`FixAgent`), with whole-text redaction before line splitting and per-line truncation.

> **NOTE: Write tests FIRST and verify they FAIL before implementing `line_window.py`**

- [X] T002 [P] Write unit tests for boundary clamping (line 1, EOF), `"045 | ..."` line-number prefixes, and `LineSliceOptions` defaults in `tests/unit/test_line_window.py`
- [X] T003 [P] Write unit test verifying multi-line secrets (PEM private key block spanning multiple lines) are redacted across the window before line splitting in `tests/unit/test_line_window.py`
- [X] T004 [P] Write unit test verifying a 10,000-character single-line minified JSON file is truncated to `<= 200` chars around `column` with `"…"` and still produces a valid window in `tests/unit/test_line_window.py`
- [X] T005 [P] Write independent-import test verifying P0.3 consumers can import `src/asf/agents/_shared/line_window.py` without importing `asf.agents._shared.syntax_check` (`sys.modules` assertion) in `tests/unit/test_line_window.py`
- [X] T006 Implement `LineSliceOptions`, `LineWindow`, `MAX_WINDOW_LINE_CHARS`, and `format_numbered_window()` in `src/asf/agents/_shared/line_window.py` (depends on T002–T005; functions `<= 30` lines, `<= 4` params)

---

## Phase 3: User Story 1 — Immediate Syntax Detection (`US1`) 🎯 MVP

**Goal**: Deterministically detect syntax errors on post-edit `.py`, `.json`, `.yaml`, and `.yml` contents in `< 10ms/file` with zero side effects, zero false positives on JSONC/BOM/custom-tag YAML/Helm templates, and safe YAML loading.

**Independent Test**: Pass post-edit file mappings and `ChangeSet`s with valid/malformed `.py`, `.json`, `.yaml`, `.yml`, skipped extensions, and exclusions into `check_changeset_syntax()` and `validate_changeset()`, verifying structured diagnostics and zero side effects.

### Tests for US1 — Syntax Checker & Context Window Builder (`syntax_check.py`) ⚠️

- [X] T007 [P] [US1] Write unit tests for valid/invalid `.py`, `.json`, `.yaml`/`.yml`, empty/whitespace rules (`.py`/`.yaml`/`.yml` valid; `.json` diagnostic), multi-document YAML (`---` with error in doc 2), `.py` syntax newer than runtime, missing `column`, deleted/unsupported extension skipping, and deterministic `(path, line)` sorting in `tests/unit/test_syntax_check.py`
- [X] T008 [P] [US1] Write unit tests for false-positive exclusions: `tsconfig.json`, `tsconfig.app.json`, `jsconfig.json`, `.vscode/settings.json` (comments + trailing commas), JSON with UTF-8 BOM, YAML custom tags (`!Ref`, `!include`, `!Sub`), and Helm `templates/deployment.yaml` / `charts/app/templates/service.yml` in `tests/unit/test_syntax_check.py`
- [X] T009 [P] [US1] Write YAML security unit test verifying payloads containing `!!python/object/apply:os.system` are NEVER executed and are reported as syntax/tag errors in `tests/unit/test_syntax_check.py`
- [X] T010 [P] [US1] Write lightweight SC-003 performance unit test measuring median elapsed time across multiple runs of typical `.py`/`.json`/`.yaml` files (`median < 10ms/file`) in `tests/unit/test_syntax_check.py`
- [X] T015 [P] [US2] Write unit tests for `build_context_windows()` enforcing `max_diagnostics=5`, `max_chars=4000`, read-only prefix-copy prohibition text, and explicit `"N other errors omitted"` notice in `tests/unit/test_syntax_check.py`

### Implementation for US1 — Modular Syntax Checker (`syntax_check.py`)

- [X] T044 [US1] Implement `SyntaxDiagnostic`, `SUPPORTED_SYNTAX_EXTENSIONS`, JSONC/Helm skip-list constants (`tsconfig*.json`, `jsconfig*.json`, `.vscode/`, `templates/**/*.yaml|yml`), and path-exclusion helpers in `src/asf/agents/_shared/syntax_check.py` (depends on T007, T008)
- [X] T011 [US1] Implement `.py` (`ast.parse`) and `.json` (UTF-8 BOM strip + `json.loads`) validators and `check_changeset_syntax()` orchestration in `src/asf/agents/_shared/syntax_check.py` (depends on T007, T008, T010, T044)
- [X] T045 [US1] Implement `_PermissiveSafeLoader(yaml.SafeLoader)` (custom tags without execution) and multi-document `.yaml`/`.yml` (`yaml.safe_load_all`) validator in `src/asf/agents/_shared/syntax_check.py` (depends on T007, T008, T009, T044)
- [X] T046 [US2] Implement `WindowLimits`, `ContextWindows`, and `build_context_windows()` in `src/asf/agents/_shared/syntax_check.py` reusing `format_numbered_window()` (depends on T006, T015, T044)
- [X] T034 Run Checkpoint 1 verification gates on `line_window.py`, `syntax_check.py`, `tests/unit/test_line_window.py`, and `tests/unit/test_syntax_check.py`: `ruff check`, `ruff format --check`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and targeted `pytest`

**🏁 CHECKPOINT 1 (Independently Mergeable)**: `line_window.py` + `syntax_check.py` + unit tests pass all static, security, structure, and unit-test gates.

### Tests for US1 — `validate_changeset()`, Rollout Config & Checkpoint 2 Safety ⚠️

- [X] T012 [P] [US1] Write regression unit test confirming `validate_changeset()` behavior and return value (`None` when valid, existing keys unchanged) are identical when there are no syntax errors in `tests/unit/test_codegen.py`
- [X] T013 [P] [US1] Write unit tests verifying `validate_changeset()` checks post-edit `"create"`/`"modify"` contents, emits `"syntaxIssues"` when invalid, skips `"delete"` entries and `skipped` (`resource_limit`), and remains pure (no telemetry side effects) in `tests/unit/test_codegen.py`
- [X] T037 [P] [US1] Write unit tests for `ProjectProfile` schema validation of `configuration.syntaxGate.mode` (`off | observe | enforce`, default `enforce`) and `configuration.syntaxGate.excludePaths` (list of glob strings) in `tests/unit/test_project_config.py`
- [X] T038 [P] [US1] Write unit tests verifying `syntaxGate.mode=off` disables syntax checking completely, `syntaxGate.mode=observe` logs redacted diagnostics without blocking/adding `syntaxIssues`, and `syntaxGate.excludePaths` skips matching project paths in `tests/unit/test_codegen.py`
- [X] T033 [P] [US1] Write Checkpoint 2 compatibility test verifying that with only Checkpoint 1+2 merged, a `ChangeSet` with `syntaxIssues` flows through `_issue_line` in `repair.py` and the existing error/repair path with formatted error messages and without breaking existing callers in `tests/unit/test_repair_syntax_compat.py`

> **Temporary Behavior (Between Checkpoint 2 and Checkpoint 3)**: While Checkpoint 2 is merged without Checkpoint 3, `validate_changeset()` detects `syntaxIssues` and `_issue_line` formats them cleanly, but `run_code_generation()` still treats them under the existing `call.repair_attempts` budget (so `repair_attempts=0` does not trigger a syntax repair call yet, numbered context windows are not attached yet, `ImplementAgent`/`FixAgent` do not yet pass `syntaxGate` project config at runtime, and `syntaxGate` telemetry counters are not emitted yet) until Checkpoint 3 lands.

### Implementation for US1 — `validate_changeset()`, `_issue_line` & Rollout Config

- [X] T039 [US1] Add `_validate_project_syntax_gate_config()` and `syntax_gate_of()` in `src/asf/configuration/project.py` for `syntaxGate.mode` (`off | observe | enforce`, default `enforce`) and `syntaxGate.excludePaths`, and pass `ValidationOptions.syntax_gate` into `validate_changeset_with_options()` in `src/asf/agents/_shared/codegen.py` (depends on T037, T038)
- [X] T014 [US1] Integrate `inspect_changeset_syntax()` into `validate_changeset()` in `src/asf/agents/_shared/codegen.py` to populate `"syntaxIssues"` only when `status == "syntax_error"` (depends on T011, T045, T012, T013, T039)
- [X] T032 [US1] Add `syntaxIssues` formatter to `_LIST_FORMATTERS` / `_issue_line` in `src/asf/agents/_shared/repair.py` so Checkpoint 2 renders readable redacted diagnostics on the existing repair/error path (depends on T033, T014)
- [X] T040 [P] [US1] Document `syntaxGate.mode` and `syntaxGate.excludePaths` in `docs/projects/myagent.example.yaml`
- [X] T035 Run Checkpoint 2 verification gates on `codegen.py`, `project.py`, `repair.py`, and Checkpoint 1+2 tests: `ruff check`, `ruff format --check`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and targeted `pytest`

**🏁 CHECKPOINT 2 (Independently Mergeable)**: `validate_changeset()` + rollout config + `_issue_line` formatting pass all gates safely on the existing repair/error path.

---

## Phase 4: User Story 2 — Single Bounded Repair Attempt (`US2`)

**Goal**: When `syntaxIssues` are detected (and no `secret` or `deniedPaths` violations exist), execute at most ONE dedicated repair call independent of `repair_attempts` and `max_fixes`, targeting original base files with redacted numbered read-only context windows capped at 5 diagnostics / 4,000 chars.

**Independent Test**: Run `ImplementAgent` and `FixAgent` with a mock `ModelGateway` across `blocks` and `json` edit formats, verifying single-shot repair, budget isolation, base-file matching, precedence rules, and failure handling.

### Tests for US2 — Repair Flow & Precedence ⚠️

- [ ] T016 [P] [US2] Write integration test verifying a `ChangeSet` containing a secret or `deniedPaths` NEVER triggers syntax repair and follows the existing rejection/error flow in `tests/integration/test_syntax_gate_repair.py`
- [ ] T017 [P] [US2] Write integration test verifying syntax repair still runs with dedicated budget `1` when agent `repair_attempts == 0`, and does NOT consume `CodeLoopPolicy.max_fixes` in `tests/integration/test_syntax_gate_repair.py`
- [ ] T018 [P] [US2] Write integration tests for BOTH `edit_format="blocks"` and `edit_format="json"` verifying `SEARCH` matches original base files, the repair prompt clarifies the numbered window is post-edit read-only for locating the error, and repair is allowed to modify files outside the failing file list in `tests/integration/test_syntax_gate_repair.py`
- [ ] T019 [P] [US2] Write integration test verifying `syntaxIssues` + other repairable validation issues (e.g., `outOfScopePaths`/`contentIssues`) are merged into ONE repair call, and post-repair failure on `validate_changeset()` rejects cleanly without retry in `tests/integration/test_syntax_gate_repair.py`

### Implementation for US2 — Repair Budget, Prompts & Agent Wiring

- [ ] T020 [P] [US2] Add a concise reminder in `BLOCKS_FORMAT_INSTRUCTIONS` in `src/asf/tools/edit_blocks.py` not to copy read-only line-number prefixes into `SEARCH`/`REPLACE` blocks
- [ ] T021 [US2] Update `src/asf/agents/_shared/repair.py` (`RepairableOutputError` syntax-repair metadata, dedicated 1-call syntax repair budget independent of `call.repair_attempts`, base-file repair prompt with `ContextWindows`, and no-retry failure path) (depends on T014, T046, T016–T019)
- [ ] T022 [US2] Wire `ImplementAgent._parse_reply()` in `src/asf/agents/implement/agent.py` and `FixAgent._validate_replacement()` in `src/asf/agents/fix/agent.py` to enforce `secrets` / `deniedPaths` precedence before syntax repair, pass `syntaxGate` project config, and re-run full `validate_changeset()` + `changeset_secret_issues()` after repair (depends on T020, T021)

---

## Phase 5: User Story 3 — Measurable Telemetry, `MapEvent` & Resume Compatibility (`US3`)

**Goal**: Track `checked`, `detected`, `repaired`, `failed`, and `check_duration_ms` strictly inside `run_code_generation()` using `try / finally` (`detected == repaired + failed`), persist stats per run in `WorkflowExecution.results`, emit `MapEvent` gate pulses, and preserve full backward compatibility (`resume_compat`).

**Independent Test**: Execute all syntax-gate scenarios (clean, repaired, failed-after-repair, denied/secret post-repair, gateway timeout/API error, cancelled/exception), assert `detected == repaired + failed`, verify persisted `syntaxGate` metadata in `AgentResult`, verify `MapEvent` gate pulses, and verify historical run resumption without `syntaxGate`.

### Tests for US3 — Telemetry Invariant, Persistence, `MapEvent` & Resume Compatibility ⚠️

- [X] T023 [P] [US3] Write integration tests asserting `detected == repaired + failed` across EVERY branch (clean, repair success, still invalid syntax, post-repair `validate_changeset` violation, repair call timeout/API error, exception/cancel mid-repair) in `tests/integration/test_syntax_gate_repair.py`
- [X] T024 [P] [US3] Write integration test verifying `syntaxGate` counters (`checked`, `detected`, `repaired`, `failed`, `checkDurationMs`, `filesChecked`) are persisted in `AgentResult.output` / error `details` (`WorkflowExecution.results`) across runs in `tests/integration/test_syntax_gate_repair.py`
- [X] T025 [P] [US3] Write backward-compatibility test verifying historical runs lacking `syntaxGate` in stored results/artifacts still resume cleanly under `resume_compat` in `tests/unit/test_resume_failed_compat_b1.py`
- [X] T041 [P] [US3] Write unit/integration test verifying `MapEvent` gate pulse emission (`type="gate"`, `station="gates"`, counts-only label, no secrets/code content) via `map_emit.py` on syntax-gate detection/repair/failure in `tests/unit/test_map_tap.py`

### Implementation for US3 — `try / finally` Accounting, Persistence & `MapEvent`

- [X] T026 [US3] Implement `SyntaxGateStats` and `try / finally` invariant accounting inside `run_code_generation()` in `src/asf/agents/_shared/repair.py` (depends on T021, T023)
- [X] T027 [US3] Persist optional `syntaxGate` dict in `AgentResult.output` and `AgentExecutionError.details` inside `src/asf/agents/implement/agent.py` and `src/asf/agents/fix/agent.py`, and emit `MapEvent` gate pulse via `src/asf/agents/_shared/map_emit.py` (depends on T022, T024, T025, T041, T026)
- [X] T036 Run Checkpoint 3 verification gates on all modified/new files (`repair.py`, `implement/agent.py`, `fix/agent.py`, `map_emit.py`, `edit_blocks.py`, tests): `ruff check`, `ruff format --check`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and targeted `pytest`
- [X] T047 [US3] Quyết định và ghi lại mặc định cuối cùng của `syntaxGate.mode`: giữ mặc định code là `"observe"` (tài liệu hóa tại `specs/015-pre-apply-syntax-gate/rollout.md`), bật tường minh `mode: enforce` trong `projects/myagent.yaml` và `docs/projects/myagent.example.yaml`

**🏁 CHECKPOINT 3 (Independently Mergeable)**: `repair` + `telemetry` + `MapEvent` + integration tests complete and passing all gates.

---

## Phase 6: Polish, Docs, Quickstart Validation & Full Verification

**Purpose**: Architecture documentation, quickstart dry-run, repository-wide verification per Constitution III & `AGENTS.md`, and requirement-to-test traceability audit.

- [X] T043 [P] Update `docs/architecture/phase-7-code-agents.md` (and `docs/architecture/README.md` if needed) to document Pre-Apply Syntax Gate and shared `src/asf/agents/_shared/line_window.py` reuse for P0.3
- [X] T042 Run every validation command in `specs/015-pre-apply-syntax-gate/quickstart.md` step by step and verify all documented paths and expected outcomes match reality
- [X] T028 Run full repository verification suite and confirm zero violations: `ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and full `pytest -n auto --dist loadscope -q`
- [X] T029 Verify all entries in the FR-001..FR-012 & SC-001..SC-005 Traceability Matrix below pass and have no missing coverage

---

## Traceability Matrix (`FR-001..FR-012` & `SC-001..SC-005`)

| Spec ID | Requirement / Criterion Summary | Verifying Task(s) | Test File |
|---|---|---|---|
| **FR-001** | Validate post-edit `.py`/`.json`/`.yaml`/`.yml` before `CODE` artifact | T007, T013, T018 | `tests/unit/test_syntax_check.py`, `tests/unit/test_codegen.py`, `tests/integration/test_syntax_gate_repair.py` |
| **FR-002** | Skip deleted files & other extensions (`.tsx`, `.java`, `.md`, JSONC, Helm, `excludePaths`) | T007, T008, T013, T038 | `tests/unit/test_syntax_check.py`, `tests/unit/test_codegen.py` |
| **FR-003** | Structured diagnostic (`path`, `line`, optional `column`, redacted `message`) | T007, T011, T044, T045 | `tests/unit/test_syntax_check.py` |
| **FR-004** | Deterministic in-process parsing, zero LLM, no heavy subprocesses | T007, T009, T010 | `tests/unit/test_syntax_check.py::test_syntax_check_never_invokes_subprocess` |
| **FR-005** | Dedicated 1-call budget independent of `max_fixes` & `repair_attempts=0` | T017 | `tests/integration/test_syntax_gate_repair.py` (incl. `test_implement_out_of_scope_then_legacy_repair_triggers_syntax_repair_once`) |
| **FR-006** | Max 5 diagnostics, 5+5 lines, `<= 4000` chars, 200-char line trim, `"N other errors omitted"`, read-only prefix rule | T002, T004, T015, T018 | `tests/unit/test_line_window.py`, `tests/unit/test_syntax_check.py`, `tests/integration/test_syntax_gate_repair.py` |
| **FR-007** | Post-repair re-validation; fail cleanly on remaining error or API/timeout/parse failure without retry | T019, T023 | `tests/integration/test_syntax_gate_repair.py` |
| **FR-008** | Redact all secrets (incl. multi-line PEM) in messages, windows, logs, prompts | T003, T009, T016 | `tests/unit/test_line_window.py`, `tests/unit/test_syntax_check.py`, `tests/integration/test_syntax_gate_repair.py` |
| **FR-009** | Counters `checked`, `detected`, `repaired`, `failed` with `detected = repaired + failed` + `MapEvent` | T023, T024, T041 | `tests/integration/test_syntax_gate_repair.py` (incl. `test_fix_agent_telemetry_invariant_on_runtime_error_and_cancel`), `tests/unit/test_map_tap.py` |
| **FR-010** | Preserve external API/artifact schemas, `syntaxGate.mode` toggle & `resume_compat` | T012, T025, T033, T037, T038 | `tests/unit/test_codegen.py`, `tests/unit/test_project_config.py`, `tests/unit/test_repair_syntax_compat.py`, `tests/unit/test_resume_failed_compat_b1.py` (incl. `test_resume_failed_compat_with_null_or_wrong_type_syntax_gate`) |
| **FR-011** | Repaired `ChangeSet` passes all existing `validate_changeset` + secret checks | T016, T019, T022 | `tests/integration/test_syntax_gate_repair.py` (incl. `test_repair_returning_clean_syntax_with_secret_fails_d1_without_extra_retry`) |
| **FR-012** | Multi-document YAML (`---`) supported; every document validated | T007, T009, T045 | `tests/unit/test_syntax_check.py` |
| **SC-001** | 100% malformed target files detected with path & line attribution | T007, T013 | `tests/unit/test_syntax_check.py`, `tests/unit/test_codegen.py` |
| **SC-002** | 0% valid ChangeSets trigger syntax repair or blocking error | T008, T012, T023, T038 | `tests/unit/test_syntax_check.py`, `tests/unit/test_codegen.py`, `tests/integration/test_syntax_gate_repair.py` |
| **SC-003** | Median syntax validation time `< 10ms` per typical file | T010 | `tests/unit/test_syntax_check.py` |
| **SC-004** | At most 1 syntax repair attempt per ChangeSet | T017, T019, T023 | `tests/integration/test_syntax_gate_repair.py` |
| **SC-005** | 0 unredacted secrets in diagnostics, windows, prompts, or logs | T003, T016 | `tests/unit/test_line_window.py`, `tests/integration/test_syntax_gate_repair.py` |

---

## Dependencies & Execution Order

- **Phase 1 (T001, T030)** → **Phase 2 (T002–T006)**: `baseline.md` captured first; `line_window.py` must pass before `syntax_check.py` (`T046`).
- **Phase 3 (US1, T007–T011, T044–T046, T015, T034, T012–T014, T032–T033, T037–T040, T035)**:
  - Checkpoint 1 completes at **T034**.
  - Checkpoint 2 completes at **T035** (safe standalone merge with temporary behavior documented above).
- **Phase 4 (US2, T016–T022)**: Depends on Checkpoint 2 (`T035`).
- **Phase 5 (US3, T023–T027, T041, T036)**: Integrates with `repair.py` (`T021`) and agent wiring (`T022`); Checkpoint 3 completes at **T036**.
- **Phase 6 (T043, T042, T028, T029)**: Runs after Checkpoint 3.

### Parallel Opportunities

- **Foundational tests**: `T002`, `T003`, `T004`, `T005` can be written in parallel.
- **US1 tests**: `T007`, `T008`, `T009`, `T010`, `T015` can run in parallel; `T012`, `T013`, `T037`, `T038`, `T033` can run in parallel.
- **US2 tests**: `T016`, `T017`, `T018`, `T019` can run in parallel; `T020` (`edit_blocks.py`) can run in parallel with tests.
- **US3 tests**: `T023`, `T024`, `T025`, `T041` can run in parallel.
