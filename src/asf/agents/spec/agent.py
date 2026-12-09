from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from asf.agents._shared.harness import HarnessComponents, fingerprint
from asf.agents._shared.map_emit import emit_output_rejected, sections_rejected_label
from asf.agents._shared.model_call import call_model
from asf.agents._shared.model_errors import invalid_response
from asf.agents._shared.reply_text import (
    canonicalize_sections,
    missing_sections,
    unwrap_code_fence,
)
from asf.agents._shared.request_checks import (
    agent_input_limit,
    artifacts_of,
    check_agent_id,
    check_attempt,
    check_language,
    is_positive_version,
)
from asf.agents._shared.response_diagnostics import diagnostic_details, evidence_for
from asf.agents._shared.routing import tier_metadata
from asf.agents.base import AgentRuntime, BaseAgent, Issue
from asf.agents.spec.prompts import (
    SpecPromptContext,
    SpecPrompts,
    SpecTemplate,
    build_spec_messages,
)
from asf.common.constants.limits import MAX_SPEC_INPUT_CHARS
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    Artifact,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelUsage,
)

__all__ = ["MAX_REQUIREMENT_CHARS", "SpecAgent", "SpecSettings"]

logger = logging.getLogger(__name__)

PREVIEW_LIMIT: int = 500

#: The agent id the gateway sends as the conversation key (``user``).
AGENT_ID: str = "agent-spec"


def _log_rejected(attempt: int, missing: list[str], content: str) -> None:
    stripped = content.lstrip()
    off_task = _has_no_heading(content) or not stripped.startswith("# SPEC")
    label = "Spec off-task response" if off_task else "Spec model response rejected"
    logger.warning("%s (attempt %d, chars=%d, missing=%s)", label, attempt, len(content), missing)


#: How much of the rejected reply is echoed back as the assistant turn.
#: A chat-UI bridge repeats the prompt it was given, so the reply can be
#: a whole conversation; the retry only needs enough of it to show the
#: model what it said instead of the document.
REJECTED_ECHO_CHARS: int = 1200


def _retry_note(missing: list[str]) -> str:
    """The follow-up turn that asks for the document a second time."""
    headings = "\n".join(missing)
    return (
        "Yes — draft it here and now. That was the answer to your question, and "
        "the assignment above is a document to write, not a conversation.\n"
        "Reply with the specification only and put each of these headings on its own "
        f"line, exactly as written:\n{headings}\n"
        "Start at the first line with the specification title. Never ask questions, "
        "never request clarification, never describe the prompt back."
    )


def _build_retry_messages(
    messages: list[ModelMessage],
    missing: list[str],
    rejected: str,
) -> list[ModelMessage]:
    """The conversation to send for the second attempt.

    The first prompt stays as it was; the rejected reply is echoed back
    as the assistant turn and followed by one short user turn that
    answers the question the model asked ("shall I draft that SPEC here
    in chat?") instead of repeating the whole assignment.

    Every route through the bridges ends somewhere useful: a chat UI that
    keeps the thread strips the leading assistant turn and sends only the
    answer (muse2api does exactly that), a plain chat-completions API
    sees an ordinary repair turn, and a bridge that had to open a new
    thread still shows the model its own refusal before the instruction.
    """
    echo = rejected.strip()[:REJECTED_ECHO_CHARS]
    turns = [ModelMessage(role="user", content=_retry_note(missing))]
    if echo:
        turns.insert(0, ModelMessage(role="assistant", content=echo))
    return [*messages, *turns]


def _log_retry_shape(
    request: AgentRequest, first: list[ModelMessage], retry: list[ModelMessage]
) -> None:
    """Say what the second attempt actually sends.

    Two identical replies are the signature of a bridge that never showed
    the model the second prompt, so the sizes are logged next to the
    rejection: a retry that is bigger than the first prompt and carries
    more messages did leave this process, and the reply that came back
    unchanged was produced elsewhere.
    """
    first_chars = sum(len(message.content) for message in first)
    retry_chars = sum(len(message.content) for message in retry)
    logger.info(
        "Spec retry prompt: %d messages / %d chars (first attempt %d / %d), conversation=%s:%s",
        len(retry),
        retry_chars,
        len(first),
        first_chars,
        AGENT_ID,
        request.request_id,
    )


#: The system line of the last-resort attempt: a chat assistant that
#: treats the harness prompt as a document to discuss still answers a
#: plain order, so this one carries no harness at all.
DOCUMENT_ORDER_SYSTEM = (
    "You write software specifications. Reply with the markdown document only: "
    "no greeting, no question, no commentary."
)


def _document_order_messages(request: AgentRequest, template: SpecTemplate) -> list[ModelMessage]:
    """A minimal, imperative request for the document.

    The two prompt-shaped attempts name the template, the rules and the
    skills; a chat-UI model reads that as a prompt to discuss and asks
    whether to draft it. This attempt asks for the file the way an
    operator would: the title, the headings, the request.
    """
    headings = "\n".join(template.required_sections)
    requirement = str(request.input.get("requirement", "")).strip()
    return [
        ModelMessage(role="system", content=DOCUMENT_ORDER_SYSTEM),
        ModelMessage(
            role="user",
            content=(
                "Write the specification document for the request below. Reply with the "
                "markdown document only.\n"
                "First line: # SPEC: <short title>\n"
                f"Then these sections, in this order, each heading on its own line:\n{headings}\n"
                f"\nRequest:\n{requirement}"
            ),
        ),
    ]


def _has_no_heading(reply: str) -> bool:
    """True when the reply contains no markdown heading at all."""
    return not any(line.strip().startswith("#") for line in reply.splitlines())


def _total_usage(responses: list[ModelResponse]) -> ModelResponse:
    """The last response, with the usage of every attempt added up."""
    prompt = sum(item.usage.prompt_tokens for item in responses)
    completion = sum(item.usage.completion_tokens for item in responses)
    return responses[-1].model_copy(
        update={"usage": ModelUsage(prompt_tokens=prompt, completion_tokens=completion)}
    )


def _merge_response(first: ModelResponse, second: ModelResponse) -> ModelResponse:
    total_usage = ModelUsage(
        prompt_tokens=first.usage.prompt_tokens + second.usage.prompt_tokens,
        completion_tokens=first.usage.completion_tokens + second.usage.completion_tokens,
    )
    return second.model_copy(update={"usage": total_usage})


# Generous on purpose: users paste whole briefs/test-case documents as
# the requirement. 200k chars matches the task agent's text cap
# (MAX_TASK_TEXT_CHARS); the old 20k cap failed real first runs.
MAX_REQUIREMENT_CHARS: int = MAX_SPEC_INPUT_CHARS


@dataclass(frozen=True)
class SpecSettings:
    prompts: SpecPrompts
    template: SpecTemplate
    model: str | None = None
    parameters: Mapping[str, Any] | None = None
    harness: HarnessComponents | None = None


def _check_requirement(
    request: AgentRequest, limit: int = MAX_SPEC_INPUT_CHARS, model: str | None = None
) -> list[Issue]:
    if "requirement" not in request.input:
        return [Issue("input.requirement", "Missing requirement in input")]
    requirement = request.input["requirement"]
    if not isinstance(requirement, str):
        return [Issue("input.requirement", "input.requirement must be a string")]
    if not requirement.strip():
        return [Issue("input.requirement", "input.requirement must be non-empty")]
    if len(requirement) > limit:
        suffix = f" for model {model}" if model else ""
        message = (
            f"input.requirement is {len(requirement)} characters, "
            f"exceeds maximum length of {limit} characters{suffix}"
        )
        return [Issue("input.requirement", message)]
    return []


def _check_spec_count(request: AgentRequest) -> list[Issue]:
    if len(artifacts_of(request, "SPEC")) > 1:
        return [Issue("artifacts", "At most one artifact of type SPEC is permitted")]
    return []


def _check_revision_feedback(request: AgentRequest) -> list[Issue]:
    if artifacts_of(request, "SPEC") and not request.feedback:
        message = "Reviewer feedback is required when revising a specification"
        return [Issue("feedback", message)]
    return []


def _check_revision_content(request: AgentRequest, index: int) -> list[Issue]:
    spec_art = request.artifacts[index]
    content = spec_art.content
    text = content.get("text") if isinstance(content, dict) else None
    if not isinstance(text, str) or not text.strip():
        message = "SPEC artifact must have inline content mapping with non-empty 'text'"
        return [Issue(f"artifacts[{index}].content.text", message)]
    return []


def _check_revision_version(request: AgentRequest, index: int) -> list[Issue]:
    version = request.artifacts[index].version
    if is_positive_version(version):
        return []
    message = f"SPEC artifact version '{version}' must match '^[1-9][0-9]*$'"
    return [Issue(f"artifacts[{index}].version", message)]


def _check_revision(request: AgentRequest) -> list[Issue]:
    spec_arts = artifacts_of(request, "SPEC")
    if len(spec_arts) != 1:
        return []
    index = request.artifacts.index(spec_arts[0])
    return [
        *_check_revision_feedback(request),
        *_check_revision_content(request, index),
        *_check_revision_version(request, index),
    ]


def _check_orphan_feedback(request: AgentRequest) -> list[Issue]:
    if request.feedback and not artifacts_of(request, "SPEC"):
        message = "feedback provided without a previous SPEC artifact to revise"
        return [Issue("artifacts", message)]
    return []


def _previous_spec(request: AgentRequest) -> Artifact | None:
    spec_arts = artifacts_of(request, "SPEC")
    return spec_arts[0] if len(spec_arts) == 1 else None


def _previous_spec_text(previous: Artifact | None) -> tuple[str, str] | None:
    if previous is None or not isinstance(previous.content, dict):
        return None
    if "text" not in previous.content:
        return None
    return (previous.version, previous.content["text"])


class SpecAgent(BaseAgent):
    """Agent responsible for creating and revising software specifications."""

    def __init__(self, runtime: AgentRuntime, settings: SpecSettings) -> None:
        super().__init__(runtime)
        self._prompts = settings.prompts
        self._template = settings.template
        self._harness = settings.harness
        self._model = settings.model
        self._parameters = dict(settings.parameters or {})
        self._metadata = AgentMetadata(
            id="agent-spec",
            name="Specification Agent",
            type="spec",
            version="1.0.0",
            status="IDLE",
            capabilities=["write-spec", "revise-spec"],
            configuration={},
        )

    @property
    def metadata(self) -> AgentMetadata:
        return self._metadata

    def _compute_revision_count(self, request: AgentRequest) -> int:
        spec_arts = artifacts_of(request, "SPEC")
        if spec_arts:
            try:
                return int(spec_arts[0].version)
            except (ValueError, TypeError):
                return 0
        return 0

    def _check(self, request: AgentRequest) -> list[Issue]:
        agent_id_message = f"agentId '{request.agent_id}' does not match '{self.metadata.id}'"
        limit = agent_input_limit(MAX_SPEC_INPUT_CHARS, self._model, self._parameters)
        validators = [
            lambda: check_agent_id(request, self.metadata.id, agent_id_message),
            lambda: _check_requirement(request, limit=limit, model=self._model),
            lambda: check_language(request, "input.language must be a non-empty string"),
            lambda: _check_spec_count(request),
            lambda: _check_revision(request),
            lambda: _check_orphan_feedback(request),
            lambda: check_attempt(request),
        ]
        return [issue for validate in validators for issue in validate()]

    def _run(self, request: AgentRequest) -> tuple[dict[str, Any], list[Artifact]]:
        previous = _previous_spec(request)
        messages = self._build_messages(request, previous)
        reply, response = self._obtain_valid_reply(request, messages)
        return self._assemble(request, previous, reply, response)

    def _obtain_valid_reply(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
    ) -> tuple[str, ModelResponse]:
        reply, response, missing = self._execute_turn(request, messages)
        responses = [response]
        if not missing:
            return reply, response
        self._reject(1, request, missing, response)

        retry = _build_retry_messages(messages, missing, response.content)
        _log_retry_shape(request, messages, retry)
        reply, response, missing = self._execute_turn(request, retry, repairs_attempted=1)
        responses.append(response)
        if not missing:
            return reply, _total_usage(responses)

        _log_rejected(2, missing, response.content)
        if _has_no_heading(reply):
            reply, missing = self._ask_plainly(request, responses)
            if not missing:
                return reply, _total_usage(responses)
        raise invalid_response(
            f"Model response is missing required template sections: {missing}",
            details=diagnostic_details(
                evidence_for(response, repairs_attempted=len(responses) - 1),
                {"missingSections": missing},
            ),
        )

    def _ask_plainly(
        self, request: AgentRequest, responses: list[ModelResponse]
    ) -> tuple[str, list[str]]:
        """Last-resort attempt: one plain order instead of the harness prompt.

        A model that answered the two prompt-shaped attempts with a
        question still writes the document when it is asked for the file
        the way an operator would (see ``_document_order_messages``).
        """
        logger.info(
            "Spec reply carried no markdown heading; asking for the document "
            "in one plain order (%d headings)",
            len(self._template.required_sections),
        )
        order = _document_order_messages(request, self._template)
        reply, response, missing = self._execute_turn(request, order, repairs_attempted=2)
        responses.append(response)
        return reply, missing

    def _reject(
        self,
        attempt: int,
        request: AgentRequest,
        missing: list[str],
        response: ModelResponse,
    ) -> None:
        """Log a rejection and pulse the map once per step.

        The pulse is the operator's "the model is being asked again"
        marker; the later attempts only add log lines, so one step never
        shows two pulses.
        """
        _log_rejected(attempt, missing, response.content)
        emit_output_rejected(
            request,
            sections_rejected_label(
                len(missing), len(self._template.required_sections), retrying=True
            ),
        )

    def _execute_turn(
        self,
        request: AgentRequest,
        messages: list[ModelMessage],
        repairs_attempted: int = 0,
    ) -> tuple[str, ModelResponse, list[str]]:
        response = call_model(self._runtime.models, self._model_request(request, messages))
        reply, missing = self._extract_reply(response, repairs_attempted)
        return reply, response, missing

    def _extract_reply(
        self, response: ModelResponse, repairs_attempted: int = 0
    ) -> tuple[str, list[str]]:
        reply = unwrap_code_fence(response.content.strip())
        if not reply:
            evidence = evidence_for(response, repairs_attempted=repairs_attempted)
            raise invalid_response(
                "Model returned an empty response", details=diagnostic_details(evidence)
            )
        required = self._template.required_sections
        reply = canonicalize_sections(reply, required)
        return reply, missing_sections(reply, required)

    def _build_messages(
        self, request: AgentRequest, previous: Artifact | None
    ) -> list[ModelMessage]:
        context = SpecPromptContext(
            prompts=self._prompts,
            template=self._template,
            requirement=request.input["requirement"].strip(),
            language=request.input.get("language"),
            project_context=request.context.get("project"),
            previous_spec=_previous_spec_text(previous),
            feedback=request.feedback,
            harness=self._harness,
        )
        return build_spec_messages(context)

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

    def _checked_reply(self, response: ModelResponse) -> str:
        reply, missing = self._extract_reply(response)
        if missing:
            raise invalid_response(
                f"Model response is missing required template sections: {missing}",
                details=diagnostic_details(evidence_for(response), {"missingSections": missing}),
            )
        return reply

    def _assemble(
        self,
        request: AgentRequest,
        previous: Artifact | None,
        reply: str,
        response: ModelResponse,
    ) -> tuple[dict[str, Any], list[Artifact]]:
        is_revision = previous is not None
        version = str(int(previous.version) + 1) if previous is not None else "1"
        art_metadata = self._artifact_metadata(request, previous, response)
        artifact = Artifact(
            id=self._runtime.new_id(),
            type="SPEC",
            name="SPEC.md",
            version=version,
            content={"format": "markdown", "text": reply},
            created_by=self.metadata.id,
            created_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            metadata=art_metadata,
        )
        summary = "Specification revised" if is_revision else "Specification created"
        output = {"summary": summary, "artifactId": artifact.id, "version": version}
        return output, [artifact]

    def _harness_fingerprint(self) -> str:
        components = self._harness or self._prompts.to_components()
        return fingerprint(components)

    def _artifact_metadata(
        self,
        request: AgentRequest,
        previous: Artifact | None,
        response: ModelResponse,
    ) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "template": "spec",
            "harnessFingerprint": self._harness_fingerprint(),
            "model": response.model,
            "usage": {
                "promptTokens": response.usage.prompt_tokens,
                "completionTokens": response.usage.completion_tokens,
            },
        }
        if previous is not None:
            metadata["revisionOf"] = previous.id
        language = request.input.get("language")
        if isinstance(language, str) and language.strip():
            metadata["language"] = language
        return metadata
