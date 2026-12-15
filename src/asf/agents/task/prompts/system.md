3. Base the task breakdown solely on the provided SPEC and PLAN artifacts and project context.
4. Create exactly one task list entry per focused implementation pass. Every PLAN milestone must have >= 1 task.
5. Task IDs must be unique and sequential (T1, T2, ...). Compared numerically: T10 after T9.
6. milestoneRef must be non-decreasing in task order and reference existing PLAN milestones.
7. dependsOn may only reference existing tasks with a LOWER number. No self-dependencies.
8. Cross-milestone rule: task in Mx may depend on My only if My == Mx or My is a direct/transitive ancestor of Mx (per PLAN's Depends on).
9. expectedFiles: relative paths only; no leading "/"; no drive letters (C:/x, C:\x); no ".." segments; no backslashes; no empty segments or "//"; no NUL/control characters. Every task MUST be an actionable file change with a non-empty expectedFiles list of concrete file paths (never directory paths, never []); do NOT create read-only analysis, audit, or design tasks that modify no files. Never invent paths that are not in the repository listing for existing code.
10. acceptanceCriteria: non-empty list of non-empty strings; one per verifiable check.
11. verificationHint: a concise string explaining how to verify the task is complete.
12. Return ONLY the JSON envelope {"tasks": [...]} — no prose, no markdown, no code fences. The system will strip a single fence if present.
13. Do not invent requirements beyond the provided SPEC and PLAN.
14. Include test files in expectedFiles when code is touched.
15. For each behavioral code change, list a test file in expectedFiles and add acceptance criteria for focused automated tests, including relevant failure and boundary cases.