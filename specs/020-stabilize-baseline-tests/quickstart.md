# Quickstart Validation Guide: `020-stabilize-baseline-tests`

## Prerequisites
- Python 3.12 (`E:\develops\JAVA\.venv312\Scripts\python.exe`)
- Working directory: `E:\develops\JAVA\MyAgents` with `PYTHONPATH=src`

## Targeted Group Verification
```powershell
$env:PYTHONPATH='src'
E:\develops\JAVA\.venv312\Scripts\python.exe -m pytest -q `
  tests/unit/test_orchestrator.py `
  tests/unit/test_orchestrator_operations.py `
  tests/unit/test_no_tests_api.py `
  tests/unit/test_operator_controls.py `
  tests/unit/test_coverage_s3.py `
  tests/unit/test_test_stages_b3.py `
  tests/unit/test_timeout_escalation_b2.py `
  tests/unit/test_optional_extras_packaging.py `
  tests/unit/test_run_visibility.py `
  tests/integration/test_branch_ci_merge_flow.py `
  tests/integration/test_preflight_wiring_r1.py
```
Expected: `0 failed`.

## Full Quality & Regression Gate
```powershell
E:\develops\JAVA\.venv312\Scripts\python.exe -m ruff check src tests harness
E:\develops\JAVA\.venv312\Scripts\python.exe -m ruff format --check src tests harness
E:\develops\JAVA\.venv312\Scripts\python.exe -m mypy src
E:\develops\JAVA\.venv312\Scripts\python.exe -m bandit -c .bandit -r src -q
E:\develops\JAVA\.venv312\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
$env:PYTHONPATH='src'; E:\develops\JAVA\.venv312\Scripts\python.exe -m pytest -q tests/unit tests/integration --ignore=tests/unit/test_branch_integration.py
```
Expected: `0` unapproved failures, `0` static gate violations.
