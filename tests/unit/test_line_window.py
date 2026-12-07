from __future__ import annotations

import subprocess
import sys


def test_window_clamping_and_line_prefixes() -> None:
    from asf.agents._shared.line_window import LineSliceOptions, format_numbered_window

    lines = [f"line_{i} = {i}" for i in range(1, 101)]
    content = "\n".join(lines)

    top = format_numbered_window("src/app.py", content, 2, LineSliceOptions(before=5, after=5))
    assert top.start_line == 1
    assert top.end_line == 7
    assert "001 | line_1 = 1" in top.rendered
    assert "007 | line_7 = 7" in top.rendered

    mid = format_numbered_window("src/app.py", content, 45)
    assert mid.start_line == 40
    assert mid.end_line == 50
    assert "045 | line_45 = 45" in mid.rendered

    bottom = format_numbered_window("src/app.py", content, 99)
    assert bottom.start_line == 94
    assert bottom.end_line == 100
    assert "100 | line_100 = 100" in bottom.rendered


def test_multiline_pem_secret_redacted_before_line_splitting() -> None:
    from asf.agents._shared.line_window import format_numbered_window

    pem_block = (
        "config = '''\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA7V5k9xR2mP8qZ3wL1nJ4vK6yT0sB\n"
        "shortline123\n"
        "-----END RSA PRIVATE KEY-----\n"
        "'''\n"
        "broken_line(\n"
    )
    window = format_numbered_window("src/creds.py", pem_block, 7)
    assert "MIIEowIBAAKCAQEA" not in window.rendered
    assert "shortline123" not in window.rendered
    assert "BEGIN RSA PRIVATE KEY" not in window.rendered
    assert "[REDACTED]" in window.rendered
    assert " | broken_line(" in window.rendered


def test_minified_10k_json_line_truncated_around_column() -> None:
    from asf.agents._shared.line_window import (
        MAX_WINDOW_LINE_CHARS,
        LineSliceOptions,
        format_numbered_window,
    )

    prefix = '{"k": "' + ("a" * 5000)
    suffix = ("b" * 5000) + '", "bad": }'
    minified = prefix + suffix
    assert len(minified) > 10000
    target_col = len(minified) - 2

    window = format_numbered_window(
        "data/huge.json",
        minified,
        1,
        LineSliceOptions(column=target_col),
    )
    rendered_line = window.rendered.split(" | ", maxsplit=1)[1]
    assert len(rendered_line) <= MAX_WINDOW_LINE_CHARS
    assert MAX_WINDOW_LINE_CHARS == 200
    assert "…" in rendered_line
    assert '"bad": }' in rendered_line


def test_line_window_imports_independently_of_syntax_check() -> None:
    code = (
        "import sys; "
        "import asf.agents._shared.line_window; "
        "assert 'asf.agents._shared.syntax_check' not in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
