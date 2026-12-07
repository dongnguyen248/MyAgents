from __future__ import annotations

import time
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from asf.agents._shared.model_call import call_model
from asf.agents.base import AgentRuntime, BaseAgent, Issue
from asf.contracts.map_events import MapEvent
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelUsage,
)
from asf.models.errors import ModelGatewayError
from asf.models.map_tap import MapTap, ModelMapLabels, set_default_map_tap
from asf.tools.map_label_policy import configured_model_label, normalize_host
from tests.unit.map_delivery_helpers import wait_for_map_delivery

T_START = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


class StepClock:
    def __init__(self) -> None:
        self.current = T_START

    def __call__(self) -> datetime:
        moment = self.current
        self.current = self.current + timedelta(seconds=1)
        return moment


class CounterId:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        return f"id-{self.count}"


class ReplyGateway:
    def __init__(self, finish_reason: str = "stop") -> None:
        self.finish_reason = finish_reason

    def map_model_label(self, agent_id: str | None) -> str:
        return "fake-1"

    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            content="a spec draft",
            model="fake-1",
            usage=ModelUsage(prompt_tokens=120, completion_tokens=30),
            finish_reason=self.finish_reason,
        )


class FailingGateway:
    def complete(self, request: ModelRequest) -> ModelResponse:
        raise ModelGatewayError("LLM_TIMEOUT", "provider is down")


class ModelAgent(BaseAgent):
    @property
    def metadata(self) -> AgentMetadata:
        return AgentMetadata(
            id="agent-spec",
            name="Spec Agent",
            type="spec",
            version="1.0.0",
            status="IDLE",
            capabilities=["spec"],
            configuration={},
        )

    def _check(self, request: AgentRequest) -> list[Issue]:
        return []

    def _run(self, request: AgentRequest) -> tuple[Any, list[Artifact]]:
        outgoing = ModelRequest(
            messages=[ModelMessage(role="user", content="write it")],
            model="fake-1",
        )
        response = call_model(self._runtime.models, outgoing)
        artifact = Artifact(
            id="spec-1",
            type="SPEC",
            name="Spec",
            version="1",
            content=response.content,
            created_by="agent-spec",
            created_at=T_START,
        )
        return response.content, [artifact]


class RecordingTap:
    def __init__(self) -> None:
        self._events: list[MapEvent] = []

    def emit(self, event: MapEvent) -> None:
        self._events.append(event)

    @property
    def events(self) -> list[MapEvent]:
        wait_for_map_delivery()
        return self._events


class RaisingTap:
    def emit(self, event: MapEvent) -> None:
        raise RuntimeError("the map is broken")


class SlowTap:
    def __init__(self) -> None:
        self.events: list[MapEvent] = []

    def emit(self, event: MapEvent) -> None:
        time.sleep(0.05)
        self.events.append(event)


def make_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        task_id="task-1",
        project_id="proj-1",
        workflow_id="software-development",
        agent_id="agent-spec",
        input={"requirement": "a login page"},
        metadata={"attempt": 1, "runId": "run-1"},
    )


def run_agent(tap: MapTap | None, gateway: Any = None) -> AgentResult:
    set_default_map_tap(tap, ModelMapLabels(configured_model_label, normalize_host))
    try:
        runtime = AgentRuntime(
            models=gateway or ReplyGateway(),
            clock=StepClock(),
            new_id=CounterId(),
        )
        return ModelAgent(runtime).execute(make_request())
    finally:
        set_default_map_tap(None)


def comparable(result: AgentResult) -> dict[str, Any]:
    return result.model_dump(mode="json")


class MapTapResultSafetyTests(unittest.TestCase):
    def test_no_tap_baseline(self) -> None:
        result = run_agent(None)
        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(result.metrics.prompt_tokens, 120)
        self.assertEqual(result.metrics.model_calls, 1)

    def test_raising_tap_leaves_the_result_unchanged(self) -> None:
        baseline = comparable(run_agent(None))
        with_tap = comparable(run_agent(RaisingTap()))
        self.assertEqual(with_tap, baseline)

    def test_slow_tap_leaves_the_result_unchanged(self) -> None:
        baseline = comparable(run_agent(None))
        with_tap = comparable(run_agent(SlowTap()))
        self.assertEqual(with_tap, baseline)

    def test_raising_tap_leaves_a_failure_result_unchanged(self) -> None:
        baseline = comparable(run_agent(None, FailingGateway()))
        with_tap = comparable(run_agent(RaisingTap(), FailingGateway()))
        self.assertEqual(with_tap, baseline)
        self.assertEqual(with_tap["status"], "FAILED")


class MapTapPulseTests(unittest.TestCase):
    def test_agent_and_model_pulses_wrap_the_execution(self) -> None:
        tap = RecordingTap()
        result = run_agent(tap)
        self.assertEqual(result.status, "SUCCESS")
        kinds = [(e.type, e.phase) for e in tap.events]
        self.assertEqual(
            kinds,
            [("agent", "start"), ("model", "start"), ("model", "end"), ("agent", "end")],
        )

    def test_model_end_pulse_carries_usage_and_parentage(self) -> None:
        tap = RecordingTap()
        run_agent(tap)
        model_end = tap.events[2]
        self.assertEqual(model_end.status, "ok")
        self.assertEqual(model_end.agent_id, "agent-spec")
        self.assertEqual(model_end.run_id, "run-1")
        self.assertEqual(model_end.parent_id, "req-1")
        self.assertEqual(model_end.prompt_tokens, 120)
        self.assertEqual(model_end.completion_tokens, 30)
        self.assertEqual(model_end.model, "fake-1")
        agent_end = tap.events[3]
        self.assertEqual(agent_end.status, "ok")
        self.assertEqual(agent_end.span_id, "req-1")

    def test_gateway_error_marks_both_pulses_as_errors(self) -> None:
        tap = RecordingTap()
        result = run_agent(tap, FailingGateway())
        self.assertEqual(result.status, "FAILED")
        model_end = tap.events[2]
        self.assertEqual(model_end.status, "error")
        self.assertEqual(model_end.error_code, "LLM_TIMEOUT")
        self.assertEqual(tap.events[3].status, "error")
        self.assertEqual(tap.events[3].error_code, "LLM_TIMEOUT")

    def test_provider_block_marks_the_model_pulse_blocked(self) -> None:
        tap = RecordingTap()
        result = run_agent(tap, ReplyGateway(finish_reason="SAFETY"))
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(tap.events[2].status, "blocked")

    def test_request_without_a_run_id_emits_nothing(self) -> None:
        tap = RecordingTap()
        set_default_map_tap(tap)
        try:
            runtime = AgentRuntime(models=ReplyGateway(), clock=StepClock(), new_id=CounterId())
            request = make_request()
            request = request.model_copy(update={"metadata": {"attempt": 1}})
            result = ModelAgent(runtime).execute(request)
        finally:
            set_default_map_tap(None)
        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(tap.events, [])


if __name__ == "__main__":
    unittest.main()


class SlowGateway:
    def __init__(self) -> None:
        self.calls = 0

    def map_model_label(self, agent_id: str | None) -> str:
        return "fake-1"

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        time.sleep(0.03)
        return ModelResponse(
            content="ok",
            model="fake-1",
            usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
            finish_reason="stop",
        )


class MapTapOrderingTests(unittest.TestCase):
    def test_second_call_starts_no_earlier_than_the_first_ends(self) -> None:
        from asf.models.map_tap import MapTapGateway, map_call_context

        tap = RecordingTap()
        gateway = MapTapGateway(SlowGateway(), tap)
        request = ModelRequest(
            messages=[ModelMessage(role="user", content="write it")],
            model="fake-1",
            metadata={"agentId": "agent-spec"},
        )
        with map_call_context(make_request(), T_START):
            gateway.complete(request)
            gateway.complete(request)
        model_events = [e for e in tap.events if e.type == "model"]
        kinds = [(e.phase, e.ts) for e in model_events]
        self.assertEqual([phase for phase, _ in kinds], ["start", "end", "start", "end"])
        self.assertGreaterEqual(kinds[2][1], kinds[1][1])


class HostGateway(SlowGateway):
    def endpoint_label(self, agent_id: str | None) -> str | None:
        return "127.0.0.1:18610"


class RaisingHostGateway(SlowGateway):
    def endpoint_label(self, agent_id: str | None) -> str | None:
        raise RuntimeError("resolver broke")


class FlakyGateway:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        time.sleep(0.03)
        if self.calls == 1:
            raise ModelGatewayError("LLM_TIMEOUT", "provider is down")
        return ModelResponse(
            content="ok",
            model="fake-1",
            usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
            finish_reason="stop",
        )


def _tap_gateway(inner: Any, tap: RecordingTap) -> Any:
    from asf.models.map_tap import MapTapGateway

    labels = ModelMapLabels(configured_model_label, normalize_host)
    return MapTapGateway(inner, tap, labels=labels)


def _model_request(**overrides: Any) -> ModelRequest:
    fields: dict[str, Any] = {
        "messages": [ModelMessage(role="user", content="write it")],
        "model": "fake-1",
        "metadata": {"agentId": "agent-spec"},
    }
    fields.update(overrides)
    return ModelRequest(**fields)


class MapTapDebugFieldTests(unittest.TestCase):
    def test_agent_uses_injected_default_label_policy(self) -> None:
        class LabeledGateway(ReplyGateway):
            def endpoint_label(self, agent_id: str | None) -> str:
                return "127.0.0.1:18610"

            def map_model_label(self, agent_id: str | None) -> str:
                return "safe-model"

        tap = RecordingTap()
        set_default_map_tap(tap, ModelMapLabels(configured_model_label, normalize_host))
        try:
            runtime = AgentRuntime(models=LabeledGateway(), clock=StepClock(), new_id=CounterId())
            ModelAgent(runtime).execute(make_request())
        finally:
            set_default_map_tap(None)
        starts = [event for event in tap.events if event.type == "model" and event.phase == "start"]
        self.assertEqual(starts[0].model, "safe-model")
        self.assertIn("127.0.0.1", starts[0].label)

    def test_gateway_without_label_policy_fails_closed(self) -> None:
        from asf.models.map_tap import MapTapGateway, map_call_context

        tap = RecordingTap()
        gateway = MapTapGateway(HostGateway(), tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(_model_request())
        self.assertEqual([event.label for event in tap.events], ["model", "model"])
        self.assertTrue(all(event.model is None for event in tap.events))

    def test_suspicious_configured_model_does_not_enter_events(self) -> None:
        from asf.models.map_tap import map_call_context

        class SuspiciousGateway(ReplyGateway):
            def map_model_label(self, agent_id: str | None) -> str:
                return "secret-value-12345"

        tap = RecordingTap()
        gateway = _tap_gateway(SuspiciousGateway(), tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(_model_request())
        self.assertNotIn("secret-value-12345", str([event.to_contract() for event in tap.events]))
        self.assertTrue(all(event.model is None for event in tap.events))

    def test_untrusted_exception_code_does_not_enter_events(self) -> None:
        from asf.models.map_tap import map_call_context

        class BadError(Exception):
            code = "PRIVATE-NOTE-SYNTHETIC"

        class BadGateway:
            def complete(self, request: ModelRequest) -> ModelResponse:
                raise BadError()

        tap = RecordingTap()
        gateway = _tap_gateway(BadGateway(), tap)
        with map_call_context(make_request(), T_START), self.assertRaises(BadError):
            gateway.complete(_model_request())
        self.assertEqual(tap.events[-1].error_code, "MODEL_ERROR")
        self.assertNotIn("PRIVATE-NOTE-SYNTHETIC", str(tap.events[-1].to_contract()))

    def test_event_construction_failure_does_not_change_model_result(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(ReplyGateway(), tap)
        with (
            patch("asf.models.map_tap.MapEvent", side_effect=ValueError("broken map")),
            map_call_context(make_request(), T_START),
        ):
            result = gateway.complete(
                ModelRequest(messages=[ModelMessage(role="user", content="hello")], model="fake-1")
            )
        self.assertEqual(result.content, "a spec draft")

    def test_untrusted_response_model_does_not_enter_events(self) -> None:
        from asf.models.map_tap import map_call_context

        class UntrustedGateway(ReplyGateway):
            def complete(self, request: ModelRequest) -> ModelResponse:
                response = super().complete(request)
                return response.model_copy(update={"model": "PRIVATE-NOTE-SYNTHETIC"})

        tap = RecordingTap()
        gateway = _tap_gateway(UntrustedGateway(), tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(
                ModelRequest(messages=[ModelMessage(role="user", content="hello")], model="fake-1")
            )
        for event in tap.events:
            self.assertNotIn("PRIVATE-NOTE-SYNTHETIC", str(event.to_contract()))

    def test_attempt_and_prompt_chars_on_both_calls(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(SlowGateway(), tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(_model_request())
            gateway.complete(_model_request())
        starts = [e for e in tap.events if e.phase == "start"]
        ends = [e for e in tap.events if e.phase == "end"]
        self.assertEqual([e.attempt for e in starts], [1, 2])
        self.assertEqual([e.attempt for e in ends], [1, 2])
        self.assertEqual([e.prompt_chars for e in starts], [8, 8])
        self.assertEqual([e.prompt_chars for e in ends], [8, 8])

    def test_prompt_chars_counts_only_text_parts_of_list_content(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(SlowGateway(), tap)
        request = ModelRequest.model_construct(
            messages=[
                ModelMessage.model_construct(
                    role="user",
                    content=["ab", {"text": "cde"}, {"image": "x"}, 42, None],
                )
            ],
            model="fake-1",
            metadata={"agentId": "agent-spec"},
        )
        with map_call_context(make_request(), T_START):
            gateway.complete(request)
        starts = [e for e in tap.events if e.phase == "start"]
        self.assertEqual(starts[0].prompt_chars, 5)

    def test_host_label_suffixes_start_and_end(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(HostGateway(), tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(_model_request())
        labels = [e.label for e in tap.events if e.type == "model"]
        self.assertEqual(labels, ["fake-1 @127.0.0.1", "fake-1 @127.0.0.1"])

    def test_broken_host_resolver_falls_back_to_plain_label(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(RaisingHostGateway(), tap)
        with map_call_context(make_request(), T_START):
            response = gateway.complete(_model_request())
        self.assertEqual(response.content, "ok")
        labels = [e.label for e in tap.events if e.type == "model"]
        self.assertEqual(labels, ["fake-1", "fake-1"])

    def test_second_call_starts_after_a_failed_first_call_ends(self) -> None:
        from asf.models.map_tap import map_call_context

        tap = RecordingTap()
        gateway = _tap_gateway(FlakyGateway(), tap)
        with map_call_context(make_request(), T_START):
            with self.assertRaises(ModelGatewayError):
                gateway.complete(_model_request())
            gateway.complete(_model_request())
        kinds = [(e.phase, e.ts) for e in tap.events if e.type == "model"]
        self.assertEqual([phase for phase, _ in kinds], ["start", "end", "start", "end"])
        self.assertGreaterEqual(kinds[2][1], kinds[1][1])


class MapTapAmbientClockTests(unittest.TestCase):
    def test_ambient_wall_clock_raises_the_start_floor(self) -> None:
        from asf.models.map_tap import MapTapGateway, map_call_context, set_default_map_clock

        later = T_START + timedelta(hours=1)
        set_default_map_clock(lambda: later)
        try:
            tap = RecordingTap()
            gateway = MapTapGateway(SlowGateway(), tap)
            with map_call_context(make_request(), T_START):
                gateway.complete(_model_request())
        finally:
            set_default_map_clock(None)
        starts = [e for e in tap.events if e.phase == "start"]
        self.assertEqual(starts[0].ts, later)


class MapTapClockBranchTests(unittest.TestCase):
    def _run_two_calls(self, make_gateway: Any) -> list[MapEvent]:
        from asf.models.map_tap import map_call_context, set_default_map_clock

        set_default_map_clock(None)
        tap = RecordingTap()
        gateway = make_gateway(tap)
        with map_call_context(make_request(), T_START):
            gateway.complete(_model_request())
            gateway.complete(_model_request())
        return [e for e in tap.events if e.type == "model"]

    def test_clock_earlier_than_the_previous_end_falls_back_to_the_floor(self) -> None:
        from asf.models.map_tap import MapTapGateway

        early = T_START - timedelta(hours=1)
        events = self._run_two_calls(
            lambda tap: MapTapGateway(SlowGateway(), tap, clock=lambda: early)
        )
        starts = [e.ts for e in events if e.phase == "start"]
        ends = [e.ts for e in events if e.phase == "end"]
        self.assertEqual(starts[0], T_START)
        self.assertEqual(starts[1], ends[0])

    def test_clock_later_than_the_floor_wins(self) -> None:
        from asf.models.map_tap import MapTapGateway

        moments = iter([T_START + timedelta(hours=1), T_START + timedelta(hours=2)])
        events = self._run_two_calls(
            lambda tap: MapTapGateway(SlowGateway(), tap, clock=lambda: next(moments))
        )
        starts = [e.ts for e in events if e.phase == "start"]
        self.assertEqual(starts[0], T_START + timedelta(hours=1))
        self.assertEqual(starts[1], T_START + timedelta(hours=2))

    def test_no_clock_uses_the_elapsed_floor(self) -> None:
        from asf.models.map_tap import MapTapGateway

        events = self._run_two_calls(lambda tap: MapTapGateway(SlowGateway(), tap))
        starts = [e.ts for e in events if e.phase == "start"]
        ends = [e.ts for e in events if e.phase == "end"]
        self.assertEqual(starts[0], T_START)
        self.assertEqual(starts[1], ends[0])


class SyntaxGateMapEventTests(unittest.TestCase):
    def test_syntax_gate_emits_map_event_gate_pulse(self) -> None:
        from asf.agents.implement.agent import ImplementAgent, ImplementSettings
        from asf.agents.implement.prompts import ImplementPrompts
        from asf.models.fake import ScriptedModelGateway
        from asf.models.map_tap import map_call_context
        from asf.tools.fake import InMemoryRepository
        from tests.unit.implement_helpers import (
            make_implement_request,
            make_valid_changeset_reply,
        )

        bad = make_valid_changeset_reply(
            changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
        )
        good = make_valid_changeset_reply(
            changes=[
                {"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}
            ]
        )
        tap = RecordingTap()
        set_default_map_tap(tap)
        try:
            gateway = ScriptedModelGateway([bad, good])
            agent = ImplementAgent(
                AgentRuntime(gateway, StepClock(), CounterId()),
                InMemoryRepository(),
                ImplementSettings(
                    prompts=ImplementPrompts("Return code"),
                    edit_format="json",
                    repair_attempts=0,
                ),
            )
            req = make_implement_request(
                metadata={"runId": "run-sg-1"},
                project_context={
                    "id": "p1",
                    "name": "P1",
                    "configuration": {"syntaxGate": {"mode": "enforce"}},
                },
                expected_files=["src/a.py"],
            )
            with map_call_context(req, T_START):
                res = agent.execute(req)
        finally:
            set_default_map_tap(None)
        self.assertEqual(res.status, "SUCCESS")
        gate_events = [e for e in tap.events if e.type == "gate" and e.station == "gates"]
        self.assertGreaterEqual(len(gate_events), 1)
        self.assertNotIn("def f()", gate_events[0].label)


class StaticGateEmitTests(unittest.TestCase):
    def test_emit_static_gate_emits_counts_only_gate_pulse(self) -> None:
        from asf.agents._shared import map_emit

        emit_fn = getattr(map_emit, "emit_static_gate", None)
        self.assertIsNotNone(emit_fn, "emit_static_gate is not implemented")
        tap = RecordingTap()
        set_default_map_tap(tap)
        try:
            emit_fn(
                mode="enforce",
                checked=1,
                passed=1,
                blocked_review=0,
                infra_failures=0,
                skipped=0,
            )
        finally:
            set_default_map_tap(None)
        gate_events = [e for e in tap.events if e.type == "gate" and e.station == "gates"]
        self.assertEqual(len(gate_events), 1)
        self.assertEqual(gate_events[0].phase, "moment")
        self.assertIn("checked=1", gate_events[0].label)
