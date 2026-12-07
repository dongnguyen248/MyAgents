"""Multi-workflow catalog resolving (WorkflowDefinition, StageGraph) per run."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asf.common.constants.workflow import (
    DEFAULT_WORKFLOW_PROFILE,
    DELIVERY_MODE_DIRECT_PUSH,
    DELIVERY_MODE_MERGE_TARGET,
    DELIVERY_MODE_PULL_REQUEST,
    WORKFLOW_ID_BY_PROFILE,
    WORKFLOW_PROFILES,
)
from asf.orchestrator.ci_escalation import ci_escalation_graph
from asf.orchestrator.code_loop import CodeLoopPolicy, loop_graph
from asf.state_machine.graph import StageGraph, build_graph
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_HOSTING_ACTIONS = frozenset({"run-pipeline", "await-merge"})


@dataclass(frozen=True)
class CompiledWorkflow:
    """A validated WorkflowDefinition paired with its compiled StageGraph."""

    definition: WorkflowDefinition
    graph: StageGraph
    contract_key: str


def _contract_key(contract: Mapping[str, Any]) -> str:
    return json.dumps(contract, sort_keys=True, separators=(",", ":"))


def _compile_workflow(
    definition: WorkflowDefinition,
    code_loop: CodeLoopPolicy | None,
) -> CompiledWorkflow:
    copied = definition.model_copy(deep=True)
    graph = build_graph(copied)
    if code_loop is not None:
        graph = loop_graph(graph, copied, code_loop)
    graph = ci_escalation_graph(graph, copied)
    return CompiledWorkflow(
        definition=copied,
        graph=graph,
        contract_key=_contract_key(copied.to_contract()),
    )


def _strip_hosting_steps(definition: WorkflowDefinition) -> WorkflowDefinition:
    kept = [step for step in definition.steps if step.action not in _HOSTING_ACTIONS]
    if len(kept) == len(definition.steps) or not kept:
        return definition
    return definition.model_copy(update={"steps": kept})


def _attach_hosting_steps(
    definition: WorkflowDefinition,
    hosting_steps: tuple[WorkflowStepDef, ...],
) -> WorkflowDefinition:
    if not hosting_steps or any(step.action in _HOSTING_ACTIONS for step in definition.steps):
        return definition
    produced = {art for step in definition.steps for art in step.produces}
    adapted = [
        step.model_copy(
            update={"consumes": [art for art in step.consumes if art in produced]},
        )
        for step in hosting_steps
    ]
    return definition.model_copy(update={"steps": [*definition.steps, *adapted]})


class WorkflowCatalog:
    """Registry of base workflows and delivery-mode variants for Orchestrator."""

    def __init__(
        self,
        default_definition: WorkflowDefinition,
        *,
        extra_definitions: Sequence[WorkflowDefinition] = (),
        code_loop: CodeLoopPolicy | None = None,
    ) -> None:
        self._code_loop = code_loop.model_copy(deep=True) if code_loop else None
        self._default = _compile_workflow(default_definition, self._code_loop)
        self._base_by_id: dict[str, WorkflowDefinition] = {
            default_definition.id: default_definition.model_copy(deep=True),
        }
        for extra in extra_definitions:
            self._base_by_id[extra.id] = extra.model_copy(deep=True)
        self._hosting_steps = tuple(
            step.model_copy(deep=True)
            for step in default_definition.steps
            if step.action in _HOSTING_ACTIONS
        )
        self._by_contract: dict[str, CompiledWorkflow] = {}
        self._by_profile_delivery: dict[tuple[str, str | None], CompiledWorkflow] = {}
        self._register_compiled(self._default)
        self._precompile_variants()

    @property
    def default(self) -> CompiledWorkflow:
        return self._default

    def register_extra(self, extra_definitions: Sequence[WorkflowDefinition]) -> None:
        """Register additional workflow definitions and precompile delivery variants."""
        for extra in extra_definitions:
            self._base_by_id[extra.id] = extra.model_copy(deep=True)
        self._precompile_variants()

    def _register_compiled(self, compiled: CompiledWorkflow) -> None:
        self._by_contract[compiled.contract_key] = compiled

    def _precompile_variants(self) -> None:
        for base in self._base_by_id.values():
            for variant in (
                base,
                _strip_hosting_steps(base),
                _attach_hosting_steps(base, self._hosting_steps),
            ):
                compiled = _compile_workflow(variant, self._code_loop)
                self._register_compiled(compiled)

    def resolve(
        self,
        workflow_profile: str | None = None,
        delivery_mode: str | None = None,
    ) -> CompiledWorkflow:
        """Resolve the compiled workflow for a (workflowProfile, deliveryMode) pair."""
        profile = workflow_profile or DEFAULT_WORKFLOW_PROFILE
        if profile not in WORKFLOW_PROFILES:
            allowed = ", ".join(WORKFLOW_PROFILES)
            raise ValueError(f"workflowProfile must be one of: {allowed}")
        cache_key = (profile, delivery_mode)
        if cache_key in self._by_profile_delivery:
            return self._by_profile_delivery[cache_key]
        base = self._base_for_profile(profile)
        variant = self._apply_delivery(base, delivery_mode)
        compiled = _compile_workflow(variant, self._code_loop)
        self._register_compiled(compiled)
        self._by_profile_delivery[cache_key] = compiled
        return compiled

    def _base_for_profile(self, profile: str) -> WorkflowDefinition:
        wf_id = WORKFLOW_ID_BY_PROFILE[profile]
        if wf_id in self._base_by_id:
            return self._base_by_id[wf_id]
        if profile == DEFAULT_WORKFLOW_PROFILE:
            return self._default.definition
        raise ValueError(f"Workflow definition '{wf_id}' for profile '{profile}' is not loaded")

    def _apply_delivery(
        self,
        base: WorkflowDefinition,
        delivery_mode: str | None,
    ) -> WorkflowDefinition:
        if delivery_mode == DELIVERY_MODE_PULL_REQUEST:
            return _attach_hosting_steps(base, self._hosting_steps)
        if delivery_mode in (DELIVERY_MODE_MERGE_TARGET, DELIVERY_MODE_DIRECT_PUSH):
            return _strip_hosting_steps(base)
        return base

    def match_contract(self, contract: Mapping[str, Any]) -> CompiledWorkflow | None:
        """Return the matching compiled workflow for a persisted run.definition contract."""
        return self._by_contract.get(_contract_key(contract))

    def for_run_definition(self, contract: Mapping[str, Any] | None) -> CompiledWorkflow:
        """Resolve a run's compiled workflow, falling back to default for legacy runs."""
        if not contract:
            return self._default
        matched = self.match_contract(contract)
        return matched if matched is not None else self._default


def register_workflows(engine: Any, extra_definitions: Sequence[WorkflowDefinition]) -> None:
    """Register additional workflow definitions on an Orchestrator instance."""
    engine._catalog.register_extra(extra_definitions)
