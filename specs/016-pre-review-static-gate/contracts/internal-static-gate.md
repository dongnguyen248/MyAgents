# Internal Contracts: Pre-Review Static Gate (`016-pre-review-static-gate`)

## 1. Project YAML Configuration (`configuration`)
```yaml
configuration:
  staticGate:
    mode: observe # off | observe | enforce (defaults to observe when staticChecks is declared)
    excludePaths:
      - "generated/**"
    protectedConfigPaths:
      - "custom-lint.toml"
    totalTimeoutSeconds: 120
  staticChecks:
    - name: ruff
      argv: [".venv/Scripts/python.exe", "-m", "ruff", "check", "--output-format=concise", "{files}"]
      timeoutSeconds: 30
      violationExitCodes: [1]
    - name: structure
      argv: [".venv/Scripts/python.exe", "scripts/check_code_structure.py", "--baseline", ".code-structure-baseline.json"]
      timeoutSeconds: 30
      fileScoped: false
      violationExitCodes: [1]
    - name: typecheck
      argv: ["npx", "tsc", "--noEmit"]
      timeoutSeconds: 45
      fileScoped: false
      violationExitCodes: [1, 2]
```

## 2. `CODE_REVIEW` Artifact Produced by Static Gate
- `created_by = "static-gate"` (distinguishes gate artifacts from `ReviewAgent` `"agent-review"` in store/dashboard).
- `content.review.verdict = "CHANGES_REQUESTED"` (accepted by `quality_routing._ALLOWED_VERDICTS["review"]`).
- `content.review.findings`: list of `Finding` dicts (`severity="ERROR"`, `path`, `line`, `description` including `[code]` + `source="static-gate"` or `"static-gate-config"`, `suggestion` with `line_window.py` excerpt).
- `metadata`: `codeArtifactId`, `codeVersion`, `taskItemId`, `baseRef`, `specArtifactId`, `specVersion`, `planArtifactId`, `planVersion`, `taskArtifactId`, `taskVersion`, `source="static-gate"` (or `"static-gate-config"`).
- On `static-gate-config` tamper in `enforce`: run transitions to `FAILED` (`code="STATIC_GATE_CONFIG_TAMPERED"`), artifact is saved in `run.artifact_history` for human inspection, and no LLM repair is triggered.

## 3. `ReviewAgent` Passed-Checks Context (`run.context["_staticGatePassed"]`)
```json
{
  "codeArtifactId": "<CODE.id>",
  "codeVersion": "<CODE.version>",
  "checks": ["ruff", "structure"]
}
```
- Emitted into `ReviewAgent` prompt **only** when `codeArtifactId` and `codeVersion` match the `CODE` artifact being reviewed. Cleared on new `CODE` and on `resume_failed`.

## 4. Telemetry (`output["staticGate"]` / `run.context` / `MapEvent`)
- `staticGate` camelCase keys:
  `mode`, `checked`, `passed`, `blockedReview`, `observed`, `observedViolations`, `infraFailures`, `skipped`, `skipReason`, `reviewCallsSaved`, `staticGateFixRounds`, `perCheck`.
- `MapEvent`:
  `type="gate"`, `station="gates"`, `phase="moment"`, `status="ok" | "error"`, `label` counts-only (`static gate (<mode>): checked=.. passed=.. blocked=.. infra=.. skipped=..`), zero raw code or secrets.
