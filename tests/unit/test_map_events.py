from __future__ import annotations

import json
import re
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

from pydantic import ValidationError

from asf.contracts.map_events import (
    MapAction,
    MapEvent,
    clean_label,
    endpoint_label,
    host_label,
    path_label,
    shell_label,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "contracts" / "schemas" / "map-event.schema.json"
TS = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


def make_event(**overrides: Any) -> MapEvent:
    fields: dict[str, Any] = {
        "id": "evt-1",
        "ts": TS,
        "run_id": "run-1",
        "span_id": "span-1",
        "type": "model",
        "station": "model",
        "phase": "start",
        "status": "running",
        "label": "fake-model",
    }
    fields.update(overrides)
    return MapEvent.model_validate(fields)


class MapEventSchemaTests(unittest.TestCase):
    def test_contract_dump_uses_camel_case(self) -> None:
        dumped = make_event(agent_id="agent-plan", duration_ms=42).to_contract()
        self.assertEqual(dumped["runId"], "run-1")
        self.assertEqual(dumped["spanId"], "span-1")
        self.assertEqual(dumped["agentId"], "agent-plan")
        self.assertEqual(dumped["durationMs"], 42)

    def test_unknown_station_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            make_event(station="browser")

    def test_overlong_label_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            make_event(label="x" * 121)

    def test_schema_file_matches_the_model(self) -> None:
        on_disk = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, MapEvent.model_json_schema(by_alias=True))

    def test_action_metadata_matches_typescript(self) -> None:
        source = (REPO_ROOT / "apps" / "dashboard" / "src" / "types" / "map.ts").read_text(
            encoding="utf-8"
        )
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        fields = {
            "action": "MapAction",
            "linesAdded": "number",
            "linesRemoved": "number",
            "progress": "number",
            "testsPassed": "number",
            "testsFailed": "number",
            "testsSkipped": "number",
            "testsTotal": "number",
            "commandIndex": "number",
            "commandTotal": "number",
            "timeoutSeconds": "number",
            "metadataUpdate": "boolean",
            "droppedEvents": "number",
            "droppedProtectedEvents": "number",
            "outcomeUnknown": "boolean",
        }
        for field, field_type in fields.items():
            with self.subTest(field=field):
                self.assertIn(field, schema["properties"])
                self.assertNotIn(field, schema["required"])
                self.assertRegex(source, rf"\b{field}\?: {field_type} \| null;")
        match = re.search(r"export type MapAction\s*=\s*(.*?);", source, re.DOTALL)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(set(re.findall(r"'([^']+)'", match.group(1))), set(get_args(MapAction)))

    def test_action_metadata_is_optional_and_validated(self) -> None:
        event = make_event(
            action="test",
            progress=75,
            tests_passed=5,
            tests_failed=1,
            tests_skipped=1,
            tests_total=7,
            command_index=1,
            command_total=2,
            timeout_seconds=30,
        )
        self.assertEqual(event.to_contract()["testsPassed"], 5)
        self.assertIsNone(make_event().action)
        for overrides in (
            {"action": "unknown"},
            {"lines_added": -1},
            {"lines_removed": -1},
            {"progress": -1},
            {"progress": 101},
            {"tests_passed": -1},
            {"command_index": 0},
            {"command_total": 0},
            {"timeout_seconds": 0},
            {"dropped_events": -1},
            {"dropped_protected_events": -1},
            {"tests_passed": 4, "tests_failed": 1, "tests_skipped": 1, "tests_total": 5},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                make_event(**overrides)

    def test_delivery_metadata_is_optional_and_event_is_immutable(self) -> None:
        event = make_event(dropped_events=3, dropped_protected_events=1)
        self.assertEqual(event.to_contract()["droppedEvents"], 3)
        self.assertEqual(event.to_contract()["droppedProtectedEvents"], 1)
        self.assertIsNone(make_event().dropped_events)
        self.assertIsNone(make_event().dropped_protected_events)
        with self.assertRaises(ValidationError):
            event.label = "changed"

    def test_metadata_update_requires_moment(self) -> None:
        self.assertTrue(make_event(phase="moment", metadata_update=True).metadata_update)
        self.assertIsNone(make_event().metadata_update)
        for phase in ("start", "end"):
            with self.subTest(phase=phase), self.assertRaises(ValidationError):
                make_event(phase=phase, metadata_update=True)

    def test_unknown_outcome_requires_end_and_is_optional(self) -> None:
        self.assertIsNone(make_event().outcome_unknown)
        self.assertTrue(
            make_event(phase="end", status="blocked", outcome_unknown=True).outcome_unknown
        )
        for phase in ("start", "moment"):
            with self.subTest(phase=phase), self.assertRaises(ValidationError):
                make_event(phase=phase, outcome_unknown=True)


class LabelTests(unittest.TestCase):
    def test_shell_label_keeps_only_the_command_name(self) -> None:
        self.assertEqual(shell_label("git push origin master"), "git")
        self.assertEqual(shell_label("/usr/bin/python -m pytest -q"), "python")
        self.assertEqual(shell_label("npm install --save left-pad"), "npm")
        self.assertEqual(shell_label(""), "")

    def test_host_label_keeps_only_the_host(self) -> None:
        url = "https://user:secret@gitlab.local:8443/group/proj.git?token=abc"
        self.assertEqual(host_label(url), "gitlab.local")
        self.assertEqual(host_label("https://api.github.com/repos/x"), "api.github.com")

    def test_clean_label_strips_controls_and_zero_width(self) -> None:
        self.assertEqual(clean_label("a\u200bb\tc\nd"), "a b c d")
        self.assertEqual(clean_label("  spaced   out  "), "spaced out")

    def test_clean_label_truncates_with_ellipsis(self) -> None:
        cleaned = clean_label("x" * 200)
        self.assertEqual(len(cleaned), 120)
        self.assertTrue(cleaned.endswith("…"))

    def test_path_label_keeps_only_the_last_two_levels(self) -> None:
        self.assertEqual(path_label("src/asf/api/demo.py"), "api/demo.py")
        self.assertEqual(path_label("demo.py"), "demo.py")
        self.assertEqual(path_label(""), "")

    def test_path_label_hides_windows_roots_and_home(self) -> None:
        label = path_label(r"E:\develops\JAVA\MyAgents\src\asf\api\demo.py")
        self.assertEqual(label, "api/demo.py")
        label = path_label("/home/dong/projects/secret-repo/passwords.txt")
        self.assertEqual(label, "secret-repo/passwords.txt")
        self.assertNotIn("dong", label)
        self.assertNotIn("home", label)


if __name__ == "__main__":
    unittest.main()


class EndpointLabelTests(unittest.TestCase):
    def test_credentials_path_and_query_never_survive(self) -> None:
        label = endpoint_label("http://user:SECRET@127.0.0.1:18610/v1/chat?token=abc")
        self.assertEqual(label, "127.0.0.1:18610")
        self.assertNotIn("SECRET", label)
        self.assertNotIn("token", label)

    def test_two_ports_on_one_host_stay_distinct(self) -> None:
        first = endpoint_label("http://127.0.0.1:18610/v1")
        second = endpoint_label("http://127.0.0.1:18620/v1")
        self.assertNotEqual(first, second)

    def test_no_explicit_port_means_host_only(self) -> None:
        self.assertEqual(endpoint_label("https://api.meta.ai/v1"), "api.meta.ai")
