# Chẩn đoán vòng lặp Spec Review (`05e6402b`, task `test-workflow`)

## A1. Phân loại 7 finding Round 1 của `ArtifactReviewAgent`

Dữ liệu từ artifact `7dfa0b6c-4aa1-4b7c-a00c-f3865a29c770` (`round=1`, `verdict=REQUEST_CHANGES`, `usage=(14,777 prompt, 1,126 completion)`, `dur=49.154s`):

| ID | Severity | Category | Location | Tóm tắt nội dung | Phân loại | Lý do |
|---|---|---|---|---|---|---|
| `F-001` | `MAJOR` | `CONSISTENCY` | `REQ-05, REQ-01, REQ-03` | `a+b` cho `add([1], [2])` hay `add('a', 'b')` có thể chạy được nhưng `REQ-05` yêu cầu từ chối non-number bằng `TypeError`. | **LỆCH SEVERITY** | Nên là `MINOR` hoặc xử lý ở `Plan`/test; với task `add(a, b)` thì `REQ-02` (`int`/`float`) + `REQ-05` (`TypeError` cho non-number) đã đủ rõ để implement kiểm tra `isinstance(..., (int, float))`. |
| `F-002` | `MAJOR` | `CLARITY` | `REQ-02, REQ-05, Open questions` | Chưa chốt `bool` (lớp con của `int`) có bị từ chối hay không. | **LỆCH SEVERITY / NHIỄU** | `SPEC v1` **đã tự liệt kê** điểm này trong `## Open questions` (*"Chưa quyết định: có nên từ chối tường minh giá trị `bool` hay không..."*). |
| `F-003` | `MAJOR` | `COMPLETENESS` | `REQ-01, REQ-06, Open questions` | Vị trí `utils.py` và đường dẫn import chưa được xác nhận. | **LỆCH SEVERITY / NHIỄU** | `SPEC v1` **đã tự ghi giả định** trong `## Open questions` (*"Vị trí chính xác của `utils.py` chưa được xác nhận trong yêu cầu"*); `SpecAgent` không được cấp quyền đọc repo nên không thể tự biết. |
| `F-004` | `MINOR` | `TESTABILITY` | `AC-04..06, REQ-05..07` | `AC-05`/`AC-06` chưa có tiêu chí test `pytest.raises(TypeError)`. | **HỢP LÝ** | Bổ sung AC kiểm thử cho `REQ-05` ở mức `MINOR` là đúng. |
| `F-005` | `MINOR` | `TESTABILITY` | `AC-01, AC-02, REQ-03` | `AC-01`/`AC-02` chưa assert rõ `type(...) is int` / `float`. | **HỢP LÝ** | Góp ý chi tiết hóa test ở mức `MINOR`. |
| `F-006` | `MINOR` | `CLARITY` | `REQ-02, Open questions` | `Decimal`, `Fraction`, `complex` nằm ngoài phạm vi nhưng chưa chốt có ném `TypeError` không. | **NHIỄU** | `SPEC v1` **đã tự ghi** các kiểu này nằm ngoài phạm vi trong `## Open questions`. |
| `F-007` | `MINOR` | `TESTABILITY` | `AC-06, Open questions` | `AC-06` giả định dùng `pytest` nhưng `Open questions` ghi mới là giả định. | **NHIỄU** | `SpecAgent` không có repo/config nên buộc phải giả định `pytest` và ghi rõ trong `Open questions`. |

**Kết luận A1**: Cả 2 finding `F-002` (`bool`) và `F-003` (`utils.py`) đều đánh **`MAJOR`** (gây `REQUEST_CHANGES`) vào chính những điểm `SPEC v1` đã chủ động ghi nhận trong `## Open questions`, cùng `F-006` (`Decimal`/`Fraction`/`complex`) và `F-007` (`pytest`).

---

## A2. Vì sao revise 2 lần mà trùng `REQ-05` (`M-dup-req-245229a3`) không được sửa?

1. **Định dạng feedback mà `SpecAgent` nhận khi revise (`(a)`)**:
   - `render_feedback` (`src/asf/agents/artifact_review/render.py:71-91`) format thành 1 dòng:
     `- [M-dup-req-245229a3][BLOCKER][CONSISTENCY] REQ-05: Requirement id REQ-05 is defined more than once. -> Keep exactly one definition of REQ-05.`
   - `revision_sections` (`src/asf/agents/_shared/prompt_context.py:51-63`) đưa toàn bộ `## Previous specification` + `## Reviewer feedback` vào user message của `SpecAgent`.
   - **Điểm mù**: Thông báo không chỉ ra 2 dòng cụ thể nơi `REQ-05` xuất hiện, trong khi `_check_duplicate_requirements` (`src/asf/agents/artifact_review/checks.py:234-245`) dùng `REQ_ID_PATTERN.findall(functional)` trên **toàn bộ text của `## Functional requirements`** — tức là **bất kỳ tham chiếu chéo nào** (như `"... tuân theo REQ-05"` nằm trong dòng định nghĩa `REQ-02` hoặc `REQ-09`) đều bị đếm thành một lần "định nghĩa" `REQ-05`!
2. **Viết lại toàn bộ spec gây phình (`(b)`)**:
   - Đúng: `SpecAgent` nhận cả `Previous specification` và viết lại toàn bộ tài liệu (từ `5,607` chars ở `v1` phình lên `9,618` chars ở `v2` và `9,684` chars ở `v3`).
3. **So sánh `REQ` ID giữa `v1`, `v2`, `v3` (`(c)`)**:
   - **`SPEC v1`** (`5,607` chars): `8` lần khớp `REQ-` (`REQ-01..REQ-08`, `dups=[]`).
   - **`SPEC v2`** (`9,618` chars): khi sửa theo 7 finding Round 1, `SpecAgent` thêm `REQ-09` và viết tham chiếu chéo tới `REQ-05` bên trong mô tả của `REQ-02`/`REQ-09` → `10` lần khớp `REQ-` (`9` unique, `dups=['REQ-05']`).
   - **`SPEC v3`** (`9,684` chars): `SpecAgent` chỉ thấy 1 dòng `- REQ-05:` nên không nhận ra tham chiếu chéo trong `REQ-02` (`"tuân theo REQ-05"`) và `REQ-09` bị `_check_duplicate_requirements` bắt lỗi → `11` lần khớp `REQ-` (`9` unique, vẫn `dups=['REQ-05']`).

---

## A3. Ảnh hưởng của `rules_section` tới `SpecAgent` và `ArtifactReviewAgent`

- **Có chép rule code thành NFR thừa**:
  - `SPEC v1` `## Non-functional requirements` ghi nguyên các rule code không liên quan tới hàm `add(a, b)`:
    - *"Cấu trúc mã: chỉ thêm một hàm, không thêm class mới, nên các giới hạn về class (tối đa 300 dòng mỗi class, tối đa 10 phương thức công khai) không bị chạm tới. Không thêm hằng số mới; nếu sau này cần hằng số, hằng số phải đặt trong file constants chuyên biệt..."* (từ `Code Structure Rules` & `Constants and Magic Values Rules`).
    - *"Bảo mật: ... không có bản ghi hay thao tác nào cần phân quyền truy cập cấp đối tượng... Không có bề mặt tấn công mạng, không có đầu vào từ HTTP..."* (từ `Security Rules`).
    - *"Xử lý lỗi: không dùng mã trạng thái HTTP thô và không dùng cơ chế `BusinessException`/`ErrorCode` của tầng API..."* (từ rule API/Error).
- **Kích thước thực tế**:
  - `SpecAgent` dùng `BuildDesignSystemContent` (`src/asf/agents/_shared/design_prompts.py:57`) với `RulesFilterOptions(agent="spec", stack=stack, budget=2500)`, nên phần rules của `SpecAgent` đã bị cắt ở mức `<= 2,500` chars (tổng prompt `SpecAgent` là `4,217` tokens).
  - Ngược lại, `ArtifactReviewAgent` (`src/asf/agents/artifact_review/prompts.py:238`) gọi `rules_section(project, _RULES_INTRO, agent="artifact-review")` mà **không truyền `RulesFilterOptions`**, và `"artifact-review"` không nằm trong `DESIGN_AGENTS` (`src/asf/agents/_shared/rules.py:24`), nên nhận trọn **20,465–20,711 chars** rules TS/React/Code Structure/Constants — làm prompt Round 1 phình lên **14,777 tokens**.

---

## A4. Quy tắc `NO_PROGRESS`

- Theo `detect_stagnation` (`src/asf/agents/artifact_review/verdict.py:144-163`) và `AiReviewApply._stagnated` (`src/asf/orchestrator/ai_review_apply.py:287-313`), nếu còn ít nhất 1 `BLOCKER` và `previous_ids <= current_ids` thì hệ thống **escalate `NO_PROGRESS` ngay sau 1 lần revise thất bại** (tức ngay ở Round 2 với Round 1, hoặc Round 3 với Round 2 trong run `05e6402b`).
- Hiện tại **không có** bước sửa nhỏ có mục tiêu nào trước khi escalate khi `_has_open_blocker` là `True`.
