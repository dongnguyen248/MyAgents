# Feature Specification: Stable Mechanical Finding IDs (`019-stable-mechanical-finding-ids`)

**Branch**: `fix/stable-mechanical-finding-ids`  
**Tier**: M (changes persisted `ARTIFACT_REVIEW` finding ID format and operator-visible escalation behavior)

## Problem Statement

Mechanical findings produced before AI review currently receive positional sequential IDs on every round: `M-001`, `M-002`, ... in `src/asf/agents/artifact_review/checks.py` and `MECH-PATH-1`, `MECH-PATH-2`, ... in `src/asf/agents/artifact_review/path_checks.py`. Stagnation detection compares open blocking findings across rounds strictly by `finding.id`.

When a producer resolves Round 1's blocking mechanical finding (`M-001` or `MECH-PATH-1`) and Round 2 triggers a different mechanical finding, Round 2's first finding receives the same positional ID (`M-001` or `MECH-PATH-1`). Stagnation detection then sees the Round 1 blocking ID still present (`previous_ids <= current_ids`) and falsely escalates the run as `NO_PROGRESS` (observed in run `7a03d041`).

## Scope

Stable IDs apply to both:
- `src/asf/agents/artifact_review/checks.py` (replacing `M-NNN`)
- `src/asf/agents/artifact_review/path_checks.py` (replacing `MECH-PATH-n`)

All mechanical findings from both modules use the `M-` prefix.

## Expected Behavior

1. Every mechanical finding emitted by `checks.py` and `path_checks.py` has a deterministic, stable `M-`-prefixed identifier:
   `M-<kind>-<first 8 hex of sha256(subject)>`
   - Derived using cryptographic SHA-256 (`hashlib.sha256` over UTF-8); Python `hash()` MUST NOT be used because it differs between processes.
   - A new ID MUST never match `^M-\d{3}$`.
   - Subject values MUST NOT include counts, limits, `known_roots`, or free-form prose.
   - **Subject encoding**: Subject parts are ALWAYS encoded as a JSON array of strings, even for a single part:
     `json.dumps(parts, ensure_ascii=False, separators=(",", ":"))`, encoded as UTF-8, then hashed with SHA-256.
   - **Check slug & subject table** (slugs are part of the persisted ID; `section missing` and `section empty` share one slug `section`):

   | Check | `<kind>` slug | Subject `parts` (`list[str]`) |
   |---|---|---|
   | Empty artifact | `empty` | `["artifact"]` |
   | Oversize artifact | `oversize` | `["artifact"]` |
   | Unclosed code fence | `unclosed-fence` | `["artifact"]` |
   | Cut table | `cut-table` | `["artifact"]` |
   | Section missing or section empty | `section` | `[section_name]` |
   | No `REQ-<n>` id defined | `no-req-ids` | `["Functional requirements"]` |
   | Duplicate `REQ-<n>` | `dup-req` | `[req_id]` |
   | `REQ-<n>` without acceptance criterion | `req-no-ac` | `[req_id]` |
   | `REQ-<n>` not in PLAN | `req-not-in-plan` | `[req_id]` |
   | Unknown `REQ-<n>` in PLAN | `unknown-plan-req` | `[req_id]` |
   | Invalid task breakdown | `invalid-breakdown` | `["artifact"]` |
   | No tasks | `no-tasks` | `["artifact"]` |
   | Too many tasks | `too-many-tasks` | `["artifact"]` |
   | Task missing field | `task-missing-field` | `[task, field]` |
   | Task without acceptance criteria | `task-no-ac` | `[task]` |
   | Duplicate task id | `dup-task` | `[task]` |
   | Self-dependency | `self-dep` | `[task]` |
   | Unknown dependency | `unknown-dep` | `[task, dependency]` |
   | Dependency cycle | `dep-cycle` | `sorted(set(cycle_members))` |
   | `REQ-<n>` not covered by tasks | `uncovered-req` | `[req_id]` |
   | No test mentioned in task | `task-no-test` | `[task]` |
   | Unsafe path | `unsafe-path` | `[task, path]` |
   | Path outside source roots (`path_checks.py`) | `outside-source-root` | `[task, path]` |

   - **Known limitation**: Tasks without an `id` keep `tasks[index]` as their `task` identifier; if an id-less task shifts position across rounds, its ID will change.
3. **Duplicate keys in one round**: When multiple findings in the same round share the same `(kind, subject)` base ID, the first keeps the base ID (`M-<kind>-<hex8>`) and later ones receive `-2`, `-3`, ... in emission order.
4. When Round 1's mechanical finding is resolved and Round 2 reports distinct mechanical findings (with a different `artifact_hash`), the IDs differ across rounds and stagnation detection does not report `NO_PROGRESS`.
5. When the exact same mechanical problem remains unresolved across rounds, it receives the identical identifier and stagnation detection still reports `NO_PROGRESS`.
6. Comparing a previously persisted positional ID (`M-001` or `MECH-PATH-1`) against a new stable ID never errors and biases toward progress rather than false stagnation.
7. Regression detection (`detect_regression`) and `RESOLVED` finding status semantics remain unchanged.

## Acceptance Criteria

- **AC-1**: A Round 1 / Round 2 pair with different `artifact_hash` values matching run `7a03d041` (Round 1 missing `REQ-<n>`; Round 2 duplicate `REQ-<n>` + missing `Acceptance criteria` references using minimal synthetic data) evaluates `detect_stagnation(round1, round2) is False`.
- **AC-2**: Leaving the same mechanical finding unresolved across two rounds still evaluates `detect_stagnation(round1, round2) is True`.
- **AC-3**: The same check kind and target subject yield the identical `M-`-prefixed ID regardless of list position (including reordered tasks in a dependency cycle), while distinct check kinds or subjects (even on the same `location`, such as two unknown dependencies on one task) yield distinct IDs; duplicate keys in the same round are disambiguated deterministically (`<base>`, `<base>-2`, `<base>-3`, ... in emission order).
- **AC-4**: Comparing a persisted legacy positional finding (`M-001` or `MECH-PATH-1`, `source="mechanical"`) in `previous` against new stable mechanical IDs in `current` (with different `artifact_hash` values) succeeds without error and returns `detect_stagnation(...) is False`. Note: a legacy ID gets one round counted as progress even if the underlying problem is unchanged; this is accepted and bounded by max revisions.
- **AC-5**: `detect_regression`, `RESOLVED` status handling, and the `MAX_MECHANICAL_FINDINGS` cap (20) in `src/asf/agents/artifact_review/checks.py` behave unchanged.
- **AC-6**: A `path outside source roots` (formerly `MECH-PATH`) problem resolved in Round 2 while a different `path outside source roots` problem appears (with different `artifact_hash` values) does not count as stagnation (`detect_stagnation(round1, round2) is False`).

## Out of Scope

- Modifying `SpecAgent` prompts or templates.
- Modifying `rules_section` or filtering project rules for `spec` review.
- Changing `MAX_FINDINGS` / `MAX_MECHANICAL_FINDINGS` (20) caps, stagnation thresholds, or the LLM reviewer path.
- Migrating historical `ARTIFACT_REVIEW` records already stored in the database.
- **Follow-up (separate issue)**: `path_checks` findings (`check_task_target_roots`) are appended after the `MAX_MECHANICAL_FINDINGS` cap in `checks.py`, so `ArtifactReviewContent` raises `ValidationError` when a `BLOCKER` exists and the combined total exceeds 20.
