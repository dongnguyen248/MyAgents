# Quickstart Validation Guide: WorkflowExecution State Transitions

**Feature**: `022-workflow-state-transitions`

## 1. Automated AST State-Write Guard
Verify zero direct `run.state = ...` or `setattr(..., "state", ...)` writes exist outside `src/asf/orchestrator/state_transitions.py`:
```powershell
pytest tests/unit/test_state_write_guard.py -q
```
Expected: 100% pass, 0 violations in `src/asf/`.

## 2. Transition, Override, and Escalation Path Tests
Verify every `StageGraph` edge, all 4 named overrides (including terminal-stage rejection and precondition failures), and all 15 escalation paths (including `record_handoff_report` presence/absence per path):
```powershell
pytest tests/unit/test_state_transitions.py tests/unit/test_state_overrides.py tests/unit/test_escalation_paths.py -q
```
Expected: All paths pass; rejected transitions raise `InvalidTransition` with transition/override name, source stage, and target stage, leaving `run.state` unchanged and emitting no events.

## 3. Repository Verification Gates
Run full project gates to confirm zero regressions and strict `mypy` compliance:
```powershell
ruff check src tests harness
ruff format --check src tests harness
mypy src
bandit -c .bandit -r src -q
python scripts/check_code_structure.py --baseline .code-structure-baseline.json
pytest -q
```
