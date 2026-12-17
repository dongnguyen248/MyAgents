# Implementation Plan: Remove Service Package Runtime Import Cycles

**Branch**: `021-remove-service-import-cycles` | **Date**: 2026-12-17 | **Spec**: [spec.md](file:///e:/develops/JAVA/MyAgents/specs/021-remove-service-import-cycles/spec.md)
**Input**: Feature specification from `specs/021-remove-service-import-cycles/spec.md`

## Summary

Eliminate all runtime circular imports between `src/asf/api/service/__init__.py` and its submodules (`commands.py`, `driver.py`, `queries.py`, `escalation_ops.py`, `now_activity.py`) by extracting shared constants, exceptions, protocols, logger, and pure formatting helpers into a dependency-light leaf module `src/asf/api/service/_shared.py`. Submodules will import from `_shared` (and directly from sibling submodules), and `src/asf/api/service/__init__.py` will place all imports at the top of the file without `# noqa: E402` while re-exporting every existing symbol identically.

## Technical Context

**Language/Version**: Python 3.12  
**Primary Dependencies**: Standard library (`logging`, `re`, `datetime`, `typing`) + existing `asf.contracts.models.ActivityEvent` (0 new dependencies)  
**Storage**: N/A  
**Testing**: `pytest` (unit + integration suites, plus new behavior/import-order tests in `tests/unit/test_service_import_cycles.py`)  
**Target Platform**: Windows & Linux (cross-platform Python package)  
**Project Type**: Internal Python service package refactor (`src/asf/api/service/`)  
**Performance Goals**: Zero runtime overhead; identical object references  
**Constraints**: Zero behavior changes, zero symbol renames, zero broken import paths or test monkeypatch targets, zero new dependencies, no baseline ratchet loosening  
**Scale/Scope**: 1 new leaf module (`_shared.py`), 6 existing service files updated (`__init__.py`, `commands.py`, `driver.py`, `queries.py`, `escalation_ops.py`, `now_activity.py`), 1 new unit test file

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

- **I. Code Structure & Readability**: PASS. Extracting `_shared.py` keeps functions <= 30 lines, nesting <= 3, removes 5 `# noqa: E402` suppressions, and reduces `src/asf/api/service/__init__.py` from 643 lines to ~445 lines (under the 500-line limit).
- **II. Security First**: PASS. No security controls, auth, secrets, or external inputs are altered.
- **III. Verification Gates Before Completion**: PASS. Plan requires `ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure`, and `pytest` with 0 regressions.
- **IV. Git & PR Discipline**: PASS. No unsolicited commits or pushes.
- **V. No Hardcoding & Shared Constants**: PASS. Existing constants move intact without introducing hardcoded literals.
- **VI–VIII. Deterministic-First / Single-Shot / Offline**: N/A (no LLM/agent changes).
- **IX. Dependency Minimalism & Scoped Changes**: PASS. Zero new dependencies; scoped strictly to `asf.api.service` cycle removal.
- **X. Test-First & Measurable Telemetry**: PASS. Behavior-locking import-order, cycle-detection, and symbol-identity tests will be written first.
- **XI. Backward Compatibility & Resume Safety**: PASS. All existing imports from `asf.api.service` and test patch targets remain intact; no schemas or workflow definitions change.

## Project Structure

### Documentation (this feature)

```text
specs/021-remove-service-import-cycles/
├── plan.md              # This file
├── research.md          # Phase 0 inspection findings
├── data-model.md        # Module dependency DAG
├── quickstart.md        # Validation commands
├── checklists/
│   └── requirements.md  # Spec quality checklist
└── tasks.md             # Phase 2 output (/speckit-tasks)
```

### Source Code (repository root)

```text
src/asf/api/service/
├── _shared.py           # NEW: leaf module for shared errors, protocols, constants, logger ("asf.api.service"), _iso/_parse_iso/_camelize
├── __init__.py          # Top-level imports (no # noqa: E402), re-exports, FactoryService
├── commands.py          # Import shared symbols from asf.api.service._shared
├── driver.py            # Import shared symbols from asf.api.service._shared
├── queries.py           # Import shared symbols from asf.api.service._shared & direct sibling imports
├── escalation_ops.py    # Import ProjectNotFoundError from asf.api.service._shared
├── now_activity.py      # Import _iso from asf.api.service._shared
├── discovery_watch.py   # Verified: no cycle; reuse logger from asf.api.service._shared (keeps name "asf.api.service")
└── queue.py             # Verified: no asf.api.service root import; no edit needed

tests/unit/
└── test_service_import_cycles.py  # NEW: behavior-locking tests for order-independent imports, 0 cycles, 0 E402, logger name, and re-export identity
```

## Complexity Tracking

No constitution violations; no exceptions or waivers required.
