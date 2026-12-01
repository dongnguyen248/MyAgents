# Tasks: Conversational Prompt Style & Thread-Friendly Retries

**Input**: Design documents from `specs/012-conversational-prompt-style/`

## Phase 1: Conversational Prompt Packaging (`FR-001`, `FR-002`, `FR-003`)

- [x] **T001** Write failing unit tests in `tests/unit/test_conversational_prompt.py` verifying: `promptStyle="conversational"` emits 0 `system` messages and 1 first-person `user` message with redundant rule/context blocks trimmed, `promptStyle="standard"` (default) preserves `system` + `user` unchanged, and `configured_gateway.build_configured_gateway` forwards `promptStyle`.
- [x] **T002** Implement `src/asf/integrations/conversational_prompt.py` and wire `prompt_style` into `src/asf/integrations/openai_compatible.py` and `src/asf/api/configured_gateway.py`.

## Phase 2: Concise Follow-Up Retries for Spec & Plan (`FR-004`)

- [ ] **T003** Write failing unit tests in `tests/unit/test_conversational_retry.py` verifying: missing-section retry in `SpecAgent` and `PlanAgent` under `promptStyle="conversational"` sends only a concise follow-up `user` message (>= 70% smaller than initial prompt) with the same `agentId:requestId` `user` key, while `"standard"` keeps existing multi-turn repair behavior.
- [ ] **T004** Add missing-section concise retry support to `src/asf/agents/plan/agent.py` (matching `SpecAgent`) and ensure `format_conversational_messages` collapses repair turns to the concise follow-up message.

## Phase 3: LLM Profile Validation, Tool-Calling Guardrails & Timeout Warnings (`FR-001`, `FR-005`, `FR-006`)

- [ ] **T005** Write failing unit tests in `tests/unit/test_llm_prompt_style_settings.py` verifying: `LlmProfiles` & `agent_connections` persist/validate `promptStyle` (default `"standard"`, reject invalid), block assigning `"conversational"` to `implement`/`test`/`fix`, and warn when `timeoutSeconds < 120` on `"conversational"` profiles (default `300s`).
- [ ] **T006** Update `src/asf/api/llm_profiles.py`, `src/asf/api/agent_connections.py`, and `src/asf/api/llm_routes.py` with `promptStyle`, tool-calling agent guardrails, and timeout warnings.

## Phase 4: Dashboard UI (`FR-007`, `SC-004`)

- [ ] **T007** Write failing dashboard tests in `apps/dashboard/tests/llmProfileDraft.test.ts` and `apps/dashboard/tests/agentLlm.test.ts` for `promptStyle` draft/input round-trip, tool-calling agent restriction (`implement`, `test`, `fix`), and `< 120s` timeout warning.
- [ ] **T008** Update `apps/dashboard/src/types/llm.ts`, `apps/dashboard/src/lib/llmProfileDraft.ts`, `apps/dashboard/src/lib/agentLlm.ts`, and LLM profile/connection form components.
