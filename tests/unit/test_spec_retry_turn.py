from __future__ import annotations

from asf.agents.spec.agent import _build_retry_messages, _retry_note
from asf.contracts.models import ModelMessage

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


def test_the_first_turn_is_not_mutated() -> None:
    before = list(FIRST_TURN)
    _build_retry_messages(FIRST_TURN, ["## Open questions"], "Do you want me to draft it?")

    assert before == FIRST_TURN
