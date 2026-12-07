# Mutation Checks: `016-pre-review-static-gate` (CP1–CP4)

> **Usage**: Apply one 1-line mutation at a time, confirm the targeted test **FAILS** (via `.venv\Scripts\python.exe -m pytest ...`), verify `git diff`, then restore with `git restore <file>`.

| Checkpoint | Target File | 1-Line Mutation | Expected Failing Test |
|---|---|---|---|
| **CP1** (`T046`) | `src/asf/orchestrator/static_gate_parser.py` | Drop `base_ref` from `base_ref_cache_key` payload | `test_static_gate_parser.py::test_base_ref_cache_key_isolated_across_refs` |
| **CP1** (`T046`) | `src/asf/orchestrator/static_gate.py` | Remove `resolved_target.is_relative_to(resolved_root)` | `test_static_gate_security.py::test_safe_check_argv_rejects_symlink_escape` |
| **CP2** (`T047`) | `src/asf/orchestrator/static_gate_runner.py` | Run `_execute_all_checks` before `_check_preconditions` | `test_pre_review_static_gate.py::test_observe_mode_checks_tamper_before_running_tools` |
| **CP2** (`T047`) | `src/asf/configuration/project.py` | Default `StaticGateSettings.mode` to `"enforce"` | `test_static_gate_config.py::test_static_checks_declared_without_mode_defaults_to_observe` |
| **CP3** (`T048`) | `src/asf/agents/review/prompts.py` | Omit `passed.get("codeVersion") == code.version` check | `test_pre_review_static_gate.py::test_enforce_passed_note_scoped_to_code_version_and_cleared_on_new_code` |
| **CP3** (`T048`) | `src/asf/orchestrator/static_gate_runner.py` | Skip `ctx.engine._request_fix(run)` in `_route_enforce_violations` | `test_pre_review_static_gate.py::test_enforce_violations_skip_review_and_route_to_fix_with_line_window` |
| **CP4** (`T049`) | `src/asf/orchestrator/static_gate_runner.py` | Remove `finally: _finalize_telemetry(...)` block | `test_pre_review_static_gate.py::test_static_gate_invariant_all_branches_and_cancel` |
| **CP4** (`T049`) | `src/asf/agents/_shared/map_emit.py` | Change `station="gates"` to `station="review"` | `test_map_tap.py::test_emit_static_gate_emits_counts_only_gate_pulse` |
