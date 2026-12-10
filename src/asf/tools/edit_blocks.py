"""SEARCH/REPLACE edit blocks: the low-token code output format.

The JSON ChangeSet format makes the model re-emit every modified
file in full, inside a JSON string: a 3-line fix in a 1000-line
file costs the whole file in output tokens, risks JSON escaping
errors, and risks being cut by the output token limit. Edit
blocks only carry the changed regions:

    FILE: src/app.py
    <<<<<<< SEARCH
    (exact original text, verbatim)
    =======
    (replacement text)
    >>>>>>> REPLACE

    CREATE: src/new_module.py
    <<<<<<< FILE
    (the new file's complete content)
    >>>>>>> FILE

    DELETE: src/old_module.py

Grammar rules (strict — anything else is an EditBlockError):

- sections start with ``FILE: <path>`` (modify an existing file),
  ``CREATE: <path>`` (new file, followed by exactly one FILE
  block), or ``DELETE: <path>`` (a single line, no block);
- a FILE section holds one or more SEARCH/REPLACE blocks, applied
  in order, each against the result of the previous one;
- a SEARCH text must occur EXACTLY ONCE in the file's current
  content — zero or multiple matches are errors naming the file
  and the match count, because guessing which occurrence the
  model meant is how files get corrupted;
- the file's line endings are preserved: a CRLF file is matched
  and rewritten in CRLF even though the model writes LF blocks;
- paths are validated like everywhere else (relative POSIX, no
  traversal) and, when an expected-file list is given, must be on
  it.

The parser's output is a full-content :class:`ChangeSet` — the
exact shape the JSON format produces — so review, test, sandbox,
traceability and rendering downstream never see a difference.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping
from typing import Any

from asf.agents._shared.security import redact_text
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.map_label_policy import _no_secrets
from asf.tools.ports import safe_path_label

__all__ = ["BLOCKS_FORMAT_INSTRUCTIONS", "EditBlockError", "parse_edit_blocks"]

SEARCH_MARKER = "<<<<<<< SEARCH"
SEPARATOR = "======="
REPLACE_MARKER = ">>>>>>> REPLACE"
FILE_MARKER = "<<<<<<< FILE"
FILE_END_MARKER = ">>>>>>> FILE"
_RAW_EXCERPT_CHARS = 300
_logger = logging.getLogger("asf.tools.edit_blocks")
_FENCE_OPEN_RE = re.compile(r"^([`~]{3,})([A-Za-z0-9_-]*)\s*$")
_FENCE_CLOSE_RE = re.compile(r"^([`~]{3,})\s*$")
_BARE_LANG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,19}$")

BLOCKS_FORMAT_INSTRUCTIONS = """Reply with edit blocks wrapped in ONE outer four-backtick code fence
(````text ... ````) — no prose, no JSON, and nothing outside the outer fence.

To MODIFY an existing file, write a FILE section with one or more
SEARCH/REPLACE blocks. The SEARCH text must be copied EXACTLY from
the file content shown (it must match one single place in the
file); the REPLACE text is what takes its place:

FILE: path/to/file.py
<<<<<<< SEARCH
def format_total(amount, tax):
    return amount + tax
=======
def format_total(amount, tax):
    return amount + tax  # total with tax
>>>>>>> REPLACE

To CREATE a new file, write a CREATE section with one FILE block
holding the file's complete content:

CREATE: path/to/new_file.py
<<<<<<< FILE
def multiply(a, b):
    return a * b
>>>>>>> FILE

To DELETE a file, write a single line:

DELETE: path/to/old_file.py

Rules:
- Only touch the files listed as expected. Paths must match exactly.
- Every SEARCH text must match exactly once in its file; include
  enough context lines to make it unique.
- Do not repeat the whole file for a small change — that is what
  the blocks are for.
- Do not add extra inner code fences unless the file content itself
  requires them (e.g. a Markdown file).
- When "Error context (read-only, numbered)" is shown, NEVER copy its
  line-number prefixes (e.g. "042 | ") into SEARCH or REPLACE blocks;
  copy raw code only.

Output instruction:
Wrap your ENTIRE reply in ONE outer four-backtick fence (````text ... ````).
End every CREATE block with exact `>>>>>>> FILE` and every SEARCH/REPLACE
block with exact `>>>>>>> REPLACE`. Output nothing outside the outer fence."""


class EditBlockError(ValueError):
    """The model's edit blocks are malformed or cannot be applied.

    ``path`` and ``existing_content`` are set only by the
    create-for-an-existing-file failure, so a caller can show the
    model the content it collided with when asking for a repair.
    """

    def __init__(
        self,
        message: str,
        *,
        path: str | None = None,
        existing_content: str | None = None,
        safe_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.path = path
        self.existing_content = existing_content
        self.safe_message = safe_message or message
        self.details: dict[str, Any] = {}


def _raw_reply_details(reply: str) -> dict[str, Any]:
    safe = redact_text(reply)
    return {
        "rawLength": len(reply),
        "rawHead": repr(safe[:_RAW_EXCERPT_CHARS]),
        "rawTail": repr(safe[-_RAW_EXCERPT_CHARS:]),
    }


def _with_raw(error: EditBlockError, reply: str) -> EditBlockError:
    error.details = _raw_reply_details(reply)
    return error


def _non_empty_bounds(lines: list[str]) -> tuple[int, int] | None:
    first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if first is None or last is None:
        return None
    return first, last


def _strip_open_fence(
    lines: list[str],
    bounds: tuple[int, int],
    open_match: re.Match[str],
    raw_reply: str,
) -> list[str]:
    first, last = bounds
    close_match = _FENCE_CLOSE_RE.match(lines[last].strip())
    char, open_len = open_match.group(1)[0], len(open_match.group(1))
    bad_close = (
        last == first
        or close_match is None
        or close_match.group(1)[0] != char
        or len(close_match.group(1)) < open_len
    )
    if bad_close:
        raise _with_raw(
            EditBlockError("Unterminated outer code fence: missing matching closing fence"),
            raw_reply,
        )
    return lines[first + 1 : last]


def _strip_outer_fence(lines: list[str], raw_reply: str) -> tuple[list[str], bool]:
    bounds = _non_empty_bounds(lines)
    if bounds is None:
        return lines, False
    first, last = bounds
    open_match = _FENCE_OPEN_RE.match(lines[first].strip())
    if open_match is not None:
        return _strip_open_fence(lines, bounds, open_match, raw_reply), True
    close_match = _FENCE_CLOSE_RE.match(lines[last].strip())
    if close_match is None:
        return lines, False
    if _BARE_LANG_RE.match(lines[first].strip()) and last > first:
        inner = lines[first + 1 : last]
        inner_first = next((i for i, ln in enumerate(inner) if ln.strip()), None)
        if inner_first is not None and _FENCE_OPEN_RE.match(inner[inner_first].strip()):
            inner = inner[inner_first + 1 :]
        return inner, True
    raise _with_raw(
        EditBlockError("Unexpected closing code fence without matching opening fence"),
        raw_reply,
    )


def _channel_b_path(path: str) -> str:
    if (
        path
        and not path.startswith("/")
        and not re.match(r"^[A-Za-z]:[/\\]", path)
        and "\\" not in path
        and ".." not in path.split("/")
        and _no_secrets(path)
    ):
        return path
    return safe_path_label(path)


def _path_error(
    template: str,
    path: str,
    *,
    path_attr: str | None = None,
    existing_content: str | None = None,
) -> EditBlockError:
    return EditBlockError(
        template.format(path=repr(path)),
        path=path_attr,
        existing_content=existing_content,
        safe_message=template.format(path=repr(_channel_b_path(path))),
    )


def _check_path(path: str, expected: Collection[str] | None) -> None:
    # Structural path rules (the same subset the agents' expectedFiles
    # validation applies); denied-path policy is enforced downstream
    # by validate_changeset on the produced ChangeSet, exactly as in
    # the JSON format path.
    if not path:
        raise EditBlockError("Section header has an empty path")
    label = safe_path_label(path)
    if path.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", path):
        raise EditBlockError(
            f"Invalid path {label!r}: path must be relative (no leading '/', no drive letters)",
        )
    if "\\" in path:
        raise EditBlockError(
            f"Invalid path {label!r}: path must not contain backslashes",
        )
    segments = path.split("/")
    if ".." in segments or any(segment == "" for segment in segments):
        raise EditBlockError(
            f"Invalid path {label!r}: no '..' or empty segments allowed",
        )
    if any(ord(char) < 32 for char in path):
        raise EditBlockError(
            f"Invalid path {label!r}: path contains control characters",
        )
    if expected is not None and path not in expected:
        raise EditBlockError(
            f"Path {path!r} is not in the expected files list"
            f" ({', '.join(sorted(expected)) or 'empty'})",
            safe_message=(
                f"Path {label!r} is not in the expected files list ({len(expected)} expected)"
            ),
        )


def _detect_eol(content: str) -> str:
    return "\r\n" if "\r\n" in content else "\n"


def _apply_search_replace(
    path: str,
    content: str,
    search: str,
    replacement: str,
) -> str:
    if not search:
        raise _path_error(
            "SEARCH block for {path} is empty; include the exact lines to replace",
            path,
        )
    eol = _detect_eol(content)
    needle = search.replace("\n", eol) if eol == "\r\n" else search
    count = content.count(needle)
    if count != 1:
        raise _path_error(
            f"SEARCH text matched {count} times in {{path}}"
            " (exactly 1 required); copy the text exactly from the"
            " file and include more context lines to make it unique",
            path,
        )
    new_text = replacement.replace("\n", eol) if eol == "\r\n" else replacement
    return content.replace(needle, new_text, 1)


class _Section:
    def __init__(self, kind: str, path: str) -> None:
        self.kind = kind  # "modify" | "create" | "delete"
        self.path = path
        self.blocks: list[tuple[str, str]] = []  # (search, replacement)
        self.file_content: str | None = None


def parse_edit_blocks(
    reply: str,
    *,
    existing_files: Mapping[str, str],
    expected_files: Collection[str] | None = None,
    replaceable_paths: Collection[str] = (),
) -> ChangeSet:
    """Parses an edit-block reply into a full-content ChangeSet.

    ``existing_files`` maps path -> current content for files that
    exist at the base ref (used to apply SEARCH/REPLACE blocks and
    to reject modifying files that do not exist).

    A CREATE section for a path in ``replaceable_paths`` is accepted
    even though the path appears in ``existing_files``: the caller
    vouches that the path exists only as a pending change, so the
    section is a wholesale replacement of that pending entry rather
    than a collision with a real file.
    """
    text = reply.replace("\r\n", "\n").replace("\r", "\n")
    lines, fence_stripped = _strip_outer_fence(text.split("\n"), reply)
    if fence_stripped:
        _logger.info("parse_edit_blocks: fenceStripped=True")
    sections: list[_Section] = []
    current: _Section | None = None
    index = 0

    def fail(message: str) -> EditBlockError:
        return _with_raw(EditBlockError(message), reply)

    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            continue
        if line.startswith(("FILE: ", "CREATE: ", "DELETE: ")):
            kind_word, _, path = line.partition(": ")
            path = path.strip()
            _check_path(path, expected_files)
            kind = {"FILE": "modify", "CREATE": "create", "DELETE": "delete"}[kind_word]
            current = _Section(kind, path)
            sections.append(current)
            continue
        if line == SEARCH_MARKER:
            if current is None or current.kind != "modify":
                raise fail(
                    "SEARCH block outside a FILE section; start the"
                    " file's section with 'FILE: <path>' first",
                )
            search_lines: list[str] = []
            while index < len(lines) and lines[index] != SEPARATOR:
                if lines[index] in (SEARCH_MARKER, REPLACE_MARKER, FILE_MARKER):
                    raise _path_error(
                        "Unterminated SEARCH block for {path}:"
                        f" missing the '{SEPARATOR}' separator line",
                        current.path,
                    )
                search_lines.append(lines[index])
                index += 1
            if index >= len(lines):
                raise _with_raw(
                    _path_error(
                        "Unterminated SEARCH block for {path}:"
                        f" missing the '{SEPARATOR}' separator line",
                        current.path,
                    ),
                    reply,
                )
            index += 1  # consume =======
            replacement_lines: list[str] = []
            while index < len(lines) and lines[index] != REPLACE_MARKER:
                replacement_lines.append(lines[index])
                index += 1
            if index >= len(lines):
                raise _with_raw(
                    _path_error(
                        "Unterminated SEARCH block for {path}:"
                        f" missing the '{REPLACE_MARKER}' end line",
                        current.path,
                    ),
                    reply,
                )
            index += 1  # consume >>>>>>> REPLACE
            current.blocks.append(
                ("\n".join(search_lines), "\n".join(replacement_lines)),
            )
            continue
        if line == FILE_MARKER:
            if current is None or current.kind != "create":
                raise fail(
                    "FILE block outside a CREATE section; start it with 'CREATE: <path>' first",
                )
            if current.file_content is not None:
                raise _path_error(
                    "CREATE section for {path} has more than one FILE block",
                    current.path,
                )
            content_lines: list[str] = []
            while index < len(lines) and lines[index] != FILE_END_MARKER:
                content_lines.append(lines[index])
                index += 1
            if index >= len(lines):
                raise _with_raw(
                    _path_error(
                        "Unterminated FILE block for {path}:"
                        f" missing the '{FILE_END_MARKER}' end line",
                        current.path,
                    ),
                    reply,
                )
            index += 1  # consume >>>>>>> FILE
            current.file_content = "\n".join(content_lines) + ("\n" if content_lines else "")
            continue
        raise fail(
            f"Unexpected line outside any block: {line[:80]!r}; reply"
            " with FILE:/CREATE:/DELETE: sections and edit blocks only",
        )

    if not sections:
        raise fail(
            "No edit blocks found in the reply; use FILE:/CREATE:/DELETE: sections as instructed",
        )

    changes: list[FileChange] = []
    for section in _merge_modify_sections(sections):
        if section.kind == "delete":
            changes.append(
                FileChange(
                    path=section.path,
                    operation="delete",
                    content=None,
                )
            )
        elif section.kind == "create":
            created = _create_change(section, existing_files, replaceable_paths)
            if created is not None:
                changes.append(created)
        else:
            if not section.blocks:
                raise _path_error(
                    "FILE section for {path} contains no SEARCH/REPLACE blocks",
                    section.path,
                )
            if section.path not in existing_files:
                raise _path_error(
                    "Cannot modify {path}: the file does not exist; use a CREATE section to add it",
                    section.path,
                )
            content = existing_files[section.path]
            for search, replacement in section.blocks:
                content = _apply_search_replace(
                    section.path,
                    content,
                    search,
                    replacement,
                )
            changes.append(
                FileChange(
                    path=section.path,
                    operation="modify",
                    content=content,
                )
            )
    return _build_changeset(changes)


def _build_changeset(changes: list[FileChange]) -> ChangeSet:
    if not changes:
        noop_err = EditBlockError(
            "All CREATE sections match existing files (no changes proposed)",
            safe_message="No changes proposed",
        )
        noop_err.details["reason"] = "noop-create"
        raise noop_err
    try:
        return ChangeSet(changes=changes)
    except ValueError as error:
        raise EditBlockError(str(error), safe_message="Invalid ChangeSet") from None


def _merge_modify_sections(sections: list[_Section]) -> list[_Section]:
    by_path: dict[str, _Section] = {}
    merged: list[_Section] = []
    for section in sections:
        existing = by_path.get(section.path)
        if existing is None:
            by_path[section.path] = section
            merged.append(section)
            continue
        if existing.kind == "modify" and section.kind == "modify":
            existing.blocks.extend(section.blocks)
            continue
        raise _path_error(
            "Path {path} appears in more than one section; combine its edits into a single section",
            section.path,
        )
    return merged


def _create_change(
    section: _Section,
    existing_files: Mapping[str, str],
    replaceable_paths: Collection[str],
) -> FileChange | None:
    """Builds a CREATE section's change.

    A replaceable path (the caller vouches it exists only as a
    pending change) is a wholesale replacement of that pending
    entry, not a collision; an identical existing file is a harmless
    no-op; any other existing path is the create-for-an-existing-file
    failure, carrying the path and its current content so the caller
    can show the model what it hit.
    """
    if section.file_content is None:
        raise _path_error(
            "CREATE section for {path} has no FILE block with the file's content",
            section.path,
        )
    if section.path in existing_files and section.path not in replaceable_paths:
        existing_content = existing_files[section.path]
        if section.file_content == existing_content:
            return None
        if not existing_content.strip():
            return FileChange(path=section.path, operation="modify", content=section.file_content)
        raise _path_error(
            "Cannot create {path}: the file already"
            " exists; use a FILE section with SEARCH/REPLACE"
            " blocks to modify it",
            section.path,
            path_attr=section.path,
            existing_content=existing_content,
        )
    return FileChange(
        path=section.path,
        operation="create",
        content=section.file_content,
    )
