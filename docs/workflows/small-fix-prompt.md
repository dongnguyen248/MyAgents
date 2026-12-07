# Prompt mẫu — việc bậc S

Dùng khi giao một bug nhỏ, nguyên nhân rõ. Điền các chỗ `<...>` rồi gửi nguyên khối
bên dưới. Quy tắc gốc nằm ở mục "Work tiering: S / M / L" trong `AGENTS.md`; file này
chỉ là bản điền sẵn, không thêm quy tắc riêng — hai bên khác nhau thì `AGENTS.md` đúng.

---

Việc bậc S — không dùng Spec Kit.

Bug: <mô tả bug trong 1-2 câu>
Bằng chứng: <lỗi/traceback/dòng log, hoặc file:line>
Phạm vi dự kiến: <file:line liên quan, nếu biết>

Làm đúng thứ tự sau, không bỏ bước:

0. Đọc mục "Work tiering: S / M / L" trong `AGENTS.md` trước khi làm, và đối chiếu việc
định làm với các điều kiện nâng bậc ở đó. Nếu chạm điều kiện nào, dừng lại và báo cáo.

a. Đọc code liên quan, xác nhận nguyên nhân gốc và nêu trong 1-2 câu trước khi sửa.

b. Viết test tái hiện bug (hoặc mã hoá tiêu chí chấp nhận), chạy và thấy FAIL trước khi sửa.
Nếu chỉ sửa tài liệu thì bỏ qua bước này.

c. Sửa tối thiểu, đúng phạm vi: không refactor, không đổi hành vi ngoài bug, không thêm
dependency; vẫn giữ các giới hạn trong `AGENTS.md`.

d. Chạy đủ cổng theo `AGENTS.md`: mục "Security rules" -> "12. Testing and CI" và các job
tương ứng trong `.github/workflows/ci.yml`. Chỉ báo cáo việc đã chạy thật; việc chưa chạy
ghi "not run" kèm lý do.

e. Tự tạo hoặc chuyển sang nhánh của bạn (thường `fix/<mô-tả-ngắn>`), chạy
`git branch --show-current` trước khi commit; không commit lên nhánh mặc định, không dùng
nhánh số `NNN-` cho bậc S. Commit theo Conventional Commits, thông điệp nêu nguyên nhân gốc.

f. DỪNG VÀ BÁO CÁO thay vì tiếp tục nếu chạm điều kiện nâng bậc — danh sách ở mục
"Upgrade triggers (mandatory)" trong `AGENTS.md` — và đề xuất nâng lên bậc tương ứng.
Không tự hạ bậc; khi không chắc giữa hai bậc, chọn bậc cao hơn và nói rõ lý do.
