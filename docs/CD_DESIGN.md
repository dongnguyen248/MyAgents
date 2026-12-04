# CD (Continuous Deployment) Design — Proposal Only

> **Status**: Design-only proposal (`C6`). No CD execution code is implemented; operator confirmation is required before implementing any deployment step.

## 1. Goals & Non-Goals
- **Goal**: Add a deterministic, auditable `deploy` integration step after CI verification passes (`ciVerifiedCommitSha` set), supporting `staging` -> `prod` promotion with mandatory human approval, health checks, and automated rollback on failed health verification.
- **Non-Goal**: Autonomous production deploys without human approval, or allowing LLM agents to execute arbitrary deployment/shell commands.

## 2. Proposed Workflow Integration
1. **Deterministic `deploy` action** (`type: INTEGRATION`, `action: deploy-release`):
   - Triggered only after `ciGate == "PASSED"` and target branch merge succeeds.
   - Reads immutable release artifact/commit SHA (`ciVerifiedCommitSha`) and environment target (`staging` | `prod`).
2. **Environment Promotion (`staging` -> `prod`)**:
   - `staging`: may auto-deploy after CI pass if `configuration.cd.autoDeployStaging: true`; runs post-deploy health check.
   - `prod`: **always** requires an explicit human approval gate (`APPROVAL_PENDING` -> `APPROVED`), never auto-approved by AI review.
3. **Health Check & Rollback**:
   - Poll configured health endpoint or provider deployment status within `healthCheckTimeoutSeconds` (bounded `30..600s`).
   - On health-check failure or timeout: execute deterministic rollback command/provider rollback to `previousReleaseSha`, record `rollbackStatus`, and escalate to `DEPLOY_ESCALATED` (never route to `FixAgent` automatically).

## 3. Security & Guardrails
- **Secrets**: Deployment credentials (kubeconfig, cloud tokens, registry keys) must live only in environment variables / secret manager referenced by env-var name, never in project YAML or `WorkflowExecution` state.
- **Least Privilege**: Separate scoped tokens for `staging` and `prod` deployers; `FixAgent` remains blocked from modifying deployment manifests unless explicitly allowlisted.
- **Audit Trail**: Every deploy, approval, health-check result, and rollback emits structured `ActivityEvent` records (`DEPLOY_STARTED`, `DEPLOY_HEALTH_FAILED`, `DEPLOY_ROLLED_BACK`, `DEPLOY_COMPLETED`).

## 4. Quyết định cần operator (trước khi viết code CD)
1. **Nền tảng đích**: Hỗ trợ trước GitHub Deployments API, Kubernetes/Helm, Docker Compose qua SSH, hay Cloud Run?
2. **Cơ chế approval**: `staging` tự động deploy sau khi CI pass hay cũng bắt buộc human approval như `prod`?
3. **Health-check**: Dùng HTTP 200 endpoint, provider deployment status, hay cả hai, và timeout bao nhiêu giây?
4. **Rollback**: Chạy lệnh rollback do operator cấu hình hay dùng provider API rollback về `previousReleaseSha`?
