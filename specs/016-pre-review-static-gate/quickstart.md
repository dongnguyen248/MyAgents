# Quickstart & Verification Guide: Deterministic Pre-Review Gate (`016-pre-review-static-gate`)

## 1. Enabling in a Project Profile (`projects/*.yaml`)
- Absent `staticChecks` → gate is completely disabled (zero-diff).
- Declare `staticChecks` with `staticGate.mode: observe` first (default when `mode` is omitted).
- After observing telemetry (`observedViolations == 0` / low `infraFailures`), switch `staticGate.mode: enforce`.

## 2. Verification Commands
```powershell
# 1. Targeted unit & integration tests
.venv\Scripts\python.exe -m pytest tests/unit/test_static_gate_parser.py tests/unit/test_static_gate_config.py tests/unit/test_static_gate_security.py tests/unit/test_map_tap.py tests/unit/test_resume_failed_compat_b1.py tests/unit/test_fix_diagnostics.py tests/integration/test_pre_review_static_gate.py -q --tb=short

# 2. Regression & golden prompt zero-diff check
.venv\Scripts\python.exe -m pytest tests/unit/test_prompt_goldens.py tests/unit/test_review_agent.py tests/unit/test_fix_agent.py -q --tb=short

# 3. Repository quality & security gates
.venv\Scripts\python.exe -m ruff check src tests harness
.venv\Scripts\python.exe -m ruff format --check src tests harness
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m bandit -c .bandit -r src -q
.venv\Scripts\python.exe scripts/check_code_structure.py --baseline .code-structure-baseline.json
```
