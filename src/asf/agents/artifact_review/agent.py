from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from asf.agents._shared.code_agents import MAX_TEXT_CHARS, linked_metadata
from asf.agents._shared.harness import HarnessComponents, fingerprint
from asf.agents._shared.model_call import call_model
from asf.agents._shared.model_errors import invalid_response
from asf.agents._shared.response_diagnostics import diagnostic_details, evidence_for
from asf.agents._shared.routing import tier_metadata
from asf.agents.artifact_review.checks import (
    DEFAULT_MAX_TASKS,
    markdown_text,
    requirement_ids,
    run_mechanical_checks,
    split_sections,
)
from asf.agents.artifact_review.path_checks import check_task_target_roots
from asf.agents.artifact_review.prompts import (
    MAX_FINDINGS,
    STAGE_TYPES,
    UPSTREAM_TYPES,
    ArtifactReviewContent,
    ArtifactReviewPrompts,
    Finding,
    ReviewTarget,
    artifacts_of,
    build_artifact_review_messages,
    review_target,
    round_of,
    stage_of,
)
from asf.agents.artifact_review.render import render_review_markdown
from asf.agents.artifact_review.repair import (
    DEFAULT_MAX_SCHEMA_REPAIRS,
    RepairConfig,
    review_with_repair,
    validate_review_response,
)
from asf.agents.artifact_review.verdict import (
    DEFAULT_BLOCK_ON,
    derive_verdict,
    merge_findings,
)
from asf.agents.base import AgentRuntime, BaseAgent, Issue
from asf.common.constants.workflow import (
    SMALL_SPEC_MAX_CHARS,
    SMALL_SPEC_MAX_REQUIREMENTS,
)
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    Artifact,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from asf.models.errors import ModelGatewayError

__all__ = ["ArtifactReviewAgent", "ArtifactReviewSettings"]

logger = logging.getLogger(__name__)

SEVERITY_ORDER = ("BLOCKER", "MAJOR", "MINOR", "NIT")
MECHANICAL_SUMMARY = (
    "Mechanical checks found blocking problems; the AI review was skipped for this round."
)
SMALL_SPEC_AUTO_APPROVE_SUMMARY = "auto-approved: small spec, mechanical checks passed"


@dataclass(frozen=True)
class _ReviewRecord:
    target: ReviewTarget
    content: ArtifactReviewContent
    text: str
    verdict: str


@dataclass(frozen=True)
class ArtifactReviewSettings:
    prompts: ArtifactReviewPrompts
    model: str | None = None
    parameters: Mapping[str, Any] | None = None
    block_on: tuple[str, ...] = DEFAULT_BLOCK_ON
    max_tasks: int = DEFAULT_MAX_TASKS
    harness: HarnessComponents | None = None
    model_profile: str | None = None
    max_schema_repairs: int = DEFAULT_MAX_SCHEMA_REPAIRS
    fallback_models: tuple[str, ...] = ()


class ArtifactReviewAgent(BaseAgent):
    """Review one SPEC, PLAN or TASK artifact; never writes artifacts."""

    def __init__(self, runtime: AgentRuntime, settings: ArtifactReviewSettings) -> None:
        super().__init__(runtime)
        self._settings = settings
        self._metadata = AgentMetadata(
            id="agent-artifact-review",
            name="Artifact Review Agent",
            type="artifact-review",
            version="1.0.0",
            status="IDLE",
            capabilities=["review-artifacts"],
            configuration=(
                {"modelProfile": settings.model_profile} if settings.model_profile else {}
            ),
        )

    @property
    def metadata(self) -> AgentMetadata:
        return self._metadata

    def _check(self, request: AgentRequest) -> list[Issue]:
        stage = stage_of(request)
        if stage not in STAGE_TYPES:
            return [Issue("input.stage", "input.stage must be one of spec, plan, task")]
        issues: list[Issue] = []
        if round_of(request) < 1:
            issues.append(Issue("input.round", "input.round must be a positive integer"))
        target_type = STAGE_TYPES[stage]
        if len(artifacts_of(request, target_type)) != 1:
            issues.append(Issue("artifacts", f"Exactly one {target_type} artifact is required"))
        for kind in UPSTREAM_TYPES[stage]:
            if len(artifacts_of(request, kind)) != 1:
                issues.append(Issue("artifacts", f"Exactly one {kind} artifact is required"))
        if len(artifacts_of(request, "ARTIFACT_REVIEW")) > 1:
            issues.append(Issue("artifacts", "At most one previous ARTIFACT_REVIEW is permitted"))
        return issues

    def _run(self, request: AgentRequest) -> tuple[Any, list[Artifact]]:
        target = review_target(request)
        upstream = {artifact.type: artifact for artifact in target.upstream}
        mechanical = run_mechanical_checks(
            target.stage, target.artifact, upstream, max_tasks=self._settings.max_tasks
        )
        mechanical = _apply_task_root_checks(request, target, mechanical)
        short_circuit = _short_circuit_content(request, target, mechanical)
        if short_circuit is not None:
            return self._assemble(request, target, short_circuit)
        messages = build_artifact_review_messages(
            prompts=self._settings.prompts,
            request=request,
            target=target,
            harness=self._settings.harness,
        )
        review, response = self._review_with_repair(request, messages)
        previous = _previous_ai_findings(target)
        merged = merge_findings(previous, list(review.findings))
        content = ArtifactReviewContent.model_construct(
            findings=_cap_findings([*mechanical, *merged]),
            summary=review.summary,
        )
        return self._assemble(request, target, content, response)

    def _review_with_repair(
        self, request: AgentRequest, messages: list[ModelMessage]
    ) -> tuple[ArtifactReviewContent, ModelResponse]:
        config = RepairConfig(
            request=request,
            messages=messages,
            primary_model=self._settings.model,
            fallback_models=self._settings.fallback_models,
            max_repairs=self._settings.max_schema_repairs,
        )
        return review_with_repair(
            config,
            lambda msgs, mdl, fb: self._call_model(request, msgs, model=mdl, is_fallback=fb),
        )

    def _call_model(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
        *,
        model: str | None = None,
        is_fallback: bool = False,
    ) -> ModelResponse:
        metadata: dict[str, Any] = {
            "requestId": request.request_id,
            "agentId": self.metadata.id,
            "cachePrefixMessages": 1,
            **tier_metadata(request.context),
        }
        if is_fallback and model is not None and model in self._settings.fallback_models:
            metadata["authorizedFallbackModel"] = model
        try:
            return call_model(
                self._runtime.models,
                ModelRequest(
                    messages=messages,
                    model=model if model is not None else self._settings.model,
                    parameters=dict(self._settings.parameters or {}),
                    metadata=metadata,
                ),
            )
        except ModelGatewayError as exc:
            if exc.code == "LLM_INVALID_RESPONSE":
                raise invalid_response(exc.message, details=exc.details) from None
            raise

    def _assemble(
        self,
        request: AgentRequest,
        target: ReviewTarget,
        content: ArtifactReviewContent,
        response: ModelResponse | None = None,
    ) -> tuple[Any, list[Artifact]]:
        verdict = derive_verdict(
            list(content.findings),
            _block_on_of(request, self._settings.block_on),
            round_number=target.round_number,
        )
        text = render_review_markdown(content, target=target, verdict=verdict)
        if len(text) > MAX_TEXT_CHARS:
            details = diagnostic_details(evidence_for(response)) if response is not None else None
            raise invalid_response(
                "Rendered artifact review exceeds the size limit", details=details
            )
        record = _ReviewRecord(target=target, content=content, text=text, verdict=verdict)
        artifact = self._review_artifact(request, record)
        output = {
            "verdict": verdict,
            "stage": target.stage,
            "round": target.round_number,
            "findings": len(content.findings),
        }
        return output, [artifact]

    def _harness_fingerprint(self) -> str:
        components = self._settings.harness or self._settings.prompts.to_components()
        return fingerprint(components)

    def _review_artifact(self, request: AgentRequest, record: _ReviewRecord) -> Artifact:
        target = record.target
        content = record.content
        payload = content.model_dump(mode="json", by_alias=True, exclude_none=True)
        counts = _open_finding_counts(content.findings)
        return Artifact(
            id=self._runtime.new_id(),
            type="ARTIFACT_REVIEW",
            name="ARTIFACT_REVIEW.json",
            version="1",
            content={"format": "json", "review": payload, "text": record.text},
            created_by=self.metadata.id,
            created_at=self._runtime.clock(),
            metadata={
                **linked_metadata(request, target.artifact),
                "reviewedArtifactId": target.artifact.id,
                "reviewedArtifactVersion": target.artifact.version,
                "stage": target.stage,
                "round": target.round_number,
                "verdict": record.verdict,
                "findingCounts": counts,
                "findingIds": [finding.id for finding in content.findings],
                "harnessFingerprint": self._harness_fingerprint(),
            },
        )


_MAX_MECHANICAL_PREVIEW_ITEMS = 3
_MAX_MECHANICAL_SUMMARY_CHARS = 500


def _apply_task_root_checks(
    request: AgentRequest,
    target: ReviewTarget,
    mechanical: list[Finding],
) -> list[Finding]:
    if target.stage != "task":
        return mechanical
    raw_roots = request.context.get("knownRoots")
    if not isinstance(raw_roots, list):
        return mechanical
    roots = [str(r) for r in raw_roots if isinstance(r, str)]
    return [*mechanical, *check_task_target_roots(target.artifact, roots)]


def _open_finding_counts(findings: list[Finding]) -> dict[str, int]:
    return {
        severity: sum(
            1 for f in findings if f.severity == severity and f.status in ("NEW", "STILL_OPEN")
        )
        for severity in SEVERITY_ORDER
    }


def _mechanical_summary(findings: list[Finding]) -> str:
    blockers = [f"{f.id} ({f.location}): {f.problem}" for f in findings if f.severity == "BLOCKER"]
    detail = "; ".join(blockers[:_MAX_MECHANICAL_PREVIEW_ITEMS])
    if len(blockers) > _MAX_MECHANICAL_PREVIEW_ITEMS:
        detail += f" (+{len(blockers) - _MAX_MECHANICAL_PREVIEW_ITEMS} more)"
    return f"{MECHANICAL_SUMMARY} Failed checks: {detail}"[:_MAX_MECHANICAL_SUMMARY_CHARS]


def _previous_ai_findings(target: ReviewTarget) -> list[Finding]:
    if target.previous is None:
        return []
    # Mechanical findings are recomputed every round; carrying them
    # forward would duplicate them under the same deterministic ids.
    return [finding for finding in target.previous.findings if finding.source == "ai"]


def _block_on_of(request: AgentRequest, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """Per-request blocking severities from the orchestrator, if valid.

    The resolved project configuration travels in the request input
    because the agent's own settings are platform-wide; an unusable
    value falls back to the settings rather than failing the review.
    """
    raw = request.input.get("blockOn")
    if not isinstance(raw, list) or not raw:
        return fallback
    known = ("BLOCKER", "MAJOR", "MINOR", "NIT")
    if any(item not in known for item in raw):
        return fallback
    severities = tuple(dict.fromkeys(raw))
    return ("BLOCKER", *(item for item in severities if item != "BLOCKER"))


def _cap_findings(findings: list[Finding]) -> list[Finding]:
    if len(findings) <= MAX_FINDINGS:
        return findings
    ranked = sorted(range(len(findings)), key=lambda i: SEVERITY_ORDER.index(findings[i].severity))
    keep = sorted(ranked[:MAX_FINDINGS])
    return [findings[i] for i in keep]


def _parse_review(response: ModelResponse, request: AgentRequest) -> ArtifactReviewContent:
    content, reason, details = validate_review_response(response, request)
    if content is not None:
        return content
    raise invalid_response(
        f"Artifact review response does not match the required schema: {reason}",
        details=details,
    )


def _short_circuit_content(
    request: AgentRequest, target: ReviewTarget, mechanical: list[Finding]
) -> ArtifactReviewContent | None:
    if any(finding.severity == "BLOCKER" for finding in mechanical):
        return ArtifactReviewContent(
            findings=mechanical,
            summary=_mechanical_summary(mechanical),
        )
    if _should_auto_approve_small_spec(request, target, mechanical):
        return ArtifactReviewContent(
            findings=[],
            summary=SMALL_SPEC_AUTO_APPROVE_SUMMARY,
        )
    return None


def _should_auto_approve_small_spec(
    request: AgentRequest, target: ReviewTarget, mechanical: list[Finding]
) -> bool:
    if target.stage != "spec" or mechanical:
        return False
    if bool(request.context.get("highRisk")):
        return False
    text = markdown_text(target.artifact)
    if len(text) > SMALL_SPEC_MAX_CHARS:
        return False
    sections = split_sections(text)
    ids = requirement_ids(sections.get("Functional requirements", ""))
    return len(ids) <= SMALL_SPEC_MAX_REQUIREMENTS
