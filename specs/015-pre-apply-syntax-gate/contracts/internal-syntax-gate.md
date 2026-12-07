# Internal Contracts: Pre-Apply Syntax Gate (`015-pre-apply-syntax-gate`)

No external HTTP/API or stored artifact schemas are broken (Constitution XI). All additions are internal Python interfaces and optional additive `syntaxGate` metadata in `AgentResult.output` / `PlatformError.details`.

## 1. `src/asf/agents/_shared/line_window.py`
```python
@dataclass(frozen=True)
class LineSliceOptions:
    before: int = 5
    after: int = 5
    max_line_chars: int = 200
    column: int | None = None

def format_numbered_window(
    path: str,
    content: str,
    target_line: int,
    options: LineSliceOptions | None = None,
) -> LineWindow: ...
```
- Redacts the **entire `content` string** via `security.redact_text(content)` **before** splitting into lines so multi-line secrets (e.g. PEM keys) are caught.
- Clamps `[target_line - before, target_line + after]` to `[1, len(lines)]`.
- Truncates each line to `max_line_chars` (`200`) centered around `column` with `"…"` before formatting `f"{lineno:03d} | {line}"`.

## 2. `src/asf/agents/_shared/syntax_check.py`
```python
SUPPORTED_SYNTAX_EXTENSIONS: frozenset[str] = frozenset({".py", ".json", ".yaml", ".yml"})
JSONC_SKIP_FILENAMES: tuple[str, ...] = ("tsconfig*.json", "jsconfig*.json")
JSONC_SKIP_DIR: str = ".vscode"
HELM_TEMPLATE_DIR: str = "templates"

def check_changeset_syntax(files: Mapping[str, str]) -> tuple[SyntaxDiagnostic, ...]: ...

def build_context_windows(
    diagnostics: Sequence[SyntaxDiagnostic],
    files: Mapping[str, str],
    limits: WindowLimits | None = None,
) -> ContextWindows: ...
```
- Pure functions, zero side effects, `<= 4` parameters per function.
- `check_changeset_syntax` strips UTF-8 BOM on `.json`, skips JSONC (`tsconfig*.json`, `jsconfig*.json`, `.vscode/`) and Helm `templates/**/*.yaml|yml`, parses YAML via `_PermissiveSafeLoader` + `yaml.safe_load_all`, sorts by `(path, line, column or 0, message)`, and redacts every `message`.

## 3. `src/asf/agents/_shared/codegen.py`
- `validate_changeset(changeset, expected_files, ref, repository)` remains pure and adds `"syntaxIssues"` to the returned `issues` dict **only when non-empty**.
- Existing keys (`outOfScopePaths`, `missingPaths`, `existingPaths`, `deniedPaths`, `contentIssues`, `limitIssues`) are unchanged.

## 4. `src/asf/agents/_shared/repair.py`
- `run_code_generation(call)` keeps its backward-compatible return signature (or exposes an optional `on_syntax_gate: Callable[[SyntaxGateStats], None] | None = None` / `CodeGenerationCall` optional callback) and uses `try / finally` so `detected == repaired + failed` always holds.
- Syntax repair has a dedicated budget of `1` independent of `call.repair_attempts` (even when `call.repair_attempts == 0`) and `CodeLoopPolicy.max_fixes`.
- `deniedPaths` (and `changeset_secret_issues`) bypass syntax repair and fail through the existing path; other repairable `validate_changeset` issues alongside `syntaxIssues` are merged into the single syntax-repair call.
- Syntax-repair prompt instructs the model to target the **original base files** (not the broken read-only excerpt) and never copy line-number prefixes.
