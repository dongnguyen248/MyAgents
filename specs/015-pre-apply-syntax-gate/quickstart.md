# Quickstart & Validation Guide: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

## Prerequisites
- Python 3.12+ in `.venv` (`PyYAML>=6` already declared in `pyproject.toml`).
- No new dependencies required.

## Verification Commands
```powershell
# 1. Targeted unit & integration tests (syntax_check, line_window, repair, codegen, telemetry, map, perf)
.venv\Scripts\python.exe -m pytest tests/unit/test_syntax_check.py tests/unit/test_line_window.py tests/unit/test_map_tap.py tests/integration/test_syntax_gate_repair.py -q

# 2. Regression tests for existing codegen / implement / fix / goldens / resume compatibility
.venv\Scripts\python.exe -m pytest tests/unit/test_codegen.py tests/unit/test_implement_agent_errors.py tests/unit/test_implement_agent_output.py tests/unit/test_implement_agent_scope.py tests/unit/test_fix_agent.py tests/unit/test_prompt_goldens.py tests/unit/test_resume_failed_compat_b1.py -q

# 3. Code quality, type safety, structure, and security gates (Constitution III)
.venv\Scripts\python.exe -m ruff check src tests harness
.venv\Scripts\python.exe -m ruff format --check src tests harness
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m bandit -c .bandit -r src -q
.venv\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
```

## Expected Outcomes
- Malformed `.py`, `.json`, `.yaml`, `.yml` files in a `ChangeSet` are caught in `< 10ms` per typical file before `CODE` artifact publication.
- At most 1 syntax repair call is issued using a separate budget; repaired outputs pass full `validate_changeset` + syntax checks.
- Telemetry invariant `detected == repaired + failed` holds across all clean, repaired, failed-repair, secret/denied-path, and timeout scenarios.
- `ruff`, `mypy`, `bandit`, and `check_code_structure.py` pass with 0 violations.
