from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / "src" / "asf"
_CENTRAL_MODULE = Path("src/asf/orchestrator/state_transitions.py")


def _iter_target_attrs(target: ast.AST) -> list[ast.Attribute]:
    if isinstance(target, ast.Attribute):
        return [target]
    if isinstance(target, (ast.Tuple, ast.List)):
        found: list[ast.Attribute] = []
        for elt in target.elts:
            found.extend(_iter_target_attrs(elt))
        return found
    return []


def _is_setattr_state_call(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Name) and node.func.id == "setattr"):
        return False
    if len(node.args) >= 2:
        arg = node.args[1]
        return isinstance(arg, ast.Constant) and arg.value == "state"
    for kw in node.keywords:
        if kw.arg == "name" and isinstance(kw.value, ast.Constant) and kw.value.value == "state":
            return True
    return False


_NON_WORKFLOW_STATE_OBJECTS = frozenset({"journal"})  # RunJournal.state in tools/local.py


def _is_workflow_state_attr(attr: ast.Attribute) -> bool:
    if attr.attr != "state":
        return False
    return not (isinstance(attr.value, ast.Name) and attr.value.id in _NON_WORKFLOW_STATE_OBJECTS)


def _find_state_writes(source: str) -> list[int]:
    tree = ast.parse(source)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if any(_is_workflow_state_attr(attr) for attr in _iter_target_attrs(target)):
                    lines.append(node.lineno)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            if any(_is_workflow_state_attr(attr) for attr in _iter_target_attrs(node.target)):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call) and _is_setattr_state_call(node):
            lines.append(node.lineno)
    return sorted(set(lines))


def test_ast_detector_catches_direct_and_setattr_state_writes() -> None:
    sample = (
        "def f(run, other):\n"
        "    run.state = other\n"
        "    setattr(run, 'state', other)\n"
        "    if run.state == 'NEW':\n"
        "        pass\n"
    )
    assert _find_state_writes(sample) == [2, 3]


def test_no_unapproved_state_writes_in_src_asf() -> None:
    violations: list[str] = []
    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(_REPO_ROOT)
        if rel == _CENTRAL_MODULE:
            continue
        hit_lines = _find_state_writes(py_file.read_text(encoding="utf-8"))
        for line in hit_lines:
            violations.append(f"{rel.as_posix()}:{line}")
    assert violations == [], f"Unauthorized .state writes found: {violations}"
