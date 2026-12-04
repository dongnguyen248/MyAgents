"""Rule-based CI failure classifier and CI_REPORT artifact builder (C2)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from asf.agents._shared.security import redact_text, sanitize_url
from asf.contracts.models import Artifact
from asf.integrations.hosting.ci_logs import sanitize_ci_log

CiClassification = Literal["INFRA", "FLAKY", "ENV", "CODE", "CONFIG", "UNKNOWN"]

_MAX_EVIDENCE_LINES = 12
_PATH_TOKEN_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:tsx|ts|jsx|js|py|java|go|rs|yaml|yml))")
_CODE_ERR_RE = re.compile(
    r"(?:FAILED\s+|AssertionError|SyntaxError|TypeError|NameError|ruff|mypy|tsc|eslint|ERROR\s+tests/"
    r"|:\d+:(?:\d+:)?\s+(?:[A-Z]\d{3,4}\b|error\b)|\(\d+,\d+\):\s+error\s+TS\d+)"
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\s+")
_GHA_MARKER_RE = re.compile(
    r"^(?:##\[(?:group|endgroup|error|warning|notice|debug|command)\]|::(?:error|warning|notice|debug)(?:\s+[^:]*)?::)\s*"
)


def normalize_ci_log(raw: str) -> str:
    """Strip ANSI codes, progress-bar CR overwrites, timestamps, and CI markers."""
    cleaned_lines: list[str] = []
    for raw_line in raw.split("\n"):
        line = _ANSI_RE.sub("", raw_line)
        if "\r" in line:
            line = line.rsplit("\r", 1)[-1]
        line = _TS_PREFIX_RE.sub("", line)
        line = _GHA_MARKER_RE.sub("", line)
        stripped = line.strip()
        if stripped:
            cleaned_lines.append(stripped)
    return "\n".join(cleaned_lines)


_CI_RULE_TABLE: tuple[tuple[CiClassification, tuple[re.Pattern[str], ...]], ...] = (
    (
        "CONFIG",
        (
            re.compile(r"yaml\s+syntax\s+error", re.IGNORECASE),
            re.compile(r"workflow\s+file\s+.*(?:invalid|error)", re.IGNORECASE),
            re.compile(r"\.gitlab-ci\.yml.*(?:invalid|syntax|error)", re.IGNORECASE),
            re.compile(r"job\s+['\"]?[\w-]+['\"]?\s+not\s+found", re.IGNORECASE),
            re.compile(r"invalid\s+(?:needs|stage|dependencies)\b", re.IGNORECASE),
        ),
    ),
    (
        "INFRA",
        (
            re.compile(r"runner\s+system\s+failure", re.IGNORECASE),
            re.compile(r"no\s+space\s+left\s+on\s+device", re.IGNORECASE),
            re.compile(
                r"(?:connection\s+reset|timed?\s*out|econnreset|ReadTimeoutError)", re.IGNORECASE
            ),
            re.compile(
                r"(?:rate\s+limit|http\s*503|service\s+unavailable|npm\s+ERR!\s+network)",
                re.IGNORECASE,
            ),
            re.compile(r"(?:exceeded.*minutes|quota\s+exceeded|runner.*lost)", re.IGNORECASE),
            re.compile(r"job\s+(?:canceled|cancelled|stuck)", re.IGNORECASE),
        ),
    ),
    (
        "ENV",
        (
            re.compile(r"ModuleNotFoundError:\s+No\s+module\s+named", re.IGNORECASE),
            re.compile(r"command\s+not\s+found", re.IGNORECASE),
            re.compile(r"(?:missing|unset)\s+(?:env|environment\s+variable|secret)", re.IGNORECASE),
            re.compile(r"unsupported\s+(?:python|node|java)\s+version", re.IGNORECASE),
        ),
    ),
)


@dataclass(frozen=True)
class CiFailureAnalysis:
    classification: CiClassification
    evidence: tuple[str, ...]
    failure_signature: str
    reason: str = ""


@dataclass(frozen=True)
class CiContextFacts:
    changed_paths: tuple[str, ...] = ()
    gate_code: str = ""
    seen_signatures: tuple[str, ...] = ()
    previously_passed: bool = False
    repo_root: Path | None = None


def classify_ci_failure(
    failed_jobs: Sequence[Mapping[str, Any]],
    facts: CiContextFacts | None = None,
) -> CiFailureAnalysis:
    """Classify failed CI jobs conservatively using deterministic rules."""
    ctx = facts or CiContextFacts()
    lines = _collect_log_lines(failed_jobs)
    if ctx.gate_code == "CI_TIMEOUT":
        evidence = tuple(lines[-_MAX_EVIDENCE_LINES:]) or ("CI gate timed out",)
        return CiFailureAnalysis(
            "INFRA", evidence, _signature("INFRA", evidence), "CI gate timed out"
        )
    rule_hit = _match_rule_table(lines)
    if rule_hit is not None:
        return rule_hit
    return _classify_code_or_fallback(lines, ctx)


def _match_rule_table(lines: Sequence[str]) -> CiFailureAnalysis | None:
    for label, patterns in _CI_RULE_TABLE:
        matched = _matching_lines(lines, patterns)
        if matched:
            return CiFailureAnalysis(
                label, matched, _signature(label, matched), f"Matched {label} log rule"
            )
    return None


def _classify_code_or_fallback(lines: Sequence[str], ctx: CiContextFacts) -> CiFailureAnalysis:
    code_evidence, code_reason = _code_error_lines(lines, ctx)
    if code_evidence:
        return CiFailureAnalysis(
            "CODE", code_evidence, _signature("CODE", code_evidence), code_reason
        )
    err_lines = _matching_lines(lines, (_CODE_ERR_RE,))
    sig = _signature("FLAKY", err_lines or lines[-5:])
    if ctx.previously_passed or (err_lines and sig in ctx.seen_signatures):
        ev = err_lines or tuple(lines[-5:]) or ("Previously passing commit failed",)
        return CiFailureAnalysis("FLAKY", ev, sig, "Repeated or previously passing failure")
    fallback = err_lines or tuple(lines[-5:])
    return CiFailureAnalysis(
        "UNKNOWN",
        fallback,
        _signature("UNKNOWN", fallback),
        "Failure does not match changed files or known infra/env rules",
    )


def _collect_log_lines(failed_jobs: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for job in failed_jobs:
        reason = normalize_ci_log(str(job.get("failureReason") or ""))
        if reason:
            lines.extend(sanitize_ci_log(ln) for ln in reason.splitlines() if ln)
        tail = normalize_ci_log(str(job.get("logTail") or ""))
        for ln in tail.splitlines():
            if ln:
                lines.append(sanitize_ci_log(ln))
    return lines


def _matching_lines(lines: Sequence[str], patterns: tuple[re.Pattern[str], ...]) -> tuple[str, ...]:
    hits = [ln for ln in lines if any(pat.search(ln) for pat in patterns)]
    return tuple(dict.fromkeys(hits))[:_MAX_EVIDENCE_LINES]


def _impacted_modules(ctx: CiContextFacts) -> set[str]:
    from asf.agents.test.selection import _expand_transitive_modules, _module_dotted_name

    changed_mods = {
        mod
        for p in ctx.changed_paths
        if (mod := _module_dotted_name(p.replace("\\", "/").removeprefix("./")))
    }
    if ctx.repo_root is None:
        return changed_mods
    impacted: set[str] = set()
    for mod in changed_mods:
        impacted.update(_expand_transitive_modules(mod, ctx.repo_root, 2))
    return impacted


def _test_targets_changed(test_path: str, ctx: CiContextFacts, impacted: set[str]) -> bool:
    from asf.agents.test.selection import _file_imports_module

    if ctx.repo_root is not None:
        full = ctx.repo_root / test_path
        return full.is_file() and any(_file_imports_module(full, mod) for mod in impacted)
    stem = Path(test_path).stem
    return any(stem == f"test_{Path(c).stem}" or Path(c).stem in stem for c in ctx.changed_paths)


def _line_code_reason(
    ln: str, norm_changed: set[str], ctx: CiContextFacts, impacted: set[str]
) -> str:
    if not _CODE_ERR_RE.search(ln):
        return ""
    paths = [m.replace("\\", "/").removeprefix("./") for m in _PATH_TOKEN_RE.findall(ln)]
    if any(p in norm_changed for p in paths):
        return "Error references a file in CODE changeset"
    if any(p.startswith("tests/") and _test_targets_changed(p, ctx, impacted) for p in paths):
        return "Failing test imports a changed module"
    return ""


def _code_error_lines(lines: Sequence[str], ctx: CiContextFacts) -> tuple[tuple[str, ...], str]:
    norm_changed = {p.replace("\\", "/").removeprefix("./") for p in ctx.changed_paths if p}
    if not norm_changed:
        return (), ""
    impacted = _impacted_modules(ctx)
    hits: list[str] = []
    reason = ""
    for ln in lines:
        line_reason = _line_code_reason(ln, norm_changed, ctx, impacted)
        if line_reason:
            hits.append(ln)
            reason = reason or line_reason
    return tuple(dict.fromkeys(hits))[:_MAX_EVIDENCE_LINES], reason


def _signature(classification: str, evidence: Sequence[str]) -> str:
    joined = f"{classification}|" + "\n".join(evidence[:5])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def _ci_report_dict(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_url = str(payload.get("pipelineUrl") or "")
    return {
        "commitSha": str(payload.get("commitSha") or ""),
        "pipelineUrl": sanitize_url(raw_url),
        "checks": list(payload.get("checks") or []),
        "failedJobs": list(payload.get("failedJobs") or []),
        "classification": str(payload.get("classification") or "UNKNOWN"),
        "classificationReason": redact_text(str(payload.get("classificationReason") or "")),
        "evidence": [redact_text(str(e)) for e in (payload.get("evidence") or [])],
        "logsUnavailable": bool(payload.get("logsUnavailable")),
        "failureSignature": str(payload.get("failureSignature") or ""),
    }


def build_ci_report_artifact(
    *,
    artifact_id: str,
    created_at: datetime,
    payload: Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> Artifact:
    """Build a redacted CI_REPORT Artifact from normalized CI gate & log data."""
    report = _ci_report_dict(payload)
    evidence = report["evidence"]
    summary = f"CI {report['classification']} on {report['commitSha'][:12]}: " + (
        "; ".join(evidence[:3]) or "no log evidence"
    )
    safe_summary = summary.replace("<untrusted_ci_log>", "[tag]").replace(
        "</untrusted_ci_log>", "[/tag]"
    )
    text = f"<untrusted_ci_log>\n{safe_summary}\n</untrusted_ci_log>"
    return Artifact(
        id=artifact_id,
        type="CI_REPORT",
        name="CI failure report",
        version="1",
        content={"format": "json", "report": report, "text": text},
        created_by="ci-gate",
        created_at=created_at,
        metadata=dict(metadata or {}),
    )
