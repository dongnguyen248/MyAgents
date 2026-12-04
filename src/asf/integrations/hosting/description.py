"""Structured PR/MR descriptions for change requests ASF opens.

Implements the repo's PR/MR description rule (see the "Pull
Request / Merge Request description" section of the root
``AGENTS.md``): a description is built from structured fields by
``render_description`` and checked by the pure
``validate_description`` before anything is opened. A description
with problems must never reach the provider.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from asf.tools.changeset import ChangeSet

__all__ = [
    "SECTION_HEADINGS",
    "ChangeRequestDescription",
    "ChangeRequestInfo",
    "build_change_request_text",
    "change_request_description",
    "render_description",
    "test_commands_of",
    "validate_description",
]

SECTION_HEADINGS = (
    "## What",
    "## Why",
    "## How",
    "## Verification",
    "## Risk & Rollback",
    "## Context",
)

_HEADING_PREFIX = "## "
_PLACEHOLDER_TOKENS = ("TODO", "TBD")
_GROUP_HOW_THRESHOLD = 20
_OPERATION_VERBS = {"create": "created", "modify": "modified", "delete": "deleted"}


@dataclass(frozen=True)
class ChangeRequestDescription:
    """The structured fields a PR/MR description is rendered from."""

    summary: str
    changes: tuple[str, ...]
    why: str
    how: tuple[str, ...]
    verification: tuple[str, ...]
    risk: str
    blast_radius: str
    rollback: str
    security_impact: str = "none"
    resolves: str = "None"
    relates_to: str = "None"
    adr: str = "None"


@dataclass(frozen=True)
class TestSkip:
    """One recorded test skip: who skipped, why, and for which item."""

    __test__ = False

    operator: str
    reason: str
    item_id: str = ""


@dataclass(frozen=True)
class ChangeRequestInfo:
    """What the hosting action knows when it opens a change request."""

    title: str
    task_id: str
    run_id: str
    branch: str
    base_branch: str
    test_commands: tuple[str, ...] = ()
    test_skips: tuple[TestSkip, ...] = ()
    excluded_files: tuple[str, ...] = ()


def render_description(fields: ChangeRequestDescription) -> str:
    """Render the six required sections, in the required order."""
    lines = [
        "## What",
        fields.summary,
        "",
        *_bullets(fields.changes),
        "",
        "## Why",
        fields.why,
        "",
        "## How",
        *_bullets(fields.how),
        "",
        "## Verification",
        *_bullets(fields.verification),
        "",
        *_risk_lines(fields),
        "## Context",
        f"Resolves: {fields.resolves}",
        f"Relates to: {fields.relates_to}",
        f"ADR/RFC: {fields.adr}",
    ]
    return "\n".join(lines) + "\n"


def _risk_lines(fields: ChangeRequestDescription) -> list[str]:
    return [
        "## Risk & Rollback",
        fields.risk,
        "",
        f"Security impact: {fields.security_impact}",
        "",
        f"Blast radius: {fields.blast_radius}",
        "",
        f"Rollback: {fields.rollback}",
        "",
    ]


def _bullets(lines: tuple[str, ...]) -> list[str]:
    return [f"- {line}" for line in lines]


def validate_description(text: str) -> list[str]:
    """Return the description's problems ([] means it may be opened).

    Pure and deterministic: heading presence, duplication and
    order; empty sections; leftover placeholders or HTML comments;
    TODO/TBD; a Verification section that neither quotes a command
    nor states what was not run; a Risk & Rollback section with no
    "Security impact:" line; and any other level-2 heading
    (bot-summary sections are not allowed).
    """
    problems: list[str] = []
    headings = _headings(text)
    problems.extend(_heading_problems(headings))
    problems.extend(_section_problems(text, headings))
    if "<!--" in text:
        problems.append("leftover HTML comment")
    for token in _PLACEHOLDER_TOKENS:
        if re.search(rf"\b{token}\b", text):
            problems.append(f"leftover placeholder: {token}")
    return problems


def _headings(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.startswith(_HEADING_PREFIX)]


def _heading_problems(headings: list[str]) -> list[str]:
    problems: list[str] = []
    for heading in SECTION_HEADINGS:
        count = headings.count(heading)
        if count == 0:
            problems.append(f"missing heading: {heading}")
        elif count > 1:
            problems.append(f"duplicated heading: {heading}")
    for heading in headings:
        if heading not in SECTION_HEADINGS:
            problems.append(f"unexpected heading (bot-summary sections are not allowed): {heading}")
    return problems + _order_problems(headings)


def _order_problems(headings: list[str]) -> list[str]:
    present = [heading for heading in headings if heading in SECTION_HEADINGS]
    expected = [heading for heading in SECTION_HEADINGS if heading in present]
    return ["headings out of order"] if present != expected else []


def _section_problems(text: str, headings: list[str]) -> list[str]:
    problems: list[str] = []
    bodies = _section_bodies(text)
    for heading in SECTION_HEADINGS:
        if heading in headings and not bodies.get(heading, "").strip():
            problems.append(f"empty section: {heading}")
    verification = bodies.get("## Verification", "")
    if verification.strip() and not _verification_ok(verification):
        problems.append("Verification lists no command and does not state what was not run")
    risk = bodies.get("## Risk & Rollback", "")
    if risk.strip() and not _security_impact_ok(risk):
        problems.append("Risk & Rollback has no 'Security impact:' line")
    return problems


def _security_impact_ok(body: str) -> bool:
    prefix = "Security impact:"
    return any(
        line.strip().startswith(prefix) and line.strip()[len(prefix) :].strip()
        for line in body.splitlines()
    )


def _section_bodies(text: str) -> dict[str, str]:
    bodies: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith(_HEADING_PREFIX):
            current = line.rstrip()
            bodies.setdefault(current, [])
        elif current is not None:
            bodies[current].append(line)
    return {heading: "\n".join(lines) for heading, lines in bodies.items()}


def _verification_ok(body: str) -> bool:
    lowered = body.lower()
    if "not run" in lowered or "tests skipped by" in lowered:
        return True
    return any(" " in span for span in re.findall(r"`([^`]+)`", body))


def change_request_description(
    info: ChangeRequestInfo, changes: ChangeSet
) -> ChangeRequestDescription:
    """Build the fields for a change request ASF opens for a task run.

    Everything stated comes from the run itself: the change set,
    the task and run ids, the branches, and the project's own test
    commands. The run reaches the CI step only after its test step
    has passed, so configured test commands are reported as passed
    in this run; a project without test commands gets an explicit
    "not run" line instead of an invented result. When the
    operator skipped the test step at a NO_TESTS stop, the
    verification section states the skip and its reason instead
    of claiming a pass.
    """
    counts = _operation_counts(changes)
    return ChangeRequestDescription(
        summary=info.title.strip() or info.task_id,
        changes=(
            f"Change set for task {info.task_id} (run {info.run_id}): "
            f"{counts} across {len(changes.changes)} file(s).",
            "Produced by the AI Software Agents implement step; no human has edited these files.",
        ),
        why=_why_text(info),
        how=tuple(_how_lines(changes)),
        verification=tuple(_verification_lines(info)),
        risk=_RISK_TEXT,
        security_impact=_security_impact(changes),
        blast_radius=(
            f"only branch `{info.branch}` and this change request. "
            f"The base branch `{info.base_branch}` is explicitly untouched until merge."
        ),
        rollback=(
            f"close this change request and delete the branch: "
            f"`git push origin --delete {info.branch}`. "
            "If it was already merged, revert the merge commit."
        ),
        relates_to=f"task {info.task_id} (run {info.run_id})",
    )


_RISK_TEXT = (
    "Two-way door: opening this change request changes nothing on the "
    "base branch; a human decides whether it merges, and the branch "
    "can be deleted without side effects."
)

_SENSITIVE_PATH_SEGMENTS = (
    "auth",
    "credential",
    "crypto",
    "password",
    "permission",
    "secret",
    "security",
    "session",
    "token",
)


def _security_impact(changes: ChangeSet) -> str:
    """The Security impact line, derived from the changeset paths.

    "none" unless a changed path names a security-sensitive area;
    then the line asks for a security review and names the areas, so
    the statement stays a fact about the run's own data.
    """
    hits = sorted(
        {
            segment
            for change in changes.changes
            for segment in _SENSITIVE_PATH_SEGMENTS
            if segment in change.path.lower()
        }
    )
    if not hits:
        return "none"
    return (
        "review required - the changeset touches security-sensitive "
        f"areas ({', '.join(hits)}); no new secret, dependency or "
        "permission change is recorded in the run data"
    )


def _why_text(info: ChangeRequestInfo) -> str:
    return (
        f"Task {info.task_id} was implemented by an AI agent run. The change "
        "set needs the project's pipeline checks and a human merge decision "
        "before it lands; the project maintainers are the reviewers."
    )


def build_change_request_text(info: ChangeRequestInfo, changes: ChangeSet) -> str:
    """Compose the builder and the renderer: fields in, markdown out."""
    return render_description(change_request_description(info, changes))


def test_skips_of(context: Mapping[str, Any]) -> tuple[TestSkip, ...]:
    """Every test skip recorded on the run, in decision order.

    The decisions are the ones ``test_ops`` recorded when the
    operator skipped items at NO_TESTS stops; a run recorded before
    the list existed falls back to its single latest decision. A
    later "replace" or pass never erases an earlier skip here.
    """
    history = context.get("testDecisions")
    entries = history if isinstance(history, list) else [context.get("testDecision")]
    return tuple(
        TestSkip(
            operator=str(entry.get("operator") or ""),
            reason=str(entry.get("reason") or ""),
            item_id=str(entry.get("itemId") or ""),
        )
        for entry in entries
        if isinstance(entry, Mapping) and entry.get("action") == "skip"
    )


def test_commands_of(profile: Mapping[str, Any]) -> tuple[str, ...]:
    """The profile's `configuration.testCommands` as display strings."""
    configuration = profile.get("configuration")
    raw = configuration.get("testCommands") if isinstance(configuration, Mapping) else None
    if not isinstance(raw, list):
        return ()
    lines: list[str] = []
    for entry in raw:
        item = entry.get("argv") if isinstance(entry, Mapping) else entry
        if isinstance(item, list) and item and all(isinstance(part, str) for part in item):
            lines.append(" ".join(item))
    return tuple(lines)


def _operation_counts(changes: ChangeSet) -> str:
    counts = {operation: 0 for operation in _OPERATION_VERBS}
    for change in changes.changes:
        counts[change.operation] += 1
    parts = [
        f"{count} {_OPERATION_VERBS[operation]}" for operation, count in counts.items() if count
    ]
    return ", ".join(parts)


def _how_lines(changes: ChangeSet) -> list[str]:
    if len(changes.changes) <= _GROUP_HOW_THRESHOLD:
        return [
            f"`{change.path}` - {_OPERATION_VERBS[change.operation]} by the implement step"
            for change in changes.changes
        ]
    grouped: dict[str, list[str]] = {}
    for change in changes.changes:
        top = change.path.split("/", 1)[0] if "/" in change.path else change.path
        grouped.setdefault(top, []).append(_OPERATION_VERBS[change.operation])
    return [
        f"`{top}` - {len(verbs)} file(s): {', '.join(sorted(set(verbs)))}"
        for top, verbs in sorted(grouped.items())
    ]


def _one_line(text: str) -> str:
    """Collapse operator free text so it cannot break the sections."""
    return " ".join(text.split())


def _skip_line(skip: TestSkip) -> str:
    if skip.item_id:
        return (
            f"Tests skipped by {_one_line(skip.operator)} for item "
            f"{_one_line(skip.item_id)}: {_one_line(skip.reason)}"
        )
    return f"Tests skipped by {_one_line(skip.operator)}: {_one_line(skip.reason)}"


def _verification_lines(info: ChangeRequestInfo) -> list[str]:
    lines: list[str] = []
    if info.test_skips:
        lines.extend(_skip_line(skip) for skip in info.test_skips)
    else:
        for command in info.test_commands:
            lines.append(f"`{command}` - passed in this run's test step, before this step")
        if not lines:
            lines.append(
                "Automated tests: not run - the project profile configures no test commands"
            )
    lines.append(
        f"Provider pipeline for branch `{info.branch}`: this step reads its "
        "status after opening and the run fails unless it passes"
    )
    lines.append(
        "Manual: not performed - the reviewer should read the change set "
        "diff and check the pipeline result before merging"
    )
    if info.excluded_files:
        joined = ", ".join(f"`{_one_line(p)}`" for p in info.excluded_files)
        lines.append(f"Excluded files (not pushed): {joined}")
    return lines
