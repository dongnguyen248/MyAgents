# Implementation Plan: Conversational Prompt Style & Thread-Friendly Retries

**Branch**: `012-conversational-prompt-style` | **Date**: 2026-12-01 | **Spec**: [spec.md](file:///e:/develops/JAVA/MyAgents/specs/012-conversational-prompt-style/spec.md)

## Summary

Add opt-in `promptStyle: "conversational"` support to LLM profiles and agent connections so text-only agents (`spec`, `plan`, `review`) communicate with conversational proxies (like `muse2api`) using a single first-person `user` message (zero `system` messages, trimmed boilerplate) on initial turns and concise follow-up `user` messages on missing-section retries while preserving the `agentId:requestId` thread key. Enforce tool-calling guardrails for `implement`/`test`/`fix` and low-timeout (`< 120s`) warnings in both backend validation and the dashboard UI.

## Technical Context

- **Language/Version**: Python 3.13 (backend), TypeScript / React + Vite + Node `node:test` (dashboard)
- **Code Structure Constraints**: `AGENTS.md` / `.code-structure-baseline.json` (max 30 lines/fn, max 4 params, nesting <= 3, complexity <= 10; new logic in new/non-baselined modules).
- **Gates**: `ruff check`, `ruff format --check`, `mypy src --platform linux`, `bandit`, `check_code_structure.py`, `pytest -q`, `npm --prefix apps/dashboard run build && npm --prefix apps/dashboard test`.

## Architecture & Module Map

1. **Conversational Prompt Formatter** (`src/asf/integrations/conversational_prompt.py` — new):
   - `PROMPT_STYLES = ("standard", "conversational")`, `DEFAULT_PROMPT_STYLE = "standard"`.
   - `format_conversational_messages(messages)` transforms `system` + `user` initial prompts into a single first-person `user` message without redundant rule/context blocks, and collapses multi-turn retry sequences (`assistant` + `user` follow-up) into the concise follow-up `user` message alone so `muse2api` continues the existing `user` thread.
   - Thin integration in `src/asf/integrations/openai_compatible.py` (`prompt_style` kwarg) and `src/asf/api/configured_gateway.py`.
2. **Plan & Spec Concise Retry** (`src/asf/agents/spec/agent.py`, `src/asf/agents/plan/agent.py`):
   - Ensure `PlanAgent` also retries missing template sections with a concise assistant-echo + follow-up user turn (matching `SpecAgent`), which `OpenAICompatibleGateway` automatically compacts to the follow-up turn when `prompt_style == "conversational"`.
3. **Profile Storage, Validation & Guardrails** (`src/asf/api/llm_profiles.py`, `src/asf/api/agent_connections.py`, `src/asf/api/llm_routes.py`):
   - Persist and validate `promptStyle` (`"standard"` | `"conversational"`, default `"standard"`).
   - Reject assigning `"conversational"` profiles to tool-calling agents (`implement`, `test`, `fix`).
   - Provide `timeout_warning` / `connection_warnings` when `promptStyle == "conversational"` and `timeoutSeconds < 120` (recommending `180–300s`, keeping `300s` default).
4. **Dashboard UI** (`apps/dashboard/src/types/llm.ts`, `src/lib/llmProfileDraft.ts`, `src/lib/agentLlm.ts`, LLM/Settings UI components):
   - Add `promptStyle` selection, tool-calling assignment guardrails, and `< 120s` timeout warnings.
