"""Tests for Step 3 autonomous config, policy compatibility, and terminal reports."""

from __future__ import annotations

from typing import Any

from asf.approval.mode import resolve_approval_mode
from asf.configuration.platform import AgentSettings
from asf.orchestrator.run_report import attach_terminal_report, build_run_report
from tests.unit.test_ai_review_stage import Harness, full_contents, gated, rc_reply


def test_explicit_autonomous_mode_defaults_on_exhausted_to_block_while_legacy_preserved() -> None:
    step = gated("spec", "spec", "SPEC", [])

    # New v2 autonomous config without onExhausted -> defaults to "block"
    ai_v2 = resolve_approval_mode(step, {"mode": "ai", "policyVersion": 2})
    assert ai_v2.mode == "ai"
    assert ai_v2.on_exhausted == "block"

    # Legacy config with mode="ai" and NO policyVersion preserves accept_with_warnings
    legacy_ai = resolve_approval_mode(step, {"mode": "ai"})
    assert legacy_ai.on_exhausted == "accept_with_warnings"

    # Legacy config (no mode override) preserves accept_with_warnings
    legacy_resolved = resolve_approval_mode(step, None)
    assert legacy_resolved.on_exhausted == "accept_with_warnings"

    # Human mode retains escalation
    human_resolved = resolve_approval_mode(step, {"mode": "human", "onExhausted": "escalate"})
    assert human_resolved.mode == "human"
    assert human_resolved.on_exhausted == "escalate"

    # mode=none is not treated as autonomous
    none_resolved = resolve_approval_mode(step, {"mode": "none", "policyVersion": 2})
    assert none_resolved.mode == "none"
    assert none_resolved.on_exhausted == "accept_with_warnings"


def test_agent_settings_validates_repair_limits_and_unique_fallbacks() -> None:
    cfg = AgentSettings(max_schema_repairs=3, fallback_models=["m1", "m2"])
    assert cfg.max_schema_repairs == 3
    assert cfg.fallback_models == ["m1", "m2"]

    try:
        AgentSettings(fallback_models=["m1", "m1"])
        raise AssertionError("Expected duplicate fallbackModels validation error")
    except ValueError:
        pass


def test_autonomous_revision_exhaustion_blocks_and_attaches_redacted_report() -> None:
    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(
        steps,
        replies=[rc_reply("NEW"), rc_reply("STILL_OPEN"), rc_reply("STILL_OPEN")],
        contents=full_contents(),
    )
    run = harness.start(
        context={"approval": {"overrides": {"mode": "ai", "maxRevisions": 1, "policyVersion": 2}}}
    )
    harness.engine.tick(run.id)  # spec -> SPEC_REVIEW
    harness.engine.tick(run.id)  # review 1 -> REQUEST_CHANGES -> SPEC_REJECTED
    harness.engine.tick(run.id)  # revision 1 -> SPEC_REVIEW
    harness.engine.tick(run.id)  # review 2 -> revisions exhausted -> BLOCKED

    blocked = harness.engine.get(run.id)
    assert blocked.state.stage == "BLOCKED"
    assert blocked.blocked_reason == "REVIEW_REVISIONS_EXHAUSTED"
    assert blocked.finished_at is not None
    assert blocked.report is not None
    assert blocked.report["version"] == 1
    assert blocked.report["what"]["finalStatus"] == "BLOCKED"
    assert "Not run" in blocked.report["how"]["verification"][0]["outcome"]
    assert "REVIEW_REVISIONS_EXHAUSTED" in blocked.report["risk"]["requiredOperatorActions"]


def test_build_run_report_redacts_secrets_and_uses_real_provenance() -> None:
    import json

    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(
        steps,
        replies=[rc_reply("NEW"), rc_reply("STILL_OPEN"), rc_reply("STILL_OPEN")],
        contents=full_contents(),
    )
    run = harness.start(
        context={"approval": {"overrides": {"mode": "ai", "maxRevisions": 1, "policyVersion": 2}}}
    )
    harness.engine.tick(run.id)  # spec -> SPEC_REVIEW
    harness.engine.tick(run.id)  # real ArtifactReviewAgent writes ARTIFACT_REVIEW
    with harness.engine._edit(run.id) as editable:
        editable.excluded_files = ["should-not-be-changedFiles.txt"]
        editable.inputs["spec"]["requirement"] = (
            "Auth bearer abcdefghijklmnopqrstuvwxyz123456 password = 'sup3rsecretvalue9'"
        )
        editable.results[0].output["filesWritten"] = ["src/app.py"]

    blocked = harness.engine.get(run.id)
    report = build_run_report(blocked, harness.engine._definition)
    assert report["how"]["changedFiles"] == ["src/app.py"]
    assert report["how"]["reviewResults"][0]["verdict"] == "REQUEST_CHANGES"
    assert report["how"]["reviewResults"][0]["findingCounts"]["BLOCKER"] == 1
    blob = json.dumps(report)
    assert "abcdefghijklmnopqrstuvwxyz123456" not in blob
    assert "sup3rsecretvalue9" not in blob
    assert "without undoing" in report["risk"]["rollback"]
    attach_terminal_report(
        harness.engine._graph, harness.engine._definition, blocked, blocked.updated_at
    )


def test_project_create_and_update_policy_version_round_trip(tmp_path: Any) -> None:
    """New/switched autonomous projects get policyVersion=2; legacy edits preserve old behavior."""
    from asf.api.service import FactoryService
    from tests.unit.test_ai_review_stage import START as NOW
    from tests.unit.test_ai_review_stage import Harness, full_contents

    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(steps, replies=[], contents=full_contents())
    service = FactoryService(harness.engine, projects={}, clock=lambda: NOW)

    base_fields: dict[str, Any] = {
        "repository": {"provider": "gitlab", "path": str(tmp_path)},
        "technology": {"backend": ["python"], "frontend": []},
        "workflow": "software-development",
    }
    # 1. New autonomous project -> policyVersion=2 -> defaults to "block"
    created = service.create_project(
        {
            "id": "proj-ai",
            "name": "Proj AI",
            **base_fields,
            "configuration": {"approval": {"channel": "teams", "mode": "ai"}},
        }
    )
    assert created["approvalPolicyVersion"] == 2
    assert (
        resolve_approval_mode(
            steps[0], service._project_profiles["proj-ai"]["configuration"]["approval"]
        ).on_exhausted
        == "block"
    )

    # 2. Legacy unversioned project with mode=ai -> unrelated edit preserves legacy semantics
    service._project_profiles["proj-legacy"] = {
        "id": "proj-legacy",
        "name": "Legacy",
        **base_fields,
        "configuration": {"approval": {"channel": "teams", "mode": "ai"}},
    }
    service._projects["proj-legacy"] = {"id": "proj-legacy", "name": "Legacy"}
    updated_legacy = service.update_project("proj-legacy", {"description": "Unrelated edit"})
    assert updated_legacy.get("approvalPolicyVersion") is None
    assert (
        resolve_approval_mode(
            steps[0], service._project_profiles["proj-legacy"]["configuration"]["approval"]
        ).on_exhausted
        == "accept_with_warnings"
    )

    # 3. Switching a human project to mode=ai -> stamps policyVersion=2 -> defaults to "block"
    service.create_project(
        {
            "id": "proj-human",
            "name": "Proj Human",
            **base_fields,
            "configuration": {"approval": {"channel": "teams", "mode": "human"}},
        }
    )
    switched = service.update_project(
        "proj-human",
        {"configuration": {"approval": {"channel": "teams", "mode": "ai"}}},
    )
    assert switched["approvalPolicyVersion"] == 2

    # 4. Global human->ai on legacy project that already had perStage.spec.mode="ai"
    service._project_profiles["proj-mixed"] = {
        "id": "proj-mixed",
        "name": "Mixed",
        **base_fields,
        "configuration": {
            "approval": {
                "channel": "teams",
                "mode": "human",
                "perStage": {"spec": {"mode": "ai"}},
            }
        },
    }
    service._projects["proj-mixed"] = {"id": "proj-mixed", "name": "Mixed"}
    upgraded = service.update_project(
        "proj-mixed",
        {"configuration": {"approval": {"mode": "ai"}}},
    )
    assert upgraded["approvalPolicyVersion"] == 2
    mixed_approval = service._project_profiles["proj-mixed"]["configuration"]["approval"]
    # Legacy perStage.spec keeps its legacy semantics; plan inherits new global autonomous default
    assert resolve_approval_mode(
        gated("spec", "spec", "SPEC", []), mixed_approval
    ).on_exhausted == ("accept_with_warnings")
    assert resolve_approval_mode(
        gated("plan", "plan", "PLAN", []), mixed_approval
    ).on_exhausted == ("block")

    # 5. Per-stage human->ai stamps only that stage, leaving global and other stages untouched
    service._project_profiles["proj-stage"] = {
        "id": "proj-stage",
        "name": "StageOnly",
        **base_fields,
        "configuration": {"approval": {"channel": "teams", "mode": "human"}},
    }
    service._projects["proj-stage"] = {"id": "proj-stage", "name": "StageOnly"}
    service.update_project(
        "proj-stage",
        {"configuration": {"approval": {"perStage": {"plan": {"mode": "ai"}}}}},
    )
    stage_approval = service._project_profiles["proj-stage"]["configuration"]["approval"]
    assert "policyVersion" not in stage_approval
    assert resolve_approval_mode(
        gated("plan", "plan", "PLAN", []), stage_approval
    ).on_exhausted == ("block")
    assert resolve_approval_mode(
        gated("spec", "spec", "SPEC", []), stage_approval
    ).on_exhausted == ("accept_with_warnings")


def test_run_report_reads_real_test_agent_evidence_including_failing_commands() -> None:
    """Report parses TestAgent's content.report (PASS/FAIL/NO_TESTS/malformed) accurately."""
    from asf.agents.test import TestAgent
    from asf.tools.ports import CommandResult, SandboxResult
    from tests.unit.test_test_agent import FakeSandbox
    from tests.unit.test_test_agent import request as make_test_req
    from tests.unit.test_test_agent import runtime as make_test_runtime

    sandbox = FakeSandbox(
        SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="",
                    stderr="FAILED test_x (bearer abcdefghijklmnopqrstuvwxyz123456)",
                    duration_ms=12,
                    timed_out=False,
                ),
                CommandResult(exit_code=0, stdout="ok", stderr="", duration_ms=5, timed_out=False),
            )
        )
    )
    agent = TestAgent(make_test_runtime(), sandbox, fail_fast=False)
    req = make_test_req(commands=[["pytest", "-q"], ["ruff", "check", "."]])
    res = agent.execute(req)
    assert res.status == "SUCCESS"
    test_art = res.artifacts[0]

    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(steps, replies=[], contents=full_contents())
    run = harness.start()
    from asf.state_machine import RunState

    with harness.engine._edit(run.id) as editable:
        editable.state = RunState(stage="COMPLETED", revisions=editable.state.revisions)
        editable.artifacts["TEST_REPORT"] = test_art

    report = build_run_report(harness.engine.get(run.id), harness.engine._definition)
    assert report["how"]["verification"] == [
        {"check": "pytest -q", "outcome": "FAIL (exit 1)"},
        {"check": "ruff check .", "outcome": "PASS (exit 0)"},
    ]
    assert "FAILED" in report["risk"]["remainingRisks"]
    assert report["risk"]["requiredOperatorActions"] == "Investigate failing tests."


def test_policy_compatibility_variants_through_baked_run_context(tmp_path: Any) -> None:
    """Variants A/B, snake_case aliases, explicit stage edits, and baked run context."""
    from asf.api.service import FactoryService
    from asf.api.service.approval_context import bake_approval_context
    from tests.unit.test_ai_review_stage import START as NOW
    from tests.unit.test_ai_review_stage import Harness, full_contents

    spec_step = gated("spec", "spec", "SPEC", [])
    plan_step = gated("plan", "plan", "PLAN", ["SPEC"])
    harness = Harness([spec_step, plan_step], replies=[], contents=full_contents())
    service = FactoryService(harness.engine, projects={}, clock=lambda: NOW)
    base_fields: dict[str, Any] = {
        "repository": {"provider": "gitlab", "path": str(tmp_path)},
        "technology": {"backend": ["python"], "frontend": []},
        "workflow": "software-development",
    }

    def _seed(pid: str, approval: dict[str, Any]) -> None:
        service._project_profiles[pid] = {
            "id": pid,
            "name": pid,
            **base_fields,
            "configuration": {"approval": approval},
        }
        service._projects[pid] = {"id": pid, "name": pid}

    # Variant A: dashboard-shaped payload {mode: ai, policyVersion: 2}
    _seed("proj-a", {"mode": "human", "perStage": {"spec": {"mode": "ai"}}})
    historical_ctx = bake_approval_context({}, service._project_profiles, "proj-a")
    service.update_project(
        "proj-a", {"configuration": {"approval": {"mode": "ai", "policyVersion": 2}}}
    )
    baked_a = bake_approval_context({}, service._project_profiles, "proj-a")
    assert (
        resolve_approval_mode(spec_step, baked_a["approval"]["overrides"]).on_exhausted
        == "accept_with_warnings"
    )
    assert (
        resolve_approval_mode(plan_step, baked_a["approval"]["overrides"]).on_exhausted == "block"
    )
    # Historical snapshot context remains unchanged
    assert resolve_approval_mode(plan_step, historical_ctx["approval"]["overrides"]).mode == "human"

    # Variant B: full-profile round trip {mode: ai, perStage: {spec: {mode: ai}}}
    _seed("proj-b", {"mode": "human", "perStage": {"spec": {"mode": "ai"}}})
    service.update_project(
        "proj-b",
        {"configuration": {"approval": {"mode": "ai", "perStage": {"spec": {"mode": "ai"}}}}},
    )
    baked_b = bake_approval_context({}, service._project_profiles, "proj-b")
    assert (
        resolve_approval_mode(spec_step, baked_b["approval"]["overrides"]).on_exhausted
        == "accept_with_warnings"
    )
    assert (
        resolve_approval_mode(plan_step, baked_b["approval"]["overrides"]).on_exhausted == "block"
    )

    # Explicit stage policy change & snake_case aliases
    _seed("proj-snake", {"mode": "human", "per_stage": {"spec": {"mode": "ai"}}})
    service.update_project(
        "proj-snake",
        {
            "configuration": {
                "approval": {
                    "mode": "ai",
                    "policy_version": 2,
                    "per_stage": {"spec": {"mode": "ai", "on_exhausted": "block"}},
                }
            }
        },
    )
    baked_s = bake_approval_context({}, service._project_profiles, "proj-snake")
    assert (
        resolve_approval_mode(spec_step, baked_s["approval"]["overrides"]).on_exhausted == "block"
    )
    assert (
        resolve_approval_mode(plan_step, baked_s["approval"]["overrides"]).on_exhausted == "block"
    )
