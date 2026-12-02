from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import yaml

from asf.agents.base import AgentRuntime
from asf.agents.fix import build_fix_agent
from asf.agents.implement import build_implement_agent
from asf.agents.plan import build_plan_agent
from asf.agents.review import build_review_agent
from asf.agents.spec import build_spec_agent
from asf.agents.task import build_task_agent
from asf.agents.test import build_test_agent
from asf.agents.test.agent import CommandResult, SandboxResult
from asf.tools.workspace_binding import WorkspaceBindingAgent as _WorkspaceBindingAgent
from asf.approval.models import ApprovalPolicy
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.orchestrator.code_loop import ESCALATED_STAGE, FIX_STEP
from asf.storage.memory import InMemoryStore
from asf.tools.fake import InMemoryRepository
from asf.tools.local import LocalWorkspace, WorkspaceRepository, WorkspaceSandbox
from asf.tools.worktree import GitWorktreeWorkspace
from asf.workflow.definition import WorkflowDefinition
from tests.integration.test_chain import (
    make_plan_artifact,
    make_spec_artifact,
    make_task_artifact,
)
from tests.integration.test_orchestrator_rework import (
    PLATFORM,
    TEMPLATES_DIR,
    change,
    drive,
    review,
)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    (repo / "test_calculator.py").write_text(
        "import calculator\n\ndef test_add():\n    assert calculator.add(1, 2) == 4\n",
        encoding="utf-8",
    )
    _git(repo, "add", "README.md", "test_calculator.py")
    _git(repo, "commit", "-m", "init")
    return repo


class _RecordingFailSandbox:
    def __init__(self, exits: list[int]) -> None:
        self._exits = list(exits)
        self.calls = 0

    def run(
        self, commands: Any, changes: Any, ref: str, *, fail_fast: bool = True
    ) -> SandboxResult:
        del changes, ref, fail_fast
        code = self._exits[min(self.calls, len(self._exits) - 1)]
        self.calls += 1
        results = tuple(
            CommandResult(
                code,
                "",
                ""
                if code == 0
                else f"FAILED tests/test_calculator.py::test_{self.calls} - AssertionError",
                1,
            )
            for _ in commands
        )
        return SandboxResult(results)


def _build_git_orchestrator(
    tmp_path: Path,
    repo: Path,
    *,
    implement_replies: list[str],
    review_replies: list[str],
    fix_replies: list[str],
    exits: list[int],
    store: InMemoryStore | None = None,
    max_fixes: int = 3,
    id_start: int = 1,
    use_worktrees: bool = True,
) -> tuple[Orchestrator, InMemoryStore, LocalWorkspace, dict[str, ScriptedModelGateway]]:
    worktrees = GitWorktreeWorkspace(tmp_path / "worktrees") if use_worktrees else None
    workspace = LocalWorkspace({"p1": repo}, worktrees=worktrees)
    repository = WorkspaceRepository(workspace, InMemoryRepository())
    sandbox = WorkspaceSandbox(workspace, _RecordingFailSandbox(exits))

    ids = count(id_start)
    gateways: dict[str, ScriptedModelGateway] = {}

    def rt(name: str, replies: list[str]) -> AgentRuntime:
        gw = ScriptedModelGateway(replies)
        gateways[name] = gw
        return AgentRuntime(
            gw,
            lambda: datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
            lambda: f"{name}-{next(ids)}",
        )

    reg = AgentRegistry()
    reg.register(
        build_spec_agent(
            rt("spec", [make_spec_artifact().content["text"]]), PLATFORM, TEMPLATES_DIR
        )
    )
    reg.register(
        build_plan_agent(
            rt("plan", [make_plan_artifact().content["text"]]), PLATFORM, TEMPLATES_DIR
        )
    )
    task_payload = json.loads(make_task_artifact().content["text"])
    task_payload["tasks"][0]["expectedFiles"] = ["calculator.py"]
    reg.register(build_task_agent(rt("task", [json.dumps(task_payload)]), PLATFORM, TEMPLATES_DIR))
    impl = build_implement_agent(
        rt("implement", implement_replies), PLATFORM, TEMPLATES_DIR, repository
    )
    reg.register(_WorkspaceBindingAgent(impl, workspace, role="implement"))
    reg.register(build_review_agent(rt("review", review_replies), PLATFORM, TEMPLATES_DIR))
    test = build_test_agent(rt("test", []), PLATFORM, TEMPLATES_DIR, sandbox)
    reg.register(_WorkspaceBindingAgent(test, workspace, role="test"))
    fix = build_fix_agent(rt("fix", fix_replies), PLATFORM, TEMPLATES_DIR, repository)
    reg.register(_WorkspaceBindingAgent(fix, workspace, role="fix"))

    defn = WorkflowDefinition.model_validate(
        yaml.safe_load(
            (
                Path(__file__).resolve().parents[2]
                / "workflow-definitions"
                / "software-development.yaml"
            ).read_text(encoding="utf-8")
        )
    )
    defn = defn.model_copy(update={"steps": defn.steps[:6]})
    active_store = store or InMemoryStore()
    orch = Orchestrator(
        defn,
        reg,
        clock=lambda: datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
        new_id=lambda: f"orch-{next(ids)}",
        store=active_store,
        approval_policy=ApprovalPolicy(reviewers=["reviewer", "op"]),
        code_loop=CodeLoopPolicy(max_fixes=max_fixes, all_task_items=False),
    )
    return orch, active_store, workspace, gateways


def _start_git_run(orch: Orchestrator) -> Any:
    return orch.start(
        task_id="t1",
        project_id="p1",
        inputs={
            "spec": {"requirement": "calc"},
            "implement": {"taskItemId": "T1", "ref": "main"},
            "review": {"taskItemId": "T1", "ref": "main"},
            "test": {"taskItemId": "T1", "ref": "main"},
        },
        context={"project": {"testCommands": [["pytest", "-q"]]}},
    )


def test_real_git_aba_cycle_triggers_fix_no_progress_without_manual_sha(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    head_sha = _git(repo, "rev-parse", "main")
    reply_a = change("calculator.py", "def add(a, b):\n    return a + b\n")
    reply_b = change("calculator.py", "def add(a, b):\n    return a + b + 2\n")
    reply_pass = change("calculator.py", "def add(a, b):\n    return a + b + 1\n")

    orch, store, _ws, gateways = _build_git_orchestrator(
        tmp_path,
        repo,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1],
    )
    run = _start_git_run(orch)
    final = drive(orch, run)

    assert final.state.stage == ESCALATED_STAGE
    assert final.state.revisions.get(FIX_STEP) == 2
    assert len(gateways["fix"].requests) == 2
    assert len(gateways["review"].requests) == 2
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "FIX_NO_PROGRESS"
    codes = [a for a in final.artifact_history.values() if a.type == "CODE"]
    assert all(c.metadata.get("baseCommitSha") == head_sha for c in codes)

    # Restart orchestrator over store and resume: pre-resume A must NOT block first post-resume fix
    restarted, _, _, gw2 = _build_git_orchestrator(
        tmp_path,
        repo,
        implement_replies=[],
        review_replies=[review()],
        fix_replies=[reply_pass],
        exits=[0],
        store=store,
        max_fixes=5,
        id_start=100,
    )
    restarted.resume(final.id, reason="retry with guidance")
    completed = drive(restarted, restarted.get(final.id))
    assert completed.state.stage == "COMPLETED", completed.errors
    assert len(gw2["fix"].requests) == 1


def test_real_git_moved_base_commit_or_changed_test_commands_not_treated_as_repeat(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path)
    reply_a = change("calculator.py", "def add(a, b):\n    return a + b\n")
    reply_b = change("calculator.py", "def add(a, b):\n    return a + b + 2\n")

    # 1) Worktree HEAD advances before fix 2 (while main stays unchanged) -> NOT FIX_NO_PROGRESS
    orch, _, ws, gateways = _build_git_orchestrator(
        tmp_path,
        repo,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
    )
    run = _start_git_run(orch)
    for _ in range(40):
        live = orch.get(run.id)
        if live.state.stage in ("COMPLETED", "FAILED", "CANCELLED", ESCALATED_STAGE):
            break
        if live.approval_id:
            orch.decide(run.id, reviewer="op", decision="APPROVED")
            continue
        if live.state.stage == "CODE_FIX" and live.state.revisions.get(FIX_STEP) == 2:
            token = ws.bind("p1", run.id)
            try:
                wt_root = ws.current_root("main")
            finally:
                ws.reset_binding(token)
            assert wt_root is not None
            (wt_root / "README.md").write_text("moved in worktree\n", encoding="utf-8")
            _git(wt_root, "add", "README.md")
            _git(wt_root, "commit", "-m", "advance worktree head")
        orch.tick(run.id)
    final_1 = orch.get(run.id)
    assert final_1.state.stage == ESCALATED_STAGE
    esc_1 = [
        o.event
        for o in final_1.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc_1 and esc_1[-1].metadata.get("reason") is None
    assert len(gateways["fix"].requests) == 2
    assert len(gateways["review"].requests) == 3

    # 2) testCommands changes before fix 2 -> fix 2 repeating A is NOT FIX_NO_PROGRESS
    tmp_2 = tmp_path / "case2"
    tmp_2.mkdir()
    repo_2 = _init_git_repo(tmp_2)
    orch_2, _, _, gw_2 = _build_git_orchestrator(
        tmp_2,
        repo_2,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 0],
    )
    run_2 = _start_git_run(orch_2)
    for _ in range(40):
        live = orch_2.get(run_2.id)
        if live.state.stage in ("COMPLETED", "FAILED", "CANCELLED", ESCALATED_STAGE):
            break
        if live.approval_id:
            orch_2.decide(run_2.id, reviewer="op", decision="APPROVED")
            continue
        if live.state.stage == "CODE_FIX" and live.state.revisions.get(FIX_STEP) == 2:
            with orch_2._edit(run_2.id) as mut:
                mut.context["project"]["testCommands"] = [["python", "-c", "print('ok')"]]
        orch_2.tick(run_2.id)
    assert orch_2.get(run_2.id).state.stage == "COMPLETED"
    assert len(gw_2["fix"].requests) == 2


def test_real_git_target_ref_moves_without_worktree_head_and_ignores_model_sha(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path)
    initial_sha = _git(repo, "rev-parse", "main")
    reply_a = change("calculator.py", "def add(a, b):\n    return a + b\n")
    reply_b = change("calculator.py", "def add(a, b):\n    return a + b + 2\n")
    reply_pass = change("calculator.py", "def add(a, b):\n    return a + b + 1\n")

    orch, _, ws, _gateways = _build_git_orchestrator(
        tmp_path,
        repo,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_pass],
        exits=[1, 1, 0],
    )
    run = _start_git_run(orch)
    new_main_sha: str | None = None
    for _ in range(40):
        live = orch.get(run.id)
        if live.state.stage in ("COMPLETED", "FAILED", "CANCELLED", ESCALATED_STAGE):
            break
        if live.approval_id:
            orch.decide(run.id, reviewer="op", decision="APPROVED")
            continue
        if (
            live.state.stage == "CODE_FIX"
            and live.state.revisions.get(FIX_STEP) == 1
            and new_main_sha is None
        ):
            (repo / "README.md").write_text("main moved\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "advance target main only")
            new_main_sha = _git(repo, "rev-parse", "main")
        orch.tick(run.id)

    final = orch.get(run.id)
    assert final.state.stage == "COMPLETED", final.errors
    assert new_main_sha is not None and new_main_sha != initial_sha
    codes = [a for a in final.artifact_history.values() if a.type == "CODE"]
    assert len(codes) == 3
    assert all(c.metadata.get("baseCommitSha") == initial_sha for c in codes)
    assert all(c.metadata.get("baseCommitSha") != new_main_sha for c in codes)

    # Forged baseCommitSha from an inner agent/model is overwritten or stripped
    from asf.tools.provenance import stamp_code_provenance_meta

    forged_result = type("Res", (), {"artifacts": [codes[0].model_copy(deep=True)]})()
    forged_result.artifacts[0].metadata["baseCommitSha"] = "f" * 40
    forged_result.artifacts[0].metadata["baseSnapshotFingerprint"] = "e" * 64
    stamp_code_provenance_meta(forged_result, (initial_sha, "d" * 64), "fix")
    assert forged_result.artifacts[0].metadata.get("baseCommitSha") == initial_sha
    assert forged_result.artifacts[0].metadata.get("baseSnapshotFingerprint") == "d" * 64
    stamp_code_provenance_meta(forged_result, None, "fix")
    assert "baseCommitSha" not in forged_result.artifacts[0].metadata
    assert "baseSnapshotFingerprint" not in forged_result.artifacts[0].metadata


def _drive_with_pre_fix2_hook(
    orch: Orchestrator,
    run_id: str,
    hook: Any,
) -> None:
    triggered = False
    for _ in range(40):
        live = orch.get(run_id)
        if live.state.stage in ("COMPLETED", "FAILED", "CANCELLED", ESCALATED_STAGE):
            break
        if live.approval_id:
            orch.decide(run_id, reviewer="op", decision="APPROVED")
            continue
        if (
            not triggered
            and live.state.stage == "CODE_FIX"
            and live.state.revisions.get(FIX_STEP) == 2
        ):
            triggered = True
            hook(live)
        orch.tick(run_id)


def test_real_git_dirty_worktree_external_tracked_and_untracked_not_fix_no_progress(
    tmp_path: Path,
) -> None:
    reply_a = change("calculator.py", "def add(a, b):\n    return a + b\n")
    reply_b = change("calculator.py", "def add(a, b):\n    return a + b + 2\n")

    # 1) External modification to a tracked file (HEAD unchanged) -> NOT FIX_NO_PROGRESS
    case1 = tmp_path / "tracked_dirty"
    case1.mkdir()
    repo1 = _init_git_repo(case1)
    orch1, _, ws1, gw1 = _build_git_orchestrator(
        case1,
        repo1,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
    )
    run1 = _start_git_run(orch1)

    def _dirty_tracked(live: Any) -> None:
        token = ws1.bind("p1", live.id)
        try:
            wt = ws1.current_root("main")
        finally:
            ws1.reset_binding(token)
        assert wt is not None
        (wt / "README.md").write_text("externally modified\n", encoding="utf-8")

    _drive_with_pre_fix2_hook(orch1, run1.id, _dirty_tracked)
    final1 = orch1.get(run1.id)
    assert final1.state.stage == ESCALATED_STAGE
    esc1 = [
        o.event
        for o in final1.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc1 and esc1[-1].metadata.get("reason") is None
    assert len(gw1["fix"].requests) == 2

    # 2) External untracked file created (HEAD unchanged) -> NOT FIX_NO_PROGRESS
    case2 = tmp_path / "untracked_dirty"
    case2.mkdir()
    repo2 = _init_git_repo(case2)
    orch2, _, ws2, gw2 = _build_git_orchestrator(
        case2,
        repo2,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
    )
    run2 = _start_git_run(orch2)

    def _dirty_untracked(live: Any) -> None:
        token = ws2.bind("p1", live.id)
        try:
            wt = ws2.current_root("main")
        finally:
            ws2.reset_binding(token)
        assert wt is not None
        (wt / "notes.txt").write_text("untracked external note\n", encoding="utf-8")

    _drive_with_pre_fix2_hook(orch2, run2.id, _dirty_untracked)
    final2 = orch2.get(run2.id)
    assert final2.state.stage == ESCALATED_STAGE
    esc2 = [
        o.event
        for o in final2.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc2 and esc2[-1].metadata.get("reason") is None
    assert len(gw2["fix"].requests) == 2


def test_real_git_direct_mode_clean_escalates_and_dirty_or_nongit_does_not(
    tmp_path: Path,
) -> None:
    reply_a = json.dumps(
        {
            "changes": [
                {
                    "path": "calculator.py",
                    "operation": "modify",
                    "content": "def add(a, b):\n    return a + b\n",
                }
            ]
        }
    )
    reply_b = json.dumps(
        {
            "changes": [
                {
                    "path": "calculator.py",
                    "operation": "modify",
                    "content": "def add(a, b):\n    return a + b + 2\n",
                }
            ]
        }
    )

    def _seed_calculator(repo: Path) -> None:
        (repo / "calculator.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
        _git(repo, "add", "calculator.py")
        _git(repo, "commit", "-m", "add calculator")

    # 1) Direct mode on clean git repo (only valid run pending changes) -> FIX_NO_PROGRESS
    c1 = tmp_path / "direct_clean"
    c1.mkdir()
    repo1 = _init_git_repo(c1)
    _seed_calculator(repo1)
    orch1, _, _, gw1 = _build_git_orchestrator(
        c1,
        repo1,
        implement_replies=[reply_a],
        review_replies=[review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1],
        max_fixes=3,
        use_worktrees=False,
    )
    final1 = drive(orch1, _start_git_run(orch1))
    assert final1.state.stage == ESCALATED_STAGE
    esc1 = [
        o.event
        for o in final1.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc1 and esc1[-1].metadata.get("reason") == "FIX_NO_PROGRESS"
    assert len(gw1["fix"].requests) == 2

    # 2) Direct mode on dirty git repo (external untracked file before fix 2) -> NOT FIX_NO_PROGRESS
    c2 = tmp_path / "direct_dirty"
    c2.mkdir()
    repo2 = _init_git_repo(c2)
    _seed_calculator(repo2)
    orch2, _, _, gw2 = _build_git_orchestrator(
        c2,
        repo2,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
        use_worktrees=False,
    )
    run2 = _start_git_run(orch2)
    _drive_with_pre_fix2_hook(
        orch2,
        run2.id,
        lambda _live: (repo2 / "external.txt").write_text("dirty\n", encoding="utf-8"),
    )
    final2 = orch2.get(run2.id)
    assert final2.state.stage == ESCALATED_STAGE
    esc2 = [
        o.event
        for o in final2.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc2 and esc2[-1].metadata.get("reason") is None
    assert len(gw2["fix"].requests) == 2

    # 3) Direct mode on non-git folder (cannot prove snapshot equivalence) -> NOT FIX_NO_PROGRESS
    c3 = tmp_path / "nongit"
    c3.mkdir()
    nongit = c3 / "folder"
    nongit.mkdir()
    (nongit / "calculator.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    (nongit / "test_calculator.py").write_text(
        "import calculator\n\ndef test_add():\n    assert calculator.add(1, 2) == 4\n",
        encoding="utf-8",
    )
    orch3, _, _, gw3 = _build_git_orchestrator(
        c3,
        nongit,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
        use_worktrees=False,
    )
    final3 = drive(orch3, _start_git_run(orch3))
    assert final3.state.stage == ESCALATED_STAGE
    esc3 = [
        o.event
        for o in final3.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc3 and esc3[-1].metadata.get("reason") is None
    assert len(gw3["fix"].requests) == 2


def _create_outside_link(link_path: Path, target_dir: Path) -> None:
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
    except OSError:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            check=True,
            capture_output=True,
        )


def test_real_git_symlink_oversized_and_staged_delete_provenance(tmp_path: Path) -> None:
    from asf.agents._shared.limits import MAX_FILE_SIZE_BYTES
    from asf.tools.changeset import ChangeSet, FileChange
    from asf.tools.provenance import git_snapshot_provenance

    reply_a = change("calculator.py", "def add(a, b):\n    return a + b\n")
    reply_b = change("calculator.py", "def add(a, b):\n    return a + b + 2\n")

    # 1) Symlink/junction pointing outside root -> unknown provenance (None), no FIX_NO_PROGRESS
    c1 = tmp_path / "symlink_case"
    c1.mkdir()
    outside = c1 / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP_SECRET_OUTSIDE\n", encoding="utf-8")
    repo1 = _init_git_repo(c1)
    orch1, _, ws1, gw1 = _build_git_orchestrator(
        c1,
        repo1,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
    )
    run1 = _start_git_run(orch1)

    def _add_outside_link(live: Any) -> None:
        token = ws1.bind("p1", live.id)
        try:
            wt = ws1.current_root("main")
        finally:
            ws1.reset_binding(token)
        assert wt is not None
        _create_outside_link(wt / "ext_link", outside)
        assert git_snapshot_provenance(wt) is None

    _drive_with_pre_fix2_hook(orch1, run1.id, _add_outside_link)
    final1 = orch1.get(run1.id)
    assert final1.state.stage == ESCALATED_STAGE
    esc1 = [
        o.event
        for o in final1.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc1 and esc1[-1].metadata.get("reason") is None
    assert len(gw1["fix"].requests) == 2

    # 2) Oversized dirty file (> MAX_FILE_SIZE_BYTES) -> unknown provenance, no FIX_NO_PROGRESS
    c2 = tmp_path / "oversized_case"
    c2.mkdir()
    repo2 = _init_git_repo(c2)
    orch2, _, ws2, gw2 = _build_git_orchestrator(
        c2,
        repo2,
        implement_replies=[reply_a],
        review_replies=[review(), review(), review()],
        fix_replies=[reply_b, reply_a],
        exits=[1, 1, 1],
        max_fixes=2,
    )
    run2 = _start_git_run(orch2)

    def _add_oversized_file(live: Any) -> None:
        token = ws2.bind("p1", live.id)
        try:
            wt = ws2.current_root("main")
        finally:
            ws2.reset_binding(token)
        assert wt is not None
        (wt / "large.bin").write_bytes(b"x" * (MAX_FILE_SIZE_BYTES + 1))
        assert git_snapshot_provenance(wt) is None

    _drive_with_pre_fix2_hook(orch2, run2.id, _add_oversized_file)
    final2 = orch2.get(run2.id)
    assert final2.state.stage == ESCALATED_STAGE
    esc2 = [
        o.event
        for o in final2.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc2 and esc2[-1].metadata.get("reason") is None
    assert len(gw2["fix"].requests) == 2

    # 3) Staged delete is treated as external dirty change, never clean
    c3 = tmp_path / "staged_delete_case"
    c3.mkdir()
    repo3 = _init_git_repo(c3)
    clean_prov = git_snapshot_provenance(repo3)
    assert clean_prov is not None
    (repo3 / "README.md").unlink()
    unstaged_del = ChangeSet(changes=[FileChange(path="README.md", operation="delete")])
    assert git_snapshot_provenance(repo3, unstaged_del) == clean_prov
    _git(repo3, "rm", "-q", "README.md")
    staged_prov = git_snapshot_provenance(repo3, unstaged_del)
    assert staged_prov is not None and staged_prov[1] != clean_prov[1]


def test_real_git_race_swap_dir_with_link_and_total_bytes_budget(tmp_path: Path) -> None:
    from asf.tools import _safe_open, provenance
    from asf.tools.changeset import ChangeSet, FileChange

    # 1) TOCTOU race: directory swapped with a junction pointing outside root right before open
    c1 = tmp_path / "race_case"
    c1.mkdir()
    outside = c1 / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP_SECRET_OUTSIDE\n", encoding="utf-8")
    repo = _init_git_repo(c1)
    sub = repo / "sub"
    sub.mkdir()
    (sub / "secret.txt").write_text("inside\n", encoding="utf-8")

    swapped = False

    def _swap_sub_with_link() -> None:
        nonlocal swapped
        if not swapped:
            swapped = True
            (sub / "secret.txt").unlink()
            sub.rmdir()
            _create_outside_link(sub, outside)

    if os.name == "nt":
        orig_verify = _safe_open._win_verified_root

        def _racy_verify(k32: Any, root: Path) -> str | None:
            res = orig_verify(k32, root)
            _swap_sub_with_link()
            return res

        _safe_open._win_verified_root = _racy_verify  # type: ignore[attr-defined]
        try:
            assert _safe_open.read_contained_nofollow_bytes(repo, "sub/secret.txt", 1024) is None
            assert provenance.git_snapshot_provenance(repo) is None
        finally:
            _safe_open._win_verified_root = orig_verify  # type: ignore[attr-defined]
    else:
        orig_posix_open = _safe_open._posix_open_nofollow

        def _racy_posix_open(
            root: Path,
            parts: tuple[str, ...],
            o_nofollow: int,
            o_dir: int,
        ) -> int | None:
            _swap_sub_with_link()
            return orig_posix_open(root, parts, o_nofollow, o_dir)

        _safe_open._posix_open_nofollow = _racy_posix_open  # type: ignore[attr-defined]
        try:
            assert _safe_open.read_contained_nofollow_bytes(repo, "sub/secret.txt", 1024) is None
            assert provenance.git_snapshot_provenance(repo) is None
        finally:
            _safe_open._posix_open_nofollow = orig_posix_open  # type: ignore[attr-defined]

    # 2) Combined pending + external dirty bytes exceeding _MAX_SNAPSHOT_TOTAL_BYTES -> None
    c2 = tmp_path / "total_budget_case"
    c2.mkdir()
    repo2 = _init_git_repo(c2)
    chunk = b"a" * 200_000
    pending_changes: list[FileChange] = []
    for idx in range(9):
        name = f"pending_{idx}.txt"
        (repo2 / name).write_bytes(chunk)
        pending_changes.append(
            FileChange(path=name, operation="create", content=chunk.decode("ascii"))
        )
    pending_cs = ChangeSet(changes=pending_changes)
    # 9 * 200_000 = 1.8 MB <= 2 MiB -> verifiable
    assert provenance.git_snapshot_provenance(repo2, pending_cs) is not None
    # Add 2 external dirty files (2 * 200_000 = 400_000) -> combined 2.2 MB > 2 MiB -> None
    (repo2 / "dirty_a.txt").write_bytes(chunk)
    (repo2 / "dirty_b.txt").write_bytes(chunk)
    assert provenance.git_snapshot_provenance(repo2, pending_cs) is None
