from __future__ import annotations

from asf.agents.spec.agent import _build_retry_messages, _log_retry_shape, _retry_note
from asf.contracts.models import AgentRequest, ModelMessage

FIRST_TURN = [
    ModelMessage(role="system", content="You are a senior business analyst."),
    ModelMessage(role="user", content="## Requirement\nWrite a spec for word-count."),
]


def test_the_retry_keeps_the_first_prompt_and_appends_a_turn() -> None:
    messages = _build_retry_messages(FIRST_TURN, ["## Scope (in / out)"], "Shall I draft it?")

    assert messages[: len(FIRST_TURN)] == FIRST_TURN
    assert [message.role for message in messages[len(FIRST_TURN) :]] == ["assistant", "user"]
    assert messages[-2].content == "Shall I draft it?"


def test_a_long_refusal_is_echoed_only_as_far_as_it_stays_useful() -> None:
    messages = _build_retry_messages(FIRST_TURN, ["## Open questions"], "x" * 5000)

    assert len(messages[-2].content) == 1200


def test_the_retry_names_every_missing_heading_and_forbids_conversation() -> None:
    missing = ["## Scope (in / out)", "## Acceptance criteria"]
    note = _retry_note(missing)

    for heading in missing:
        assert heading in note
    assert "Never ask questions" in note
    assert note.startswith("Yes")


def test_the_retry_size_is_logged_so_a_stale_reply_is_visible(caplog) -> None:
    retry = _build_retry_messages(FIRST_TURN, ["## Open questions"], "Shall I draft it?")

    request = AgentRequest(
        agent_id="agent-spec",
        request_id="req-42",
        task_id="t-1",
        project_id="p-1",
        workflow_id="w-1",
        input={"requirement": "x"},
    )

    with caplog.at_level("INFO", logger="asf.agents.spec.agent"):
        _log_retry_shape(request, FIRST_TURN, retry)

    assert "4 messages" in caplog.text
    assert "first attempt 2" in caplog.text
    assert "conversation=agent-spec:req-42" in caplog.text


def test_the_first_turn_is_not_mutated() -> None:
    before = list(FIRST_TURN)
    _build_retry_messages(FIRST_TURN, ["## Open questions"], "Do you want me to draft it?")

    assert before == FIRST_TURN
