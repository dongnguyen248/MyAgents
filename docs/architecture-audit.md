# Architecture & Baseline Test Audit (`master` `096e715`)

- **Commit**: `096e715` (`master`)
- **Python**: `3.12` (`E:\develops\JAVA\.venv312\Scripts\python.exe`)
- **Baseline Static Gates**: `ruff check src tests harness` (PASS), `ruff format --check src tests harness` (PASS), `mypy src` (PASS, 290 files), `bandit -c .bandit -r src -q` (PASS, 0 issues), `scripts/check_code_structure.py --baseline .code-structure-baseline.json` (PASS, 0 violations)
- **Baseline `pytest`**: `pytest -q tests/unit tests/integration --ignore=tests/unit/test_branch_integration.py --tb=no -rf` -> **34 failed, 3302 passed, 14 skipped** (487 subtests passed)

## Summary by Group

| Group | Count | Classification | Root Cause |
|---|---:|---|---|
| 1. `"Stored workflow definition or execution policy differs"` | 16 | Outdated test/fixture | Tests mutate `engine._definition.steps[0]` in-place after `Orchestrator.__init__` compiled `self._catalog`, desynchronizing `run.definition` from `self._catalog._by_contract`. |
| 2. Operator / No-Tests API (`test_no_tests_api.py`, `test_operator_controls.py`) | 11 | Outdated test/fixture | `_parked_run` and `_force` call `engine._edit(run_id)` directly without invalidating `FactoryService._runs_cache`, so HTTP routes read stale `SPEC_REVIEW` state (returning 409 / missing `escalationReason`). |
| 3. `Orchestrator._graph` has no setter | 3 | Outdated test/fixture | Tests assign `engine._graph = ...` directly after `Orchestrator._graph` became a read-only `@property` backed by `self._catalog`. |
| 4. Singletons | 4 | Outdated test/fixture (3) + Environment/fixture (1) | Missing `importorskip`, missing `_invalidate_runs_cache()` in `_force_stage`, `list_projects()[0]` picking real repo project in `test_branch_ci_merge_flow.py`, and `projects_dir=_ROOT / "projects"` leakage in `test_preflight_wiring_r1.py`. |
| **Total** | **34** | **0 real production bugs** | All 34 failures are test-fixture drift or missing test isolation. |

## Full 34-Failure Inventory

### Group 1 — `ValueError: Stored workflow definition or execution policy differs` (16)
1. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[review-APPROVE-PLAN]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
2. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[review-PASS-FAILED]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
3. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[review-None-FAILED]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
4. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[test-PASS-PLAN]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
5. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[test-APPROVE-FAILED]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
6. `tests/unit/test_orchestrator.py::test_quality_verdict_must_match_the_specific_agent_contract[test-None-FAILED]` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
7. `tests/unit/test_orchestrator.py::test_missing_agent_and_unsupported_action_are_explicit_failures` — mutates `engine._definition.steps[0]` at `:357` (`outdated test/fixture`)
8. `tests/unit/test_orchestrator.py::test_step_timeout_does_not_publish_artifacts` — mutates `engine._definition.steps[0]` at `:451` (`outdated test/fixture`)
9. `tests/unit/test_orchestrator_operations.py::test_retry_never_overrides_nonretryable_or_unlisted_errors[False-None]` — mutates `engine._definition.steps[0]` at `:318` (`outdated test/fixture`)
10. `tests/unit/test_orchestrator_operations.py::test_retry_never_overrides_nonretryable_or_unlisted_errors[True-allowlist1]` — mutates `engine._definition.steps[0]` at `:318` (`outdated test/fixture`)
11. `tests/unit/test_orchestrator_operations.py::test_retry_never_overrides_nonretryable_or_unlisted_errors[True-allowlist2]` — mutates `engine._definition.steps[0]` at `:318` (`outdated test/fixture`)
12. `tests/unit/test_orchestrator_operations.py::test_apply_failure_gets_zero_automatic_retries` — mutates `engine._definition.steps[0]` at `:282` (`outdated test/fixture`)
13. `tests/unit/test_orchestrator_operations.py::test_spawn_failure_still_retries_within_its_limit` — mutates `engine._definition.steps[0]` at `:302` (`outdated test/fixture`)
14. `tests/unit/test_orchestrator_operations.py::test_retry_success_resets_budget_and_retains_attempt_history` — mutates `engine._definition.steps[0]` at `:337` (`outdated test/fixture`)
15. `tests/unit/test_orchestrator_operations.py::test_backoff_wait_is_capped_and_cancellable` — mutates `engine._definition.steps[0]` at `:357` (`outdated test/fixture`)
16. `tests/unit/test_orchestrator_operations.py::test_action_handler_executes_through_contract_without_concrete_integration` — mutates `engine._definition.steps[0]` at `:434` (`outdated test/fixture`)

### Group 2 — Operator / No-Tests API (11)
17. `tests/unit/test_no_tests_api.py::test_skip_tests_records_the_decision` — `_parked_run` edits `engine._edit` without `service._invalidate_runs_cache()` (`outdated test/fixture`)
18. `tests/unit/test_no_tests_api.py::test_replace_test_commands_validates_before_storing` — same (`outdated test/fixture`)
19. `tests/unit/test_no_tests_api.py::test_skip_tests_run_scope_records_the_standing_decision` — same (`outdated test/fixture`)
20. `tests/unit/test_no_tests_api.py::test_skip_tests_fail_closed_when_reason_missing_or_report_inconsistent` — same (`outdated test/fixture`)
21. `tests/unit/test_no_tests_api.py::test_env_failure_blocks_skip_tests_and_allows_retest_or_replace` — same (`outdated test/fixture`)
22. `tests/unit/test_operator_controls.py::test_escalation_resume_grants_exactly_one_fresh_budget` — `_force` edits `engine._edit` without `service._invalidate_runs_cache()` (`outdated test/fixture`)
23. `tests/unit/test_operator_controls.py::test_operator_conflict_maps_to_409` — same (`outdated test/fixture`)
24. `tests/unit/test_operator_controls.py::test_recover_refused_while_drive_is_live` — same (`outdated test/fixture`)
25. `tests/unit/test_operator_controls.py::test_recover_accepted_when_in_flight_is_overdue` — same (`outdated test/fixture`)
26. `tests/unit/test_operator_controls.py::test_recover_without_replay_fails_the_run` — same (`outdated test/fixture`)
27. `tests/unit/test_operator_controls.py::test_fail_escalated_run_then_resume_failed_resets_fix_budget` — same (`outdated test/fixture`)

### Group 3 — `AttributeError: property '_graph' of 'Orchestrator' object has no setter` (3)
28. `tests/unit/test_coverage_s3.py::test_sandbox_preflight_direct_helpers` — assigns `engine._graph = ...` at `:203` (`outdated test/fixture`)
29. `tests/unit/test_test_stages_b3.py::test_orchestrator_runs_full_stage_once_after_gate_passes` — assigns `engine._graph = ...` (`outdated test/fixture`)
30. `tests/unit/test_timeout_escalation_b2.py::test_timeout_report_escalates_to_test_escalated_without_burning_fix_budget` — assigns `engine._graph = ...` (`outdated test/fixture`)

### Group 4 — Singletons (4)
31. `tests/unit/test_optional_extras_packaging.py::test_api_and_driver_test_files_guard_optional_imports` — `tests/integration/test_direct_concurrency.py` lacks `pytest.importorskip(...)` (`outdated test/fixture`)
32. `tests/unit/test_run_visibility.py::test_adopt_orphans_bounded_at_three` — `_force_stage` edits `engine._edit` without `service._invalidate_runs_cache()` (`outdated test/fixture`)
33. `tests/integration/test_branch_ci_merge_flow.py::test_production_wiring_in_build_demo_wires_integration_and_fails_closed` — `next(iter(service.list_projects()))` selects a real project with a git repo/remote instead of an isolated `tmp_path` project (`environment / outdated fixture`)
34. `tests/integration/test_preflight_wiring_r1.py::test_preflight_blocks_missing_fastapi_with_zero_model_calls` — passes `projects_dir=_ROOT / "projects"`, leaking on-disk `projects/myagent.yaml` config (`outdated test/fixture`)
