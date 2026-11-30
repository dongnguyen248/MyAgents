from __future__ import annotations

from asf.agents.spec.agent import _build_retry_messages, _retry_note
from asf.contracts.models import ModelMessage

FIRST_TURN = [
    ModelMessage(role="system", content="You are a senior business analyst."),
    ModelMessage(role="user", content="## Requirement\nWrite a spec for word-count."),
]


def test_the_retry_keeps_the_first_prompt_and_appends_a_turn() -> None:
    messages = _build_retry_messages(FIRST_TURN, ["## Scope (in / out)"])

    assert messages[: len(FIRST_TURN)] == FIRST_TURN
    assert [message.role for message in messages[len(FIRST_TURN) :]] == ["user"]


def test_the_retry_names_every_missing_heading_and_forbids_conversation() -> None:
    missing = ["## Scope (in / out)", "## Acceptance criteria"]
    note = _retry_note(missing)

    for heading in missing:
        assert heading in note
    assert "Never ask questions" in note
    assert note.startswith("Yes")


def test_the_first_turn_is_not_mutated() -> None:
    before = list(FIRST_TURN)
    _build_retry_messages(FIRST_TURN, ["## Open questions"])

    assert before == FIRST_TURN
