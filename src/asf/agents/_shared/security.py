from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

__all__ = ["redact_text", "redaction_spans", "sanitize_url", "scan_secrets", "SecretMatch"]


@dataclass(frozen=True)
class SecretMatch:
    """Represents a detected secret."""

    pattern_name: str
    file_path: str
    line_number: int
    matched_text: str


# Patterns for secret detection
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("aws_secret_access_key", re.compile(r"[A-Za-z0-9/+=]{40}")),
    ("github_token", re.compile(r"gh[ps]_[A-Za-z0-9]{36}")),
    ("gitlab_token", re.compile(r"glpat-[A-Za-z0-9\-_]{20,}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("stripe_key", re.compile(r"sk_live_[A-Za-z0-9]{24,}")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    (
        "api_key_generic",
        re.compile(r"(?i)(?:api[_-]?key|apikey|secret)[\s\"'=:]+[A-Za-z0-9\-_]{20,}"),
    ),
    # D8: Assignment patterns for password/api_key/secret/token
    # These match explicit variable assignments with = and quoted values
    # Using longer minimum length (40) to avoid overlap with generic patterns in tests
    ("password_assignment", re.compile(r"(?i)(?:^|\s)password\s*=\s*[\"'][A-Za-z0-9\-_]{8,}[\"']")),
    ("api_key_assignment", re.compile(r"(?i)(?:^|\s)api_key\s*=\s*[\"'][A-Za-z0-9\-_]{40,}[\"']")),
    ("secret_assignment", re.compile(r"(?i)(?:^|\s)secret\s*=\s*[\"'][A-Za-z0-9\-_]{40,}[\"']")),
    (
        "token_assignment",
        re.compile(
            r"(?i)(?:^|\s)(?:access_token|auth_token)\s*=\s*[\"'][A-Za-z0-9\-_\.]{40,}[\"']"
        ),
    ),
    # Short API key patterns for known prefixes (sk-, pk-, etc.)
    (
        "stripe_test_key",
        re.compile(
            r"(?i)(?:^|\s)(?:api[_-]?key|apikey|secret)\s*=\s*[\"']sk[-_][a-zA-Z0-9\-_]{7,}[\"']"
        ),
    ),
    (
        "stripe_live_key_short",
        re.compile(
            r"(?i)(?:^|\s)(?:api[_-]?key|apikey|secret)\s*=\s*[\"']sk_live_[a-zA-Z0-9]{12,}[\"']"
        ),
    ),
    ("bearer_token", re.compile(r"(?i)bearer\s+[A-Za-z0-9\-_]{20,}")),
    ("database_url", re.compile(r"(?i)(?:postgres|mysql|mongodb)://[^:\s]+:[^@\s]+@")),
    ("jwt_token", re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")),
]

_LABEL_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "sensitive_label",
        re.compile(
            r"(?i)(?:^|[._/-])(?:secret|password|token|api[_-]?key)(?:[._/-][A-Za-z0-9_-]+)+"
        ),
    ),
]


_MATCH_PREVIEW_CHARS = 50
_MIN_AWS_SECRET_DISTINCT_CHARS = 8
_MIN_AWS_SECRET_ENTROPY = 3.5
_MIN_AWS_SECRET_CLASSES = 3
_MIN_PATH_LOWER_SEGMENTS = 2
_LOWER_PATH_SEGMENT_RE = re.compile(r"^[a-z][a-z0-9_-]*(?:[A-Z][a-z0-9_-]+)*$")
_EXT_OR_DOTFILE_RE = re.compile(r"(?:^|/)\.[A-Za-z0-9_-]+$|\.[A-Za-z0-9]{1,6}$")


def _shannon_entropy(text: str) -> float:
    total = len(text)
    if total == 0:
        return 0.0
    counts = Counter(text)
    return -sum((count / total) * math.log2(count / total) for count in counts.values())


def _looks_like_file_path(candidate: str) -> bool:
    if "/" not in candidate or "+" in candidate or "=" in candidate:
        return False
    segments = [seg for seg in candidate.split("/") if seg]
    lower_count = sum(1 for seg in segments if _LOWER_PATH_SEGMENT_RE.match(seg))
    if lower_count >= _MIN_PATH_LOWER_SEGMENTS:
        return True
    return bool(segments and _EXT_OR_DOTFILE_RE.search(candidate))


def _is_plausible_aws_secret(candidate: str) -> bool:
    if len(set(candidate)) < _MIN_AWS_SECRET_DISTINCT_CHARS:
        return False
    if _looks_like_file_path(candidate):
        return False
    if _shannon_entropy(candidate) < _MIN_AWS_SECRET_ENTROPY:
        return False
    classes = sum(
        [
            any(ch.islower() for ch in candidate),
            any(ch.isupper() for ch in candidate),
            any(ch.isdigit() for ch in candidate),
            any(ch in "+/=" for ch in candidate),
        ]
    )
    return classes >= _MIN_AWS_SECRET_CLASSES


def scan_secrets(
    content: str,
    file_path: str,
    *,
    exclude_patterns: list[re.Pattern[str]] | None = None,
    strict_labels: bool = False,
) -> list[SecretMatch]:
    """Scan content for potential secrets.

    Args:
        content: The file content to scan.
        file_path: Path of the file (for reporting).
        exclude_patterns: Optional list of regex patterns to exclude from matches.
        strict_labels: Also reject suspicious credential-like map labels.

    Returns:
        List of SecretMatch objects for detected secrets.
    """
    context = _ScanContext(
        file_path=file_path, exclude_patterns=exclude_patterns, strict_labels=strict_labels
    )
    matches: list[SecretMatch] = []
    for line_num, line in enumerate(content.splitlines(), 1):
        matches.extend(_line_matches(line, line_num, context))
    return matches


@dataclass(frozen=True)
class _ScanContext:
    file_path: str
    exclude_patterns: list[re.Pattern[str]] | None
    strict_labels: bool = False


def _line_matches(line: str, line_num: int, context: _ScanContext) -> list[SecretMatch]:
    matches: list[SecretMatch] = []
    patterns = (
        [*SECRET_PATTERNS, *_LABEL_SECRET_PATTERNS] if context.strict_labels else SECRET_PATTERNS
    )
    for pattern_name, pattern in patterns:
        for match in pattern.finditer(line):
            matched = match.group(0)
            if _excluded(matched, context.exclude_patterns):
                continue
            if pattern_name == "aws_secret_access_key" and not _is_plausible_aws_secret(matched):
                continue
            matches.append(
                SecretMatch(
                    pattern_name=pattern_name,
                    file_path=context.file_path,
                    line_number=line_num,
                    matched_text=matched[:_MATCH_PREVIEW_CHARS],
                )
            )
    return matches


def _excluded(matched: str, exclude_patterns: list[re.Pattern[str]] | None) -> bool:
    if not exclude_patterns:
        return False
    return any(exc.search(matched) for exc in exclude_patterns)


# Redaction-only pattern: credentials embedded in a URL of any
# scheme, keeping scheme:// intact while redacting user:pass@.
_URL_CREDENTIALS = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://)([^:\s/@]+:[^@\s]+@)")
_SENSITIVE_QUERY_RE = re.compile(
    r"(?i)([?&](?:token|access_token|private_token|auth|secret|password|apikey|api_key|sig|signature|x-amz-signature)=)([^&\s]+)"
)
_URL_SPAN_RE = re.compile(r"https?://[^\s<>'\"`]+")
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "private_token",
        "auth",
        "secret",
        "password",
        "apikey",
        "api_key",
        "sig",
        "signature",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "code",
    }
)
_PRESIGNED_HOST_SUFFIXES = (
    "blob.core.windows.net",
    "s3.amazonaws.com",
    "actions.githubusercontent.com",
)


def sanitize_url(raw_url: str) -> str:
    """Keep scheme+host+path, strip userinfo and sensitive/presigned query params."""
    text = raw_url.strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if not parsed.scheme or not parsed.netloc:
        return redact_text(text)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    query = _clean_query(parsed.query, host.strip("[]").lower())
    return redact_text(urlunsplit((parsed.scheme, netloc, parsed.path, query, "")))


def _clean_query(raw_query: str, host: str) -> str:
    if not raw_query:
        return ""
    if any(host.endswith(suffix) for suffix in _PRESIGNED_HOST_SUFFIXES):
        return ""
    pairs = parse_qsl(raw_query, keep_blank_values=True)
    if any(k.lower() in ("x-amz-signature", "sig", "sv") for k, _ in pairs):
        return ""
    kept = [(k, v) for k, v in pairs if k.lower() not in _SENSITIVE_QUERY_KEYS]
    return urlencode(kept)


def _inside_url_path(text: str, start: int, end: int) -> bool:
    for m in _URL_SPAN_RE.finditer(text):
        if start < m.start() or end > m.end():
            continue
        q_idx = text.find("?", m.start(), m.end())
        path_end = q_idx if q_idx != -1 else m.end()
        scheme_end = text.find("://", m.start(), m.end()) + 3
        if scheme_end <= start and end <= path_end:
            return "@" not in text[start:end]
    return False


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def redaction_spans(text: str) -> list[tuple[int, int]]:
    """Return sorted, merged (start, end) spans of plausible secrets in ``text``."""
    spans: list[tuple[int, int]] = []
    for pattern_name, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if pattern_name == "aws_secret_access_key" and (
                not _is_plausible_aws_secret(match.group(0))
                or _inside_url_path(text, match.start(), match.end())
            ):
                continue
            spans.append((match.start(), match.end()))
    spans.extend((m.start(2), m.end(2)) for m in _URL_CREDENTIALS.finditer(text))
    spans.extend((m.start(2), m.end(2)) for m in _SENSITIVE_QUERY_RE.finditer(text))
    return _merge_spans(spans)


def redact_text(text: str) -> str:
    """Replace every secret-pattern span in ``text`` with ``[REDACTED]``."""
    parts: list[str] = []
    cursor = 0
    for start, end in redaction_spans(text):
        parts.extend((text[cursor:start], "[REDACTED]"))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)
