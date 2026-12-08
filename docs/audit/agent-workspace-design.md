# Thiết kế mở rộng khả năng đọc codebase cho Agent (`B1`, `B2`, `B3`)

> Tài liệu thiết kế chờ duyệt — **chưa** sửa code cho B1–B3.

---

## B1. Cho `SpecAgent` và `PlanAgent` nhìn thấy repo (chỉ đọc)

### Phương án đề xuất: Truyền snapshot đã dựng sẵn (`TreeListing` + `RepoMap` / context bounded) thay vì cấp `RepositoryPort` tự do
- **Lý do**:
  - `SpecAgent` và `PlanAgent` không có `expectedFiles` và không cần đọc nội dung file tùy ý. Nếu cấp `RepositoryPort` trực tiếp, việc gọi nhiều `read_file` bên trong agent dễ làm prompt phình to, khó kiểm soát determinism và tăng rò rỉ dữ liệu.
  - Thay vào đó, ở lớp orchestrator / `WorkspaceBindingAgent` (khi `workspace.has_local_root(project_id)` là `True`), dựng sẵn một `repoContext` chỉ-đọc gồm:
    1. `build_tree_listing(repository, ref="HEAD", max_paths=TREE_LISTING_MAX_PATHS)` (đã ẩn `_IGNORED_DIRS` + các đường dẫn bị chặn bởi `ALWAYS_DENIED_*` sau A1).
    2. Outline cấu trúc mức nông (hoặc `build_repo_map` với `expected_files=[]` và `max_chars` giới hạn chặt, ví dụ `3000–4000` chars cho `SpecAgent`, `6000` chars cho `PlanAgent`).
- **Giới hạn kích thước / token**:
  - Tổng phần `repoContext` chặn cứng (hard cap): `<= 4,000` chars (~1,000 tokens) cho `SpecAgent` và `<= 6,000` chars (~1,500 tokens) cho `PlanAgent`; cắt ở ranh giới dòng kèm dòng báo `... (truncated)`.
- **Ảnh hưởng tới cache & determinism của test scripted**:
  - Đặt `repoContext` trong `user` message (sau `system` prompt cố định) để **không phá prefix prompt cache** (`cachePrefixMessages: 1`).
  - Với project **không có `repository.path`** (chế độ in-memory/scripted hoặc test cũ không gắn `LocalWorkspace`), `repoContext` để rỗng/bỏ qua hoàn toàn → **100% tương thích ngược**, không làm lệch golden prompt tests hiện có.
- **Rủi ro lộ dữ liệu**:
  - Đã được giảm thiểu bởi bộ lọc A1 (`ALWAYS_DENIED_*` + `read_contained_nofollow_bytes`) và `redact_text` trước khi đưa vào prompt.
- **Rủi ro kỹ thuật**:
  - Nếu repo mới khởi tạo chưa có commit (`HEAD` rỗng), `LocalRepository` đọc working tree bình thường nhưng `git` worktree chưa tồn tại trước bước code; cần đọc từ `plain_root` chỉ-đọc.
- **File dự kiến bị ảnh hưởng**:
  - `src/asf/agents/spec/{agent,prompts,factory}.py`
  - `src/asf/agents/plan/{agent,prompts,factory}.py`
  - `src/asf/api/demo.py` (hoặc `WorkspaceBindingAgent` cho role `spec`/`plan`)
  - `tests/unit/test_spec_agent.py`, `tests/unit/test_plan_agent.py`, `tests/unit/test_prompt_goldens.py`
- **Kế hoạch test**:
  - Project không có `repository.path` → prompt `SpecAgent`/`PlanAgent` giữ nguyên y hệt hiện tại.
  - Project có `repository.path` → prompt có danh sách file thật (đã ẩn `.env`, `*.key`) và không vượt `max_chars`.
- **Câu hỏi cần chốt**:
  1. `SpecAgent` chỉ cần cây file (`TreeListing`) hay cần thêm outline từ `build_repo_map`?
  2. Giới hạn cứng `max_chars` mong muốn cho `SpecAgent` (`4000`?) và `PlanAgent` (`6000`?) là bao nhiêu?

---

## B2. Truy xuất nội dung (`grep`) theo kiến trúc pipeline cố định

### Thiết kế pipeline cố định (không tool-calling loop động)
- **Kiến trúc**: Thêm method chỉ-đọc trên `RepositoryPort` (hoặc module riêng `src/asf/agents/_shared/repo_search.py` sử dụng `RepositoryPort.list_tree` + `read_file` nếu muốn giữ `RepositoryPort` tối giản; khuyến nghị module riêng dùng `list_tree` + `read_file` trước để không phải sửa mọi fake `RepositoryPort` trong test, sau này có thể tối ưu bằng adapter):
  1. **Trích xuất từ khóa tất định**: lấy định danh (`PascalCase`, `snake_case`, tên module/file, route path) từ `requirement` / `task.description` / `task.expectedFiles` bằng regex xác định (không dùng LLM).
  2. **Lọc & xếp hạng**:
     - Chỉ duyệt các path từ `list_tree` (đã loại `_IGNORED_DIRS` và file bị chặn bởi A1).
     - Ưu tiên file cùng thư mục với `expectedFiles` hoặc có tên file khớp từ khóa, kết hợp `build_repo_map`.
  3. **Giới hạn cứng**: tối đa `MAX_SEARCH_FILES_SCANNED = 80`, `MAX_SEARCH_MATCHES = 20`, mỗi match tối đa `1` dòng ngữ cảnh ± `2` dòng, tổng snippet `<= 4,000` chars.
- **Ai gọi**:
  - `TaskAgent` (khi lập `expectedFiles`), `ImplementAgent` (khi `expectedFiles` có file mới hoặc cần tìm call-site), và `FixAgent` (khi lỗi nhắc tới symbol nằm ngoài `expectedFiles`).
- **Đánh giá các giới hạn hiện tại trong `src/asf/agents/_shared/repomap.py`**:
  - `MAX_OUTLINE_FILES = 12`: **Đáng nâng lên `20–24`** khi repo lớn có nhiều file lân cận, vì mỗi outline chỉ trích signature ngắn nên tốn ít token.
  - `TREE_LISTING_MAX_PATHS = 400`: **Giữ nguyên hoặc nâng nhẹ lên `600`**; quá lớn sẽ lãng phí token cho thư mục sâu.
  - `READ_MAX_BYTES = 65536` (64 KB cho repomap scan): **Giữ nguyên** — file > 64 KB thường là generated/bundle hoặc data, không nên scan import/outline.
  - `MAX_TREE_DEPTH = 6`: **Giữ nguyên** (đủ cho hầu hết cấu trúc `src/...` của Python/TS/Java mà tránh đi sâu vào cây lồng nhau).
- **Rủi ro**:
  - Scan nhiều file bằng Python thuần trên repo > 5,000 file có thể chậm nếu không giới hạn `MAX_SEARCH_FILES_SCANNED` và bỏ qua file nhị phân / > `READ_MAX_BYTES`.
- **File dự kiến bị ảnh hưởng**:
  - `src/asf/agents/_shared/repo_search.py` (mới)
  - `src/asf/agents/{task,implement,fix}/agent.py` & `prompts.py`
  - `tests/unit/test_repo_search.py`
- **Kế hoạch test**:
  - Tìm đúng snippet theo định danh; bỏ qua `.env`, `*.key`, `node_modules`, `.git`; không vượt `MAX_SEARCH_MATCHES` và cap ký tự; không crash với file binary/non-UTF8.
- **Câu hỏi cần chốt**:
  1. Triển khai `repo_search` qua `list_tree` + `read_file` ở `_shared/repo_search.py` hay thêm `search_text(...)` trực tiếp vào `RepositoryPort` (và `InMemoryRepository`)?
  2. Có bật bước `grep` cố định cho `TaskAgent` ngay đợt đầu hay chỉ `ImplementAgent` + `FixAgent` trước?

---

## B3. Đo hiệu quả trước/sau (`harness/` và `evaluation/`)

### Hiện trạng `harness/` và `src/asf/evaluation/`
- **`harness/evaluation/`** (`cases.py`, `runner.py`, `cli.py`):
  - Hiện là runner **offline, deterministic, scripted** (`ScriptedModelGateway`) chỉ chạy đến **`SpecAgent` + `PlanAgent`** (`EvaluationRunner`), chấm hoàn thành (`must_complete`), số revision, và sự tồn tại của `expected_artifacts`. Chưa gắn `TaskAgent`/`ImplementAgent`/`TestAgent`/`LocalWorkspace`.
- **`harness/harness2/`**:
  - Có khung H2 (`demo` offline với fake solver), `run`/`judge`/`report` chưa nối LLM thật (`cli.py:29-30`).
- **`src/asf/evaluation/`** (`service.py`, `aggregates.py`, `models.py`):
  - Tổng hợp metrics từ dữ liệu run thực tế (agent run counts, duration, review pass rate, test pass rate, AI review metrics).

### Đề xuất 4 task mẫu cố định & tiêu chí chấm
1. **Task 1 (Bug fix nhỏ trên 1 module có sẵn)**: thêm validation/edge-case vào một hàm Python hiện có + test tương ứng.
2. **Task 2 (Feature nhỏ xuyên 2 lớp)**: thêm 1 field/query param mới từ service → API route + test.
3. **Task 3 (Sửa lỗi đa file theo import)**: đổi chữ ký 1 helper dùng chung ở 2–3 file call-site (kiểm tra tác dụng của `B2` grep tìm call-site).
4. **Task 4 (Task trên dự án TS/React hoặc cấu trúc nhiều thư mục)**: kiểm tra `TaskAgent`/`SpecAgent` chọn đúng đường dẫn file thật (`B1`).

- **Tiêu chí chấm**:
  1. `expectedFiles` accuracy (% đường dẫn do `TaskAgent` đề xuất thực sự tồn tại hoặc đúng vị trí quy ước trong repo).
  2. `ChangeSet` apply rate (% lần `ImplementAgent` xuất `ChangeSet` hợp lệ và `apply_changeset` thành công ngay lần đầu, không lỗi `SEARCH/REPLACE` hay path sai).
  3. First-pass test rate & final `COMPLETED` rate (`TestAgent` PASS mà không cần vòng `Fix`, hoặc tổng số vòng `Fix` giảm).
  4. Prompt size / token overhead (`fixPromptMetrics`, `prompt_tokens`).

- **Phân tách phần chạy được với scripted vs cần LLM thật**:
  - **Chạy được với `ScriptedModelGateway` (offline)**: kiểm chứng pipeline wiring, prompt có chứa đúng tree/repo_map/grep snippet, `ChangeSet` áp được vào worktree, test command chạy thật qua `LocalSandbox`, và metrics ghi nhận đúng.
  - **Cần LLM thật**: đo chất lượng suy luận thực tế (LLM có chọn đúng `expectedFiles`, có sửa đủ call-site, giảm tỷ lệ đoán sai đường dẫn và giảm số vòng `Fix` hay không).

- **Rủi ro**:
  - Kết quả với LLM thật có tính ngẫu nhiên giữa các lần gọi → cần chạy mỗi task tối thiểu `k=3` lần hoặc so sánh trên cùng model/temperature cố định.
- **File dự kiến bị ảnh hưởng**:
  - `harness/evaluation/{cases.py,runner.py}` (mở rộng hỗ trợ `Task`→`Implement`→`Test` trên fixture repo tạm)
  - `tests/unit/test_evaluation_runner.py` (hoặc tương đương)
- **Câu hỏi cần chốt**:
  1. Bạn muốn mở rộng `harness/evaluation/runner.py` cho benchmark đến `TestAgent` trên `tmp_path` git repo ngay, hay giữ `harness/evaluation/` chỉ test `Spec/Plan` và tạo benchmark suite riêng cho full code loop?
  2. Bạn có sẵn bộ 3–5 task lịch sử từ `myagent` (như `implement-pagination-for-execution-history`) để đóng băng làm fixture benchmark không?
