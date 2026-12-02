"""The named-LLM-endpoint store behind the dashboard's LLM page."""

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.llm_profiles import LlmProfiles, profile_view


def _store(tmp_path: Path | None = None) -> LlmProfiles:
    return LlmProfiles(tmp_path / "llm-profiles.json" if tmp_path else None)


def test_a_saved_profile_never_exposes_its_key() -> None:
    store = _store()
    saved = store.save(
        "local-proxy",
        {
            "name": "Local muse2api",
            "provider": "custom",
            "baseUrl": "http://127.0.0.1:18610/v1",
            "model": "muse-chat",
            "apiKey": "sk-secret-1234",
        },
    )
    assert saved["keyConfigured"] is True
    assert saved["keyHint"] == "…1234"
    assert "apiKey" not in saved
    assert "sk-secret-1234" not in json.dumps(store.public())


def test_an_omitted_key_keeps_the_stored_one_and_clear_key_drops_it() -> None:
    store = _store()
    base = {"provider": "custom", "baseUrl": "http://proxy/v1", "model": "m", "apiKey": "sk-1"}
    store.save("p", base)
    store.save("p", {**{k: v for k, v in base.items() if k != "apiKey"}, "name": "renamed"})
    assert (store.find("p") or {})["apiKey"] == "sk-1"
    store.save("p", {"clearKey": True})
    assert (store.find("p") or {})["apiKey"] == ""


def test_the_custom_provider_needs_a_base_url() -> None:
    with pytest.raises(ValueError, match="base URL"):
        _store().save("p", {"provider": "custom", "model": "m"})


def test_a_base_url_must_be_http() -> None:
    with pytest.raises(ValueError, match="http"):
        _store().save("p", {"provider": "custom", "baseUrl": "proxy:18610", "model": "m"})


def test_an_unknown_provider_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown model provider"):
        _store().save("p", {"provider": "nope", "model": "m"})


def test_a_profile_id_cannot_carry_a_path_separator() -> None:
    with pytest.raises(ValueError, match="Invalid profile id"):
        _store().save("../etc/passwd", {"provider": "scripted"})


def test_the_loaded_model_list_is_cached_on_the_profile() -> None:
    store = _store()
    store.save("p", {"provider": "custom", "baseUrl": "http://proxy/v1", "model": "m"})
    saved = store.note_models("p", ["muse-chat", "muse-spark", "muse-chat"])
    assert saved is not None and saved["models"] == ["muse-chat", "muse-spark"]


def test_assigning_and_unassigning_an_agent() -> None:
    store = _store()
    store.save("p", {"provider": "scripted"})
    store.assign("spec", "p")
    assert store.profile_of_agent("spec") == "p"
    assert store.agents_on("p") == ["spec"]
    store.assign("spec", None)
    assert store.profile_of_agent("spec") is None
    with pytest.raises(ValueError, match="Unknown LLM profile"):
        store.assign("spec", "missing")


def test_deleting_a_profile_drops_its_assignments() -> None:
    store = _store()
    store.save("p", {"provider": "scripted"})
    store.assign("spec", "p")
    assert store.delete("p") is True
    assert store.profile_of_agent("spec") is None
    assert store.delete("p") is False


def test_a_saved_profile_survives_a_restart(tmp_path: Path) -> None:
    first = _store(tmp_path)
    first.save(
        "p",
        {"provider": "custom", "baseUrl": "http://proxy/v1", "model": "m", "apiKey": "sk-9"},
    )
    first.assign("plan", "p")
    second = _store(tmp_path)
    assert second.find("p") is not None
    assert (second.find("p") or {})["apiKey"] == "sk-9"
    assert second.profile_of_agent("plan") == "p"


def test_a_corrupt_stored_entry_is_skipped_not_fatal(tmp_path: Path) -> None:
    path = tmp_path / "llm-profiles.json"
    path.write_text(
        json.dumps(
            {
                "profiles": [
                    {"id": "bad", "provider": "nope"},
                    {"id": "good", "provider": "scripted", "model": "", "name": "Kept"},
                ],
                "agentProfiles": {"spec": "bad", "plan": "good"},
            }
        ),
        encoding="utf-8",
    )
    store = LlmProfiles(path)
    assert [p["id"] for p in store.public()] == ["good"]
    assert store.profile_of_agent("spec") is None
    assert store.profile_of_agent("plan") == "good"


def test_the_public_view_is_the_contract_shape() -> None:
    view = profile_view(
        {
            "id": "p",
            "name": "P",
            "provider": "openai",
            "baseUrl": "",
            "model": "gpt-4o",
            "apiKey": "",
            "models": ["gpt-4o"],
        }
    )
    assert set(view) == {
        "id",
        "name",
        "provider",
        "baseUrl",
        "model",
        "models",
        "promptStyle",
        "keyConfigured",
        "keyHint",
    }
    assert view["keyConfigured"] is False and view["keyHint"] == ""
