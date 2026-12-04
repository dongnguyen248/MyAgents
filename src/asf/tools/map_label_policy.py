"""Fail-closed target labels for live map metadata."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from asf.contracts.map_events import path_label, shell_label

logger = logging.getLogger(__name__)

MAX_EXTRA_ITEMS = 200
MAX_ITEM_CHARS = 253
MAX_ENV_CHARS = MAX_EXTRA_ITEMS * (MAX_ITEM_CHARS + 1)
MAX_PATH_SEGMENT_CHARS = 40
IPV6_LOOPBACK = "::1"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", IPV6_LOOPBACK})
DEFAULT_COMMANDS = frozenset(
    {
        "pytest",
        "python",
        "python3",
        "py",
        "pip",
        "ruff",
        "mypy",
        "git",
        "node",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "tsc",
        "eslint",
        "prettier",
        "vitest",
        "jest",
        "make",
        "go",
        "cargo",
        "mvn",
        "gradle",
    }
)
DEFAULT_EXTENSIONS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".json",
        ".md",
        ".txt",
        ".yaml",
        ".yml",
        ".toml",
        ".html",
        ".css",
        ".java",
        ".go",
        ".rs",
        ".ps1",
        ".sh",
    }
)
_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_HOST = re.compile(r"[a-z0-9.-]+")
_EXTENSION = re.compile(r"\.[A-Za-z0-9_-]+")


def _no_secrets(value: str) -> bool:
    try:
        from asf.agents._shared.security import redact_text, scan_secrets

        return not scan_secrets(value, "map", strict_labels=True) and redact_text(value) == value
    except Exception:
        logger.debug("Map label security check failed", exc_info=False)
        return False


def _valid_segment(value: str) -> bool:
    return bool(
        value
        and value not in (".", "..")
        and len(value) <= MAX_PATH_SEGMENT_CHARS
        and _SEGMENT.fullmatch(value)
        and _no_secrets(value)
    )


def _valid_extension(value: str) -> bool:
    return bool(
        len(value) <= MAX_PATH_SEGMENT_CHARS and _EXTENSION.fullmatch(value) and _no_secrets(value)
    )


def _valid_file(value: str) -> bool:
    parts = value.split("/")
    return bool(len(parts) <= 2 and all(_valid_segment(part) for part in parts))


def normalize_host(value: str) -> str | None:
    if value == IPV6_LOOPBACK:
        return value
    if "://" not in value and not value.startswith("[") and value.count(":") > 1:
        return None
    try:
        parts = urlsplit(value if "://" in value else f"//{value}")
        host = parts.hostname
        _ = parts.port
    except ValueError:
        return None
    return host if _valid_host(host) else None


def is_test_command(argv: tuple[str, ...]) -> bool:
    from asf.agents.test.stages import is_pytest_argv

    if not argv:
        return False
    if is_pytest_argv(argv):
        return True
    executable = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if executable in ("vitest", "jest"):
        return True
    if executable in ("npm", "pnpm", "yarn"):
        return argv[1:2] == ("test",) or argv[1:3] == ("run", "test")
    if executable == "go":
        return argv[1:2] == ("test",)
    return executable in ("mvn", "gradle") and "test" in argv[1:]


def configured_model_label(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_ITEM_CHARS:
        return None
    return value if all(_valid_segment(part) for part in value.split("/")) else None


def _valid_host(host: str | None) -> bool:
    if host == IPV6_LOOPBACK:
        return True
    if not host or len(host) > MAX_ITEM_CHARS or not _HOST.fullmatch(host):
        return False
    return _no_secrets(host)


def _configured_items(
    environ: Mapping[str, str], key: str, validate: Callable[[str], bool]
) -> frozenset[str]:
    raw = environ.get(key, "")
    if not raw:
        return frozenset()
    if len(raw) > MAX_ENV_CHARS:
        logger.warning("Map allowlist entries rejected: configuration too large")
        return frozenset()
    items = raw.split(",")
    valid = [item.strip() for item in items[:MAX_EXTRA_ITEMS] if validate(item.strip())]
    logger.info(
        "Map allowlist entries: %d accepted, %d rejected", len(valid), len(items) - len(valid)
    )
    return frozenset(valid)


@dataclass(frozen=True)
class MapLabelPolicy:
    commands: frozenset[str]
    extensions: frozenset[str]
    files: frozenset[str]
    hosts: frozenset[str]

    def command(self, value: str) -> str:
        label = shell_label(value)
        return label if label in self.commands and _valid_segment(label) else "command"

    def file(self, value: str, committed: frozenset[str] | None) -> str:
        normalized = value.replace("\\", "/")
        label = path_label(normalized)
        extension = PurePosixPath(label).suffix.lower()
        fallback = f"file ({extension})" if extension in self.extensions else "file"
        parts = normalized.split("/")
        if committed is None or any(part in ("", ".", "..") for part in parts):
            return fallback
        if extension not in self.extensions or not _valid_file(label):
            return fallback
        if normalized in committed or label in self.files:
            return label
        return fallback

    def host(self, value: str, trusted: frozenset[str] | None) -> str:
        label = normalize_host(value)
        if label is None or trusted is None:
            return "host"
        return label if label in (trusted | self.hosts | LOOPBACK_HOSTS) else "host"


@dataclass(frozen=True)
class MapHostLabels:
    policy: MapLabelPolicy
    trusted: Callable[[], frozenset[str] | None]

    def label(self, value: str) -> str:
        try:
            return self.policy.host(value, self.trusted())
        except Exception:
            logger.debug("Map host label failed", exc_info=False)
            return "host"


def load_label_policy(environ: Mapping[str, str]) -> MapLabelPolicy:
    commands = _configured_items(environ, "ASF_MAP_EXTRA_COMMANDS", _valid_segment)
    extensions = _configured_items(environ, "ASF_MAP_EXTRA_EXTENSIONS", _valid_extension)
    files = _configured_items(environ, "ASF_MAP_EXTRA_FILES", _valid_file)
    hosts = _configured_items(
        environ, "ASF_MAP_EXTRA_HOSTS", lambda value: normalize_host(value) == value
    )
    return MapLabelPolicy(
        commands=DEFAULT_COMMANDS | commands,
        extensions=DEFAULT_EXTENSIONS | frozenset(item.lower() for item in extensions),
        files=files,
        hosts=hosts,
    )
