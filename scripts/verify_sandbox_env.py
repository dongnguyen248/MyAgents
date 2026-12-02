"""Verify a fresh git worktree + LocalSandbox executes with the project's Python extras."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from asf.configuration.loader import load_projects
from asf.contracts.models import Artifact
from asf.orchestrator.env_failure import classify_test_env_failure_details
from asf.tools.changeset import ChangeSet
from asf.tools.local import LocalSandbox, SandboxSettings, resolve_sandbox_python
from asf.tools.ports import CommandSpec, SandboxResult
from asf.tools.worktree import GitWorktreeWorkspace

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SMOKE_COMMANDS = [
    CommandSpec(argv=("python", "-c", "import sys; print(sys.executable)")),
    CommandSpec(argv=("python", "-c", "import fastapi, httpx, pymysql; print('OK')")),
    CommandSpec(argv=("python", "-m", "pytest", "-q", "--collect-only")),
]


def _format_smoke_report(res: SandboxResult) -> tuple[bool, str]:
    lines = []
    for cmd in res.commands:
        lines.append(f"[exit={cmd.exit_code}] {cmd.stdout.strip()}")
        if cmd.stderr.strip():
            lines.append(cmd.stderr.strip()[:600])
    ok = all(cmd.exit_code == 0 for cmd in res.commands)
    if not ok:
        artifact = Artifact.model_construct(
            name="TEST_REPORT",
            content={
                "commands": [
                    {"exitCode": c.exit_code, "stdout": c.stdout, "stderr": c.stderr}
                    for c in res.commands
                ]
            },
        )
        is_env, reason, _ = classify_test_env_failure_details(artifact, None)
        lines.append(
            f"ENV_FAILURE={is_env} reason={reason or 'ENV_FAILURE'} "
            "Hint: activate .venv or set configuration.sandboxPython."
        )
    return ok, "\n".join(lines)


def verify_fresh_worktree(
    *,
    repo_root: Path = _REPO_ROOT,
    sandbox_python: str | None = None,
) -> tuple[bool, str]:
    """Create a fresh worktree, run Python/pytest checks via LocalSandbox, and clean up."""
    projects = load_projects(repo_root / "projects")
    myagent = projects.get("myagent")
    cfg = myagent.configuration if myagent is not None else {}
    configured_py = sandbox_python or (cfg.get("sandboxPython") if isinstance(cfg, dict) else None)
    resolved_py = resolve_sandbox_python(configured_py, project_id="myagent")
    settings = SandboxSettings(python_executable=resolved_py)

    run_id = f"smoke-r2-{uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix="asf-wt-smoke-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        workspace = GitWorktreeWorkspace(tmp_path / "worktrees")
        wt_path = workspace.ensure(repo_root, "myagent", run_id, "HEAD")
        try:
            sandbox = LocalSandbox(wt_path, settings=settings, allow_relabel=True)
            empty = ChangeSet.model_construct(changes=[])
            res = sandbox.run(_SMOKE_COMMANDS, empty, "HEAD", fail_fast=False)
        finally:
            workspace.remove(repo_root, "myagent", run_id)
    return _format_smoke_report(res)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sandbox-python", default=None)
    args = parser.parse_args()
    ok, report = verify_fresh_worktree(sandbox_python=args.sandbox_python)
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
