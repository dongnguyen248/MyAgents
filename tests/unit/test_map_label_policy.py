from __future__ import annotations

from asf.tools.map_label_policy import load_label_policy


def test_defaults_and_invalid_extras_are_fail_closed() -> None:
    policy = load_label_policy(
        {
            "ASF_MAP_EXTRA_COMMANDS": "custom,*,password=value,secret-value-12345",
            "ASF_MAP_EXTRA_EXTENSIONS": ".custom,.*",
            "ASF_MAP_EXTRA_FILES": "safe/new.custom,../unsafe.custom",
            "ASF_MAP_EXTRA_HOSTS": "extra.example,*.example",
        }
    )
    assert policy.command("pytest") == "pytest"
    assert policy.command("custom") == "custom"
    assert policy.command("unknown") == "command"
    assert policy.command("secret-value-12345") == "command"
    assert policy.file("src/main.py", frozenset({"src/main.py"})) == "src/main.py"
    assert policy.file("src/private-name.py", frozenset()) == "file (.py)"
    assert policy.file("safe/new.custom", frozenset()) == "safe/new.custom"
    assert policy.file("safe/new.custom", None) == "file (.custom)"
    assert policy.host("https://extra.example/path", frozenset()) == "extra.example"
    assert policy.host("https://untrusted.example/path", frozenset()) == "host"


def test_host_loopback_and_ipv6_fail_closed() -> None:
    policy = load_label_policy({})
    assert policy.host("::1", frozenset()) == "::1"
    assert policy.host("[::1]:8080", frozenset()) == "::1"
    assert policy.host("::2", frozenset()) == "host"
    assert policy.host("fe80::1", frozenset()) == "host"
    assert policy.host("::ffff:127.0.0.1", frozenset()) == "host"


def test_oversized_extras_do_not_remove_defaults() -> None:
    value = ",".join(f"tool{index}" for index in range(201))
    policy = load_label_policy({"ASF_MAP_EXTRA_COMMANDS": value})
    assert policy.command("pytest") == "pytest"
    assert policy.command("tool200") == "command"


def test_path_label_collisions_do_not_trust_new_files() -> None:
    policy = load_label_policy({})
    assert policy.file("other/src/main.py", frozenset({"src/main.py"})) == "file (.py)"
