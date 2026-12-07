# Rollout Guide: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`, T047)

## 1. Quyết định hiện tại
- **Mặc định trong code**: `"observe"` (`src/asf/agents/_shared/codegen.py:syntax_gate_from_request` và `src/asf/configuration/project.py:syntax_gate_of`).
- **Dự án nội bộ (`MyAgent`)**: Bật tường minh `configuration.syntaxGate.mode: enforce` trong `projects/myagent.yaml` và `docs/projects/myagent.example.yaml`.
- **Lý do**: Hiện chưa có số liệu baseline thật từ MariaDB (`baseline.md`). Giữ mặc định `"observe"` giúp mọi project chưa khai báo `syntaxGate` thu thập được telemetry `observedDetected` an toàn, không làm phát sinh chi phí gọi repair ngoài dự kiến và không chặn nhầm trước khi có dữ liệu thực tế.

---

## 2. Điều kiện chuyển mặc định toàn cục sang `"enforce"`
Chỉ đổi `default_mode` trong code từ `"observe"` sang `"enforce"` khi đạt đủ:
1. **Độ phủ mẫu**: Tối thiểu **20–30 run thật** chạy ở chế độ `observe` trên nhiều loại tác vụ (`ImplementAgent` và `FixAgent`).
2. **Độ chính xác**: Các ca `observedDetected == 1` đối chiếu khớp với lỗi cú pháp thật trong `CODE` artifact; **0 false positive** (không chặn nhầm file hợp lệ).
3. **Ngưỡng đề xuất (chờ người dùng chốt)**:
   - Tỷ lệ repair thành công trên các ca `enforce` thử nghiệm (`repaired / detected`) đạt mức chấp nhận được (đề xuất `>= 70%`, tức `failed / detected <= 30%` trên mẫu tối thiểu).
   - Không có sự cố tăng đột biến thời gian xử lý (`checkDurationMs` trung vị `< 10ms` mỗi file).

---

## 3. Cách theo dõi telemetry (chỉ-đọc)
`syntaxGate` được lưu trong `WorkflowExecution.results` (cột/trường JSON `results` của từng run, bên trong `output["syntaxGate"]` hoặc `errors[0]["details"]["syntaxGate"]`).

### MariaDB (chỉ-đọc)
```sql
SELECT
    id AS run_id,
    project_id,
    JSON_EXTRACT(results, '$[*].output.syntaxGate') AS output_gates,
    JSON_EXTRACT(results, '$[*].errors[*].details.syntaxGate') AS error_gates
FROM workflow_executions
WHERE JSON_SEARCH(results, 'one', 'syntaxGate') IS NOT NULL
ORDER BY started_at DESC
LIMIT 50;
```

### SQLite (chỉ-đọc, môi trường dev/local nếu dùng)
```sql
SELECT
    id AS run_id,
    project_id,
    results
FROM workflow_executions
WHERE results LIKE '%syntaxGate%'
ORDER BY started_at DESC
LIMIT 50;
```

---

## 4. Cách tắt nhanh hoặc loại trừ đường dẫn
- **Tắt hoàn toàn cho một project**: Đặt trong `projects/<project>.yaml`:
  ```yaml
  configuration:
    syntaxGate:
      mode: off
  ```
- **Chuyển về chỉ quan sát (không chặn, không gọi repair)**:
  ```yaml
  configuration:
    syntaxGate:
      mode: observe
  ```
- **Bỏ qua một số file/thư mục cụ thể (khi vẫn bật `enforce`)**:
  ```yaml
  configuration:
    syntaxGate:
      mode: enforce
      excludePaths:
        - "generated/**"
        - "templates/**"
  ```

---

## 5. Khoảng trống đã biết
- Hàm thuần `validate_changeset()` (`src/asf/agents/_shared/codegen.py`) giữ mặc định `mode="enforce"` khi gọi trực tiếp không qua `ValidationOptions`. Kết quả kiểm tra toàn bộ `src/asf/`, `scripts/`, `harness/` cho thấy **chỉ unit test** gọi `validate_changeset()`, còn mọi agent production (`ImplementAgent`, `FixAgent`) đều đi qua `validate_changeset_with_options()` với cấu hình từ `syntax_gate_from_request()`.
