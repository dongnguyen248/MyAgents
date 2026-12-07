from __future__ import annotations

from pathlib import Path

import pytest

from asf.common.constants.workflow import (
    DELIVERY_MODE_DIRECT_PUSH,
    DELIVERY_MODE_MERGE_TARGET,
    DELIVERY_MODE_PULL_REQUEST,
    WORKFLOW_PROFILE_FULL,
    WORKFLOW_PROFILE_QUICK,
    WORKFLOW_PROFILE_QUICK_REVIEW,
)
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.workflow_catalog import WorkflowCatalog
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]
_WF_DIR = _ROOT / "workflow-definitions"


def _build_catalog() -> WorkflowCatalog:
    full = load_workflow(_WF_DIR / "software-development.yaml")
    quick = load_workflow(_WF_DIR / "quick-fix.yaml")
    quick_review = load_workflow(_WF_DIR / "quick-review.yaml")
    return WorkflowCatalog(
        full,
        extra_definitions=(quick, quick_review),
        code_loop=CodeLoopPolicy(max_fixes=3),
    )


def test_catalog_resolves_default_full_workflow() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_FULL, DELIVERY_MODE_PULL_REQUEST)
    step_ids = [step.id for step in entry.definition.steps]
    assert step_ids == ["spec", "plan", "task", "implement", "review", "test", "ci", "merge"]


def test_catalog_resolves_quick_without_ci_for_direct_push() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_QUICK, DELIVERY_MODE_DIRECT_PUSH)
    step_ids = [step.id for step in entry.definition.steps]
    assert step_ids == ["implement", "test"]


def test_catalog_resolves_quick_with_ci_and_merge_for_pull_request() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_QUICK, DELIVERY_MODE_PULL_REQUEST)
    step_ids = [step.id for step in entry.definition.steps]
    assert step_ids == ["implement", "test", "ci", "merge"]


def test_catalog_resolves_full_without_ci_for_merge_target() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_FULL, DELIVERY_MODE_MERGE_TARGET)
    step_ids = [step.id for step in entry.definition.steps]
    assert step_ids == ["spec", "plan", "task", "implement", "review", "test"]


def test_catalog_resolves_quick_review_test_before_review() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_QUICK_REVIEW, DELIVERY_MODE_DIRECT_PUSH)
    step_ids = [step.id for step in entry.definition.steps]
    assert step_ids == ["implement", "test", "review"]


def test_catalog_matches_stored_definition_contract() -> None:
    catalog = _build_catalog()
    entry = catalog.resolve(WORKFLOW_PROFILE_QUICK, DELIVERY_MODE_DIRECT_PUSH)
    matched = catalog.match_contract(entry.definition.to_contract())
    assert matched is not None
    assert matched.definition.id == entry.definition.id
    assert [s.id for s in matched.definition.steps] == ["implement", "test"]


def test_catalog_rejects_unknown_profile() -> None:
    catalog = _build_catalog()
    with pytest.raises(ValueError, match="workflowProfile"):
        catalog.resolve("nonexistent", DELIVERY_MODE_DIRECT_PUSH)
