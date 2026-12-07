# Quickstart & Verification Guide (`017-fix-history-compaction-window`)

```powershell
# Targeted unit & integration tests
.venv\Scripts\python.exe -m pytest tests/unit/test_fix_history.py tests/integration/test_fix_history_compaction.py tests/unit/test_fix_agent.py tests/unit/test_prompt_goldens.py tests/unit/test_agent_rules.py -q --tb=short

# Full test suite
.venv\Scripts\python.exe -m pytest -q --tb=short

# Repo quality & security gates
.venv\Scripts\python.exe -m ruff check src tests harness
.venv\Scripts\python.exe -m ruff format --check src tests harness
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m bandit -c .bandit -r src -q
.venv\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
```
