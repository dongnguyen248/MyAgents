"""Small text helpers for model replies, shared by the text agents."""

from __future__ import annotations

import re
from collections.abc import Sequence

_MIN_FENCE_LINES = 2

#: An ATX heading: up to three spaces, one to six ``#``, the text, an
#: optional closing run of ``#`` (``## Title ##``).
_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")

#: A line that is nothing but a bold run: ``**Background / Goal**``.
_BOLD = re.compile(r"^ {0,3}\*\*(.+?)\*\*[ \t]*:?[ \t]*$")

#: Leading list or section numbering: ``1.``, ``2)``, ``1.2``, ``A.``, ``-``.
_NUMBERING = re.compile(r"^(?:[-*+][ \t]+)?\(?(?:\d{1,2}(?:\.\d{1,2})*|[A-Za-z])[ .)]+")

_EMPHASIS = re.compile(r"[*_`]+")

#: Punctuation models wrap or trail a hand-written title with.
_EDGE = " #\t:：–—-"


def unwrap_code_fence(reply: str) -> str:
    """Remove one wrapping ``` fence from a reply, if it has one."""
    if not (reply.startswith("```") and reply.endswith("```")):
        return reply
    lines = reply.splitlines()
    if len(lines) >= _MIN_FENCE_LINES and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return reply


def section_title(text: str) -> str:
    """The comparable form of a section title.

    Providers differ in how they render a heading: ``## Title``,
    ``### Title``, ``## 1. Title``, ``**Title**``, ``Title:``,
    ``## Title ##``. All of them name the same section, so titles are
    compared without hashes, numbering, emphasis or surrounding
    punctuation, and with runs of whitespace collapsed. Case still
    matters: the template's spelling is the contract, and a reply that
    renames a section is what the retry is for.
    """
    title = _EMPHASIS.sub("", text).strip(_EDGE)
    title = _NUMBERING.sub("", title).strip(_EDGE)
    return " ".join(title.split())


def _heading_title(line: str) -> str | None:
    """The normalised title when `line` is heading-shaped, else None."""
    atx = _ATX.match(line)
    if atx is not None:
        return section_title(atx.group(2))
    bold = _BOLD.match(line)
    return section_title(bold.group(1)) if bold is not None else None


def _spaceless(title: str) -> str:
    """The title with every space gone, so ``Background/Goal`` also matches."""
    return "".join(title.split())


def _required_titles(required: Sequence[str]) -> dict[str, str]:
    """Both normalised spellings of each title -> the template's spelling."""
    titles: dict[str, str] = {}
    for section in required:
        display = section.strip().lstrip("#").strip()
        key = section_title(section)
        titles[key] = display
        titles[_spaceless(key)] = display
    return titles


def _matched_title(line: str, titles: dict[str, str]) -> str | None:
    """The template title this line introduces, or None.

    A markdown heading in any level, a bold-only line and a plain line
    that is exactly the title all count; prose lines never do. Spacing
    inside a title is optional (``Scope (in/out)`` names the same
    section as ``Scope (in / out)``), the words and their case are not.
    """
    heading = _heading_title(line)
    candidate = heading if heading is not None else section_title(line)
    return titles.get(candidate) or titles.get(_spaceless(candidate))


def missing_sections(reply: str, required: Sequence[str]) -> list[str]:
    """The template sections `reply` never introduces, in template order."""
    titles = _required_titles(required)
    found = {
        title
        for line in reply.splitlines()
        for title in [_matched_title(line, titles)]
        if title is not None
    }
    return [section for section in required if titles[section_title(section)] not in found]


def canonicalize_sections(reply: str, required: Sequence[str]) -> str:
    """Rewrite recognised section titles as canonical ``## Title`` lines.

    The reply is otherwise untouched: the agents store and render it,
    and a section the model spelled ``**Background / Goal**`` or
    ``### 1. Background / Goal`` reads as a section there too. A line
    that introduces no template section is left exactly as it came.
    """
    titles = _required_titles(required)
    lines = [
        f"## {title}" if (title := _matched_title(line, titles)) is not None else line
        for line in reply.splitlines()
    ]
    return "\n".join(lines)
