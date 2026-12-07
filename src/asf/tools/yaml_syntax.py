from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import yaml

__all__ = [
    "MAX_YAML_ALIAS_DEPTH",
    "MAX_YAML_CONSTRUCT_NODES",
    "YamlCheckResult",
    "check_yaml_syntax",
]

_PYTHON_TAG_PREFIX = "tag:yaml.org,2002:python"
MAX_YAML_CONSTRUCT_NODES = 1_000_000
MAX_YAML_ALIAS_DEPTH = 8
_RESOURCE_LIMIT_REASON = "resource_limit"


@dataclass(frozen=True)
class YamlCheckResult:
    """Outcome of parsing a YAML stream."""

    status: Literal["ok", "syntax_error", "skipped"]
    line: int = 1
    column: int | None = None
    message: str = ""
    reason: str = ""


class _YamlResourceLimitError(yaml.YAMLError):
    """Raised when YAML alias or node expansion exceeds safe bounds."""


class _PermissiveSafeLoader(yaml.SafeLoader):
    """SafeLoader accepting non-Python custom tags (!Ref, !include) as plain data."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._node_weights: dict[int, int] = {}
        self._alias_depth = 0
        self._expanded_nodes = 0

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            target = self.anchors.get(event.anchor)
            weight = self._node_weights.get(id(target), 1) if target is not None else 1
            self._expanded_nodes += weight
            if self._expanded_nodes > MAX_YAML_CONSTRUCT_NODES:
                raise _YamlResourceLimitError("YAML expanded node limit exceeded")
            return super().compose_node(parent, index)
        self._expanded_nodes += 1
        if self._expanded_nodes > MAX_YAML_CONSTRUCT_NODES:
            raise _YamlResourceLimitError("YAML node limit exceeded")
        node = super().compose_node(parent, index)
        if node is not None:
            self._node_weights[id(node)] = self._subtree_weight(node)
        return node

    def _subtree_weight(self, node: yaml.Node) -> int:
        if isinstance(node, yaml.SequenceNode):
            total = 1 + sum(self._node_weights.get(id(child), 1) for child in node.value)
        elif isinstance(node, yaml.MappingNode):
            total = 1 + sum(
                self._node_weights.get(id(k), 1) + self._node_weights.get(id(v), 1)
                for k, v in node.value
            )
        else:
            total = 1
        if total > MAX_YAML_CONSTRUCT_NODES:
            raise _YamlResourceLimitError("YAML alias expansion limit exceeded")
        return total

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        if self._alias_depth > MAX_YAML_ALIAS_DEPTH:
            raise _YamlResourceLimitError("YAML alias depth limit exceeded")
        self._alias_depth += 1
        try:
            return super().construct_object(node, deep=deep)
        finally:
            self._alias_depth -= 1


def _construct_custom_tag(
    loader: _PermissiveSafeLoader,
    tag_suffix: str,
    node: yaml.Node,
) -> Any:
    if tag_suffix.startswith(_PYTHON_TAG_PREFIX):
        raise yaml.constructor.ConstructorError(
            "could not determine a constructor for the tag",
            None,
            f"disallowed tag {tag_suffix!r}",
            node.start_mark,
        )
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_PermissiveSafeLoader.add_multi_constructor("", _construct_custom_tag)


def _yaml_error_result(exc: yaml.YAMLError) -> YamlCheckResult:
    mark = getattr(exc, "problem_mark", None)
    line = (mark.line + 1) if mark is not None else 1
    column = (mark.column + 1) if mark is not None else None
    problem = getattr(exc, "problem", None) or str(exc)
    return YamlCheckResult(status="syntax_error", line=line, column=column, message=str(problem))


def check_yaml_syntax(content: str) -> YamlCheckResult:
    """Validate multi-document YAML syntax safely with resource-limit skipping."""
    loader: _PermissiveSafeLoader | None = None
    try:
        loader = _PermissiveSafeLoader(content)
        while loader.check_data():
            loader.get_data()
    except _YamlResourceLimitError as exc:
        return YamlCheckResult(status="skipped", reason=_RESOURCE_LIMIT_REASON, message=str(exc))
    except (RecursionError, MemoryError) as exc:
        return YamlCheckResult(
            status="skipped",
            reason=_RESOURCE_LIMIT_REASON,
            message=type(exc).__name__,
        )
    except yaml.YAMLError as exc:
        return _yaml_error_result(exc)
    except ValueError as exc:
        msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        return YamlCheckResult(status="syntax_error", line=1, column=None, message=msg)
    finally:
        if loader is not None:
            loader.dispose()
    return YamlCheckResult(status="ok")
