# Audit summary

Date: 2026-11-27 · Branch `arena/de2d2118-myagents` · HEAD `a2eed49` · Read-only audit, no source
file, configuration, schema, migration or dependency was modified.

Companion documents: `workflow-analysis.md`, `findings.md`, `verification-report.md`,
`remediation-plan.md`.

## 1. Overall assessment

**ASF (AI Software Agents)** is a well-structured Python platform that runs a spec → plan →
task → implement → review → test → ci → merge workflow with human approval gates. The parts
that carry the most risk — the dispatch loop, checkpoint concurrency, the sandbox and the
changeset applier — are engineered with unusual care for a project of this size:

- the dispatch loop is a three-phase tick with a claim token, `SELECT … FOR UPDATE` on the
  claim, an optimistic row version on save, and an explicit "your dispatch is stale, discard
  it" path (`engine.py:364-482`);
- the sandbox drops every `ASF_*` variable, enforces a name-validated allowlist, redirects
  `HOME`/`TMPDIR` into a per-run temp dir, runs with `shell=False`, caps both output streams,
  uses a new process group and optional rlimits (`tools/local.py:246-300, 479-545`);
- changeset paths are resolved and re-checked for containment, so `..`/absolute/drive-letter
  and symlink escapes are refused (`tools/changeset_apply.py:29-45`);
- the code-structure ratchet is real and currently green (executed: 0 new violations).

The two structural weaknesses are **operational**: the API has no authentication at all
(trusting the loopback bind as an access control), and a run's entire state lives in a single
JSON row that grows until the database refuses it — a limit the module's own docstring already
names, with the fix "proposed, not yet built".

I found **no CRITICAL** issue: no confirmed data-corruption path, no injection reached by
user input, no committed secret.

## 2. Findings by severity

| Severity | Count | Ids |
|---|---|---|
| CRITICAL | 0 | — |
| HIGH | 2 | F-01 (no API authentication), F-03 (unbounded execution payload) |
| MEDIUM | 5 | F-02 (no Host/Origin guard), F-04 (non-atomic migrations), F-05 (plaintext provider key), F-06 (`/activity` full scan), F-07 (silent observer failures) |
| LOW | 2 | F-08 (documented size limits exceeded, baselined), F-11 (stagnation can be missed on a shifted location — potential risk) |
| INFO | 2 | F-09 (3.12-only syntax vs tooling), F-10 (untracked `.patch` in the tree) |

Confidence: all ten are High except F-02, which is Medium (code-level CSRF/rebinding exposure
that I did not exercise in a browser).

## 3. Most important issues

1. **F-01 — the approval gates are unauthenticated.** Approving an escalated gate, replacing
   the model endpoint, or deleting a project are all a plain `curl` away for any local process.
   The gates are the platform's core safety mechanism; binding to `127.0.0.1` is a deployment
   detail, not an access control.
2. **F-03 — runs die when their payload reaches `max_allowed_packet`.** Every artifact, the
   artifact history and every observation are serialised into one `LONGTEXT` column on every
   checkpoint. Long runs — the expensive ones — are the ones that fail. The code warns at 50 %
   of the cap and then keeps going.
3. **F-04/F-05/F-06/F-07** — the operational debt around it: migrations that can race,
   a provider key written world-readable, an activity endpoint that scans all history per poll,
   and observers whose failures are invisible.

## 4. Workflow weaknesses

| Area | Observation | Reference |
|---|---|---|
| Dispatch correctness | No defect found: claim token + `FOR UPDATE` + version guard + stale-discard | `engine.py:364-482` |
| Crash recovery | `in_flight` set after a crash forces an explicit `recover()`; resume under a changed definition or policy is refused | `engine.py:1020-1092`, `resume_compat.py:67-136` |
| Escalation routing | Environment failure, no-tests, timeout and no-progress escalations all avoid burning fix budget — deliberate and consistent | `quality_routing.py:123-203` |
| Stagnation detection | Failure-signature stagnation is sound (returns "unknown" for truncated/non-pytest output); artifact-review stagnation can miss progress when a finding's location shifts (potential risk, not confirmed) | `fix_diagnostics.py:290-337`, `artifact_review/verdict.py:143-163` |
| Approval audit trail | "Approve anyway" creates a real HUMAN/APPROVED decision rather than skipping the gate | `gate_ops.py:59-...` |
| Operator surface | No authn/z, no Host/Origin guard on mutating routes | F-01, F-02 |

## 5. Verification summary

| Gate | Status |
|---|---|
| Code-structure ratchet | **PASS** — `0 violation(s), 198 total measured`, exit 0 |
| Syntax compile (3.11) | 3 of 259 files fail — expected, `requires-python >=3.12` |
| Unit/integration tests | **BLOCKED** — 0 tests could execute on 3.11 (1230 collected, 112 collection errors, all 3.12-syntax) |
| ruff / mypy / bandit / markdownlint / gitleaks | **NOT RUN** — not installed in this environment; CI enforces them |
| Dashboard build and tests | **NOT RUN** — `node_modules` absent, `npm ci` not performed |
| MariaDB behaviour (F-03, F-04) | **NOT RUN** — no server available; conclusions are code-level |

No test result is claimed anywhere in this audit except the code-structure ratchet, which I
executed.

## 6. Audit coverage

Deep: `orchestrator/` dispatch + routing + diagnostics, `storage/mariadb.py`, `tools/`
(sandbox, process control, changeset apply), `api/app.py` route surface,
`api/model_settings.py` persistence, `api/service/queries.py` activity path,
`scripts/check_code_structure.py`, CI workflow.

Not audited (disclosed, not skipped silently): the eight agent implementations under
`src/asf/agents/*/` beyond `artifact_review/verdict.py`; `agents/_shared/rules.py` (568 lines);
`harness/` and `evaluation/`; the whole dashboard frontend (123 TS/TSX files); most of
`api/demo.py` and `api/service/commands.py`; the 256-file test suite.

## 7. Recommended next steps (in order)

1. Decide and implement the API trust model (F-01) — smallest viable version is a
   startup-generated token plus a Host/Origin guard (F-02), which also closes the CSRF path.
2. Split observations and artifact history out of the execution payload (F-03) — this is the
   one finding that turns a long run into a lost run.
3. Harden the store open path (F-04) and the settings file permissions (F-05).
4. Make observer failures visible (F-07) and paginate `/activity` at the store (F-06).
5. Establish a 3.12 CI-parity environment so audits and agents can actually run the suite
   (F-09); then re-run this audit's blocked checks.

Details, dependencies, acceptance criteria and suggested tests per item are in
`remediation-plan.md`.
