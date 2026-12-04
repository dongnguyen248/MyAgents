# CI Feedback State Machine Architecture

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> IMPLEMENTING: START
    IMPLEMENTING --> REVIEWING: COMPLETE
    REVIEWING --> TESTING: COMPLETE / APPROVED
    TESTING --> COMPLETED: COMPLETE (ciGate == PASS)
    TESTING --> CODE_FIX: CI_FIX (CODE within maxCiFixAttempts)
    TESTING --> CI_ESCALATED: CI_NO_PROGRESS / budget exhausted / ENV / CONFIG / UNKNOWN / CI_RETRIGGER_DISABLED / CI_RETRIGGER_FORBIDDEN
    CODE_FIX --> REVIEWING: COMPLETE
    CI --> CI_ESCALATED: ESCALATE
    CI --> CODE_FIX: CI_FIX (when code-loop present)
    CI_ESCALATED --> CI: RESUME / RETRIGGER
    CI_ESCALATED --> TESTING: RESUME / RETRIGGER
    CI_ESCALATED --> CODE_FIX: CI_FIX (Send to Fix)
    CI_ESCALATED --> CANCELLED: CANCEL
    CI_ESCALATED --> FAILED: FAIL
    COMPLETED --> [*]
    CANCELLED --> [*]
    FAILED --> [*]
```

## Edges & Budgets

| Source | Trigger | Target | Guard / Condition |
|---|---|---|---|
| `TESTING` / `CI` | `CI_FIX` | `CODE_FIX` | `classification == CODE`, `failureSignature` not repeated (`CI_NO_PROGRESS`), `_ciFixAttempts < maxCiFixAttempts` (default `2`, separate from `max_fixes`) |
| `TESTING` / `CI` | `ESCALATE` / park | `CI_ESCALATED` | `ENV`, `CONFIG`, `UNKNOWN`, `CI_NO_PROGRESS`, `CI_FIX_BUDGET_EXHAUSTED`, `CI_RETRIGGER_DISABLED`, `CI_RETRIGGER_FORBIDDEN`, or `_ciRetriggers >= maxCiRetriggers` (default `2`) |
| `CI_ESCALATED` | `RETRIGGER` | `CI` / `TESTING` | Operator clicks **Retrigger** (`POST /runs/{id}/escalation/retrigger-ci`) |
| `CI_ESCALATED` | `RESUME` | `CI` / `TESTING` | Operator clicks **Resume** (`POST /runs/{id}/escalation/resume`) |
| `CI_ESCALATED` | `CI_FIX` | `CODE_FIX` | Operator clicks **Send to Fix** (`POST /runs/{id}/escalation/send-ci-fix`) |
| `CI_ESCALATED` | `CANCEL` / `FAIL` | `CANCELLED` / `FAILED` | Terminal operator decision |
