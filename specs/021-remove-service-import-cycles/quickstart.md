# Quickstart & Validation Guide: Remove Service Package Runtime Import Cycles

**Feature**: `021-remove-service-import-cycles`  
**Date**: 2026-12-17

## Prerequisites
- Python 3.12 virtual environment (`E:\develops\JAVA\.venv312\Scripts\python.exe`) with `PYTHONPATH=src`.

## Validation Scenarios

### 1. Order-Independent Submodule Imports (Fresh Interpreter)
Verify each submodule can be imported before `asf.api.service` in a fresh Python process with zero `ImportError`:
```powershell
$env:PYTHONPATH='src'
foreach ($mod in @('asf.api.service.commands', 'asf.api.service.driver', 'asf.api.service.queries', 'asf.api.service.escalation_ops', 'asf.api.service.now_activity', 'asf.api.service')) {
  E:\develops\JAVA\.venv312\Scripts\python.exe -c "import $mod; print('OK:', '$mod')"
}
```
Expected: All 6 print `OK: ...` with exit code 0.

### 2. Zero `# noqa: E402` & Zero Import Cycles
- Confirm `src/asf/api/service/__init__.py` contains 0 `E402` suppressions.
- Confirm AST/import inspection of `src/asf/api/service/*.py` shows 0 cycles between `__init__.py` and any submodule.

### 3. Static & Test Gates
Run from repo root (`E:\develops\JAVA\MyAgents`):
```powershell
E:\develops\JAVA\.venv312\Scripts\python.exe -m ruff check src tests harness
E:\develops\JAVA\.venv312\Scripts\python.exe -m ruff format --check src tests harness
E:\develops\JAVA\.venv312\Scripts\python.exe -m mypy src
E:\develops\JAVA\.venv312\Scripts\python.exe -m bandit -c .bandit -r src -q
E:\develops\JAVA\.venv312\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
$env:PYTHONPATH='src'; E:\develops\JAVA\.venv312\Scripts\python.exe -m pytest -q tests/unit tests/integration --ignore=tests/unit/test_branch_integration.py
```
Expected: All 5 static gates exit 0 and `pytest` passes with 0 failures.
