"""Unit tests for scripts/check_code_structure.py new_or_worse() semantics (A1)."""

from __future__ import annotations

from scripts.check_code_structure import Violation, new_or_worse


def test_new_or_worse_empty_violations_returns_empty() -> None:
    baseline = {("src/a.py", "fn", "function-lines"): 40}
    assert new_or_worse([], baseline) == []


def test_new_or_worse_allows_violations_within_baseline() -> None:
    baseline = {("src/a.py", "fn", "function-lines"): 40}
    within = [Violation(file="src/a.py", symbol="fn", rule="function-lines", measured=38, limit=30)]
    equal = [Violation(file="src/a.py", symbol="fn", rule="function-lines", measured=40, limit=30)]
    assert new_or_worse(within, baseline) == []
    assert new_or_worse(equal, baseline) == []


def test_new_or_worse_flags_new_and_exceeded_violations() -> None:
    baseline = {("src/a.py", "fn", "function-lines"): 40}
    worse = Violation(file="src/a.py", symbol="fn", rule="function-lines", measured=41, limit=30)
    new_v = Violation(file="src/b.py", symbol="other", rule="function-lines", measured=35, limit=30)
    assert new_or_worse([worse, new_v], baseline) == [worse, new_v]
