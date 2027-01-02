import io
import json

import pytest

from toolschema_doctor.cli import _format_markdown, main
from toolschema_doctor.models import AuditReport, Diagnostic


@pytest.mark.parametrize(
    "flags,expected",
    [([], 0), (["--max-tokens", "1"], 0), (["--max-tokens", "1", "--strict"], 1)],
)
def test_check_markdown_exit_policy(monkeypatch, capsys, flags, expected):
    tool = {
        "name": "ping",
        "description": "Check service health.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(tool)))
    args = ["check", "-", "--targets", "openai-strict", "--format", "markdown", *flags]
    assert main(args) == expected
    output = capsys.readouterr().out
    assert "## toolschema-doctor check" in output
    if flags:
        assert "| WARNING | TSD011 | budget |" in output
    else:
        assert "**PASS**" in output
        assert "| Severity |" not in output


def test_check_markdown_escapes_mixed_diagnostics():
    report = AuditReport(
        diagnostics=[
            Diagnostic("TSD001", "error", "gemini", "a|b", "$", "bad\r\nvalue|here", r"dir\a.json"),
            Diagnostic("TSD011", "warning", "budget", "<toolset>", "$", "over budget", "tools"),
        ]
    )
    output = _format_markdown(report)
    assert "1 error(s), 1 warning(s)" in output
    rows = [line for line in output.splitlines() if line.startswith("|")]
    assert len(rows) == 4
    assert all(row.count("|") == 8 for row in rows)
    assert rows[2] == (
        "| ERROR | TSD001 | gemini | a&#124;b | $ | bad value&#124;here | dir&#92;a.json |"
    )
    assert rows[3].startswith("| WARNING | TSD011 | budget | &lt;toolset&gt; |")
