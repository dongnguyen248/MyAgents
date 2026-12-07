# Mutation Checks (`015-pre-apply-syntax-gate`)

> **CẢNH BÁO AN TOÀN**: Các thay đổi dưới đây đang nằm trên working tree chưa commit. **TUYỆT ĐỐI KHÔNG** dùng `git checkout` để khôi phục vì sẽ làm mất thay đổi của feature. Trước khi thử bất kỳ đột biến nào, hãy sao lưu file đích bằng `Copy-Item` và khôi phục lại bằng `Copy-Item` ngay sau khi chạy xong.

---

## Quy trình sao lưu & khôi phục an toàn (PowerShell)

```powershell
# Trước khi sửa file <PATH>:
Copy-Item "<PATH>" "<PATH>.bak" -Force

# Sau khi chạy pytest thấy FAIL như mong đợi, khôi phục ngay:
Copy-Item "<PATH>.bak" "<PATH>" -Force
Remove-Item "<PATH>.bak"
```

---

## Đột biến (a1) — Đảo thứ tự syntax gate lên trước secret check ở `ImplementAgent` (D3)
- **File & dòng**: `src/asf/agents/implement/agent.py:390-400`
- **Thay đổi (1 khối)**: Chuyển 6 dòng `secret_issues = changeset_secret_issues(changeset) ...` xuống **sau** `validate_and_observe_changeset(changeset, options, "Model response has invalid change set")`.
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_secret_with_syntax_error_never_triggers_syntax_repair`
  - `tests/integration/test_syntax_gate_repair.py::test_secret_with_syntax_error_never_triggers_repair_with_budget_one`
  - `tests/integration/test_syntax_gate_repair.py::test_syntax_gate_redacts_secrets_across_all_channels`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\implement\agent.py" "src\asf\agents\implement\agent.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "secret" -q
Copy-Item "src\asf\agents\implement\agent.py.bak" "src\asf\agents\implement\agent.py" -Force; Remove-Item "src\asf\agents\implement\agent.py.bak"
```

---

## Đột biến (a2) — Đảo thứ tự syntax gate lên trước secret check ở `FixAgent` (D3)
- **File & dòng**: `src/asf/agents/fix/agent.py:428-433`
- **Thay đổi (1 khối)**: Gọi `changeset = self._validate_replacement(run, changeset, stats)` **trước** `secret_issues = changeset_secret_issues(changeset)`.
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_fix_agent_secret_with_syntax_error_never_triggers_repair`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\fix\agent.py" "src\asf\agents\fix\agent.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "test_fix_agent_secret_with_syntax_error_never_triggers_repair" -q
Copy-Item "src\asf\agents\fix\agent.py.bak" "src\asf\agents\fix\agent.py" -Force; Remove-Item "src\asf\agents\fix\agent.py.bak"
```

---

## Đột biến (b) — Cho phép syntax repair lần 2 (vi phạm SC-004 / D2)
- **File & dòng**: `src/asf/agents/_shared/repair.py:160`
- **Thay đổi (1 dòng)**: Đổi `return has_syntax and not has_denied and not syntax_used` → `return has_syntax and not has_denied`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_sc004_at_most_one_syntax_repair_even_with_higher_repair_attempts`
  - `tests/integration/test_syntax_gate_repair.py::test_fix_agent_sc004_at_most_one_syntax_repair_with_budget_three`
  - `tests/integration/test_syntax_gate_repair.py::test_telemetry_invariant_still_invalid_and_post_repair_validation_failure`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\repair.py" "src\asf\agents\_shared\repair.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "sc004 or still_invalid" -q
Copy-Item "src\asf\agents\_shared\repair.py.bak" "src\asf\agents\_shared\repair.py" -Force; Remove-Item "src\asf\agents\_shared\repair.py.bak"
```

---

## Đột biến (c) — Bỏ cập nhật `failed` ở nhánh exception (vi phạm bất biến D1)
- **File & dòng**: `src/asf/agents/_shared/repair.py:167` (`_finalize_syntax_stats`)
- **Thay đổi (1 dòng)**: Đổi `stats.failed = 0 if succeeded else 1` → `stats.failed = 0`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_telemetry_invariant_still_invalid_and_post_repair_validation_failure`
  - `tests/integration/test_syntax_gate_repair.py::test_telemetry_invariant_on_repair_call_failures_and_cancel` (cả 4 case `timeout`, `unparseable`, `runtime-error`, `cancelled`)
  - `tests/integration/test_syntax_gate_repair.py::test_persists_syntax_gate_in_error_details_across_runs`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\repair.py" "src\asf\agents\_shared\repair.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "telemetry_invariant or persists_syntax_gate" -q
Copy-Item "src\asf\agents\_shared\repair.py.bak" "src\asf\agents\_shared\repair.py" -Force; Remove-Item "src\asf\agents\_shared\repair.py.bak"
```

---

## Đột biến (d) — Bỏ `redact_text` trong `_safe_message` (vi phạm FR-008)
- **File & dòng**: `src/asf/agents/_shared/syntax_check.py:141`
- **Thay đổi (1 dòng)**: Đổi `return redact_text(single_line)` → `return single_line`
- **Test PHẢI fail**:
  - `tests/unit/test_syntax_check.py::test_syntax_diagnostic_message_redacts_secret_on_error_line` (`yaml-secret-on-error-line` và `json-secret-on-error-line`)
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\syntax_check.py" "src\asf\agents\_shared\syntax_check.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/unit/test_syntax_check.py -k "redacts_secret_on_error_line" -q
Copy-Item "src\asf\agents\_shared\syntax_check.py.bak" "src\asf\agents\_shared\syntax_check.py" -Force; Remove-Item "src\asf\agents\_shared\syntax_check.py.bak"
```

---

## Đột biến (e) — Khiến `mode="off"` vẫn chạy kiểm tra
- **File & dòng**: `src/asf/agents/_shared/codegen.py:219`
- **Thay đổi (1 dòng)**: Đổi `if cfg.mode != "enforce":` → `if cfg.mode == "observe":`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_agent_modes_off_observe_enforce_without_secrets[off]`
  - `tests/unit/test_agent_syntax_gate_wiring.py::test_implement_agent_wires_syntax_gate_modes[off]`
  - `tests/unit/test_agent_syntax_gate_wiring.py::test_fix_agent_wires_syntax_gate_modes[off]`
  - `tests/unit/test_codegen.py::test_validate_changeset_syntax_gate_modes_and_exclude_paths`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\codegen.py" "src\asf\agents\_shared\codegen.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py tests/unit/test_agent_syntax_gate_wiring.py tests/unit/test_codegen.py -k "off or syntax_gate_modes" -q
Copy-Item "src\asf\agents\_shared\codegen.py.bak" "src\asf\agents\_shared\codegen.py" -Force; Remove-Item "src\asf\agents\_shared\codegen.py.bak"
```

---

## Đột biến (f) — Cho phép `secretIssues` đi vào repair prompt
- **File & dòng**: `src/asf/agents/implement/agent.py:392`
- **Thay đổi (1 dòng)**: Đổi `raise invalid_response(` → `raise RepairableOutputError(`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_secret_with_syntax_error_never_triggers_repair_with_budget_one`
  - `tests/unit/test_implement_agent_limits.py` (các test `secretIssues` khi `repair_attempts=1`)
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\implement\agent.py" "src\asf\agents\implement\agent.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "test_secret_with_syntax_error_never_triggers_repair_with_budget_one" -q
Copy-Item "src\asf\agents\implement\agent.py.bak" "src\asf\agents\implement\agent.py" -Force; Remove-Item "src\asf\agents\implement\agent.py.bak"
```

---

## Đột biến (g) — Cho phép retry thêm khi repair trả output sạch cú pháp nhưng chứa secret (2a)
- **File & dòng**: `src/asf/agents/implement/agent.py:392`
- **Thay đổi (1 dòng)**: Đổi `raise invalid_response(` → `raise RepairableOutputError(`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_repair_returning_clean_syntax_with_secret_fails_d1_without_extra_retry`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\implement\agent.py" "src\asf\agents\implement\agent.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "test_repair_returning_clean_syntax_with_secret_fails_d1_without_extra_retry" -q
Copy-Item "src\asf\agents\implement\agent.py.bak" "src\asf\agents\implement\agent.py" -Force; Remove-Item "src\asf\agents\implement\agent.py.bak"
```

---

## Đột biến (h) — Tiêu hao `repair_attempts` khi chạy syntax repair (2b)
- **File & dòng**: `src/asf/agents/_shared/repair.py:180`
- **Thay đổi (1 dòng)**: Thêm `state.repairs += 1` ngay sau `state.syntax_used = True` trong `_repair_or_raise`.
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_implement_out_of_scope_then_legacy_repair_triggers_syntax_repair_once`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\repair.py" "src\asf\agents\_shared\repair.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "test_implement_out_of_scope_then_legacy_repair_triggers_syntax_repair_once" -q
Copy-Item "src\asf\agents\_shared\repair.py.bak" "src\asf\agents\_shared\repair.py" -Force; Remove-Item "src\asf\agents\_shared\repair.py.bak"
```

---

## Đột biến (i) — Bỏ cập nhật `failed` ở `FixAgent` khi exception/cancel (2c)
- **File & dòng**: `src/asf/agents/_shared/repair.py:173`
- **Thay đổi (1 dòng)**: Đổi `stats.failed = 0 if succeeded else 1` → `stats.failed = 0`
- **Test PHẢI fail**:
  - `tests/integration/test_syntax_gate_repair.py::test_fix_agent_telemetry_invariant_on_runtime_error_and_cancel`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\repair.py" "src\asf\agents\_shared\repair.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/integration/test_syntax_gate_repair.py -k "test_fix_agent_telemetry_invariant_on_runtime_error_and_cancel" -q
Copy-Item "src\asf\agents\_shared\repair.py.bak" "src\asf\agents\_shared\repair.py" -Force; Remove-Item "src\asf\agents\_shared\repair.py.bak"
```

---

## Đột biến (j) — Không parse JSON lỗi `syntaxGate` sai kiểu khi resume (2d)
- **File & dòng**: `tests/unit/test_resume_failed_compat_b1.py` (kiểm tra hồi quy — đột biến trực tiếp vào `src/asf/orchestrator/resume_compat.py` nếu ép kiểu `dict` cứng cho `output["syntaxGate"]`).
- **Thay đổi (1 dòng minh họa)**: Nếu `resume_compat` giả định `result.output["syntaxGate"]` luôn là `dict` và gọi `.get(...)` không kiểm tra `isinstance(..., dict)`, `test_resume_failed_compat_with_null_or_wrong_type_syntax_gate` sẽ fail `AttributeError`.

---

## Đột biến (k) — Gọi `subprocess.run` trong `check_changeset_syntax` (2e)
- **File & dòng**: `src/asf/agents/_shared/syntax_check.py:155` (`_check_python`)
- **Thay đổi (1 dòng)**: Thêm `import subprocess; subprocess.run(["python", "--version"], check=False)` trước `ast.parse(...)`.
- **Test PHẢI fail**:
  - `tests/unit/test_syntax_check.py::test_syntax_check_never_invokes_subprocess`
- **Lệnh chạy**:
```powershell
Copy-Item "src\asf\agents\_shared\syntax_check.py" "src\asf\agents\_shared\syntax_check.py.bak" -Force
.venv\Scripts\python.exe -m pytest tests/unit/test_syntax_check.py -k "test_syntax_check_never_invokes_subprocess" -q
Copy-Item "src\asf\agents\_shared\syntax_check.py.bak" "src\asf\agents\_shared\syntax_check.py" -Force; Remove-Item "src\asf\agents\_shared\syntax_check.py.bak"
```

---

## Đột biến (l) — Thay đổi quy tắc bỏ qua thư mục `templates` ở root (2f)
- **File & dòng**: `src/asf/agents/_shared/syntax_check.py:136` (`_should_skip_helm`)
- **Thay đổi (1 dòng)**: Đổi `return HELM_TEMPLATE_DIR in parts[:-1]` → `return len(parts) > 2 and HELM_TEMPLATE_DIR in parts[1:-1]`
- **Test PHẢI fail**:
  - `tests/unit/test_syntax_check.py::test_helm_templates_root_and_nested_currently_skipped[root-templates-dir]`
