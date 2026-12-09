from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from asf.agents._shared.harness import HarnessComponents, fingerprint
from asf.agents._shared.map_emit import emit_output_rejected, sections_rejected_label
from asf.agents._shared.model_call import call_model
from asf.agents._shared.model_errors import invalid_response
from asf.agents._shared.off_task_retry import (
    build_off_task_retry_messages,
    has_no_heading,
    is_off_task_reply,
    log_off_task,
    off_task_details,
    plain_order_messages,
    sum_response_usage,
)
from asf.agents._shared.reply_text import (
    canonicalize_sections,
    missing_sections,
    unwrap_code_fence,
)
from asf.agents._shared.request_checks import (
    agent_input_limit,
    artifacts_of,
    check_agent_id,
    check_artifact_types,
    check_attempt,
    check_language,
    check_orphan_feedback,
    check_required_artifact,
    check_revision_artifact,
)
from asf.agents._shared.response_diagnostics import diagnostic_details, evidence_for
from asf.agents._shared.routing import tier_metadata
from asf.agents.base import AgentRuntime, BaseAgent, Issue
from asf.agents.plan.linked_spec import linked_spec_issues, stamp_linked_spec
from asf.agents.plan.prompts import (
    MilestoneValidationError,
    PlanPromptContext,
    PlanPrompts,
    PlanTemplate,
    build_plan_messages,
    validate_milestones,
)
from asf.common.constants.limits import MAX_PLAN_INPUT_CHARS
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    Artifact,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)

__all__ = ["MAX_PLAN_CHARS", "PlanAgent", "PlanSettings"]

MAX_PLAN_CHARS: int = MAX_PLAN_INPUT_CHARS

_ALLOWED_TYPES = {"SPEC", "PLAN"}


@dataclass(frozen=True)
class PlanSettings:
    prompts: PlanPrompts
    template: PlanTemplate
    model: str | None = None
    parameters: Mapping[str, Any] | None = None
    harness: HarnessComponents | None = None


def _check_requirement_absent(request: AgentRequest) -> list[Issue]:
    if "requirement" not in request.input:
        return []
    message = (
        "input.requirement must not be present for PlanAgent; "
        "SPEC artifact provides the requirement"
    )
    return [Issue("input.requirement", message)]


def _check_content_size(
    request: AgentRequest, limit: int = MAX_PLAN_INPUT_CHARS, model: str | None = None
) -> list[Issue]:
    total = 0
    for artifact in request.artifacts:
        if artifact.type not in _ALLOWED_TYPES:
            continue
        if isinstance(artifact.content, dict) and isinstance(artifact.content.get("text"), str):
            total += len(artifact.content["text"])
    if total > limit:
        suffix = f" for model {model}" if model else ""
        message = f"Combined SPEC+PLAN content is {total} characters, exceeds limit {limit}{suffix}"
        return [Issue("artifacts", message)]
    return []


def _previous_plan(request: AgentRequest) -> Artifact | None:
    plan_arts = artifacts_of(request, "PLAN")
    return plan_arts[0] if len(plan_arts) == 1 else None


def _previous_plan_text(previous: Artifact | None) -> tuple[str, str] | None:
    if previous is None or not isinstance(previous.content, dict):
        return None
    if "text" not in previous.content:
        return None
    return (previous.version, previous.content["text"])


def _is_conversational_model(gateway: Any) -> bool:
    seen: set[int] = set()
    current = gateway
    while current is not None and id(current) not in seen:
        if getattr(current, "is_conversational", False):
            return True
        seen.add(id(current))
        current = (
            getattr(current, "_inner", None)
            or getattr(current, "inner", None)
            or getattr(current, "_gateway", None)
            or getattr(current, "_models", None)
        )
    return False


def _plan_followup_note(missing: list[str]) -> str:
    headings = "\n".join(missing)
    return (
        "Please update the plan to include these missing sections:\n"
        f"{headings}\n"
        "Output only the complete markdown document."
    )


def _spec_text_of(spec_art: Artifact) -> str:
    if isinstance(spec_art.content, dict):
        return str(spec_art.content.get("text") or "")
    return ""


def _missing_in_reply(raw: str, spec_art: Artifact, required: list[str]) -> list[str]:
    if not raw:
        return list(required)
    stamped = canonicalize_sections(stamp_linked_spec(raw, spec_art), required)
    return missing_sections(stamped, required)


class PlanAgent(BaseAgent):
    """Agent responsible for creating and revising implementation plans."""

    def __init__(self, runtime: AgentRuntime, settings: PlanSettings) -> None:
        super().__init__(runtime)
        self._prompts = settings.prompts
        self._template = settings.template
        self._harness = settings.harness
        self._model = settings.model
        self._parameters = dict(settings.parameters or {})
        self._metadata = AgentMetadata(
            id="agent-plan",
            name="Planning Agent",
            type="plan",
            version="1.0.0",
            status="IDLE",
            capabilities=["write-plan", "revise-plan"],
            configuration={},
        )

    @property
    def metadata(self) -> AgentMetadata:
        return self._metadata

    def _compute_revision_count(self, request: AgentRequest) -> int:
        """Computes revision count from the PLAN artifact version."""
        plan_arts = artifacts_of(request, "PLAN")
        if plan_arts:
            try:
                return int(plan_arts[0].version)
            except (ValueError, TypeError):
                return 0
        return 0

    def _check(self, request: AgentRequest) -> list[Issue]:
        agent_id_message = f"agentId '{request.agent_id}' does not match '{self.metadata.id}'"
        revision_message = "Reviewer feedback is required when revising a plan"
        limit = agent_input_limit(MAX_PLAN_INPUT_CHARS, self._model, self._parameters)
        validators = [
            lambda: check_agent_id(request, self.metadata.id, agent_id_message),
            lambda: _check_requirement_absent(request),
            lambda: check_language(request, "input.language must be a non-empty string"),
            lambda: check_required_artifact(request, "SPEC"),
            lambda: check_revision_artifact(request, "PLAN", revision_message),
            lambda: check_orphan_feedback(request, "PLAN"),
            lambda: check_artifact_types(request, _ALLOWED_TYPES),
            lambda: check_attempt(request),
            lambda: _check_content_size(request, limit=limit, model=self._model),
        ]
        return [issue for validate in validators for issue in validate()]

    def _run(self, request: AgentRequest) -> tuple[dict[str, Any], list[Artifact]]:
        spec_art = artifacts_of(request, "SPEC")[0]
        previous = _previous_plan(request)
        messages = self._build_messages(request, spec_art, previous)
        response, reply = self._obtain_reply(request, messages, spec_art)
        metadata = self._artifact_metadata(request, spec_art, previous, response)
        return self._assemble(previous, reply, metadata)

    def _obtain_conversational(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
        spec_art: Artifact,
        first_resp: ModelResponse,
    ) -> tuple[ModelResponse, str]:
        req_secs = self._template.required_sections
        raw = unwrap_code_fence(first_resp.content.strip())
        missing = _missing_in_reply(raw, spec_art, req_secs) if raw else []
        if not missing:
            return first_resp, self._checked_reply(request, first_resp, spec_art)
        emit_output_rejected(
            request, sections_rejected_label(len(missing), len(req_secs), retrying=True)
        )
        retry_msgs = [
            *messages,
            ModelMessage(role="assistant", content=raw[:400]),
            ModelMessage(role="user", content=_plan_followup_note(missing)),
        ]
        retry_resp = call_model(self._runtime.models, self._model_request(request, retry_msgs))
        return retry_resp, self._checked_reply(request, retry_resp, spec_art)

    def _obtain_reply(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
        spec_art: Artifact,
    ) -> tuple[ModelResponse, str]:
        response = call_model(self._runtime.models, self._model_request(request, messages))
        if _is_conversational_model(self._runtime.models):
            return self._obtain_conversational(request, messages, spec_art, response)
        return self._recover_off_task(request, messages, spec_art, response)

    def _recover_off_task(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
        spec_art: Artifact,
        response: ModelResponse,
    ) -> tuple[ModelResponse, str]:
        req_secs = self._template.required_sections
        raw = unwrap_code_fence(response.content.strip())
        missing = _missing_in_reply(raw, spec_art, req_secs) if raw else []
        if not missing or not is_off_task_reply(raw, missing, req_secs):
            return response, self._checked_reply(request, response, spec_art)
        log_off_task(self.metadata.id, 1, response.content)
        emit_output_rejected(
            request, sections_rejected_label(len(missing), len(req_secs), retrying=True)
        )
        retry_msgs = build_off_task_retry_messages(messages, missing, response.content)
        resp2 = call_model(self._runtime.models, self._model_request(request, retry_msgs))
        raw2 = unwrap_code_fence(resp2.content.strip())
        missing2 = _missing_in_reply(raw2, spec_art, req_secs)
        if not missing2:
            return sum_response_usage([response, resp2]), self._checked_reply(
                request, resp2, spec_art
            )
        return self._plain_ask_or_fail(request, spec_art, [response, resp2], (raw2, missing2))

    def _plain_ask_or_fail(
        self,
        request: AgentRequest,
        spec_art: Artifact,
        responses: list[ModelResponse],
        last_state: tuple[str, list[str]],
    ) -> tuple[ModelResponse, str]:
        raw, missing = last_state
        req_secs = self._template.required_sections
        if is_off_task_reply(raw, missing, req_secs) and has_no_heading(raw, prefix="# PLAN:"):
            log_off_task(self.metadata.id, 2, responses[-1].content)
            plain_msgs = plain_order_messages(
                "implementation plan", "# PLAN: <short title>", req_secs, _spec_text_of(spec_art)
            )
            resp3 = call_model(self._runtime.models, self._model_request(request, plain_msgs))
            responses.append(resp3)
            raw = unwrap_code_fence(resp3.content.strip())
            missing = _missing_in_reply(raw, spec_art, req_secs)
            if not missing:
                return sum_response_usage(responses), self._checked_reply(request, resp3, spec_art)
        raise invalid_response(
            f"Model response is missing required template sections: {missing}",
            details=diagnostic_details(
                evidence_for(responses[-1], repairs_attempted=len(responses) - 1),
                {"missingSections": missing, **off_task_details(raw)},
            ),
        )

    def _build_messages(
        self,
        request: AgentRequest,
        spec_art: Artifact,
        previous: Artifact | None,
    ) -> list[ModelMessage]:
        context = PlanPromptContext(
            prompts=self._prompts,
            template=self._template,
            spec_artifact=spec_art.to_contract(),
            language=request.input.get("language"),
            project_context=request.context.get("project"),
            previous_plan=_previous_plan_text(previous),
            feedback=request.feedback,
            harness=self._harness,
        )
        return build_plan_messages(context)

    def _model_request(self, request: AgentRequest, messages: list[ModelMessage]) -> ModelRequest:
        return ModelRequest(
            messages=messages,
            parameters=dict(self._parameters),
            model=self._model,
            metadata={
                "agentId": self.metadata.id,
                "requestId": request.request_id,
                "cachePrefixMessages": 1,
                **tier_metadata(request.context),
            },
        )

    def _checked_reply(
        self, request: AgentRequest, response: ModelResponse, spec_art: Artifact
    ) -> str:
        reply = unwrap_code_fence(response.content.strip())
        if not reply:
            raise invalid_response(
                "Model returned an empty response",
                details=diagnostic_details(evidence_for(response)),
            )
        reply = stamp_linked_spec(reply, spec_art)
        reply = canonicalize_sections(reply, self._template.required_sections)
        self._require_sections(request, reply, response)
        self._require_milestones(reply, response)
        self._require_linked_spec(reply, spec_art, response)
        return reply

    def _require_sections(self, request: AgentRequest, reply: str, response: ModelResponse) -> None:
        missing = missing_sections(reply, self._template.required_sections)
        if missing:
            emit_output_rejected(
                request,
                sections_rejected_label(
                    len(missing), len(self._template.required_sections), retrying=False
                ),
            )
            raise invalid_response(
                f"Model response is missing required template sections: {missing}",
                details=diagnostic_details(evidence_for(response), {"missingSections": missing}),
            )

    def _require_milestones(self, reply: str, response: ModelResponse) -> None:
        try:
            validate_milestones(reply)
        except MilestoneValidationError as error:
            raise invalid_response(
                "Model response has invalid milestone structure",
                details=diagnostic_details(
                    evidence_for(response), {"milestoneIssues": error.issues}
                ),
            ) from None

    def _require_linked_spec(self, reply: str, spec_art: Artifact, response: ModelResponse) -> None:
        issues = linked_spec_issues(reply, spec_art)
        if issues:
            raise invalid_response(
                "Model response has invalid Linked SPEC section",
                details=diagnostic_details(evidence_for(response), {"linkedSpecIssues": issues}),
            )

    def _assemble(
        self,
        previous: Artifact | None,
        reply: str,
        metadata: dict[str, Any],
    ) -> tuple[dict[str, Any], list[Artifact]]:
        version = str(int(previous.version) + 1) if previous is not None else "1"
        artifact = Artifact(
            id=self._runtime.new_id(),
            type="PLAN",
            name="PLAN.md",
            version=version,
            content={"format": "markdown", "text": reply},
            created_by=self.metadata.id,
            created_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            metadata=metadata,
        )
        summary = "Plan revised" if previous is not None else "Plan created"
        output = {"summary": summary, "artifactId": artifact.id, "version": version}
        return output, [artifact]

    def _harness_fingerprint(self) -> str:
        components = self._harness or self._prompts.to_components()
        return fingerprint(components)

    def _artifact_metadata(
        self,
        request: AgentRequest,
        spec_art: Artifact,
        previous: Artifact | None,
        response: ModelResponse,
    ) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "template": "plan",
            "harnessFingerprint": self._harness_fingerprint(),
            "model": response.model,
            "usage": {
                "promptTokens": response.usage.prompt_tokens,
                "completionTokens": response.usage.completion_tokens,
            },
            "specArtifactId": spec_art.id,
            "specVersion": spec_art.version,
        }
        if previous is not None:
            metadata["revisionOf"] = previous.id
        language = request.input.get("language")
        if isinstance(language, str) and language.strip():
            metadata["language"] = language
        return metadata

    @staticmethod
    def _validate_linked_spec_section(reply: str, spec_art: Artifact) -> list[str]:
        """Validate that the 'Linked SPEC' section in the LLM output matches
        the input SPEC artifact.

        Returns a list of issue strings (empty if valid).
        """
        return linked_spec_issues(reply, spec_art)
