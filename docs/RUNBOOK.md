# ASF — Runbook: lệnh chạy từng phần (Windows / PowerShell)

Thứ tự chạy tổng thể:
**Cài đặt (1 lần) → Kiểm chứng (tests) → Harness (offline) → Backend API → Dashboard**
Phần Teams/Gemini thật là tùy chọn, làm sau cùng.

Yêu cầu máy: Python **3.12** (bản chuẩn như CI — CI là mốc tham chiếu; 3.13 cũng dùng được), Node.js 18+ (đang dùng tốt với Node 24), PowerShell.
Mở PowerShell tại thư mục gốc project (nơi có `pyproject.toml`).

---

## 0. Cài đặt — làm 1 lần duy nhất

```powershell
py -3.12 -m venv .venv   # máy chỉ có 3.13 thì dùng py -3.13
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,api,mariadb]" -c requirements.lock
```

- `requirements.lock` ghim đúng version của mọi gói (kể cả ruff/mypy/bandit/pytest) — CI cài cùng một lệnh này. Sau khi pin thay đổi, xoá `.venv` và tạo lại từ đầu. Quy trình bump version dev tools: xem README, mục "Bumping the pinned dev tools".

- `dev` = pytest/ruff/mypy/bandit. `teams` = fastapi/uvicorn/httpx (backend API cần).
- Không cần cài DB server, không cần Docker (thư mục `docker/` hiện chỉ có README).

## 1. Kiểm chứng nhanh — nên chạy trước mọi thứ

```powershell
python -m pytest tests\ -q          # kỳ vọng: 1131 passed, 404 subtests
python -m ruff check src\ harness\ tests\
python -m mypy src\
python -m bandit -r src\
python -m asf                        # chỉ in version 0.1.0
```

## 2. Phase 11 — Harness (offline, không cần .env, không cần DB)

```powershell
python -m harness.evaluation.cli                       # 3 cases, in PASS/score từng case
python -m harness.evaluation.cli --out report.json     # thêm xuất report JSON
```

## 3. Phase 9 + 10 — Backend API (FastAPI + MetricsService)

### 3a. Chạy thử không cần server (headless, chứng minh pipeline chạy hết)

```powershell
python -m asf.api.demo --selftest
# kỳ vọng dòng cuối: SELFTEST OK - final stage: COMPLETED
```

### 3b. Chạy server thật

```powershell
# Cách A — chạy thật trên MariaDB (giữ run/approval qua các lần restart).
# Cần .env ở thư mục gốc repo chứa ASF_MARIADB_PASSWORD (xem mục 5):
python -m asf.api.demo --port 8000

# Cách B — chạy tạm trong RAM (không cần DB; mất HẾT run/approval khi tắt,
# chỉ để demo nhanh — server sẽ in cảnh báo to khi khởi động):
python -m asf.api.demo --port 8000 --ephemeral
```

Không có `.env`/mật khẩu MariaDB mà cũng không truyền `--ephemeral` thì
server từ chối khởi động và in hướng dẫn cấu hình — không còn store file
nào để tự rơi xuống nữa.

Kiểm tra sống: mở http://127.0.0.1:8000/health → `{"status":"ok"}`

### 3c. Điều khiển qua API (terminal PowerShell khác, server vẫn chạy)

```powershell
# Tạo run (projectId lấy từ thư mục projects\: vhpc hoặc vnpc)
curl.exe -X POST http://127.0.0.1:8000/runs -H "Content-Type: application/json" -d '{\"taskId\":\"task-1\",\"projectId\":\"vhpc\",\"inputs\":{\"spec\":{\"requirement\":\"Build a calculator\"}}}'

# Đẩy workflow 1 bước (thay <RUN_ID> bằng id trả về ở bước trên)
curl.exe -X POST http://127.0.0.1:8000/runs/<RUN_ID>/tick

# Xem approval đang chờ
curl.exe http://127.0.0.1:8000/approvals

# Duyệt (thay <APPROVAL_ID>)
curl.exe -X POST http://127.0.0.1:8000/approvals/<APPROVAL_ID>/decision -H "Content-Type: application/json" -d '{\"decision\":\"APPROVE\",\"comment\":\"ok\"}'
# decision nhận: APPROVE | REJECT | REQUEST_CHANGES | COMMENT

# Lặp tick → approvals → decision cho SPEC, PLAN, TASK cho tới khi COMPLETED:
curl.exe http://127.0.0.1:8000/workflows
curl.exe http://127.0.0.1:8000/tasks
curl.exe http://127.0.0.1:8000/agents
curl.exe http://127.0.0.1:8000/activity?limit=20
curl.exe http://127.0.0.1:8000/metrics/overview
```

## 4. Dashboard (Phase 9 — frontend nối backend thật)

Backend (phần 3b) phải chạy TRƯỚC. Terminal mới:

```powershell
cd apps\dashboard
Copy-Item .env.example .env
npm install
npm run dev          # http://localhost:5173
```

- `.env` chỉ có 1 dòng: `VITE_API_BASE_URL=http://127.0.0.1:8000`
- Không có file `.env` này → dashboard tự dùng mock data trong trình duyệt.
- Kiểm tra build: `npm run build`

## 5. Database — MariaDB là store duy nhất cho chạy thật

- Cần một server MariaDB và một tài khoản có quyền trên database của ASF,
  ví dụ (chạy bằng tài khoản root của MariaDB):
  `CREATE USER 'asf'@'127.0.0.1' IDENTIFIED BY '<mật khẩu>';`
  `GRANT ALL PRIVILEGES ON asf.* TO 'asf'@'127.0.0.1';`
  Database và bảng được store tự tạo + migrate khi mở — không cần tạo tay.
- Kết nối khai trong file `.env` ở thư mục gốc repo (đã gitignore; mẫu ở
  `.env.example`): bắt buộc có `ASF_MARIADB_PASSWORD`; các biến
  `ASF_MARIADB_HOST` / `ASF_MARIADB_PORT` / `ASF_MARIADB_USER` /
  `ASF_MARIADB_DATABASE` chỉ cần khi khác mặc định 127.0.0.1 / 3306 / asf / asf.
- Metrics (Phase 10): sống trong RAM của process backend, tắt server là reset.
  Thư viện có `snapshot()/restore()` dạng JSON nếu sau này muốn lưu ra file.
- Tests: unit test dùng `InMemoryStore` (đúng contract của store MariaDB,
  không bền qua process); hành vi MariaDB thật nằm ở
  `tests/integration/test_mariadb_store.py`, tự skip khi không đặt
  `ASF_TEST_MARIADB=1` — cách chạy bằng Docker xem `src/asf/storage/README.md`.

## 6. .env / biến môi trường — toàn cảnh

Project Python **không tự đọc file `.env`** (không dùng python-dotenv).
Biến môi trường phải set thật vào shell. Config thường thì đi qua file YAML.

| Biến / file | Dùng cho | Bắt buộc? |
|---|---|---|
| `apps/dashboard/.env` → `VITE_API_BASE_URL` | Dashboard nối backend thật | Có, nếu muốn dashboard dùng data thật |
| `ASF_CONFIG_DIR` | Đổi thư mục config mặc định (`.\config`) | Không |
| `config\platform.local.yaml` | Override config local (đã gitignore) — Teams channel/reviewer để ở đây | Chỉ khi làm Teams |
| `ASF_TEAMS_WORKFLOW_URL` | URL trigger của Power Automate Flow (chính là credential) | Chỉ khi làm Teams |
| `ASF_TEAMS_CALLBACK_SECRET` | Secret callback ASF↔Flow, ≥ 32 ký tự, không khoảng trắng | Chỉ khi làm Teams |
| `ASF_LIVE_GEMINI_API_KEY` | Gọi Gemini thật | Chỉ khi chạy Gemini live |
| `ASF_LIVE_GEMINI_MODEL` | Model id Gemini | Chỉ khi chạy Gemini live |

Set biến trong PowerShell (chỉ có hiệu lực trong cửa sổ đó):

```powershell
$env:ASF_TEAMS_WORKFLOW_URL = "https://...URL trigger của Flow..."
$env:ASF_TEAMS_CALLBACK_SECRET = "chuỗi-ngẫu-nhiên-ít-nhất-32-ký-tự"
```

File config nền: copy `config\platform.example.yaml` → `config\platform.yaml`
nếu muốn chỉnh model profile/endpoint; trong file chỉ được ghi dạng
`credentials: {env: TEN_BIEN}` — **không bao giờ ghi secret thật vào YAML**.
Bản demo API chạy được mà không cần file này (loader tự dùng defaults).

## 7. Tùy chọn — Teams demo (Phase 8, làm sau) + Gemini thật

Đã set 2 env ở phần 6 + khai channel trong `config\platform.local.yaml`
(khung YAML mẫu nằm trong `src\asf\integrations\teams\README.md`) thì:

```powershell
python -m asf.integrations.teams.demo --send                      # model giả lập, Teams thật
python -m asf.integrations.teams.demo --send --gemini --requirement "YOUR_REQUIREMENT"
```

Callback của Flow phải về được máy mày qua HTTPS công khai (cần proxy/tunnel),
server callback nghe ở port 3978 mặc định (`--port` để đổi).

Gemini smoke test riêng (1 request):

```powershell
$env:ASF_LIVE_GEMINI_API_KEY = "..."
$env:ASF_LIVE_GEMINI_MODEL = "<model id>"
python scripts\gemini_smoke.py
```

## 8. Branch Integration, CI Gate & Teams Terminal Report

- Khi tạo task trên Dashboard, chọn `targetBranch` từ `GET /projects/{project_id}/branches` (`refs/heads/*`; không tự fallback sang `main` khi detached HEAD).
- Sau khi local test pass, hệ thống thực hiện theo thứ tự nghiêm ngặt:
  1. Push working branch (`asf/<task-slug>-<run-id>`) lên `origin` (không `--force`).
  2. Chờ CI gate của đúng commit vừa push theo `requiredCiChecks` và `ciTimeoutSeconds` (mặc định `900` giây, biên `30..7200`). `0` check hoặc check còn pending khi hết hạn đều fail.
  3. Nếu `targetBranch` di chuyển trong lúc chờ CI, merge `targetBranch` vào working branch rồi chạy lại local test, push và CI.
  4. Merge local đúng commit đã pass CI vào `targetBranch` (fail-closed nếu dirty tree hoặc conflict) rồi push `targetBranch` lên `origin` (không auto-PR/MR, không auto-rollback nếu push lỗi).
  5. Gửi báo cáo Teams (`What / Why / How / Risk`, đã redact secret và đường dẫn nội bộ) qua env var cấu hình trong `teamsWebhookEnv` (ví dụ `ASF_TEAMS_REPORT_WEBHOOK_URL` trong `.env.example`, không lưu raw webhook URL trong YAML). Nếu merge + push `targetBranch` đều thành công nhưng chỉ Teams gửi lỗi, run chuyển sang `COMPLETED_WITH_WARNINGS`.
- **An toàn khi test flow push/merge**: Luôn dùng sandbox/test repository riêng để thử nghiệm flow push, CI và merge — không trỏ project vào live ASF repo. Repo đích phải ở trạng thái sạch (`DIRTY_WORKTREE`) và đang checkout đúng `targetBranch` (`TARGET_NOT_CHECKED_OUT`), nếu không bước merge sẽ fail closed.

## 9. Fix-loop Escalation & Test Environment Failures

- `FIX_NO_PROGRESS`: Kích hoạt khi bước fix lặp lại chính xác một changeset `CODE` trước đó hoặc chu kỳ `A -> B -> A` trong cùng task item, cùng base commit/ref và cùng ngữ cảnh test sau mốc `WORKFLOW_RESUMED` gần nhất. Khi resume từ trạng thái escalate này, operator cần cung cấp guidance khác rỗng để tiếp tục.
- `ENV_FAILURE`: Khi test fail do lỗi môi trường/baseline (thiếu dependency ngoài, lỗi kết nối dịch vụ, lỗi không liên quan stack đang sửa), workflow chuyển sang `TEST_ESCALATED` với lý do `ENV_FAILURE` thay vì tự động tiêu tốn fix budget hoặc cho phép `skip_tests`. Operator sửa môi trường rồi bấm **Retest** hoặc **Replace test commands** (`skip_tests` chỉ được phép khi có bằng chứng `NO_TESTS` hợp lệ). Cấu hình `configuration.sandboxPython: "backend"` hoặc đường dẫn tuyệt đối tới Python trong project profile để chọn interpreter.
- Profile được nạp từ `projects/*.yaml` khi backend khởi động, không phải từ run store. Khi Retest/Resume, backend đọc lại riêng `sandboxPython` và `testCommands` từ YAML, kể cả với run cũ; các cấu hình khác vẫn theo profile đã nạp, cần restart hoặc cập nhật qua dashboard. Sau khi cập nhật mã backend phải restart một lần. Lệnh **Replace test commands** vẫn là override riêng của run.
- Bước Implement yêu cầu AI viết test cho hành vi thay đổi trong các file đã được duyệt; test thuộc CODE và qua review như mã khác. Với đúng một lệnh pytest đơn giản không chỉ định đường dẫn, Test chạy các file test hợp lệ được tạo hoặc sửa trong CODE; báo cáo ghi `targeted generated tests`. Nếu không có test phù hợp, lệnh có tùy chọn/đường dẫn khác, hoặc adapter không hỗ trợ fallback an toàn, Test chạy lệnh cấu hình. Nếu pytest không thu thập được test chọn lọc, Test chạy lại lệnh cấu hình trong cùng workspace và báo `configured suite after targeted tests collected nothing`. Thất bại test thật không được thay bằng kết quả suite. Giới hạn 120 giây vẫn áp dụng cho từng lệnh; CI không đổi. Retest/Resume run cũ không tạo lại test.
- `fixDiagnostics`: `outputTail` và `codeDiffs` được redact secret trước khi cắt ngắn và gắn dấu `[truncated earlier output]` / `[truncated diff]` khi vượt ngưỡng.

## 10. Sandbox dùng sai Python (Troubleshooting)

- **Triệu chứng**: Run dừng ở `*_ESCALATED` với lý do `ENV_FAILURE`, báo thiếu `fastapi` / `httpx` / `pymysql` / `pytest` dù đã cài vào `.venv`, hoặc phần `Interpreter` hiển thị system/Conda Python (ví dụ `D:\anaconda3\python.exe`).
- **Nguyên nhân**:
  1. `configuration.sandboxPython` đang là `inherit` (hoặc chưa khai báo), nên `LocalSandbox` lấy `python` đầu tiên trong `PATH`.
  2. Trên Windows, `CreateProcessW` tìm tên lệnh trần (`python`) theo `PATH` của process cha nếu không resolve theo `env["PATH"]`.
- **Cách kiểm tra nhanh**:
  - Trên dashboard UI: bấm **Run diagnostics** trong card `EnvDiagnostics` để xem `interpreter`, `interpreterSource`, `pythonVersion`, trạng thái từng module và cảnh báo.
  - Qua CLI: chạy `.\.venv\Scripts\python.exe scripts\doctor.py --project <project-id>`.
  - Qua API: `GET /projects/<project-id>/sandbox/diagnostics`.
- **Cách khắc phục**:
  1. Đặt `configuration.sandboxPython: "backend"` (khuyên dùng) hoặc đường dẫn tuyệt đối tới `.venv\Scripts\python.exe` trong `projects/<project-id>.yaml`.
  2. Bấm **Retest** trên dashboard (hoặc `POST /runs/<run-id>/escalation/retest`): backend tự reload `sandboxPython` / `testCommands` / `stackRoots`, xoá cache preflight của project và ghi sự kiện `CONFIG_REFRESHED` rồi `SANDBOX_PREFLIGHT_OK` khi đạt.
- **Chuẩn hoá line endings (CRLF → LF)**: Repo đã có `.gitattributes` và `.editorconfig` đặt `eol=lf` (ngoại trừ `*.ps1`/`*.bat`/`*.cmd`). Để chuẩn hoá các file cũ trong một commit riêng: chạy `git add --renormalize . && git commit -m "chore: normalize line endings"`.

## 11. Test chạy lâu / timeout

- **Cấu hình timeout theo lệnh và theo bước**:
  - `configuration.testCommands` hỗ trợ cả danh sách `argv` cũ lẫn object `{ argv, timeoutSeconds, stage }` (`timeoutSeconds` từ `5` đến `3600`, mặc định `300`; `stage`: `gate` | `full` | `ci-only`, mặc định `gate`).
  - `configuration.testStepTimeoutSeconds` (tối đa `7200`) giới hạn tổng thời gian cộng dồn cho toàn bộ bước `test`.
  - Trên dashboard UI (**Replace test commands**), có thể gõ tiền tố `[900s] pytest -q` để đặt `timeoutSeconds: 900` cho lệnh.
- **Phân tầng `gate` / `full` / `ci-only` & `selection`**:
  - `gate` chạy ở mọi lần thử (và sau khi Fix sẽ chạy lại các node ID lỗi trước với `fail_fast=True`); `full` chạy một lần sau khi `gate` pass và review `APPROVE`; `ci-only` bỏ qua ở local sandbox.
  - Khi chạy `gate`, `TestAgent` tự thu hẹp phạm vi (`selection: "scoped"`) theo file test thay đổi, AST import và `configuration.testSelection`; nếu chạm file cấu hình toàn cục (`pyproject.toml`, `conftest.py`, …) hoặc không khớp target nào sẽ fallback về full `gate` (không bao giờ chạy 0 test).
- **`pytest-timeout` (chống treo từng test)**:
  - `pyproject.toml` cấu hình mặc định `timeout = 120`, `timeout_method = "thread"` (và khuyến nghị `--timeout=60` cho `gate`). Một test treo sẽ fail kèm traceback (`verdict = "FAIL"`) để Fix agent sửa, không làm kẹt cả suite.
- **Theo dõi tiến độ & huỷ nhanh**:
  - Khi lệnh đang chạy, `LocalSandbox` phát sự kiện `TEST_PROGRESS` mỗi `15s` (`commandIndex/commandTotal`, `elapsedSeconds/timeoutSeconds`, `tail` đã redact). Dashboard hiển thị bộ đếm `Running tests · mm:ss / mm:ss` và cảnh báo `<20% remaining`.
  - Khi bấm **Cancel**, backend kích hoạt tín hiệu huỷ để kill cây tiến trình test trong `< 10s`.
- **Phân loại timeout khi escalate**:
  - `TEST_TIMEOUT` (hoặc `COMMAND_TIMEOUT`): lệnh test vượt timeout, xuất `TEST_REPORT` với `verdict: "TIMEOUT"`, output đã redact và escalate sang `TEST_ESCALATED` mà **không** đốt fix budget và **không** cho `skip_tests`.
  - `WORKFLOW_STEP_TIMEOUT`: vượt deadline của toàn bước workflow (`workflow-definitions/software-development.yaml` đặt `timeout: 7200` cho bước `test`).
  - `LLM_TIMEOUT`: model provider không phản hồi kịp trong lúc gọi LLM.

## 12. Vòng phản hồi CI/CD (CI Feedback Loop)

- **Thu thập log & phân loại lỗi CI**:
  - Khi CI gate (`targetBranch` / `run-pipeline`) thất bại, `handle_ci_gate_failure` thu thập tối đa `5` job lỗi (`64 KiB`/job, tổng `256 KiB`), redact secret (`redact_text` + `scan_secrets`), bọc trong `<untrusted_ci_log>`, tạo artifact `CI_REPORT` và ghi vào `ciHistory`.
  - Bộ phân loại (`src/asf/orchestrator/ci_failure.py`) gán nhãn bảo thủ: `CONFIG`, `INFRA`, `ENV`, `CODE` (chỉ khi lỗi nằm ở file trong `changedPaths` hoặc `tests/`), `FLAKY`, hoặc `UNKNOWN`.
- **Điều phối tự động**:
  - `CODE`: chuyển sang `CODE_FIX` qua trigger `CI_FIX` (ngân sách riêng `maxCiFixAttempts`, mặc định `2`). Nếu lặp lại cùng `failureSignature`, kích hoạt guard `CI_NO_PROGRESS` và escalate sang `CI_ESCALATED`.
  - `INFRA` / `FLAKY`: tự động retrigger pipeline (tối đa `maxCiRetriggers`, mặc định `2`), hết ngân sách thì escalate sang `CI_ESCALATED`.
  - `ENV` / `CONFIG` / `UNKNOWN`: escalate ngay sang `CI_ESCALATED` kèm `pipelineUrl`, `evidence`, `suggestedActions`.
- **Quyền token provider & bảo vệ file CI**:
  - Tách biệt quyền **ĐỌC** (mặc định, `allowRetrigger: false`) và quyền **GHI** (`allowRetrigger: true` khi cho phép retrigger):

| Thao tác | Provider | Method & Endpoint | Đọc/Ghi | Scope GitHub | Scope GitLab |
|---|---|---|---|---|---|
| Liệt kê job lỗi | GitHub | `GET /repos/{o}/{r}/actions/runs?head_sha=...` & `/jobs` | Đọc | `actions:read`, `checks:read` | — |
| Tải log job | GitHub | `GET /repos/{o}/{r}/actions/jobs/{id}/logs` (redirect tới blob) | Đọc | `actions:read` | — |
| Liệt kê job lỗi | GitLab | `GET /projects/{id}/pipelines` & `/jobs?scope[]=failed` | Đọc | — | `read_api` |
| Tải trace job | GitLab | `GET /projects/{id}/jobs/{id}/trace` | Đọc | — | `read_api` |
| Retrigger CI | GitHub | `POST /repos/{o}/{r}/actions/runs/{id}/rerun-failed-jobs` | **Ghi** | `actions:write` | — |
| Retry pipeline | GitLab | `POST /projects/{id}/pipelines/{id}/retry` | **Ghi** | — | `api` |

  - `configuration.ci.protectedPaths` mặc định chặn `FixAgent` sửa `.github/workflows/**`, `.gitlab-ci.yml`, `Jenkinsfile`, `**/Dockerfile*` trừ khi đặt `autoFixPipelineConfig: true`.
- **Thao tác trên Dashboard (`CI_ESCALATED`)**:
  - Card **CI Failed** hiển thị check lỗi, link pipeline, classification, evidence, raw log thu gọn, và các nút **Retrigger** (`POST /runs/{id}/escalation/retrigger-ci`), **Resume**, **Send to Fix** (`POST /runs/{id}/escalation/send-ci-fix`), **Cancel**.
