"""Section detection in model replies: the template spellings a provider
actually returns must all count as the same section."""

from asf.agents._shared.reply_text import (
    canonicalize_sections,
    missing_sections,
    section_title,
    unwrap_code_fence,
)

REQUIRED = [
    "## Background / Goal",
    "## Scope (in / out)",
    "## Acceptance criteria",
]


def test_an_exactly_formatted_reply_has_no_missing_sections() -> None:
    reply = "\n".join(REQUIRED) + "\n\nText."
    assert missing_sections(reply, REQUIRED) == []
    assert canonicalize_sections(reply, REQUIRED) == reply


def test_a_deeper_heading_level_still_names_its_section() -> None:
    reply = "### Background / Goal\n\n### Scope (in / out)\n\n### Acceptance criteria"
    assert missing_sections(reply, REQUIRED) == []


def test_numbering_and_emphasis_do_not_hide_a_section() -> None:
    reply = "## 1. Background / Goal\n\n**Scope (in / out)**\n\n## Acceptance criteria:"
    assert missing_sections(reply, REQUIRED) == []


def test_a_closing_hash_run_and_trailing_colon_are_tolerated() -> None:
    reply = "## Background / Goal ##\n#### Scope (in / out)\n## Acceptance criteria —"
    assert missing_sections(reply, REQUIRED) == []


def test_inner_spacing_is_folded_while_case_is_still_a_mismatch() -> None:
    reply = "## Background /  Goal\n## scope (in / out)\n## Acceptance criteria"
    assert missing_sections(reply, REQUIRED) == ["## Scope (in / out)"]


def test_a_reply_without_the_sections_reports_them_in_template_order() -> None:
    reply = "Here is a spec I wrote for you.\n\nIt has prose but no headings."
    assert missing_sections(reply, REQUIRED) == REQUIRED


def test_a_prose_line_that_merely_mentions_a_section_does_not_count() -> None:
    reply = "## Background / Goal\n\nWe discussed Background / Goal above.\n"
    assert missing_sections(reply, REQUIRED) == REQUIRED[1:]


def test_canonicalizing_rewrites_every_recognised_heading() -> None:
    reply = (
        "Some preamble.\n\n### 1. Background / Goal\n\n"
        "**Scope (in / out)**:\n\nA. Acceptance criteria:"
    )
    assert canonicalize_sections(reply, REQUIRED) == (
        "Some preamble.\n\n## Background / Goal\n\n## Scope (in / out)\n\n## Acceptance criteria"
    )


def test_canonicalizing_leaves_unknown_lines_alone() -> None:
    reply = "# Not a template section\n## Background / Goal\nplain text"
    assert canonicalize_sections(reply, REQUIRED) == (
        "# Not a template section\n## Background / Goal\nplain text"
    )


def test_a_fenced_reply_is_unwrapped_before_the_sections_are_read() -> None:
    raw = "```markdown\n" + "\n".join(REQUIRED) + "\n```"
    reply = unwrap_code_fence(raw)
    assert missing_sections(reply, REQUIRED) == []


def test_titles_are_compared_after_normalisation() -> None:
    assert section_title("## 3.2  Scope (in / out):") == section_title("Scope (in / out)")


def test_the_canonical_form_is_idempotent() -> None:
    once = canonicalize_sections("### 1. Background / Goal", REQUIRED)
    assert canonicalize_sections(once, REQUIRED) == once == "## Background / Goal"


def test_spacing_inside_a_title_is_optional() -> None:
    reply = "## Background/Goal\n## Scope (in/out)\n## Acceptance criteria"
    assert missing_sections(reply, REQUIRED) == []
    assert canonicalize_sections(reply, REQUIRED).splitlines()[:2] == [
        "## Background / Goal",
        "## Scope (in / out)",
    ]
