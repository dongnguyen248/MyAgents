"""The model providers and agents the settings layer knows by name.

Kept in its own module, free of imports, so the pieces that only need
to *validate* a provider or an agent id (the LLM profile store, the
catalogue) do not drag in the provider gateways and their transports.
:mod:`asf.api.model_settings` re-exports all three names.
"""

from __future__ import annotations

from typing import Any

__all__ = ["MODEL_AGENTS", "PROVIDERS", "agent_key"]

#: Model providers the settings record may name. ``custom`` is any
#: OpenAI-compatible endpoint (a local proxy such as muse2api included).
PROVIDERS = ("scripted", "gemini", "openai", "github-models", "meta", "posco-pgpt", "custom")

#: Agents that call a model and may carry a per-agent model override.
#: Test (no model calls) and the decomposer (complex tier: always the
#: shared model) are absent. Test-all cap: len(MODEL_AGENTS) + 1.
MODEL_AGENTS = ("spec", "plan", "task", "implement", "review", "fix", "artifact-review")


def agent_key(raw: Any) -> str | None:
    """Normalize a request-metadata agent id to a MODEL_AGENTS key.

    Agents stamp their full metadata id (``agent-spec``); settings are
    keyed by the short type (``spec``). Anything unrecognized yields
    None, i.e. "use the shared model".
    """
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if key.startswith("agent-"):
        key = key[len("agent-") :]
    return key if key in MODEL_AGENTS else None
