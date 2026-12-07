from __future__ import annotations

import re
from dataclasses import dataclass

from asf.agents._shared.security import redact_text

__all__ = [
    "DEFAULT_WINDOW_AFTER",
    "DEFAULT_WINDOW_BEFORE",
    "MAX_WINDOW_LINE_CHARS",
    "LineSliceOptions",
    "LineWindow",
    "format_numbered_window",
]

DEFAULT_WINDOW_BEFORE = 5
DEFAULT_WINDOW_AFTER = 5
MAX_WINDOW_LINE_CHARS = 200
_MIN_LINE_WIDTH = 3
_HALF_DIVISOR = 2
_ELLIPSIS = "…"
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
    re.DOTALL,
)


@dataclass(frozen=True)
class LineSliceOptions:
    """Bounds and formatting options for a numbered read-only line window."""

    before: int = DEFAULT_WINDOW_BEFORE
    after: int = DEFAULT_WINDOW_AFTER
    max_line_chars: int = MAX_WINDOW_LINE_CHARS
    column: int | None = None


@dataclass(frozen=True)
class LineWindow:
    """Clamped, redacted, line-numbered read-only excerpt of a file."""

    path: str
    start_line: int
    end_line: int
    target_line: int
    rendered: str


def _redact_whole_text(content: str) -> str:
    masked_pem = _PEM_BLOCK_RE.sub("[REDACTED]", content)
    return redact_text(masked_pem)


def _truncate_line(line: str, max_chars: int, column: int | None) -> str:
    if len(line) <= max_chars:
        return line
    if column is None or column <= 1:
        return line[: max_chars - len(_ELLIPSIS)] + _ELLIPSIS
    focus = min(max(column - 1, 0), len(line))
    budget = max_chars - len(_ELLIPSIS) * _HALF_DIVISOR
    half = max(budget // _HALF_DIVISOR, 1)
    start = max(0, focus - half)
    end = min(len(line), start + budget)
    if end == len(line):
        start = max(0, end - budget)
    prefix = _ELLIPSIS if start > 0 else ""
    suffix = _ELLIPSIS if end < len(line) else ""
    return f"{prefix}{line[start:end]}{suffix}"[:max_chars]


def format_numbered_window(
    path: str,
    content: str,
    target_line: int,
    options: LineSliceOptions | None = None,
) -> LineWindow:
    """Format a redacted, bounded, line-numbered excerpt around ``target_line``."""
    opts = options or LineSliceOptions()
    redacted = _redact_whole_text(content)
    lines = redacted.splitlines()
    if not lines:
        return LineWindow(path=path, start_line=1, end_line=1, target_line=1, rendered="001 | ")
    clamped_target = min(max(target_line, 1), len(lines))
    start = max(1, clamped_target - opts.before)
    end = min(len(lines), clamped_target + opts.after)
    width = max(_MIN_LINE_WIDTH, len(str(end)))
    rendered_lines: list[str] = []
    for lineno in range(start, end + 1):
        col = opts.column if lineno == clamped_target else None
        trimmed = _truncate_line(lines[lineno - 1], opts.max_line_chars, col)
        rendered_lines.append(f"{lineno:0{width}d} | {trimmed}")
    return LineWindow(
        path=path,
        start_line=start,
        end_line=end,
        target_line=clamped_target,
        rendered="\n".join(rendered_lines),
    )
