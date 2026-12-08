# Design — API trust boundary (F-01 + F-02)

Status: **proposed, awaiting owner approval.** Nothing in this document is implemented yet.
Scope: F-01 (no authentication) and F-02 (no Host/Origin guard) from `findings.md`.
Out of scope: everything else in `remediation-plan.md`, in particular F-03 (payload split).

## 1. Re-verification in the current code (before any change)

| Claim in `findings.md` | Re-checked | Verdict |
|---|---|---|
| "No `Depends(...)`/`Security(...)`, no auth middleware anywhere in `api/app.py`" | `grep -rn "Depends(\|Security(\|HTTPBearer\|APIKeyHeader\|OAuth2" src/asf/api` → no hit | **CONFIRMED for `app.py`** |
| "None of the routes declares a security dependency" | ⚠️ **INACCURATE.** `src/asf/api/sandbox_diagnostics.py:182-196` implements `_check_operator_auth()` (401 missing / 403 invalid, `hmac.compare_digest`) and `:216` applies it to `GET /projects/{id}/sandbox/diagnostics`. | **Refined**: one route *can* be protected, but only when `ASF_OPERATOR_TOKEN` (or `service._operator_token`) is set; with the default environment the guard returns `None` and the route is open too. The substance of F-01 (default configuration is unauthenticated) is unchanged. |
| Existing proof of the 401/403 semantics | `tests/integration/test_diagnostics_security_v4.py:54-90` (sets `ASF_OPERATOR_TOKEN`, asserts enforcement) and `tests/unit/test_hermetic_guard_v5.py:27` (asserts the variable is *not* set during the normal suite) | Confirms the pattern and the "tests run open" convention |
| "No `TrustedHostMiddleware` and no manual `Host`/`Origin` check" | `grep -rn "TrustedHost\|allowed_hosts\|headers.get(\"origin\")\|sec-fetch" src/asf` → no hit | **CONFIRMED** (F-02) |
| "Body-less POST routes are cross-site callable" | `app.py`: `tick` :441, `cancel` :450, `retry` :459, `resume` :468, `drive` :506 — no body parameter | **CONFIRMED** |
| CORS is the only origin control | `app.py:224-228`, two `localhost:5173` origins, `allow_methods=["*"]`, `allow_headers=["*"]`, no `allow_credentials` | **CONFIRMED** |
| Server binding | `demo.py:1116-1121` `uvicorn.run(..., host="127.0.0.1", ...)`; `start.ps1:24` prints `127.0.0.1` | **CONFIRMED** |

Two additional facts that shape the design (not in the audit):

1. **The dashboard's live stream cannot send headers.** `apps/dashboard/src/services/api/httpApi.ts:173` and `:189` use `new EventSource(...)`, which has no header API. Any header-only scheme breaks the live map and the activity feed.
2. **The demo server logs request lines.** `demo.py`'s `uvicorn.run(...)` sets no `access_log=False` (unlike `integrations/teams/demo.py:213`), so anything placed in a query string is written to the log as-is.

## 2. Design

### 2.1 Enforcement point — one HTTP middleware, not 48 route dependencies

`app.py` registers 39 routes itself plus 6 (`escalation_routes`), 2 (`map_routes`) and 1
(`sandbox_diagnostics`). Adding `Depends` to each is the failure mode this design must avoid
(one forgotten route = one hole). Proposal: a new module `src/asf/api/auth.py` exposing
`install_api_guard(app, policy)`, which adds a single `@app.middleware("http")` gate. New
routes are then covered by construction.

### 2.2 Token

- **Source, in order**: `ASF_OPERATOR_TOKEN` (already the project's name, already honoured by
  `sandbox_diagnostics`) → `policy.token` passed by the caller (`create_app(service,
  guard=GuardPolicy(token=...))`) → no token configured.
- **Generation**: the demo entry point (`demo.py` main) generates one with
  `secrets.token_urlsafe(32)` when the env var is unset, and persists it at
  `<data_dir>/operator_token` with mode `0600` so a restart does not invalidate the open
  dashboard tab. It prints the token and the file path once, and the dashboard reads it from
  `VITE_OPERATOR_TOKEN`.
- **Transmission**: header `Authorization: Bearer <token>` (primary) or `X-Operator-Token`
  (same two shapes `_check_operator_auth` already accepts, so the existing route keeps
  working unchanged). Comparison with `hmac.compare_digest`, constant-time.
- **Live stream (SSE)**: `GET /events` and `GET /map/events` additionally accept
  `?token=<token>`, because `EventSource` cannot set headers. This is the only
  query-string channel; it is limited to those two paths and requires the Host/Origin guard
  below. Mitigation for the logging concern: the guard rejects a query token on any other
  path, and the demo server is switched to `access_log=False` for those two paths only, or —
  simpler and preferred — the whole demo server keeps access logging off, matching
  `integrations/teams/demo.py:213`.

### 2.3 Exempt routes (and why)

| Path | Method | Exempt | Why |
|---|---|---|---|
| `/health` | GET | yes | Liveness probe; returns `{"status": "ok"}` and nothing else (`app.py:231-233`) |
| `/docs`, `/redoc`, `/openapi.json` | GET | **no** (recommended) | The OpenAPI document describes every mutating route; leave it behind the token. If the owner prefers, they can be exempted — they leak schema, not data. |
| `OPTIONS *` | OPTIONS | yes | CORS preflight; the browser sends no credentials on it, and the CORS middleware answers it before the guard runs (see 2.5). |
| everything else | all | no | |

### 2.4 Host and Origin guard (F-02)

Applied inside the same middleware, before the token check:

1. **Host allowlist**: `127.0.0.1`, `localhost`, `[::1]` (port ignored). Anything else → `400`
   `{"detail": "Invalid host header"}`. Implemented in the middleware rather than via
   `TrustedHostMiddleware` so both checks produce the same error shape and can be unit-tested
   together; the behaviour is what `TrustedHostMiddleware` does.
2. **Origin check**, unsafe methods only (`POST`/`PUT`/`PATCH`/`DELETE`): if an `Origin`
   header is present and does not match `http://localhost:5173` / `http://127.0.0.1:5173`
   (the existing CORS allowlist, single source of truth in `api/auth.py`) → `403`
   `{"detail": "Origin not allowed"}`. A missing `Origin` (curl, CLI, server-to-server) is
   allowed — the token still applies.
3. **`Sec-Fetch-Site: cross-site`** on unsafe methods → `403`, belt and braces for browsers
   that send it (Chrome/Edge/Firefox do).

### 2.5 Interaction with CORS (must not loosen the guard)

Starlette runs the **last-added** middleware first. Order will be:

```
request -> CORSMiddleware (outermost, added last)
        -> api guard (Host -> Origin -> token)
        -> route
```

- Preflight `OPTIONS` is answered by `CORSMiddleware` and never reaches the guard.
- A rejected request (400/403) still gets CORS response headers for allowlisted origins, so
  the dashboard can read the error instead of showing "CORS error".
- The guard never sets permissive headers; `allow_origins` stays the two `localhost:5173`
  entries, and `allow_credentials` stays unset.

### 2.6 Default posture (the one decision that needs your call)

| Option | Behaviour | Cost |
|---|---|---|
| **A — always require a token** | Every `create_app()` requires a token; **12 existing call sites in `tests/unit`** (`test_api_app.py` ×3, `test_agent_setup_integration.py` ×2, and one each in `test_agent_rules_setup.py`, `test_api_model_settings.py`, `test_map_routes.py`, `test_no_tests_api.py`, `test_operator_controls.py`, `test_project_rule_library.py`, `test_security_hardening_r10.py`) **plus every `create_app(` in `tests/integration`** must pass one or opt out explicitly | Safest; touches more tests; contradicts the repo's "flags off ⇒ identical behaviour" habit |
| **B — guard active only when a token is configured (recommended)** | `create_app(service)` behaves exactly as today (tests, embedders); `python -m asf.api.demo` / `asf serve` always configures one (env or generated) | The shipped server is protected; a library embedder must opt in. Matches `sandbox_diagnostics`'s existing conditional behaviour and `test_hermetic_guard_v5.py` |
| **C — env-only switch (`ASF_API_AUTH=off` escapes)** | Same as B plus an explicit off switch | An escape hatch cheap to misuse |

Recommendation: **B**, with the demo entry point generating a token unconditionally (no
"off" path in the shipped server). Documented in `docs/RUNBOOK.md` and `start.ps1`.

## 3. Files to change (for the implementation step)

| File | Change | Lines (est.) |
|---|---|---|
| `src/asf/api/auth.py` | new: `GuardPolicy`, `install_api_guard`, host/origin/token checks, `Exempt` set | ~110 |
| `src/asf/api/app.py` | `create_app(service, *, guard: GuardPolicy \| None = None)`; install guard before CORS | ~10 |
| `src/asf/api/demo.py` | resolve/generate token, `chmod 0600`, print path + token, pass `GuardPolicy` | ~25 |
| `src/asf/api/sandbox_diagnostics.py` | reuse `api/auth.py`'s token comparison instead of its private helper (no behaviour change) | ~10 |
| `src/asf/api/server_config.py` | new: `server_run_options(port)` — loopback bind, `timeout_graceful_shutdown`, **`access_log=False`** (added after the owner's decision 4; testable in isolation) | ~20 |
| `apps/dashboard/src/services/api/httpApi.ts` | `Authorization` header in the two `fetch` sites; `?token=` on the two `EventSource` URLs | ~12 |
| `apps/dashboard/.env.example` | `VITE_OPERATOR_TOKEN=` | 1 |
| `start.ps1` | print where the token lives | ~3 |
| `docs/RUNBOOK.md` | how to run with/without the guard | ~15 |
| `tests/unit/test_api_auth.py` | new test module (see 4) | ~120 |

Tier by `AGENTS.md`: **M** (9 files, one design decision, no schema/API-shape change for the
dashboard's own contract beyond an added header).

## 4. Test plan (to be written with the implementation)

`tests/unit/test_api_auth.py`, using `TestClient` and the same `FactoryService` fixtures the
existing API tests use:

| Case | Expected |
|---|---|
| `GET /health` without token | 200 (exempt) |
| `GET /agents` without token when a token is configured | 401 |
| `GET /agents` with `Authorization: Bearer <token>` | 200 |
| `GET /agents` with `X-Operator-Token: <token>` | 200 |
| `POST /runs/{id}/cancel` with a wrong token | 403 |
| `POST /runs/{id}/cancel` with `Origin: https://evil.example` and a valid token | 403 |
| `POST /runs/{id}/cancel` with `Host: evil.example` | 400 |
| `GET /events?token=<token>` | 200 / stream opens |
| `GET /agents?token=<token>` (query token on a non-SSE path) | 401 (only SSE paths accept it) |
| `create_app(service)` with no configured token | unchanged behaviour (all existing tests keep passing) |
| Existing `tests/integration/test_diagnostics_security_v4.py` | still green after the helper move |

Dashboard regression check (manual, since the frontend has no test for the HTTP client):
start the demo server with a generated token, open the dashboard with `VITE_OPERATOR_TOKEN`
set, confirm the activity feed and live map stream, and one mutating action (pause/continue).

## 5. Risks and rollback

| Risk | Mitigation |
|---|---|
| A route is registered on a *different* app instance (e.g. `register_map_routes(create_app(...))`) and escapes the guard | The guard is installed on the app object inside `create_app`, before any `register_*`, so routes added later still pass through its middleware; the test above asserts a map route |
| Token leaks through the SSE query string into logs | Query token limited to two paths; demo server switches to `access_log=False` |
| Breaking the existing `sandbox_diagnostics` behaviour | Keep that route's response codes identical; its integration test is the regression gate |
| Tests that build the app without a token start failing | Option B keeps them green by construction |
| Operator loses the token | It is printed at startup and persisted `0600` in the data dir; deleting the file regenerates on next start (old dashboard tabs reconnect with the new token after reload) |

Rollback: the change is one new module plus wiring; reverting the three Python files and the
dashboard client restores today's behaviour exactly.

## 6. Decisions locked by the owner (đã duyệt, 2026-11-27)

| # | Question | Decision (binding) |
|---|---|---|
| 1 | Posture | **B** — the guard is installed only when a token is configured. Every entry point that serves HTTP always configures one before `uvicorn.run` (`ASF_OPERATOR_TOKEN`, else a generated `<data_dir>/operator_token`), so a shipped backend is never open; `create_app(service)` without a token keeps today's behaviour so existing tests need no edit |
| 2 | OpenAPI | `/docs`, `/redoc`, `/openapi.json` **require the token**. Only `GET /health` and `OPTIONS` (preflight) are exempt |
| 3 | Dashboard token delivery | **`VITE_OPERATOR_TOKEN` only**, copied by hand from the startup banner. No `/auth/token` route, no dev-only token endpoint; the dashboard run docs carry the new step |
| 4 | SSE | `/events` and `/map/events` **also** accept `?token=`, on those two paths only, behind the same Host/Origin guard. `access_log=False` on every entry point that serves the dashboard (`demo.py`; asserted by `server_run_options`), because the query token would otherwise land in the log |
| 5 | Escape hatch | **None.** No `ASF_API_AUTH=off`, no other switch that disables the guard |

Consequences already reflected in this document: §1 posture B, §2.3 exempt list, §3 the
dashboard client and `server_config`, §4 the test cases, §5 the access-log mitigation.

Still outside this step: F-03 (approval/authority boundaries) is not started, and the Teams
demo (`integrations/teams/demo.py`) has its own `create_app` and is unchanged.
