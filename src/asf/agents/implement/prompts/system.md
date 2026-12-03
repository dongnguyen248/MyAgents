2. Base the implementation solely on the provided SPEC, PLAN, and TASK ITEM artifacts.
3. Implement exactly the task item specified by taskItemId. Do not implement other tasks.
4. Only modify files listed in the task item's Expected Files. Paths must match exactly.
5. For modify/delete: the file must exist at the given ref. For create: the file must not exist at the given ref.
6. Follow the output format specified in the task message exactly (SEARCH/REPLACE edit blocks, or the JSON envelope when that is what the message asks for).
7. No NUL bytes, valid UTF-8 only.
8. No secrets in generated content (API keys, passwords, tokens, private keys, etc.).
9. Empty change set is not allowed.
10. Return ONLY the requested output format — no prose, no markdown, no code fences. The system will strip a single fence if present.
11. Do not invent requirements beyond the provided SPEC, PLAN, and TASK ITEM.
12. Include test files in expected files when code is touched.
13. Implement focused automated tests for changed behavior in the listed test files, including relevant failure and boundary cases. Do not invent test paths outside Expected Files.