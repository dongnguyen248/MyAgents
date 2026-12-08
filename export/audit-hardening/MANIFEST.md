# Export bundle — audit hardening (sandbox session)

Source: branch `arena/de2d2118-myagents` @ `a2eed49` in `dongnguyen248/MyAgents`.
That branch is a **root commit** (unrelated history to `master`), so this bundle — not a
merge — is the transfer path. Everything here was authored in this session; see
`MANUAL.md` for the two files whose hunks could not be isolated mechanically.

## Contents

| Part | What it is |
|---|---|
| `files/` | 24 **new** files, at their repo-relative paths. Pure additions — copy them in, nothing to merge. |
| `mixed.patch` | Unified diff (`-p1`, LF) of **only my hunks** in 14 **existing** files. 32 hunks. Verified by reverse+forward round-trip per file (14/14 PASS, see below). |
| `MANUAL.md` | The edits I could not isolate into a verified hunk: `src/asf/api/service/queries.py` and `src/asf/tools/changeset_apply.py`. Exact before/after text included. |

**Not in this bundle (group B, pre-existing work I did not author):**
`.code-structure-baseline.json`, `package-lock.json`, `specs/007…015`, orchestrator `ci_*`
modules, the dashboard pages/components, `projects/rules/*` deletions, `start.ps1`,
`src/asf/common/constants/`, `src/asf/common/map_buffer.py`, `src/asf/common/map_delivery.py`,
`src/asf/tools/local_process.py`, `sandbox_python.py`, `changeset_observer.py`,
`worktree.py`, `provenance.py`, and every other pre-existing file.

## How to apply

```bash
# 1. new files
cp -r export/audit-hardening/files/. .

# 2. existing files
git apply --check export/audit-hardening/mixed.patch
git apply         export/audit-hardening/mixed.patch

# 3. the two files in MANUAL.md, by hand
```

If a hunk is rejected because your copy of that region differs from mine, do **not** force
it: take the hunk from `mixed.patch` as the description of the change and apply it by hand,
the way `MANUAL.md` describes. `git apply -3` is safe to try first.

## Files → finding → suggested commit

Nine commits, in this order. Findings are `docs/audit/findings.md` (`F-xx`) and
`remediation-plan.md` (`P2-x`).

| # | Commit (suggested message) | Finding | Files |
|---|---|---|---|
| C1 | `feat(api): operator token auth, loopback host/origin guard` | F-01, F-02 | `files/src/asf/api/auth.py`, `files/src/asf/api/server_config.py`, `patch: src/asf/api/app.py`, `patch: src/asf/api/demo.py`, `patch: apps/dashboard/src/services/api/httpApi.ts`, `patch: apps/dashboard/.env.example`, `patch: apps/dashboard/README.md`, `files/tests/unit/test_api_auth.py` |
| C2 | `fix(api): credential files are owner-only, never world-readable` | F-05 | `files/src/asf/common/private_file.py`, `patch: src/asf/api/hosting_tokens.py`, `patch: src/asf/api/model_settings.py`, `files/tests/unit/test_model_settings_permissions.py` |
| C3 | `fix(tools): deny-list and symlink guard on every project read` | F-12 | `files/src/asf/tools/repository_read.py`, `patch: src/asf/tools/ports.py`, `patch: src/asf/tools/local.py`, `patch: src/asf/tools/__init__.py`, `patch: src/asf/agents/implement/agent.py`, `files/tests/unit/test_repository_read_guard.py`, `files/tests/unit/test_implement_denied_expected_files.py`, `files/tests/integration/test_e2e_implement_reads_real_file.py` |
| C4 | `perf(activity): filter events before materialising views` | F-06 | `files/src/asf/api/service/activity_order.py`, `MANUAL: src/asf/api/service/queries.py`, `files/tests/unit/test_activity_pagination.py` |
| C5 | `fix(observability): report failing observers at WARNING once` | F-07 | `files/src/asf/common/observer_report.py`, `MANUAL: src/asf/tools/changeset_apply.py`, `files/tests/unit/test_observer_failure_surfaces.py` |
| C6 | `refactor(api): project profile checks leave the service mixin` | F-08 | `files/src/asf/api/service/profile_checks.py`, `patch: src/asf/api/service/commands.py`, `files/tests/unit/test_project_path_validation.py` |
| C7 | `feat(api): sandbox diagnostics endpoint` | F-14 / S4 (diagnostics surface) | `files/src/asf/api/sandbox_diagnostics.py` |
| C8 | `test(api): workspace path fixture, runbook for the diagnostics flow` | F-08/F-12 follow-up | `patch: tests/unit/test_api_service.py`, `patch: docs/RUNBOOK.md` |
| C9 | `docs(audit): findings, remediation plan, verification report` | all | `files/docs/audit/*.md` (8 files) |

## What each `mixed.patch` hunk does

| File | Hunks | Mine |
|---|---|---|
| `src/asf/tools/__init__.py` | 2 | `DeniedPathError` in the ports import and in `__all__`. |
| `src/asf/api/hosting_tokens.py` | 4 | `private_file` imports, `_owner_only_acl` + `applies_owner_only_acl`, private write in `_save`, re-tighten after write. |
| `src/asf/api/app.py` | 2 | `asf.api.auth` import; `create_app(..., *, guard: GuardPolicy \| None = None)` + guard install. |
| `src/asf/api/model_settings.py` | 3 | `private_file` import; `enforce_private_when_readable` on load; private write in `_persist` (the `mkdir` it replaces). |
| `src/asf/tools/ports.py` | 1 | `DeniedPathError` class. |
| `src/asf/tools/local.py` | 4 | `repository_read` import; `list_tree` deny filter; `read_file` → guarded `read_text`; `_is_git_repo` + `read_base_file`. |
| `src/asf/agents/implement/agent.py` | 5 | `security`/`base` imports, ports import expansion, `_read_error`, `_read_existing_files` typed failures. |
| `src/asf/api/service/commands.py` | 3 | `validate_profile_extras` import + call replace the three inline checks. |
| `src/asf/api/demo.py` | 4 | auth/server_config imports, operator-token line + print, `create_app(guard=...)`, `uvicorn.run(**server_run_options(...))`. |
| `tests/unit/test_api_service.py` | 2 | `tmp_path` fixture in `test_project_view_exposes_workspace_fields`. |
| `apps/dashboard/src/services/api/httpApi.ts` | 5 | `VITE_OPERATOR_TOKEN` → Bearer header on REST, `?token=` on both `EventSource` streams. |
| `apps/dashboard/README.md` | 2 | the `httpApi.ts` bullet and step 1 of "Connecting a real backend". |
| `apps/dashboard/.env.example` | 1 | `VITE_OPERATOR_TOKEN=` with its comment. |
| `docs/RUNBOOK.md` | 3 | the `.env` block, the operator-token bullets, the two env-var table rows. |

## `asf.*` modules the new files import that are **not** in this bundle

Check these exist in your tree before running the tests; they are pre-existing modules I
did not touch.

| New file | Imports from |
|---|---|
| `src/asf/api/auth.py` | — |
| `src/asf/api/server_config.py` | — |
| `src/asf/common/private_file.py` | — |
| `src/asf/common/observer_report.py` | — |
| `src/asf/api/service/activity_order.py` | `asf.contracts.models` |
| `src/asf/api/service/profile_checks.py` | `asf.api.project_rule_resolution`, `asf.configuration.project` |
| `src/asf/tools/repository_read.py` | `asf.agents._shared.paths`, `asf.tools._safe_open`, `asf.tools.changeset_apply`, `asf.tools.ports` |
| `src/asf/api/sandbox_diagnostics.py` | `asf.agents._shared.security`, `asf.tools.changeset`, `asf.tools.local`, `asf.tools.ports`, `asf.tools.sandbox_python` |
| `tests/unit/test_api_auth.py` | `asf.api.app` |
| `tests/unit/test_model_settings_permissions.py` | `asf.api.hosting_tokens`, `asf.api.model_settings`, `asf.common` |
| `tests/unit/test_observer_failure_surfaces.py` | `asf.tools.changeset`, `asf.tools.changeset_apply`, `asf.tools.changeset_observer`, `asf.tools.local_process`, `asf.tools.ports` |
| `tests/unit/test_activity_pagination.py` | `asf.api.service.queries`, `asf.contracts.models` |
| `tests/unit/test_repository_read_guard.py` | `asf.tools.local`, `asf.tools.ports` |
| `tests/unit/test_implement_denied_expected_files.py` | `asf.agents.base`, `asf.agents.implement.agent`, `asf.agents.loading`, `asf.models.fake`, `asf.tools.local` |
| `tests/unit/test_project_path_validation.py` | `asf.api.service` |
| `tests/integration/test_e2e_implement_reads_real_file.py` | `asf.agents.*`, `asf.api.service`, `asf.approval.models`, `asf.models.fake`, `asf.orchestrator`, `asf.storage.memory`, `asf.tools.fake`, `asf.tools.local`, `asf.tools.workspace_binding`, `asf.tools.worktree`, `asf.workflow.definition` |

New tests reach `asf.api.*` through `src/asf/api/app.py`, which needs the `api` extra:
`pytest.importorskip("fastapi")` in `tests/unit/test_api_service.py` is pre-existing (not mine).

## Tests

```bash
# the eight new test files (needs the api extra: pip install -e '.[api]')
python -m pytest -q \
  tests/unit/test_api_auth.py \
  tests/unit/test_model_settings_permissions.py \
  tests/unit/test_observer_failure_surfaces.py \
  tests/unit/test_activity_pagination.py \
  tests/unit/test_repository_read_guard.py \
  tests/unit/test_implement_denied_expected_files.py \
  tests/unit/test_project_path_validation.py \
  tests/integration/test_e2e_implement_reads_real_file.py

# the one existing test this bundle changes
python -m pytest -q tests/unit/test_api_service.py::test_project_view_exposes_workspace_fields
```

Two of the new test files (`test_activity_pagination.py`, `test_observer_failure_surfaces.py`)
exercise the code that lives in `MANUAL.md`; run them **after** those edits.

Full-suite sanity check used in this session (before the two manual files were split out):
`python -m ruff check .`, `python -m ruff format --check .`, `python -m mypy src`,
`python -m bandit -r src -q`, and `python -m pytest -q` — all green on the whole tree
(0 ruff violations, mypy "no issues found in 266 source files", bandit exit 0). Those runs
covered group B as well, so they are **not** a claim about this bundle alone.

## Verification performed

- Round-trip per file: copy current file, `git apply -R` my hunks, `git apply` forward,
  compare SHA-256 with the original. **14/14 PASS.**
- `git apply --check -p1` of `mixed.patch` against a tree reconstructed from the reversed
  copies: **clean, 32/32 hunks.**
- Patch line endings LF, no CRLF, paths repo-relative (`-p1`).

## Caveats

1. **`docs/audit/findings.md` already exists on `master`** (authored by another session).
   The copy in `files/` is mine (14 findings). Merging them is a human decision — do not
   blind-copy over theirs.
2. `src/asf/api/service/commands.py`: I reconstructed the pre-existing import lines
   (`validate_project_rule_files`, `keep_changes_on_failure_of`, `workspace_mode_of`) from
   my own edit history. If your import block differs, only the import hunk is rejected —
   the call-site hunk applies anyway.
3. `src/asf/tools/local.py`: my `_is_git_repo` duplicates `asf.tools.worktree.is_git_repo`,
   which the file already imports. Behaviour differs (mine checks `self._root`, the shared
   helper may resolve differently), so I kept both. Collapsing them is a follow-up, not a
   bug fix.
4. The `_activity_events` metrics handler and `list_activity` in `queries.py`, and the four
   observer call sites in `changeset_apply.py`, are the only places where my change sits
   inside a region that pre-existing work rewrote: they are in `MANUAL.md` instead of the
   patch, by design.

## Appendix — SHA-256

### New files (`files/`)

```
55acaf08cf8b15c8f2b0794c7d458e484b0ba988a66e545478cad0e7a71d5e4b  docs/audit/api-trust-boundary-design.md
76d3de6ed399d46833ddf7955ca44d50160a0806d2091b5a3be6bcba58d55b42  docs/audit/audit-summary.md
5e003556d7af96093115bbc0bc915c27d4ea444d25702eb10617004079427930  docs/audit/f-03-execution-payload-design.md
8cd913e65e4e09b542e3d8c26ae3bbaa861e0277539fa8737df40f6cb770bb37  docs/audit/f-04-migrations-atomicity-design.md
ceaae2db35c368a576d54bbae5ab491ad5758f76d9b1e3a1d40727c1d0d8fd8b  docs/audit/findings.md
e6224b70aa43a8a4a738fc8f28e87cdd5c2779f1bf1f66ac2c966ba3ba8387ba  docs/audit/remediation-plan.md
cd28ab2db9ff5f81fb88b3c313df672ed7d247cd15f09a301c862dcde47e7027  docs/audit/verification-report.md
804dc7070e5d69a91e168cd8618a33939ed9a7f0f2b52e0ab763cd6e5fe468e2  docs/audit/workflow-analysis.md
0c10a0ac45b0d2bbc4b89c1a5c94529c0438afa604a09d62d39f1c5537c0302d  src/asf/api/auth.py
40136c42d59c2088761911466fc7634a4646830aaf630892d883096ef3d1b4c9  src/asf/api/sandbox_diagnostics.py
96e4433032e2d0785c49af6545b6e51a643bc6db2a22b9951e1181cdc1fe7eae  src/asf/api/server_config.py
b2bac36360d4349c4d1dfe943547e3f98d6f1a100bc9c4a0ae4809d141688c2f  src/asf/api/service/activity_order.py
43ec37cc1d331292b560cc30e8ba0cedd39e5544d7aa8458b1a89ee1e7adccc0  src/asf/api/service/profile_checks.py
908dde02359eb398c619478aca42ec8741ce46d4d5953766ee3206e2ca8dd262  src/asf/common/observer_report.py
22e576be55ed6806487b6a68643c790b59062bff50cf0665b7ce723a88a18fd7  src/asf/common/private_file.py
e45c7d563ed3e8b1cb23f66c7687991e0b6c3d49dd1aba61ec73ce2ad77b948d  src/asf/tools/repository_read.py
1e9d82ee75a25a72015a3bb8edf5c4805cf062c38e563e6f4b8aab9a0bba1b31  tests/integration/test_e2e_implement_reads_real_file.py
fbd9ed5a96d41987195b2a66ccf75d8a0727118131f64b808cccd0c4627fcde4  tests/unit/test_activity_pagination.py
97dfd4de853dbb76fed7302a3e9421a68a212933939a357f534881066325cd52  tests/unit/test_api_auth.py
c4a31285efbda9064a003cd4442734703a05d6d4e0c5f3769eebad968a6855d8  tests/unit/test_implement_denied_expected_files.py
c928c8aedadc5a9db90182caff58296b28d41bb42f3ef1c9962fbd669e1f65cd  tests/unit/test_model_settings_permissions.py
aef318d5dc9f467a4cb25163c03a292fa9ad948edf3bd3f829984764cbc5e517  tests/unit/test_observer_failure_surfaces.py
000f327657fa6dde22e361621481ab6166ef79a3a7add14f899e2903ab1faad4  tests/unit/test_project_path_validation.py
923a9f45d7c6e939ae041d2bc4077089dffb4ea09381a5d94493f6f4903ae202  tests/unit/test_repository_read_guard.py
```

### Existing files after `mixed.patch` (my tree = expected result)

```
db135df71125b86a21dfc3d7b543c17bd9a1a0b16fe34a6a73a3b5927290f006  src/asf/tools/__init__.py
8a6bc84883bbf480c7a0f975071c875c42af7508d6184a624698035fd4fa816a  src/asf/api/hosting_tokens.py
de94130eb2087c57cd262c3c4fb6ca88134407eed66e37c66d794db2a596b12e  src/asf/api/app.py
51efc4135379c9e826d5871c9d2c10b64e7cc3d19f944c519f36f73affb645a9  src/asf/api/model_settings.py
119296b339dfd467bcaa1b763aca26d4a3803c8b8209530a253d7958f3595289  src/asf/tools/ports.py
ccee63305e49b782d65f7cc4f0b24b67a093170e2188919875f2b5df622c7883  src/asf/tools/local.py
30d7cbaba1555122bcae1ed70abb33ebe86eb40f0f8a8e94b3d2b43ffeb4b6cb  src/asf/agents/implement/agent.py
f50fddcc1035c06e1686ea45df9d4438a61b678274fa4ac0fa38bfa38264fadb  src/asf/api/service/commands.py
5f90792bd3c2a2358370c822d20d57da56a36a3e125343f30cfa9c7bb26d8e56  src/asf/api/demo.py
6e6ba9d0935067250bf944600291736b3734a6dbaae12520571b3c9cd402978b  tests/unit/test_api_service.py
9d71f9ef667da61d08060d0675e4d2983fcbf3a841861b56646d1beec2438096  apps/dashboard/src/services/api/httpApi.ts
7235e0e8180f3f57535e7ab64139c714a40ae3be77504364e84c77b014d08f75  apps/dashboard/README.md
ad1e055de377862b73ccb24b3de78a0a5fdf3f363224e1390bd8ffed1c3b7fbc  apps/dashboard/.env.example
29f8253bf7b3223c4487f6b8468d7d2a6afa8d309f83fcdc86b35c88c6b6d09b  docs/RUNBOOK.md
```
