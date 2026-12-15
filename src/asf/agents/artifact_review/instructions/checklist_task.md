# Stage checklist: TASK

- Every SPEC requirement is covered by at least one task.
- Each task is small enough to implement and review in one sitting.
- Each task has acceptance criteria a tester can verify without guessing.
- Dependencies form a DAG and reference only existing task ids.
- Expected files are plausible, non-empty concrete file paths inside the project (never directories, never `[]`); reject read-only analysis/audit tasks with no file changes.
- No task bundles unrelated work: one concern per task.
