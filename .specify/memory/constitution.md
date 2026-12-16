<!--
Sync Impact Report
Version: 1.2.0 -> 1.3.0
Modified principles:
- III. Verification Gates Before Completion (explicitly forbids deleting, skipping, or relaxing tests and requires zero new regressions across ruff, mypy, bandit, check_code_structure, and pytest).
- IV. Git & PR Discipline (explicitly forbids unsolicited commits in addition to unsolicited pushes or PRs).
- IX. Dependency Minimalism (explicitly requires small, easily revertible changes, zero new dependencies, and no module splitting outside spec scope).
- X. Test-First & Measurable Telemetry (requires characterization tests locking existing behavior before modifying code).
- XI. Backward Compatibility & Resume Safety (explicitly forbids changing behavior, public APIs, import paths, schemas, or stored workflow definitions during refactors unless explicitly specified in spec.md and approved by the owner).
Added sections: None.
Removed sections: None.
Dependent templates: Unchanged; consume this constitution at runtime.
Deferred items: None.
-->
# MyAgents (AI Software Agents / ASF) Constitution

This constitution codifies the non-negotiable engineering, security, verification, harness architecture, and Git workflow rules enforced in this repository (`AGENTS.md`, `docs/architecture/harness2.md`, `pyproject.toml`, `.bandit`, `.github/workflows/ci.yml`). All specifications, implementation plans, and task lists MUST comply with these principles.

## Core Principles

### I. Code Structure & Readability (Ratchet-Enforced)
- **Functions**: Maximum 30 code lines (excluding comments, blank lines, docstrings; target 20 or fewer), maximum 4 parameters (`PLR0913`; use a parameter object/dataclass/DTO for more), maximum nesting depth 3, cyclomatic complexity 10 or less (`C901`), maximum 25 statements (`PLR0915`). One function does one thing at one level of abstraction.
- **Classes & Files**: Maximum 300 lines per class, 10 public methods, 7 injected dependencies/fields; maximum 500 lines per file, one main class per file. Extract collaborators instead of splitting with mixins.
- **Explicit Syntax**: Always use braces for every control-flow block (`if`, `else`, `for`, `while`, `foreach`, `do`) in braces-based languages (TypeScript, Java, C#). Put every control-flow body on its own line in Python (`E701`/`E702`). No nested ternaries, no magic numbers/strings (`PLR2004`; use named constants or enums).
- **Comments**: Default is NO comment; code explains itself through clear names and small functions. Write comments ONLY for non-obvious library/framework behavior, WHY-not-WHAT explanations (1-2 lines), intentional rule exceptions, or public `Protocol`/non-obvious docstrings. Never leave commented-out code (`ERA001`), section banners, or unrequested TODO/FIXMEs.
- **Ratchet Rule**: `.code-structure-baseline.json` and `pyproject.toml` `[tool.ruff.lint.per-file-ignores]` blocks may only shrink, never grow.

### II. Security First (Overrides Convenience & Style)
- **Fail Closed & Least Privilege**: Deny on error, missing config, or failed check; never weaken security controls silently.
- **Secrets & Redaction**: Never hardcode or commit secrets, tokens, passwords, or provider-shaped fakes (including tests, fixtures, docs). Every piece of content routed to logs, LLM prompts, or artifacts MUST pass through `security.redact_text` / `scan_secrets` in `src/asf/agents/_shared/security.py`. Add new secret names to `.env.example` with empty/fake values. Report any discovered secret immediately for rotation.
- **Path & Sandbox Enforcement**: All file operations and command executions MUST respect `check_denied_paths` and the existing sandbox preflight (`sandbox_preflight`) checks.
- **Input/Output & Crypto**: Treat all external input as untrusted. Use parameterized SQL, safe YAML/JSON loaders, and path-traversal checks. Return generic errors to clients (no stack traces, internal paths, tokens, or prompts). Use Argon2id/bcrypt/scrypt for passwords, CSPRNG for tokens/IDs, constant-time comparison for secrets.
- **LLM & Agent Safety**: Delimit untrusted data from instructions, authorize tool calls, cap input/output/cost, and scan model output with `scan_secrets`.

### III. Verification Gates Before Completion
Every code change must pass the repository's real gates with zero new errors or regressions (never delete, skip, or relax tests to make a check pass, and never add unapproved `nosec`/`noqa` suppressions):
- **Python**: `ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src` (strict mode enforced on `asf.orchestrator.*`, `asf.state_machine.*`, `asf.approval.*`), `bandit -c .bandit -r src -q`, `pytest -q` (CI runs `--cov=asf --cov-report=term-missing`), `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`.
- **Secrets Scan**: `gitleaks git --redact .` (matches `.gitleaks.toml`).
- **Dashboard (`apps/dashboard`)**: `npm run build`, `npm test`, `npm run lint`, `npm run format:check` (plus `npm audit` when dependencies change).
- **Truthful Reporting**: Never claim a check passed without running it and observing real output. Note any unrun or blocked check explicitly.

### IV. Git & PR Discipline
- **Branch Safety**: Never reset, rebase, or amend unpushed/shared branches without explicit instruction. Never lose local unpushed branches.
- **Commits**: Use Conventional Commits (`type(scope): imperative summary`, max 72 chars). Stage and commit files individually; never run `git add -A` or `git commit -a`.
- **No Unsolicited Commit, Push, or PR**: Never commit, push to remote, or create a PR/MR unless the user explicitly commands it.
- **PR/MR Format**: Every PR/MR description must contain the exact 6 headings in order: `## What`, `## Why`, `## How`, `## Verification`, `## Risk & Rollback` (with `Security impact:` and two-way/one-way door classification), and `## Context`.

### V. No Hardcoding & Shared Constants
- **Mandatory Extraction**: AI agents MUST NOT embed application-specific fixed values in executable logic. Statuses, error codes, artifact types, domain identifiers, paths, protocol keys, and fixed technical limits MUST use named constants or enums, even when used only once. Ordinary language literals (`None`, booleans, empty containers, and trivial indexing/counting values) are exempt unless they encode a domain rule.
- **Canonical Location**: Python constants MUST live in `src/asf/common/constants/<domain>.py`. Agents MUST search existing modules (`artifacts`, `errors`, `limits`, `llm`, `paths`) and reuse the canonical definition before adding one. Extend the owning domain module; create a focused domain module only when no existing module fits. Do not duplicate values in agent-local modules or create a monolithic constants file.
- **Names & Dependencies**: Constants MUST have descriptive `UPPER_SNAKE_CASE` names; finite domain value sets MUST use an appropriate enum or an existing contract type. Constants modules MUST remain dependency-light and MUST NOT import agents, orchestrators, API services, or perform I/O. Prefer standard-library or framework constants where they already define the value, such as `http.HTTPStatus`.
- **Configuration Is Not a Constant**: Roles, permissions, authorization policies, model/provider selections, endpoints, retry budgets, timeouts, thresholds, and business settings that vary by project or deployment MUST be validated configuration or admin-managed data, enforced by the backend. A technical configuration default MAY be a common constant, but moving a configurable policy into `common/constants` does not satisfy this rule. Secrets MUST remain in environment variables or a secret manager, never in constants.
- **Frontend & Contracts**: Frontend fixed domain values MUST reuse the existing TypeScript common/constants or canonical contract module; frontend code MUST NOT import Python modules or create a second conflicting contract. Values crossing API boundaries MUST retain their wire format and have contract coverage when changed. Static presentation copy and representative test data do not require extraction unless they encode shared domain behavior.
- **Completion Check**: Before reporting completion, agents MUST inspect every added or modified literal, classify it as a canonical constant, validated configuration, standard-library/framework value, or an allowed exemption, and remove unexplained hardcoding. Changes to shared constants MUST include focused checks for affected consumers. Agents MUST NOT perform an unrelated repository-wide constants refactor to satisfy a local change.

### VI. Deterministic-First Execution ($0 > $0.01)
- **Mandatory Deterministic Pre-Checks**: Any validation or classification achievable via deterministic tools (parser, AST, linter, schema validator, regex) with equivalent accuracy MUST be executed deterministically before invoking an LLM.
- **Scoped LLM Responsibility**: LLM calls MUST be reserved for semantic tasks that deterministic tools cannot resolve—specifically business logic, edge cases, architecture review, and security judgment.

### VII. Single-Shot Contracted Agents & Bounded Isolation
- **Single-Shot Contract**: ASF core agents (`Implement`, `Fix`, `Review`, `Test`) MUST preserve the single-shot execution model with strongly typed inputs and outputs.
- **Isolation & Budgets**: All agent execution MUST remain bounded by sandbox isolation (`SandboxPort`) and explicit step/token/retry budgets. Agents MUST NOT be converted into open-ended autonomous CLI-style loops.

### VIII. Offline & Human-Gated Self-Improvement (D2)
- **Offline Execution Only**: Per decision D2 in `docs/architecture/harness2.md`, any self-improvement mechanism (guardrails, memory consolidation, harness candidates) MUST run offline only.
- **Human-Gated Patches**: Self-improvement tooling MUST output patch proposals for explicit human review and approval. Automatic modification of prompts, source code, or configuration in production runtime is strictly prohibited.

### IX. Dependency Minimalism & Scoped Changes
- **Standard Library & Existing Stack First**: New third-party dependencies MUST NOT be added when the Python/Node standard library or an existing repository dependency satisfies the requirement.
- **Small, Revertible & Spec-Scoped Changes**: Keep every change small and easily revertible; do NOT split or extract modules outside the approved spec scope.
- **Plan Justification**: Any newly proposed dependency MUST include explicit justification in `plan.md` covering necessity, maintenance status, license, and security audit impact.

### X. Test-First & Measurable Telemetry
- **Test-First & Behavior-Locking Requirement**: Write tests locking existing behavior BEFORE modifying code in any refactor. Every behavior specified in `spec.md` MUST have at least one unit or integration test proving it before completion, and every new metric or telemetry signal MUST have automated test coverage.
- **Measurable KPIs**: Every new feature MUST emit measurable before/after telemetry or metrics enabling objective KPI evaluation in reports.

### XI. Backward Compatibility & Resume Safety
- **Behavior & Contract Preservation**: Refactors MUST NOT change observable behavior, public APIs, import paths, data schemas, or stored workflow definitions (`resume_compat` MUST remain intact) unless explicitly specified in `spec.md` and approved by the owner.
- **Additive Evolution**: Any newly introduced schema fields MUST be optional or define explicit default values.

## Development Workflow & Spec Kit Integration

- Feature tracking uses Spec Kit artifacts under `specs/NNN-<short-name>/` (`spec.md`, `plan.md`, `tasks.md`).
- Task status markers in `tasks.md` follow `docs/speckit-workflow.md`: `[ ]` pending, `[x]` completed (with commit hash), `[~]` implemented locally but unpushed, `[!]` / `[NEEDS DECISION]` awaiting owner decision.
- No implementation code may be written or modified during spec-only or infrastructure-only turns.

## Governance

- `AGENTS.md`, `docs/architecture/harness2.md` (D2), and CI workflows (`.github/workflows/ci.yml`) are authoritative sources; this constitution mirrors and extends them for Spec Kit governance and MUST NOT invent conflicting rules.
- Amendments follow semantic versioning: `MAJOR` for backward-incompatible principle removals or redefinitions, `MINOR` for new principles or materially expanded guidance, `PATCH` for clarifications or non-semantic refinements.
- Any exception to code-structure limits requires an explicit one-line justification comment and must fall under allowed exceptions (pure data/config mappings, generated code, dispatch tables, test fixtures).

**Version**: 1.3.0 | **Ratified**: 2026-11-26 | **Last Amended**: 2026-12-16
