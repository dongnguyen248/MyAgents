"""Deterministic, content-addressed IDs for mechanical review findings."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

_HASH_HEX_LEN = 8


def stable_mechanical_id(kind: str, parts: Sequence[str]) -> str:
    """Build a deterministic M-<kind>-<sha256[:8]> finding identifier."""
    payload = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:_HASH_HEX_LEN]
    return f"M-{kind}-{digest}"


def assign_unique_id(base_id: str, counts: dict[str, int]) -> str:
    """Disambiguate duplicate base IDs within one round in emission order."""
    count = counts.get(base_id, 0) + 1
    counts[base_id] = count
    if count == 1:
        return base_id
    return f"{base_id}-{count}"
