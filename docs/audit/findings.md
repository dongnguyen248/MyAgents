# Security & Architecture Audit Findings

## F-12: `LocalRepository` cho phép đọc file nhạy cảm (`.env*`, `*.pem`, `*.key`) và đi theo symlink trỏ vào trong `root`

- **Severity**: **HIGH**
  - **Giải thích mức độ**: Dù `resolve_within` chặn `..` và symlink trỏ ra ngoài `root`, `LocalRepository.list_tree` và `LocalRepository.read_file` (`src/asf/tools/local.py`) không áp dụng danh sách `ALWAYS_DENIED_*` (`src/asf/agents/_shared/paths.py`) và không mở file với cờ no-follow (`read_contained_nofollow_bytes` ở `src/asf/tools/_safe_open.py`). Do đó một symlink nội bộ (`alias.py -> .env`) hoặc lời gọi `read_file` trên `.env` / `*.key` / `*.pem` có thể đưa bí mật vào prompt gửi tới LLM provider bên ngoài. (Không phải CRITICAL vì `ImplementAgent`/`FixAgent` đã chặn `.env` trực tiếp trong `expectedFiles` khi kiểm tra tên file thuần túy, nhưng vẫn hở qua symlink nội bộ và `list_tree`/`read_base_file`.)
- **Affected Files**:
  - `src/asf/tools/local.py` (`LocalRepository.list_tree`, `LocalRepository.read_file`, `LocalRepository.read_base_file`)
  - `src/asf/agents/implement/agent.py` (`ImplementAgent._read_existing_files` bắt `RepositoryError` rõ ràng)
- **Remediation**:
  - Áp dụng `check_denied_paths` cho cả đường dẫn yêu cầu và đường dẫn sau `resolve_within` trong `LocalRepository`, ẩn các đường dẫn bị chặn khỏi `list_tree`, và đọc file bằng `read_contained_nofollow_bytes` (`_safe_open.py`).
- **Status**: `implemented, chờ nghiệm thu pytest 3.12`
