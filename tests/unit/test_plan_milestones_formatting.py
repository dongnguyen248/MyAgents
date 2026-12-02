"""Tests for tolerant milestone field parsing in PLAN artifacts."""

from __future__ import annotations

from asf.agents.plan.milestones import parse_milestones


def test_parse_milestones_accepts_bold_asterisk_and_case_variants() -> None:
    plan = """# Plan

## Milestones
### M1: Core Auth
- **Deliverables**: auth.py, login.py
- **Acceptance Criteria:** unit tests pass
* **Depends On**: none

### M2: API Wiring
Deliverables: routes.py
Acceptance criteria:
  - integration tests pass
Depends on: M1
"""
    milestones = parse_milestones(plan)
    assert len(milestones) == 2
    assert milestones[0].id == "M1"
    assert milestones[0].deliverables == "auth.py, login.py"
    assert milestones[0].acceptance_criteria == "unit tests pass"
    assert milestones[0].depends_on == ()
    assert milestones[1].id == "M2"
    assert milestones[1].deliverables == "routes.py"
    assert "integration tests pass" in milestones[1].acceptance_criteria
    assert milestones[1].depends_on == ("M1",)
