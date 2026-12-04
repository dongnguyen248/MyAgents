# LLM endpoints: profiles, model lists, assignments

The dashboard's **LLM settings** page manages named model endpoints. This
document covers what the backend does behind it, and how to point the
agents at a local OpenAI-compatible proxy such as
[muse2api](https://github.com/dongnguyen248/muse2api).

## The record

`src/asf/api/llm_profiles.py` keeps one JSON file in the backend's data
directory (`llm-profiles.json`; `ASF_LLM_PROFILES_FILE` overrides the
path). It holds the profiles and which agent type each one is assigned
to:

```json
{
  "profiles": [
    {
      "id": "local-proxy",
      "name": "Local muse2api",
      "provider": "custom",
      "baseUrl": "http://127.0.0.1:18610/v1",
      "model": "muse-chat",
      "apiKey": "…",
      "models": ["muse-chat", "muse-spark"]
    }
  ],
  "agentProfiles": { "spec": "local-proxy" }
}
```

Keys are write-only, exactly like the shared key in the model settings:
no endpoint returns one, `keyConfigured` and a last-4 hint are all the UI
sees. Omitting `apiKey` on a save keeps the stored one; `clearKey: true`
drops it. The file is a runtime file — never commit it.

## Loading models

`POST /llm/models` asks the endpoint which model ids it offers:

```json
{ "provider": "custom", "baseUrl": "http://127.0.0.1:18610/v1",
  "apiKey": "sk-…", "profileId": "local-proxy" }
```

The key is the one typed in the dialog, else the one stored on the
profile. `src/asf/api/model_catalogue.py` builds the request:

| Provider | URL tried | Auth |
| --- | --- | --- |
| `custom`, `openai`, `meta` | `{base}/models`, then `{base}/v1/models` when the base is a bare host | `Authorization: Bearer`, retried with `x-api-key` on 401/403 |
| `github-models` | `{base}/models` | `Authorization: Bearer` |
| `gemini` | `{base}/models` (`v1beta` by default) | `?key=` query parameter |

A base URL ending in `/chat/completions` is trimmed first. The response
may be `{"data": [{"id": …}]}`, `{"models": [{"name": "models/…"}]}`,
a bare list, or a registry keyed by id; ids are deduplicated and capped
at 300. Gemini entries that do not support `generateContent` are skipped.

An endpoint that errors, answers with something that is not JSON, or
reports nothing is an explicit failure (`422` with the provider's own
message, e.g. `127.0.0.1:18610 answered 401: invalid key`) — never an
empty list that would look like success.

### muse2api

muse2api listens on `http://127.0.0.1:18610` and serves the OpenAI
protocol under `/v1`. Create a profile with:

- **Provider**: `custom` (OpenAI-compatible endpoint)
- **Base URL**: `http://127.0.0.1:18610/v1`
- **API key**: the key from muse2api (`MUSE2API_API_KEY`, or the one it
  generates into `data/api_key` on first start)
- **Load models**, then pick one from the list.

## What a profile does to a run

Saving a profile does not route anything by itself: the model settings
(provider, base URL, key, model) are what the routing gateway reads.

- **Agent pages**: the LLM section of an agent is a picker over these
  profiles — it lists them by name and shows the endpoint of the chosen
  one. Nothing is typed per agent any more; adding an endpoint is a
  profile, and picking it is one select. `GET /llm/assignments` returns
  the current choice per agent type (agent type → profile id).
- `PUT /agents/{agent_id}/llm` is what the picker saves with. It writes
  the endpoint into the settings' `agentConnections[agent]` and the
  model into `agentModels[agent]`, which is what the routing gateway
  reads; "inherit the shared settings" (a `null` profile id) or deleting
  the profile clears both again.
- On a fresh install — settings still say `scripted` — the first profile
  saved with a model **becomes the shared model**, so a setup done
  entirely on the LLM page works. Once a provider is configured this
  never fires: the shared model and the per-agent assignments are the
  operator's.

`POST /llm/profiles/{id}/test` makes one tiny completion through the
profile and reports the provider's error text when it fails.

## The preflight checks the endpoint the run will use

Before the first model call the run preflight opens a TCP connection to
the model endpoint (`_check_provider`): three attempts, two seconds
each, and only then `PROVIDER_UNREACHABLE`. It resolves that endpoint
the same way dispatch does — `effective_settings(agent)` for the agent
of the step the run is on — so a per-agent profile wins over the shared
`baseUrl`. A shared `baseUrl` left pointing at an old local proxy does
not block a run whose first agent has its own, live profile.

A provider that stays unreachable escalates before any work happens,
so the escalated panel offers **Retest** (fix the endpoint, then
retest) and no fix budget: `budget` is `null` and the reason says which
`host:port` was checked. Missing Python modules (`ENV_FAILURE`) keep
their own stop — Resume or Replace test commands.

## Reply format and the spec agent

The spec (and plan) agents require the template's `## ` sections in the
model's reply. Providers differ in how they render a heading, so
`src/asf/agents/_shared/reply_text.py` compares titles rather than raw
lines: `## Title`, `### Title`, `## 1. Title`, `**Title**`, `Title:` and
`## Title ##` all name the same section, and a recognised title is
rewritten to the canonical `## Title` before the reply is stored.

Spacing inside a title is optional too (`Scope (in/out)` names the same
section as `Scope (in / out)`); the words and their case are not.

A reply that names none of them still fails with
`LLM_INVALID_RESPONSE` and `missingSections` in the error details: the
agent asks once more, listing the headings to write, and fails the step
rather than storing a spec the review gate cannot read.

The error details stay free of model output (counts, codes and the
missing section names only — see
`tests/unit/test_invalid_response_diagnostics.py`), so the reply itself
is read from the backend log, where the rejection records a redacted,
bounded preview:

```
WARNING asf.agents.spec.agent: Spec model response rejected due to missing sections (attempt 1, missing=['## Scope (in / out)']): '# SPEC: ...'
```

The failure banner lists every missing section on one line, so the
counts (`replyChars`, `finishReason`, `repairsAttempted`) stay visible
next to them.

The second attempt is sent as **new turns** — the first prompt is left
untouched, the rejected reply comes back as the `assistant` turn (capped
at 1200 characters) and a short `user` turn answers the question the
model asked ("shall I draft that SPEC here in chat?" → "Yes — draft it
here and now"). All three routes end somewhere useful:

- a chat-UI bridge that keeps the thread (muse2api) strips the leading
  assistant turn and sends only the answer, so the model hears the reply
  to its own question;
- a plain chat-completions API sees an ordinary repair turn;
- a bridge that had to open a new thread still shows the model its own
  refusal, then the instruction.

For the same reason the OpenAI-compatible gateway sends the step's
identity as the request's `user` field (`agentId:requestId`,
`src/asf/integrations/openai_compatible.py`). muse2api continues a
muse.ai conversation **only** for a non-empty `user`; without one every
request opens a fresh thread and the repair turn is just the whole
prompt again. Two steps never share a key, and OpenAI itself reads
`user` for abuse monitoring only.

For the same reason the OpenAI-compatible gateway sends the step's
identity as the request's `user` field (`agentId:requestId`,
`src/asf/integrations/openai_compatible.py`). muse2api continues a
muse.ai conversation **only** for a non-empty `user`; without one every
request opens a fresh thread and the repair turn is just the whole
prompt again. Two steps never share a key, and OpenAI itself reads
`user` for abuse monitoring only.

If that reply still carries **no markdown heading at all**, the agent
makes one last attempt with a plain order (`_document_order_messages`):
a two-message request — "you write specifications, reply with the
markdown document only" and the title line, the template headings and
the requirement. A chat assistant that read the harness prompt as a
document to discuss still answers a plain order, and the harness is
dropped for that one call so nothing in it looks like a prompt. A reply
that *has* headings but misses some never gets this attempt: it is
already writing a document, so the note above is sent instead.

If the retry also comes back without headings, the model behind the
proxy is not following the template: a chat assistant replies in prose
no matter how the contract is worded, so a different model or provider
(one that accepts `system` messages as instructions) is the fix.
