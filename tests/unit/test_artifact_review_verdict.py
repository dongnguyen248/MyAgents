"""Phase 12: verdict derivation, carry-forward, stagnation, regression."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from asf.agents.artifact_review.checks import run_mechanical_checks
from asf.agents.artifact_review.path_checks import check_task_target_roots
from asf.agents.artifact_review.prompts import ArtifactReviewContent, Finding
from asf.agents.artifact_review.verdict import (
    RoundOutcome,
    carry_forward_findings,
    derive_verdict,
    detect_regression,
    detect_stagnation,
    merge_findings,
    open_blocking,
)
from asf.contracts.models import Artifact


def finding(
    fid: str,
    severity: str = "MAJOR",
    status: str = "NEW",
    source: str = "ai",
) -> Finding:
    return Finding(
        id=fid,
        severity=severity,  # type: ignore[arg-type]
        category="TRACEABILITY",
        location="REQ-1",
        problem="a concrete problem",
        required_change="a concrete change",
        status=status,  # type: ignore[arg-type]
        waiver_reason="accepted risk" if status == "WAIVED" else None,
        source=source,  # type: ignore[arg-type]
    )


def test_derive_verdict_approves_with_no_open_blocking() -> None:
    assert derive_verdict([]) == "APPROVE"
    assert derive_verdict([finding("F-001", "MINOR")]) == "APPROVE"
    assert derive_verdict([finding("F-001", "BLOCKER", "RESOLVED")]) == "APPROVE"


def test_derive_verdict_blocks_on_open_blocker_and_major() -> None:
    assert derive_verdict([finding("F-001", "BLOCKER")]) == "REQUEST_CHANGES"
    assert derive_verdict([finding("F-001", "MAJOR", "STILL_OPEN")]) == "REQUEST_CHANGES"


def test_derive_verdict_honours_custom_block_on() -> None:
    minor = finding("F-001", "MINOR")
    assert derive_verdict([minor], ("BLOCKER", "MAJOR", "MINOR")) == "REQUEST_CHANGES"
    assert derive_verdict([minor], ("BLOCKER",)) == "APPROVE"


def test_bias_guard_round_two_new_minor_cannot_block() -> None:
    minor = finding("F-009", "MINOR", "NEW")
    block_on = ("BLOCKER", "MAJOR", "MINOR")
    assert derive_verdict([minor], block_on, round_number=1) == "REQUEST_CHANGES"
    assert derive_verdict([minor], block_on, round_number=2) == "APPROVE"
    still_open = finding("F-001", "MINOR", "STILL_OPEN")
    assert derive_verdict([still_open], block_on, round_number=2) == "REQUEST_CHANGES"
    mechanical = finding("M-001", "MINOR", "NEW", source="mechanical")
    assert derive_verdict([mechanical], block_on, round_number=2) == "REQUEST_CHANGES"


def test_carry_forward_readds_unmentioned_open_findings() -> None:
    previous = [finding("F-001", "MAJOR", "NEW"), finding("F-002", "MINOR", "RESOLVED")]
    current = [finding("F-003", "NIT")]
    merged = carry_forward_findings(previous, current)
    assert [item.id for item in merged] == ["F-003", "F-001"]
    assert merged[1].status == "STILL_OPEN"


def test_carry_forward_keeps_mentioned_and_closed_findings_closed() -> None:
    previous = [finding("F-001", "MAJOR", "STILL_OPEN"), finding("F-002", "MAJOR", "WAIVED")]
    current = [finding("F-001", "MAJOR", "RESOLVED")]
    merged = carry_forward_findings(previous, current)
    assert [item.id for item in merged] == ["F-001"]
    assert merged[0].status == "RESOLVED"


def test_detect_regression_finds_resolved_then_open() -> None:
    previous = [finding("F-001", "MAJOR", "RESOLVED"), finding("F-002", "MAJOR", "STILL_OPEN")]
    current = [finding("F-001", "MAJOR", "STILL_OPEN"), finding("F-002", "MAJOR", "RESOLVED")]
    assert detect_regression(previous, current) == ["F-001"]


def _outcome(findings: list[Finding], artifact_hash: str, change_ratio: float) -> RoundOutcome:
    return RoundOutcome(
        findings=tuple(findings), artifact_hash=artifact_hash, change_ratio=change_ratio
    )


def test_stagnation_identical_artifact() -> None:
    previous = _outcome([finding("F-001", "BLOCKER")], "hash-a", 0.5)
    current = _outcome([finding("F-001", "BLOCKER")], "hash-a", 0.0)
    assert detect_stagnation(previous, current) is True


def test_stagnation_same_blocking_set_and_barely_changed() -> None:
    previous = _outcome([finding("F-001", "BLOCKER")], "hash-a", 0.0)
    current = _outcome([finding("F-001", "BLOCKER", "STILL_OPEN")], "hash-b", 0.01)
    assert detect_stagnation(previous, current) is True


def test_stagnation_trivial_edit_same_blockers_still_open() -> None:
    # A large content change alone is not progress: every blocker from
    # the previous round is still open, so the round stagnated.
    previous = _outcome([finding("F-001", "BLOCKER")], "hash-a", 0.0)
    current = _outcome([finding("F-001", "BLOCKER", "STILL_OPEN")], "hash-b", 0.9)
    assert detect_stagnation(previous, current) is True


def test_no_stagnation_when_the_blocking_set_shrank() -> None:
    previous = _outcome([finding("F-001", "BLOCKER"), finding("F-002", "MAJOR")], "hash-a", 0.0)
    shrank = _outcome([finding("F-002", "MAJOR", "STILL_OPEN")], "hash-b", 0.01)
    assert detect_stagnation(previous, shrank) is False
    replaced = _outcome([finding("F-002", "BLOCKER")], "hash-b", 0.01)
    assert detect_stagnation(previous, replaced) is False
    cleared = _outcome([], "hash-b", 0.01)
    assert detect_stagnation(previous, cleared) is False


def test_merge_findings_soft_matches_a_renumbered_finding() -> None:
    previous = [finding("F-001", "BLOCKER", "STILL_OPEN")]
    renumbered = finding("F-007", "BLOCKER", "NEW")
    merged = merge_findings(previous, [renumbered])
    assert [item.id for item in merged] == ["F-001"]
    assert merged[0].status == "STILL_OPEN"
    # The blocking count is not inflated by the renumbering, and the
    # unresolved blocker is not hidden either.
    assert len(open_blocking(merged, ("BLOCKER", "MAJOR"))) == 1
    assert derive_verdict(merged) == "REQUEST_CHANGES"


def test_merge_findings_soft_match_uses_category_and_normalized_location() -> None:
    previous = [finding("F-001", "MAJOR", "STILL_OPEN")]
    moved = Finding(
        id="F-009",
        severity="MAJOR",
        category="CLARITY",
        location="REQ-1",
        problem="same place, different category",
        required_change="a concrete change",
        status="NEW",
    )
    merged = merge_findings(previous, [moved])
    # Different category: not the same finding, so the old one is
    # carried forward alongside the new one.
    assert [item.id for item in merged] == ["F-009", "F-001"]


def test_merge_findings_still_carries_forward_unmatched_findings() -> None:
    previous = [
        finding("F-001", "BLOCKER", "STILL_OPEN"),
        finding("F-002", "MAJOR", "RESOLVED"),
    ]
    unrelated = Finding(
        id="F-003",
        severity="MINOR",
        category="TRACEABILITY",
        location="REQ-9",
        problem="a different place entirely",
        required_change="a concrete change",
        status="NEW",
    )
    merged = merge_findings(previous, [unrelated])
    assert [item.id for item in merged] == ["F-003", "F-001"]
    assert merged[1].status == "STILL_OPEN"


def test_content_validation_waived_rules() -> None:
    with pytest.raises(ValidationError):
        Finding(
            id="F-001",
            severity="MINOR",
            category="CLARITY",
            location="x",
            problem="p",
            required_change="c",
            status="WAIVED",
        )
    with pytest.raises(ValidationError):
        Finding(
            id="F-001",
            severity="BLOCKER",
            category="CLARITY",
            location="x",
            problem="p",
            required_change="c",
            status="WAIVED",
            waiver_reason="accepted",
        )


def test_content_rejects_model_supplied_verdict_and_overflow() -> None:
    with pytest.raises(ValidationError):
        ArtifactReviewContent.model_validate(
            {"findings": [], "summary": "ok", "verdict": "APPROVE"}
        )
    too_many = [finding(f"F-{index:03d}").model_dump() for index in range(21)]
    with pytest.raises(ValidationError):
        ArtifactReviewContent.model_validate({"findings": too_many, "summary": "ok"})
    with pytest.raises(ValidationError):
        ArtifactReviewContent.model_validate({"findings": [], "summary": "x" * 601})


def _spec_art(text: str, aid: str = "spec-1") -> Artifact:
    return Artifact(
        id=aid,
        type="SPEC",
        name="SPEC.md",
        version="1",
        created_by="agent-spec",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        content={"text": text},
    )


def _task_art(expected_files: list[str], aid: str = "task-1") -> Artifact:
    payload = {"tasks": [{"id": "T1", "expectedFiles": expected_files}]}
    return Artifact(
        id=aid,
        type="TASK",
        name="TASK.json",
        version="1",
        created_by="agent-task",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        content={"text": json.dumps(payload)},
    )


def test_resolved_mechanical_blocker_with_new_blocker_not_stagnation() -> None:
    base = (
        "## Background / Goal\nGoal.\n## Scope (in / out)\nScope.\n"
        "## Functional requirements\n{reqs}\n"
        "## Non-functional requirements\nFast.\n"
        "{ac}## Open questions\nNone.\n## Revision history\n- v1\n"
    )
    r1_spec = base.format(reqs="- No id here.", ac="## Acceptance criteria\n- AC-1: ok.\n")
    r2_spec = base.format(reqs="- REQ-1: A.\n- REQ-1: B.", ac="")
    r1 = _outcome(run_mechanical_checks("spec", _spec_art(r1_spec, "s1"), {}), "hash-r1", 0.5)
    r2 = _outcome(run_mechanical_checks("spec", _spec_art(r2_spec, "s2"), {}), "hash-r2", 0.5)
    assert detect_stagnation(r1, r2) is False


def test_unresolved_identical_mechanical_blocker_triggers_stagnation() -> None:
    spec = "## Background / Goal\nGoal.\n"
    r1 = _outcome(run_mechanical_checks("spec", _spec_art(spec, "s1"), {}), "hash-r1", 0.0)
    r2 = _outcome(run_mechanical_checks("spec", _spec_art(spec, "s2"), {}), "hash-r2", 0.05)
    assert detect_stagnation(r1, r2) is True


def test_legacy_positional_mechanical_id_not_stagnation() -> None:
    spec = "## Background / Goal\nGoal.\n"
    current = run_mechanical_checks("spec", _spec_art(spec, "s2"), {})
    for legacy_id in ("M-001", "MECH-PATH-1"):
        prev = _outcome([finding(legacy_id, "BLOCKER", source="mechanical")], "hash-r1", 0.0)
        curr = _outcome(current, "hash-r2", 0.05)
        assert detect_stagnation(prev, curr) is False


def test_resolved_mechanical_regression_unchanged() -> None:
    spec = "## Background / Goal\nGoal.\n"
    r1_finding = run_mechanical_checks("spec", _spec_art(spec, "s1"), {})[0]
    resolved = r1_finding.model_copy(update={"status": "RESOLVED"})
    reopened = r1_finding.model_copy(update={"status": "STILL_OPEN"})
    assert detect_regression([resolved], [reopened]) == [r1_finding.id]


def test_resolved_path_check_with_new_path_check_not_stagnation() -> None:
    r1 = _outcome(
        check_task_target_roots(_task_art(["bad/a.py"], "t1"), {"src/asf"}), "hash-r1", 0.5
    )
    r2 = _outcome(
        check_task_target_roots(_task_art(["bad/b.py"], "t2"), {"src/asf"}), "hash-r2", 0.5
    )
    assert detect_stagnation(r1, r2) is False


def test_minor_only_findings_approve_immediately_while_major_requests_changes() -> None:
    minor_only = [
        finding("F-001", "MINOR"),
        finding("F-002", "NIT"),
    ]
    assert derive_verdict(minor_only, round_number=1) == "APPROVE"

    missing_core = [finding("F-003", "MAJOR")]
    assert derive_verdict(missing_core, round_number=1) == "REQUEST_CHANGES"


def test_mechanical_blockers_still_request_changes_after_b3() -> None:
    missing_section = run_mechanical_checks(
        "spec", _spec_art("## Background / Goal\nOnly goal.\n", "s1"), {}
    )
    assert any(f.severity == "BLOCKER" for f in missing_section)
    assert derive_verdict(missing_section, round_number=1) == "REQUEST_CHANGES"
    assert derive_verdict(missing_section, round_number=2) == "REQUEST_CHANGES"

    dup_req_text = (
        "## Background / Goal\nGoal.\n"
        "## Scope (in / out)\nIn.\n"
        "## Functional requirements\n- REQ-05: A.\n- REQ-05: B.\n"
        "## Non-functional requirements\nN/A: pure.\n"
        "## Acceptance criteria\n- AC-01: REQ-05.\n"
        "## Open questions\nNone.\n"
        "## Revision history\n- v1.\n"
    )
    dup_findings = run_mechanical_checks("spec", _spec_art(dup_req_text, "s2"), {})
    assert any(f.severity == "BLOCKER" and f.category == "CONSISTENCY" for f in dup_findings)
    assert derive_verdict(dup_findings, round_number=2) == "REQUEST_CHANGES"
