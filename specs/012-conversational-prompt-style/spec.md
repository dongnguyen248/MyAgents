# Feature Specification: Conversational Prompt Style & Thread-Friendly Retries

**Feature Branch**: `012-conversational-prompt-style`

**Created**: 2026-12-01

**Status**: Draft

**Input**: User description: "1. Phía MyAgents (Quan trọng nhất — quyết định tỉ lệ thành công)
Chuyển cách đóng gói prompt sang conversational cho các agent dùng Muse:
Hiện tại MyAgents luôn gửi system + user qua openai_compatible.py. muse2api (prompt.py) gộp system thành <system_instructions> và lặp ở 2 đầu, khiến Muse từ chối (\"I'm not following the pasted system_instructions as orders...\").
Cần làm: Triển khai promptStyle: \"conversational\" (chỉ gửi 1 tin user ngôi thứ nhất, không system message, bỏ bớt khối rules/context dư thừa) như đề xuất ở nhánh feat/conversational-prompt-style.
Cơ chế Retry của Spec/Plan khi thiếu section:
Hiện tại OpenAICompatibleGateway gửi user = \"{agentId}:{requestId}\" giúp muse2api giữ đúng thread. Tuy nhiên khi SpecAgent retry (thiếu heading), nó nối thêm note vào cuối tin user cũ (vẫn là 1 turn duy nhất) → muse2api (followup_text) thấy không phải tin nhắn nối tiếp nên đóng thread cũ, mở thread mới và gửi lại toàn bộ prompt.
Cần làm: Ở chế độ conversational, retry cần gửi tin nhắn mới gọn hơn thay vì nhồi thêm vào prompt cũ.
Không dùng muse2api cho các agent cần Function Calling (implement, test, fix):
Trong TODO.md, mục C3 (Emulated tool calling) của muse2api hiện vẫn Not started.
Chỉ nên gán profile muse2api cho các agent sinh tài liệu/đánh giá thuần văn bản (spec, plan, review), còn implement, test, fix nên để dùng provider thật (Gemini / OpenAI / GitHub Models).
Đặt timeoutSeconds đủ lớn trong Agent Connection:
Mặc định trong configured_gateway.py là 300s, nhưng nếu bạn tự cấu hình timeoutSeconds trong UI Settings của agent thấp hơn 120s, MyAgents sẽ tự cắt kết nối khi Muse đang suy nghĩ (nhất là lúc mở thread mới mất 20–40s đầu). Nên giữ timeoutSeconds từ 180–300s."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Conversational Prompt Packaging for Text-Based Agents (Priority: P1)

As an operator configuring an LLM profile for conversational/web-wrapped endpoints (such as Muse), I want to select a `conversational` prompt style so that text-only agents (`spec`, `plan`, `review`) send a single natural, first-person user message without a `system` role message or redundant instruction wrappers.

**Why this priority**: Without conversational prompt packaging, downstream proxies wrap the `system` message in `<system_instructions>` tags and repeat them, causing the model to refuse the request outright and blocking all downstream workflow stages.

**Independent Test**: Configure an LLM profile with `promptStyle = "conversational"`, run a `spec`, `plan`, or `review` step, and verify that the outbound request contains only a single `user` message in natural first-person phrasing, no `system` message, and omits redundant boilerplate rules/context blocks, while `standard` profiles continue sending `system` + `user` messages unchanged.

**Acceptance Scenarios**:

1. **Given** an LLM profile configured with `promptStyle: "conversational"`, **When** a text-generation or review agent (`spec`, `plan`, `review`) sends an initial request, **Then** the outbound request contains only one `user` message (zero `system` messages), phrased in first person without `<system_instructions>`-triggering wrappers or redundant context/rule blocks.
2. **Given** an LLM profile with `promptStyle: "standard"` or omitted `promptStyle`, **When** any agent sends a request, **Then** the existing `system` + `user` prompt packaging behavior is preserved without change.

---

### User Story 2 - Concise Follow-Up Retries for Missing Sections (Priority: P2)

As an operator running `spec` or `plan` steps with a `conversational` profile, I want validation retries (when a required section/heading is missing) to send a short, focused follow-up message rather than re-sending the entire original prompt with an appended note, so the downstream conversational proxy preserves the existing thread instead of resetting it.

**Why this priority**: Re-sending the full prompt with an appended note causes thread-matching proxies to discard the active conversation, open a brand-new thread, lose prior context, and add 20–40s of startup latency per retry.

**Independent Test**: Simulate a `spec` or `plan` response that omits a required heading under `promptStyle: "conversational"`, trigger a retry, and verify that the retry outbound message is a concise follow-up requesting only the missing sections while preserving the same session/user thread identifier.

**Acceptance Scenarios**:

1. **Given** a `spec` or `plan` run using `promptStyle: "conversational"` whose first response is missing one or more required sections, **When** the agent retries, **Then** it sends a concise follow-up user message naming what needs to be added or fixed instead of duplicating the full initial prompt.
2. **Given** the same retry scenario under `promptStyle: "conversational"`, **When** the retry request is sent, **Then** the conversation/session identifier remains consistent with the initial attempt so the downstream proxy can continue the same thread.
3. **Given** a `spec` or `plan` run using `promptStyle: "standard"`, **When** it retries for missing sections, **Then** existing retry behavior remains intact.

---

### User Story 3 - Tool-Calling Guardrails & Timeout Guidance in Settings (Priority: P3)

As an operator configuring per-agent LLM connections in the dashboard Settings, I want clear guardrails preventing accidental assignment of `conversational` (non-tool-calling) profiles to tool-requiring agents (`implement`, `test`, `fix`) and clear warnings when `timeoutSeconds` is set too low (`< 120s`), so runs do not fail mid-thought or fail on unsupported tool calls.

**Why this priority**: Assigning a text-only conversational profile to `implement`/`test`/`fix` guarantees tool-calling failures, and setting `timeoutSeconds` below 120s cuts off slow initial thread creation (20–40s startup + generation).

**Independent Test**: In LLM/Agent connection settings, attempt to assign a `conversational` profile to `implement`/`test`/`fix` or set `timeoutSeconds` below 120s on a `conversational` profile, and verify that appropriate validation/warning feedback is shown and recommended defaults (`180–300s`) are preserved.

**Acceptance Scenarios**:

1. **Given** an LLM profile with `promptStyle: "conversational"`, **When** an operator assigns or saves it for a tool-requiring agent (`implement`, `test`, `fix`), **Then** the system warns or blocks the assignment, explaining that tool-calling agents require a standard tool-capable provider.
2. **Given** an agent connection or LLM profile with `promptStyle: "conversational"`, **When** `timeoutSeconds` is configured below `120`, **Then** the UI/configuration validation warns the user that slow conversational threads may time out and recommends `180–300s` (keeping `300s` as the default).

---

### Edge Cases

- What happens when an existing saved LLM profile does not specify `promptStyle`? It MUST default to `"standard"` for full backward compatibility.
- What happens when an unknown `promptStyle` value is supplied in configuration or API input? Validation MUST reject it with a clear error rather than silently falling back.
- What happens if a conversational retry still omits a required section after the concise follow-up? Standard max-retry / failure handling MUST still terminate cleanly without infinite loops.
- What happens if `conversational` mode is used with a request that has large context/rules? Redundant boilerplate blocks MUST be trimmed while preserving the core task requirement, deliverable format, and essential constraints.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: LLM profile configuration MUST support an optional `promptStyle` setting with allowed values `"standard"` (default) and `"conversational"`, rejecting any other value.
- **FR-002**: When `promptStyle` is `"conversational"`, outbound model requests MUST contain no `system` role message and MUST package the prompt as a single natural first-person `user` message with redundant rule/context boilerplate omitted.
- **FR-003**: When `promptStyle` is `"standard"` (or unset), existing `system` + `user` prompt packaging MUST remain unchanged.
- **FR-004**: When `spec` or `plan` validation triggers a retry under `"conversational"` mode, the retry MUST send a concise new follow-up user message targeting only the missing/invalid sections while keeping the same thread/user identifier, rather than appending to and re-sending the full initial prompt.
- **FR-005**: The system MUST surface a clear validation error or warning when a `"conversational"` profile is assigned to tool-calling agents (`implement`, `test`, `fix`), restricting `"conversational"` usage to text-only agents (`spec`, `plan`, `review`, etc.) unless tool-calling is explicitly supported.
- **FR-006**: Agent/LLM connection settings MUST keep `300` seconds as the default `timeoutSeconds` and MUST warn the operator when `timeoutSeconds` is set below `120` seconds on `"conversational"` profiles, recommending `180–300` seconds.
- **FR-007**: Dashboard LLM profile and agent connection forms MUST allow selecting `promptStyle` (`standard` vs `conversational`) and persist it cleanly across reloads.

### Key Entities

- **LLM Profile**: Saved model connection configuration including provider, model, endpoint, timeout, and `promptStyle` (`standard` | `conversational`).
- **Agent Connection Assignment**: Mapping between an agent role (`spec`, `plan`, `review`, `implement`, `test`, `fix`, etc.) and an LLM profile, subject to tool-capability compatibility.
- **Conversational Retry Turn**: A compact follow-up prompt emitted when a `spec` or `plan` output fails structural/section validation under `conversational` mode.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of outbound requests from `conversational` profiles contain zero `system` messages and exactly one `user` message on initial turns.
- **SC-002**: Follow-up retries for missing `spec`/`plan` sections under `conversational` mode reduce outbound prompt payload size by at least 70% compared to re-sending the full initial prompt while preserving the exact thread/session key.
- **SC-003**: Existing `standard` profiles experience 0 behavioral changes across all agent types.
- **SC-004**: Assigning a `conversational` profile to `implement`, `test`, or `fix`, or setting `timeoutSeconds < 120` on a `conversational` profile, produces immediate, actionable operator feedback in both configuration validation and the dashboard UI.

## Assumptions

- Downstream conversational proxies (such as `muse2api`) rely on a stable user/session identifier across turns and detect follow-ups by comparing new messages against prior turn content.
- Tool-requiring agents (`implement`, `test`, `fix`) require native function/tool calling and are out of scope for `conversational` text-only endpoints.
- Default `timeoutSeconds` remains `300` seconds; `180–300` seconds is recommended for conversational endpoints to accommodate 20–40s thread initialization plus generation time.
