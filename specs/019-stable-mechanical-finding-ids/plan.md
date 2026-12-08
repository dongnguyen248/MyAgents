# Implementation Plan: Stable Mechanical Finding IDs (`019-stable-mechanical-finding-ids`)

**Branch**: `fix/stable-mechanical-finding-ids`  
**Tier**: M (changes persisted `ARTIFACT_REVIEW` finding ID format across `checks.py` and `path_checks.py`)

## Codebase Survey

- `src/asf/agents/artifact_review/checks.py` (484 non-blank lines, near the 500-line file limit):
  - `_Collector.add` (L77–90) currently assigns `id=f"M-{len(self.findings) + 1:03d}"` and enforces `MAX_MECHANICAL_FINDINGS = 20`.
  - `_Issue` (L64–70) holds `(severity, category, location, problem, required_change)`.
  - `_check_task_paths` (L535–552) currently falls back to `"tasks"` when `id` is missing/blank instead of `f"tasks[{index}]"`.
- `src/asf/agents/artifact_review/path_checks.py`:
  - `_root_finding` (L41–58) currently assigns `id=f"MECH-PATH-{idx}"`.
  - `check_task_target_roots` (L68–85) currently falls back to `"tasks"` when `id` is missing/blank instead of `f"tasks[{index}]"`.
- `src/asf/agents/artifact_review/agent.py`:
  - `_apply_task_root_checks` (L260–271) combines `[*mechanical, *check_task_target_roots(target.artifact, roots)]` for `stage == "task"`. **No change to `agent.py` is needed.**
- `src/asf/agents/artifact_review/verdict.py`:
  - `_open_blocking_ids` (L140–141), `detect_stagnation` (L144–163), and `detect_regression` (L133–137) compare `finding.id` sets. **Do not touch `verdict.py`.**
- `src/asf/agents/artifact_review/prompts.py` & `contracts/`:
  - `Finding.id` (`prompts.py:52`) only requires `str = Field(min_length=1)` and non-blank (`reject_blank_strings`), with no regex or max-length restriction; **no schema change in `contracts/` is needed**.

## Design Details

1. **Module split (staying under the 500-line file limit)**:
   - `checks.py` is currently 484 non-blank lines and will exceed 500 lines with stable ID metadata. Split `src/asf/agents/artifact_review/` cleanly with no import cycles (`task_checks.py` must not import `checks.py`):
     - `finding_ids.py`: `stable_mechanical_id` and `assign_unique_id` (used by `collector.py` and `path_checks.py`).
     - `collector.py`: `Issue`, `Collector`, `MAX_MECHANICAL_FINDINGS`, `markdown_text`, `requirement_ids` (imports `finding_ids.py`).
     - `task_checks.py`: all TASK-stage checks and their constants (imports `collector.py`; never imports `checks.py`).
     - `checks.py`: `run_mechanical_checks` entry point plus common/spec/plan checks; re-exports its current public names so existing imports remain valid.
   - The split is a pure move; do not update `.code-structure-baseline.json`.
2. **ONE shared ID builder (`finding_ids.py`)**:
   - `stable_mechanical_id(kind: str, parts: Sequence[str]) -> str` encodes `parts` with `json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))` as UTF-8, takes `hashlib.sha256(payload).hexdigest()[:8]`, and returns `f"M-{kind}-{digest}"`.
   - Never use Python `hash()`.
   - `assign_unique_id(base_id: str, counts: dict[str, int]) -> str` increments `counts[base_id]`; returns `base_id` when count is `1`, and `f"{base_id}-{count}"` when count is `>= 2`.
   - Every check in `checks.py`, `task_checks.py`, and `path_checks.py` passes its fixed `<kind>` slug and `parts` list per the table in `spec.md`.
   - `_check_task_paths` (in `task_checks.py`) and `check_task_target_roots` (in `path_checks.py`) use `f"tasks[{index}]"` when a task has no usable `id`, matching `_check_one_item`.
3. **Module-local duplicate suffix assignment (`-2`, `-3`, ...)**:
   - The `"outside-source-root"` slug is used exclusively by `path_checks.py`, so IDs from `checks.py`/`task_checks.py` and `path_checks.py` cannot collide.
   - `Collector` keeps its own `counts: dict[str, int]` for `checks.py` and `task_checks.py`.
   - `check_task_target_roots` keeps a local `counts: dict[str, int]` and calls `stable_mechanical_id` + `assign_unique_id` directly. It must NOT go through `Collector` (which would apply `MAX_MECHANICAL_FINDINGS` to `path_checks.py`), takes no new parameters, and requires no changes to `agent.py`.
4. **Unchanged components (explicitly out of scope)**:
   - Do NOT modify `verdict.py`.
   - Do NOT modify `MAX_MECHANICAL_FINDINGS` (20) in `collector.py` or `MAX_FINDINGS` (20) in `prompts.py`.
   - Do NOT address the post-cap `path_checks` `ValidationError` behavior (tracked as a separate follow-up in `spec.md`).
5. **Code structure & quality gates**:
   - Follow `AGENTS.md`: functions <= 30 lines (target <= 20), max 4 parameters, max nesting depth 3, no redundant comments, `ruff check`, `ruff format --check`, `mypy src`, `bandit -c .bandit -r src -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, and `pytest`.

## AC-to-Test Mapping

| Acceptance Criterion | Test File | Named Test |
|---|---|---|
| **AC-1** | `tests/unit/test_artifact_review_verdict.py` | `test_resolved_mechanical_blocker_with_new_blocker_not_stagnation` |
| **AC-2** | `tests/unit/test_artifact_review_verdict.py` | `test_unresolved_identical_mechanical_blocker_triggers_stagnation` |
| **AC-3** (stability, distinctness, cycle reorder, two unknown deps, duplicate suffixes) | `tests/unit/test_artifact_review_checks.py` | `test_stable_ids_independent_of_position`, `test_distinct_subjects_produce_distinct_ids`, `test_reordered_cycle_members_produce_same_id`, `test_two_unknown_deps_on_one_task_produce_distinct_ids`, `test_duplicate_keys_suffixed_in_emission_order` (including a `path_checks` case with the same path listed twice in one task) |
| **AC-3** (literal ID guard against slug/encoding drift) | `tests/unit/test_artifact_review_checks.py` | `test_literal_stable_mechanical_id` |
| **AC-4** | `tests/unit/test_artifact_review_verdict.py` | `test_legacy_positional_mechanical_id_not_stagnation` |
| **AC-5** | `tests/unit/test_artifact_review_verdict.py`, `tests/unit/test_artifact_review_checks.py` | `test_resolved_mechanical_regression_unchanged`, `test_max_mechanical_findings_cap_preserved` |
| **AC-6** | `tests/unit/test_artifact_review_verdict.py` | `test_resolved_path_check_with_new_path_check_not_stagnation` |

## Planned File Changes

### Production files
- `src/asf/agents/artifact_review/finding_ids.py` — new module exporting `stable_mechanical_id` and `assign_unique_id`.
- `src/asf/agents/artifact_review/collector.py` — new module containing `Issue`, `Collector` (with its own `counts` dict), `MAX_MECHANICAL_FINDINGS`, `markdown_text`, and `requirement_ids`.
- `src/asf/agents/artifact_review/task_checks.py` — new module containing all TASK-stage checks and their constants, passing `kind` + `subject_parts` to `Issue` and using `f"tasks[{index}]"` in `_check_task_paths` (must not import `checks.py`).
- `src/asf/agents/artifact_review/checks.py` — keep `run_mechanical_checks` and common/spec/plan checks, assign `kind` + `subject_parts` at each `Issue(...)` call site, and re-export current public names.
- `src/asf/agents/artifact_review/path_checks.py` — replace `MECH-PATH-{idx}` with `stable_mechanical_id("outside-source-root", [task_id, path])`, use `assign_unique_id` with a local `counts` dict (not `Collector`), and use `f"tasks[{index}]"` fallback.

### Test files
- `tests/unit/test_artifact_review_checks.py` — add the AC-3 and AC-5 unit tests, including `test_literal_stable_mechanical_id` and `test_duplicate_keys_suffixed_in_emission_order` (covering both `checks.py` and `path_checks.py` with the same path listed twice in one task).
- `tests/unit/test_artifact_review_verdict.py` — add the AC-1, AC-2, AC-4, AC-5, and AC-6 verdict tests (with distinct `artifact_hash` values across rounds).
- `tests/unit/test_ai_review_stage.py` — update L425 (`test_mechanical_blocker_short_circuits_the_model`) from `M-001` to the literal stable ID for missing `## Open questions`.
