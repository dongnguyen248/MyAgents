# Baseline KPI Report: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

**Collected**: 2026-12-07  
**Status**: **Không có baseline**

## Lý do không có baseline định lượng
- **Nơi lưu run thật**: Kết quả khảo sát cấu hình (`src/asf/storage/mariadb.py`, `.env.example`, `.env`, `projects/myagent.yaml`) cho thấy các run thật được lưu trong **MariaDB** qua biến môi trường `ASF_MARIADB_*` (không dùng SQLite trong `data/`). Thư mục `data/logs/asf.log` chỉ chứa log vận hành xoay vòng, không lưu cấu trúc `CODE` artifact hay danh sách vòng `CODE_FIX` đầy đủ để đối chiếu chính xác.
- **Lý do chưa truy cập được dữ liệu thật**: Bước thu thập này chạy offline trong phạm vi Checkpoint 1, không kết nối vào instance MariaDB bên ngoài để truy vấn lịch sử run.
- **Không ghi số `0` giả định**: Để tránh hiểu nhầm rằng tỷ lệ lỗi cú pháp trước đây bằng 0, báo cáo này xác nhận **chưa có số liệu baseline trước rollout**.

## Đề xuất thu thập số liệu bằng chế độ Observe & Rollout (`T047`)
1. Xem hướng dẫn triển khai đầy đủ tại [`rollout.md`](rollout.md).
2. Mặc định của code (`syntax_gate_from_request` / `syntax_gate_of`) giữ ở **`observe`** để thu thập `syntaxGate` telemetry trên các run thật mà không làm gián đoạn hoặc tăng chi phí repair ngoài dự kiến.
3. Dự án nội bộ (`projects/myagent.yaml`, đồng bộ với `docs/projects/myagent.example.yaml`) đã bật tường minh `configuration.syntaxGate.mode: enforce`.
