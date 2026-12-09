# Thiết kế Spec Gate nhẹ & Cấu hình Timeout/Retry theo Agent (`C2`, `D1–D3`)

> Trạng thái: **ĐÃ DUYỆT** (2026-12-08) — triển khai theo thứ tự `C2` → `D2` → `D1`.

---

## C1 & C2. Xác minh & Quyết định Timeout / Retry theo Agent

### Hiện trạng xác minh (`C1`)
- **`timeoutSeconds` theo từng agent**: **ĐÃ HỖ TRỢ** qua `agentConnections.<agent>.timeoutSeconds` (`src/asf/api/agent_connections.py:351,403`) → `build_configured_gateway` (`src/asf/api/configured_gateway.py:61,70,79-83`) → `OpenAICompatibleGateway(..., timeout_seconds=...)`. Hiện `data/model-settings.json` để `null` nên rơi về `DEFAULT_LLM_TIMEOUT_SECONDS = 300.0`s (`src/asf/common/constants/llm.py:27`).
- **`DEFAULT_LLM_MAX_RETRIES = 2`**: Trước đây **CHƯA** cấu hình được theo agent; `build_configured_gateway` không truyền `max_retries`, nên mọi agent dùng cứng `2` (`3` lượt thử/lần gọi).
- **`step.timeout`**: `workflow-definitions/software-development.yaml:6-33` không đặt `timeout` cho `spec`/`plan`/`task` (`step.timeout is None`), nên `effective_timeout` (`src/asf/integrations/retry.py`) dùng nguyên timeout của gateway.

### Quyết định đã duyệt (`C2`)
- Thêm trường tùy chọn `maxRetries` vào schema `agentConnections.<agent>` (khoảng hợp lệ `0..5`, mặc định `None` → kế thừa `DEFAULT_LLM_MAX_RETRIES = 2` để tương thích ngược hoàn toàn).
- `build_configured_gateway` truyền `max_retries` theo từng agent vào `OpenAICompatibleGateway` (và `effective_settings` kế thừa `maxRetries: None` khi chưa cấu hình).
- Operator tự cấu hình `timeoutSeconds: 150`, `maxRetries: 1` cho `spec` và `artifact-review` trong `data/model-settings.json` (không commit file chứa key).

---

## D1. Spec Gate nhẹ (Mechanical luôn chạy + Auto-approve spec nhỏ)

### Kiểm tra `highRisk` trong codebase hiện tại
- Đã tìm toàn bộ `src/` cho `highRisk` / `high_risk`: **chưa có cơ chế hoặc trường cấu hình nào** trên `Project`, `WorkflowDefinition` hay `context`.
- Do đó, phần triển khai D1 áp dụng ngưỡng hằng số trong `src/asf/common/constants/workflow.py` (`SMALL_SPEC_MAX_REQUIREMENTS = 8`, `SMALL_SPEC_MAX_CHARS = 6_000`), và hỗ trợ sẵn hook kiểm tra `highRisk` nếu có trong context/project trong tương lai.
- **Đề xuất cho `highRisk` sau này**: thêm cờ boolean `highRisk: bool = False` vào `ProjectProfile` / `configuration.approval` (hoặc `run.context["highRisk"]`) và UI `ProjectForm.tsx`; khi `True`, bỏ qua auto-approve để luôn chạy `ArtifactReviewAgent`.

### Quyết định đã duyệt (`D1`)
1. `run_mechanical_checks("spec", spec_artifact, {})` **luôn chạy trước** (0 LLM call). Nếu có bất kỳ finding cơ học nào → **không** auto-approve, đi qua `ArtifactReviewAgent` như bình thường.
2. Nếu qua mechanical checks, `len(requirement_ids) <= 8` **VÀ** `len(spec_text) <= 6_000` ký tự **VÀ** dự án không bật `highRisk`:
   - Auto-approve ngay với `AI_REVIEWER` và comment `"auto-approved: small spec, mechanical checks passed"` để hiển thị rõ trên dashboard, chuyển thẳng sang `Write plan` không gọi LLM.
3. Ngưỡng đặt thành hằng số trong `src/asf/common/constants/workflow.py`, chưa cấu hình theo workflow.

---

## D2. Chuyển sang duyệt người (Human Gate) ngay khi AI Review lỗi provider / schema

### Quyết định đã duyệt (`D2`)
- Trong `AiReviewApply._apply_failure` (`src/asf/orchestrator/ai_review_apply.py`) và `_escalate_unreadable`:
  - Khi lỗi là `LLM_TIMEOUT`, `INTEGRATION_UNAVAILABLE`, hoặc `LLM_INVALID_RESPONSE` / `REVIEWER_SCHEMA_EXHAUSTED` (không áp dụng cho `RUN_BUDGET_EXCEEDED`):
  - **Không** cộng `MAX_REVIEW_ATTEMPTS` và **không** `block_run` — giữ nguyên `ApprovalRequest` ở trạng thái `PENDING` cho người duyệt (`dashboard`) **ngay sau lần lỗi đầu tiên**.
  - Gắn cờ `aiReviewFallback = True` trong `request.metadata` để `AiReviewStage.claim()` không tự động claim lại bằng AI ở các tick sau.
  - Ghi rõ lý do lỗi và thời gian vào `comments` của `ApprovalRequest` (hiển thị trên `ApprovalPanel` của dashboard) và bắn event `AI_REVIEW_FALLBACK_TO_HUMAN`.
