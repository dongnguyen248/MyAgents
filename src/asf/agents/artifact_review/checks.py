"""Deterministic mechanical checks, run before any model call.

Failures become findings with ``source="mechanical"``; a mechanical
BLOCKER short-circuits the round (the model is not called). The checks
mirror the shipped templates in ``templates/`` — the section lists are
pinned against those files by a unit test.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from asf.agents.artifact_review.collector import (
    MAX_MECHANICAL_FINDINGS,
    Collector,
    Issue,
    markdown_text,
    requirement_ids,
)
from asf.agents.artifact_review.prompts import Finding
from asf.agents.artifact_review.task_checks import DEFAULT_MAX_TASKS, check_task
from asf.common.constants.limits import MAX_ARTIFACT_REVIEW_INPUT_CHARS
from asf.contracts.models import Artifact

__all__ = [
    "DEFAULT_MAX_TASKS",
    "MAX_ARTIFACT_CHARS",
    "MAX_MECHANICAL_FINDINGS",
    "PLAN_SECTIONS",
    "SPEC_SECTIONS",
    "markdown_text",
    "requirement_ids",
    "run_mechanical_checks",
    "split_sections",
]

MAX_ARTIFACT_CHARS = MAX_ARTIFACT_REVIEW_INPUT_CHARS
_REQ_DEF_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|#+\s+)?(?:\*\*)?(REQ-\d+)\b")

SPEC_SECTIONS = (
    "Background / Goal",
    "Scope (in / out)",
    "Functional requirements",
    "Non-functional requirements",
    "Acceptance criteria",
    "Open questions",
    "Revision history",
)
PLAN_SECTIONS = (
    "Linked SPEC",
    "Scope and out of scope",
    "Approach / architecture",
    "Impacted components",
    "Milestones",
    "Testing strategy",
    "Risks & mitigations",
    "Open questions",
    "Revision history",
)


def split_sections(text: str) -> dict[str, str]:
    """Map each '## Heading' to its body text."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(body).strip() for name, body in sections.items()}


def run_mechanical_checks(
    stage: str,
    artifact: Artifact,
    upstream: Mapping[str, Artifact],
    *,
    max_tasks: int = DEFAULT_MAX_TASKS,
) -> list[Finding]:
    """All deterministic checks for one stage's artifact."""
    collector = Collector()
    if stage == "task":
        check_task(collector, artifact, upstream, max_tasks)
    else:
        text = markdown_text(artifact)
        _check_common(collector, text)
        if stage == "spec":
            _check_spec(collector, text)
        elif stage == "plan":
            _check_plan(collector, text, upstream)
    return collector.findings


def _check_common(collector: Collector, text: str) -> None:
    if not text.strip():
        collector.add(
            Issue(
                "BLOCKER",
                "COMPLETENESS",
                "artifact",
                "The artifact is empty.",
                "Produce the full artifact content.",
                "empty",
                ("artifact",),
            )
        )
        return
    if len(text) > MAX_ARTIFACT_CHARS:
        collector.add(
            Issue(
                "BLOCKER",
                "COMPLETENESS",
                "artifact",
                f"The artifact is {len(text)} characters, over the {MAX_ARTIFACT_CHARS} limit.",
                "Shorten the artifact to fit the size limit.",
                "oversize",
                ("artifact",),
            )
        )
    _check_truncation(collector, text)


def _check_truncation(collector: Collector, text: str) -> None:
    if text.count("```") % 2 == 1:
        collector.add(
            Issue(
                "BLOCKER",
                "CORRECTNESS",
                "artifact",
                "The artifact ends inside an unclosed code fence (truncated).",
                "Complete the truncated section and close the code fence.",
                "unclosed-fence",
                ("artifact",),
            )
        )
    last_line = next((line for line in reversed(text.splitlines()) if line.strip()), "")
    if last_line.lstrip().startswith("|") and not last_line.rstrip().endswith("|"):
        collector.add(
            Issue(
                "BLOCKER",
                "CORRECTNESS",
                "artifact",
                "The artifact ends mid-table (the last row is incomplete).",
                "Complete the truncated table row.",
                "cut-table",
                ("artifact",),
            )
        )


def _check_sections(collector: Collector, text: str, required: tuple[str, ...]) -> dict[str, str]:
    sections = split_sections(text)
    for name in required:
        if name not in sections:
            _report_section(
                collector,
                name,
                f"Required section '## {name}' is missing.",
                f"Add the '## {name}' section with real content.",
            )
        elif not sections[name]:
            _report_section(
                collector,
                name,
                f"Section '## {name}' is present but empty.",
                f"Write the content of the '## {name}' section.",
            )
    return sections


def _report_section(collector: Collector, name: str, problem: str, change: str) -> None:
    collector.add(
        Issue(
            "BLOCKER",
            "COMPLETENESS",
            f"## {name}",
            problem,
            change,
            "section",
            (name,),
        )
    )


def _check_spec(collector: Collector, text: str) -> None:
    sections = _check_sections(collector, text, SPEC_SECTIONS)
    functional = sections.get("Functional requirements", "")
    ids = requirement_ids(functional)
    if not ids:
        collector.add(
            Issue(
                "BLOCKER",
                "COMPLETENESS",
                "## Functional requirements",
                "No numbered requirement id (REQ-<n>) is defined.",
                "Give every functional requirement a stable REQ-<n> id.",
                "no-req-ids",
                ("Functional requirements",),
            )
        )
        return
    _check_duplicate_requirements(collector, functional)
    _check_acceptance_coverage(collector, ids, sections.get("Acceptance criteria", ""))


def _check_duplicate_requirements(collector: Collector, functional: str) -> None:
    positions: dict[str, list[int]] = {}
    for line_no, line in enumerate(functional.splitlines(), start=1):
        match = _REQ_DEF_RE.match(line)
        if match is not None:
            positions.setdefault(match.group(1), []).append(line_no)
    for duplicate in sorted(req for req, lines in positions.items() if len(lines) > 1):
        line_list = ", ".join(str(n) for n in positions[duplicate])
        collector.add(
            Issue(
                "BLOCKER",
                "CONSISTENCY",
                duplicate,
                f"Requirement id {duplicate} is defined more than once (lines {line_list}).",
                (
                    f"Keep one definition of {duplicate}, renumber duplicates, "
                    "and update Acceptance criteria."
                ),
                "dup-req",
                (duplicate,),
            )
        )


def _check_acceptance_coverage(collector: Collector, ids: list[str], criteria: str) -> None:
    for req_id in ids:
        if req_id not in criteria:
            collector.add(
                Issue(
                    "BLOCKER",
                    "TRACEABILITY",
                    req_id,
                    f"Requirement {req_id} has no acceptance criterion referencing it.",
                    f"Add an acceptance criterion that references {req_id}.",
                    "req-no-ac",
                    (req_id,),
                )
            )


def _check_plan(collector: Collector, text: str, upstream: Mapping[str, Artifact]) -> None:
    _check_sections(collector, text, PLAN_SECTIONS)
    spec = upstream.get("SPEC")
    if spec is None:
        return
    spec_ids = requirement_ids(markdown_text(spec))
    referenced = set(requirement_ids(text))
    _check_plan_coverage(collector, spec_ids, referenced)
    _check_plan_unknown(collector, spec_ids, referenced)


def _check_plan_coverage(collector: Collector, spec_ids: list[str], referenced: set[str]) -> None:
    for req_id in spec_ids:
        if req_id not in referenced:
            collector.add(
                Issue(
                    "BLOCKER",
                    "TRACEABILITY",
                    req_id,
                    f"SPEC requirement {req_id} is never referenced in the PLAN.",
                    f"Reference {req_id} in the approach or a milestone of the PLAN.",
                    "req-not-in-plan",
                    (req_id,),
                )
            )


def _check_plan_unknown(collector: Collector, spec_ids: list[str], referenced: set[str]) -> None:
    for req_id in sorted(referenced - set(spec_ids)):
        collector.add(
            Issue(
                "BLOCKER",
                "CONSISTENCY",
                req_id,
                f"The PLAN references {req_id}, which does not exist in the SPEC.",
                f"Remove the reference to {req_id} or add it to the SPEC.",
                "unknown-plan-req",
                (req_id,),
            )
        )
