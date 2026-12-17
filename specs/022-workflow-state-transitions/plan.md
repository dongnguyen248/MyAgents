# Implementation Plan: WorkflowExecution State Transitions

**Branch**: `022-workflow-state-transitions` | **Date**: 2026-12-17 | **Spec**: [spec.md](file:///E:/develops/JAVA/MyAgents/specs/022-workflow-state-transitions/spec.md)

**Input**: Feature specification from `specs/022-workflow-state-transitions/spec.md`

## Summary

Centralize all `WorkflowExecution.state` (`run.state`) writes in Python while keeping `StageGraph` as the single source of truth for stage transitions. Follow a strict behavior-preserving rollout:
1. **Characterization tests first**: Lock existing behavior for all `StageGraph` edges, the 4 override paths (explicitly NOT treated as bugs without verifying intent), and all 15 escalation paths (`record_handoff_report` per-path matrix).
2. **Centralized gateway & helpers**: Implement `src/asf/orchestrator/state_transitions.py` with validated `transition`, `apply_override` (named overrides with preconditions), `update_revisions`, `restore_state`, and `escalate_run`.
3. **One-module-at-a-time migration**: Migrate each of the 16 `.state =` write modules individually, running targeted + regression `pytest` after each module.
4. **AST write guard**: Enforce `tests/unit/test_state_write_guard.py` catching `.state = ...` and `setattr(..., "state", ...)` across `src/asf/` (excluding `state_transitions.py`).

## Technical Context

**Language/Version**: Python 3.12+ (project `pyproject.toml`)
**Primary Dependencies**: Standard library (`ast`, `enum`, `dataclasses`, `pathlib`) + existing `asf.state_machine` and `asf.orchestrator` modules (zero new dependencies)
**Storage**: Existing `WorkflowExecution` persistence (`resume_compat` unchanged)
**Testing**: `pytest` (unit + integration + AST guard tests)
**Target Platform**: Windows / Linux CI (`pytest`, `ruff`, `mypy`, `bandit`, `check_code_structure.py`, `gitleaks`)
**Project Type**: Backend Python orchestrator & state machine (`src/asf/`)
**Performance Goals**: Zero runtime overhead beyond existing `StageGraph.apply()` validation
**Constraints**:
- Preserve all observable behavior (`StageGraph`, `resume_compat`, events, error codes, per-path `record_handoff_report`)
- Out of scope: splitting modules by community, changing `Artifact` or `AgentRequest`
- Code structure limits: max 30 code lines/fn, max 4 params, max nesting 3, CC <= 10, max 500 lines/file, strict `mypy` on `asf.orchestrator.*` and `asf.state_machine.*`
**Scale/Scope**: 16 production files currently writing `.state =`, 4 override sites, 15 escalation paths, 4 `InvalidTransition` catch/suppress sites

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

- **I. Code Structure & Readability**: PASS — New `state_transitions.py` will use small single-purpose functions (<= 30 lines, <= 4 params, CC <= 10), no magic strings (`OverrideTransition` enum), and zero new entries in `.code-structure-baseline.json` or `per-file-ignores`.
- **II. Security First**: PASS — Overrides fail closed with `InvalidTransition`; redacted messages preserved; no new secrets or external inputs.
- **III. Verification Gates**: PASS — Full `ruff`, `mypy src`, `bandit`, `check_code_structure.py`, `gitleaks`, and `pytest` planned.
- **V. No Hardcoding & Shared Constants**: PASS — Override names and stage constants reuse existing constants or `OverrideTransition` enum.
- **IX. Dependency Minimalism & Scoped Changes**: PASS — Zero new dependencies; no module splitting by community; no `Artifact`/`AgentRequest` changes.
- **X. Test-First & Measurable Telemetry**: PASS — Characterization tests and AST guard written before refactoring callers.
- **XI. Backward Compatibility & Resume Safety**: PASS — `StageGraph` and `resume_compat` remain untouched.

## Project Structure

### Documentation (this feature)

```text
specs/022-workflow-state-transitions/
├── plan.md              # This file (/speckit-plan command output)
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output
│   └── state-transition-gateway.md
└── tasks.md             # Phase 2 output (/speckit-tasks command - NOT created by /speckit-plan)
```

### Source Code (repository root)

```text
src/asf/
├── state_machine/
│   ├── graph.py                 # Unchanged (StageGraph)
│   └── machine.py               # InvalidTransition message formatting (if needed)
├── orchestrator/
│   ├── state_transitions.py     # NEW: single centralized run.state write gateway + overrides + escalate_run
│   ├── ai_review.py             # Route run.state write through state_transitions
│   ├── blocked.py               # Route run.state write through state_transitions
│   ├── ci_escalation.py         # Route run.state writes & escalations through state_transitions
│   ├── ci_feedback.py           # Route CI_FEEDBACK_ESCALATE override & trigger through state_transitions
│   ├── ci_push_state.py         # Route COMPLETED_DOWNGRADE_TO_WARNINGS override through state_transitions
│   ├── engine.py                # Route all run.state writes through state_transitions
│   ├── fix_budget.py            # Route FIX_BUDGET_EXTEND & FIX_STALLED_ESCALATE overrides through state_transitions
│   ├── fix_diagnostics.py       # Route escalation through state_transitions
│   ├── gate_ops.py              # Route gate transitions through state_transitions
│   ├── operator_actions.py      # Route resume & revision updates through state_transitions
│   ├── preflight_port.py        # Route escalation through state_transitions (preserving suppress semantics)
│   ├── quality_routing.py       # Route transitions & escalations through state_transitions
│   ├── sandbox_preflight.py     # Route escalation through state_transitions
│   ├── static_gate_runner.py    # Route run.state write through state_transitions
│   └── test_ops.py              # Route run.state write through state_transitions
└── api/service/
    └── escalation_ops.py        # Route edited.state writes through state_transitions

tests/unit/
├── test_state_write_guard.py    # NEW: AST guard blocking direct .state = and setattr(..., "state", ...) in src/asf/
├── test_state_transitions.py    # NEW: Per-edge StageGraph & gateway transition tests
├── test_state_overrides.py      # NEW: Tests for all 4 overrides + terminal-stage & precondition rejection tests
└── test_escalation_paths.py     # NEW: Tests for all 15 escalation paths & per-path record_handoff_report matrix
```

**Structure Decision**: Keep all existing module boundaries intact (no community-based module splitting), keep `StageGraph` as the single source of truth, and introduce `src/asf/orchestrator/state_transitions.py` as the single centralized write gateway for `WorkflowExecution.state`.

## Phased Migration Strategy

1. **Phase A — Behavior-Locking Tests First**: Write characterization tests locking current behavior for `StageGraph` edges, the 4 existing overrides (treating them as intentional behavior to preserve, not bugs), and all 15 escalation paths.
2. **Phase B — Gateway, Escalate & Override Helpers**: Implement `src/asf/orchestrator/state_transitions.py` with `StageGraph.apply()` delegation, precondition-checked named overrides, `InvalidTransition` reporting (naming transition/override, source stage, target stage; no state mutation or event on rejection), and `escalate_run`.
3. **Phase C — Incremental Module-by-Module Migration**: Migrate one module at a time (16 modules total), running regression tests after each module:
   - Non-override, non-escalation `.state =` sites (`blocked.py`, `gate_ops.py`, `operator_actions.py`, `static_gate_runner.py`, `test_ops.py`, `escalation_ops.py`, `engine.py`)
   - Escalation-only sites (`ai_review.py`, `ci_escalation.py`, `fix_diagnostics.py`, `preflight_port.py`, `quality_routing.py`, `sandbox_preflight.py`)
   - Override sites (`ci_feedback.py:138`, `fix_budget.py:205`, `fix_budget.py:250`, `ci_push_state.py:507`)
4. **Phase D — AST Guard & Full Verification**: Enable the AST state-write guard across `src/asf/` (catching `.state =` and `setattr(..., "state", ...)`) and run full repository verification gates.

## Complexity Tracking

No constitution violations.
