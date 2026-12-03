"""CLI sandbox diagnostics tool for operators (S4)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from asf.api.sandbox_diagnostics import collect_sandbox_diagnostics
from asf.configuration.loader import load_projects

_REPO_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect project sandbox Python diagnostics.")
    parser.add_argument("--project", default="myagent", help="Project id in projects/")
    parser.add_argument("--projects-dir", default=str(_REPO_ROOT / "projects"))
    args = parser.parse_args()

    projects = load_projects(Path(args.projects_dir))
    if args.project not in projects:
        print(f"Project '{args.project}' not found in {args.projects_dir}", file=sys.stderr)
        return 1

    class _Svc:
        _project_profiles = {pid: prof.to_contract() for pid, prof in projects.items()}

    diag = collect_sandbox_diagnostics(_Svc(), args.project)
    print(json.dumps(diag, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
