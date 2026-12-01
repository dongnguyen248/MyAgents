"""Shared hosting provider resolution and pre-flight access verification."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text
from asf.integrations.hosting.factory import build_provider
from asf.integrations.hosting.http import Transport
from asf.integrations.hosting.ports import HostingError, HostingProvider

ProfileSource = Callable[[str], Mapping[str, Any] | None]


class PreflightError(Exception):
    """Pre-flight hosting check failed with an operator-facing code."""

    def __init__(self, code: str, message: str) -> None:
        scrubbed = redact_text(message)
        super().__init__(scrubbed)
        self.code = code
        self.message = scrubbed


@dataclass(frozen=True)
class ProviderLookup:
    profiles: ProfileSource
    environ: Mapping[str, str] | None = None
    transport: Transport | None = None
    tokens: Callable[[str], str | None] | None = None


def repository_for(profiles: ProfileSource, project_id: str) -> Mapping[str, Any] | None:
    """Return the project's repository mapping when present."""
    profile = profiles(project_id) or {}
    repository = profile.get("repository")
    return repository if isinstance(repository, Mapping) else None


def provider_for_project(project_id: str, lookup: ProviderLookup) -> HostingProvider | None:
    """Build the configured HostingProvider for ``project_id``, or None."""
    repo = repository_for(lookup.profiles, project_id)
    if lookup.tokens is None:
        return build_provider(repo, environ=lookup.environ, transport=lookup.transport)
    return build_provider(
        repo,
        environ=lookup.environ,
        transport=lookup.transport,
        stored_token=lookup.tokens(project_id),
    )


def build_preflight(
    *,
    profiles: ProfileSource,
    environ: Mapping[str, str] | None = None,
    transport: Transport | None = None,
    tokens: Callable[[str], str | None] | None = None,
) -> Callable[[str], None]:
    """Return a callable that verifies hosting access for a project_id."""
    lookup = ProviderLookup(
        profiles=profiles,
        environ=environ,
        transport=transport,
        tokens=tokens,
    )

    def _preflight(project_id: str) -> None:
        try:
            provider = provider_for_project(project_id, lookup)
        except HostingError as error:
            raise PreflightError("HOSTING_CONFIG", str(error)) from error
        if provider is None:
            return
        repo = repository_for(profiles, project_id)
        raw_path = repo.get("path") if repo is not None else None
        local_repo = Path(raw_path) if isinstance(raw_path, str) and raw_path.strip() else None
        try:
            provider.verify_access(local_repo=local_repo)
        except HostingError as error:
            raise PreflightError("HOSTING_ERROR", str(error)) from error

    return _preflight
