# Data Model: `020-stabilize-baseline-tests`

This feature introduces no production data model, database schema, or API contract changes. It tracks a documentation-only audit entity in `docs/architecture-audit.md`:

- **BaselineFailureRecord**:
  - `test_id`: Full pytest node ID (`module::test_name`)
  - `group`: One of `definition_policy_mismatch` (16), `operator_no_tests_cache` (11), `readonly_graph_property` (3), `singleton` (4)
  - `classification`: `outdated test/fixture` | `real bug` | `environment/Windows`
  - `root_cause`: Exact file, line, and mechanism of failure
  - `resolution`: `fixed` (test fixture updated) | `approved waiver`
