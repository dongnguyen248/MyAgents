from __future__ import annotations

import ast
import unittest
from pathlib import Path

from tests.unit.purity import assert_pure_package

REPO_ROOT = Path(__file__).resolve().parents[2]


class AgentRulesTests(unittest.TestCase):
    def test_purity_guards(self):
        # 1. Purity guard over all of src/asf/agents
        agents_dir = REPO_ROOT / "src" / "asf" / "agents"
        assert_pure_package(self, agents_dir)

        # 2. Purity guard over all of src/asf/contracts
        contracts_dir = REPO_ROOT / "src" / "asf" / "contracts"
        assert_pure_package(self, contracts_dir)

        # 3. Purity guard over src/asf/models (ports, errors, fake)
        models_dir = REPO_ROOT / "src" / "asf" / "models"
        assert_pure_package(self, models_dir, include=["ports.py", "errors.py", "fake.py"])

        # 4. Purity guard over src/asf/approval
        approval_dir = REPO_ROOT / "src" / "asf" / "approval"
        assert_pure_package(self, approval_dir)

        # 5. Purity guard over src/asf/state_machine
        sm_dir = REPO_ROOT / "src" / "asf" / "state_machine"
        assert_pure_package(self, sm_dir)

    def test_agent_logic_modules_import_boundaries(self):
        """Logic modules (base.py, spec/agent.py, spec/prompts.py) may import only
        asf.contracts, asf.models.ports, asf.models.errors, asf.agents.* and stdlib/pydantic.
        They must not import pathlib, importlib, os, shutil, tempfile.
        The shared rules helper (asf.agents._shared.rules) is allowlisted:
        it is pure (json/typing only) and carries the standing project
        rules into agent system prompts. The routing helper
        (asf.agents._shared.routing) is allowlisted on the same terms:
        pure (typing only), it carries the run's model tier into agent
        model-request metadata. The skills helper
        (asf.agents._shared.skills) is allowlisted on the same terms:
        pure (json/typing only), it carries the project's enabled
        skill bodies into agent system prompts. The model-errors
        helper (asf.agents._shared.model_errors) is allowlisted on
        the same terms: it builds the one standard invalid-response
        error every agent reports for an unusable model reply. The
        response-diagnostics helper
        (asf.agents._shared.response_diagnostics) is allowlisted on
        the same terms: pure (json/re/typing/pydantic only, plus the
        allowlisted security redactor), it builds the bounded
        evidence details attached to that error. The
        model-call helper (asf.agents._shared.model_call) is
        allowlisted on the same terms: it is the one place that
        interprets a model response's finish_reason (truncation,
        provider blocks) for every agent. The counting gateway
        (asf.models.counting) is allowlisted: BaseAgent wraps every
        agent's gateway in it so usage accounting and step-deadline
        injection are platform concerns, not agent bookkeeping. The
        security helper (asf.agents._shared.security) is allowlisted
        on the same terms: pure (re/dataclasses only), it redacts
        secret-shaped spans from the error messages BaseAgent puts
        on AGENT_FAILED events. The prompt-context helper
        (asf.agents._shared.prompt_context) is allowlisted on the
        same terms: pure (json/typing only), it builds the project
        context and revision sections the text agents' prompts
        share. The request-checks helper
        (asf.agents._shared.request_checks) is allowlisted on the
        same terms: pure (re/typing only), it holds the request
        validators the agents' _check methods compose. The reply-text
        helper (asf.agents._shared.reply_text) is allowlisted on the
        same terms: pure string handling for model replies (fence
        unwrapping, heading extraction). The harness helper
        (asf.agents._shared.harness) is allowlisted on the same
        terms: pure (hashlib/json/dataclasses only), it holds the
        harness components every agent assembles its system prompt
        from and the fingerprint stamped on artifacts. The log-context
        helper (asf.agents._shared.log_context) is allowlisted on the
        same terms: pure (contextvars only), it carries the run, task,
        agent and request ids of the execution in progress into the
        backend's log lines. The live-map helper
        (asf.agents._shared.map_emit) is allowlisted on the same
        terms: it is the one place agents report display-only map
        pulses (execution boundaries, one pulse pair per model call);
        reporting is fire-and-forget, swallows every tap error and
        never reads anything back, so it cannot affect execution. The
        map tap gateway (asf.models.map_tap) is allowlisted on the
        same terms as the counting gateway: BaseAgent wraps every
        agent's gateway in it when a tap is installed, so model
        pulses are a platform concern, not agent bookkeeping.
        """
        agents_dir = REPO_ROOT / "src" / "asf" / "agents"
        logic_modules = [
            agents_dir / "base.py",
            agents_dir / "spec" / "agent.py",
            agents_dir / "spec" / "prompts.py",
        ]

        forbidden_stdlib = {"pathlib", "importlib", "os", "shutil", "tempfile"}
        allowed_asf_modules = {
            "asf.contracts",
            "asf.contracts.models",
            "asf.models.ports",
            "asf.models.errors",
            "asf.agents",
            "asf.agents.base",
            "asf.agents._shared.rules",
            "asf.agents._shared.routing",
            "asf.agents._shared.skills",
            "asf.agents._shared.model_errors",
            "asf.agents._shared.response_diagnostics",
            "asf.agents._shared.security",
            "asf.agents._shared.model_call",
            "asf.agents._shared.request_checks",
            "asf.agents._shared.reply_text",
            "asf.agents._shared.prompt_context",
            "asf.agents._shared.design_prompts",
            "asf.agents._shared.harness",
            "asf.agents._shared.log_context",
            "asf.agents._shared.map_emit",
            "asf.models.counting",
            "asf.models.map_tap",
            "asf.agents.spec",
            "asf.agents.spec.agent",
            "asf.agents.spec.prompts",
            "asf.common.constants",
            "asf.common.constants.limits",
            "asf.common.constants.llm",
        }

        for py_file in logic_modules:
            self.assertTrue(py_file.exists(), f"File {py_file} does not exist")
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in forbidden_stdlib:
                            self.assertFalse(
                                alias.name == bad or alias.name.startswith(f"{bad}."),
                                f"Forbidden stdlib import '{alias.name}' in {py_file.name}",
                            )
                        if alias.name.startswith("asf."):
                            self.assertIn(
                                alias.name,
                                allowed_asf_modules,
                                f"Disallowed asf import '{alias.name}' in {py_file.name}",
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    for bad in forbidden_stdlib:
                        self.assertFalse(
                            mod == bad or mod.startswith(f"{bad}."),
                            f"Forbidden stdlib import from '{mod}' in {py_file.name}",
                        )
                    if node.level == 0 and mod.startswith("asf."):
                        self.assertIn(
                            mod,
                            allowed_asf_modules,
                            f"Disallowed asf import from '{mod}' in {py_file.name}",
                        )

    def test_nothing_under_agents_imports_forbidden_packages(self):
        """Nothing under asf.agents may import asf.approval, asf.state_machine,
        asf.workflow, asf.storage, asf.integrations, asf.models.providers,
        asf.models.fake, asf.orchestrator.
        """
        agents_dir = REPO_ROOT / "src" / "asf" / "agents"
        forbidden = [
            "asf.approval",
            "asf.state_machine",
            "asf.workflow",
            "asf.storage",
            "asf.integrations",
            "asf.models.providers",
            "asf.models.fake",
            "asf.orchestrator",
        ]

        assert_pure_package(self, agents_dir, forbidden_modules=forbidden)

    def test_contracts_import_boundaries(self):
        """asf.contracts must not import asf.agents, asf.models, asf.workflow,
        asf.state_machine, asf.storage, asf.integrations, asf.orchestrator.
        """
        contracts_dir = REPO_ROOT / "src" / "asf" / "contracts"
        forbidden = [
            "asf.agents",
            "asf.models",
            "asf.workflow",
            "asf.state_machine",
            "asf.storage",
            "asf.integrations",
            "asf.orchestrator",
        ]
        assert_pure_package(self, contracts_dir, forbidden_modules=forbidden)

    def test_models_import_boundaries(self):
        """asf.models must import only asf.contracts (and itself)."""
        models_dir = REPO_ROOT / "src" / "asf" / "models"
        forbidden = [
            "asf.agents",
            "asf.approval",
            "asf.configuration",
            "asf.workflow",
            "asf.state_machine",
            "asf.storage",
            "asf.integrations",
            "asf.orchestrator",
        ]
        assert_pure_package(self, models_dir, forbidden_modules=forbidden)
