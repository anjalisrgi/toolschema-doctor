"""Tests for Python AST static tool extraction and CLI commands."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from toolschema_doctor import __version__
from toolschema_doctor.cli import _format_github, _source_file, main
from toolschema_doctor.loader import load_tools_from_paths, load_tools_from_python
from toolschema_doctor.models import AuditReport, Diagnostic


@pytest.mark.parametrize(
    "decorator",
    [
        "tool",
        "function_tool",
        "function_tool(strict_mode=False)",
        "tool_plain",
        "agent.tool_plain",
        "agent.tool_plain()",
    ],
)
def test_load_tools_from_python_ast_extracts_types_without_import(
    tmp_path: Path, decorator: str
) -> None:
    py_file = tmp_path / "agent_tools.py"
    py_file.write_text(
        "raise RuntimeError('should never execute at audit time')\n\n"
        "def helper(): pass\n\n"
        "@other_tool\n"
        "def unrelated(): pass\n\n"
        f"@{decorator}\n"
        "def query_metrics(service: str, limit: int = 20, tags: list[str] | None = None) -> dict:\n"
        '    """Query latency metrics for a microservice."""\n'
        "    return {}\n",
        encoding="utf-8",
    )

    tools = load_tools_from_python(py_file)
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "query_metrics"
    assert tool.description == "Query latency metrics for a microservice."
    assert tool.schema["required"] == ["service"]
    assert tool.schema["properties"]["service"] == {"type": "string"}
    assert tool.schema["properties"]["limit"] == {"type": "integer", "default": 20}
    assert tool.schema["properties"]["tags"]["type"] == ["array", "null"]


def test_cli_version(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])

    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == f"toolschema-doctor {__version__}\n"
    assert re.match(r"^toolschema-doctor \d+\.\d+\.\d+$", captured.out)
    assert not captured.err


def test_cli_check_normalize_and_budget_end_to_end(tmp_path: Path, capsys) -> None:
    in_file = tmp_path / "mcp_tools.json"
    in_file.write_text(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "result": {
                    "tools": [
                        {
                            "name": "list_orders",
                            "description": "List recent orders for a customer account.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "customer_id": {"type": "string", "description": "Account ID"},
                                    "status": {"type": "string", "description": "Status filter"},
                                },
                                "required": ["customer_id"],
                            },
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    # Strict OpenAI audit fails before normalization
    rc_fail = main(["check", str(in_file), "--targets", "openai-strict", "--format", "json"])
    assert rc_fail == 1
    captured = json.loads(capsys.readouterr().out)
    assert captured["summary"]["errors"] >= 1

    # Normalize into OpenAI Strict output file
    out_file = tmp_path / "openai_tools.json"
    rc_norm = main(["normalize", str(in_file), "--target", "openai-strict", "-o", str(out_file)])
    assert rc_norm == 0

    # Auditing normalized file against openai-strict succeeds cleanly
    rc_pass = main(["check", str(out_file), "--targets", "openai-strict", "--strict"])
    assert rc_pass == 0
    _ = capsys.readouterr()

    # Budget subcommand succeeds cleanly
    rc_budget = main(["budget", str(out_file), "--max-tokens", "2000", "--json"])
    assert rc_budget == 0
    budget_out = json.loads(capsys.readouterr().out)
    assert budget_out["summary"]["total_tokens"] < 2000

    # Bad target option returns exit code 2
    assert main(["check", str(out_file), "--targets", "invalid-provider"]) == 2


def test_cli_unicode_and_whitespace_paths(tmp_path: Path, capsys) -> None:
    sub = tmp_path / "my tools 폴더"
    sub.mkdir()
    in_file = sub / "tööl schema.json"
    in_file.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "name": "get_weather",
                        "description": "Fetch current weather.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"city": {"type": "string", "description": "City name"}},
                            "required": ["city"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out_file = sub / "normalized out.json"
    assert main(["normalize", str(in_file), "--target", "openai-strict", "-o", str(out_file)]) == 0
    assert out_file.exists()
    assert main(["check", str(out_file), "--targets", "openai-strict", "--strict"]) == 0
    _ = capsys.readouterr()


def test_cli_reads_schema_from_stdin(monkeypatch, capsys) -> None:
    payload = json.dumps(
        {
            "tools": [
                {
                    "name": "ping",
                    "description": "Check service health.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"target": {"type": "string", "description": "Host"}},
                        "required": ["target"],
                        "additionalProperties": False,
                    },
                }
            ]
        }
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert main(["check", "-", "--targets", "openai-strict", "--strict"]) == 0
    _ = capsys.readouterr()


@pytest.mark.parametrize("payload", ["{", ""])
def test_check_rejects_invalid_stdin(monkeypatch, capsys, payload: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert main(["check", "-"]) == 1
    assert "TSD001" in capsys.readouterr().out


def test_check_rejects_repeated_stdin_before_reading(monkeypatch, capsys) -> None:
    stream = io.StringIO('{"tools": []}')
    monkeypatch.setattr("sys.stdin", stream)
    assert main(["check", "-", "-", "--targets", "mcp"]) == 1
    output = capsys.readouterr().out
    assert "TSD001" in output
    assert "stdin (-) can only be specified once" in output
    assert stream.tell() == 0


def test_loader_rejects_nonadjacent_stdin_paths(tmp_path: Path, monkeypatch) -> None:
    stream = io.StringIO('{"name": "ping", "inputSchema": {"type": "object"}}')
    monkeypatch.setattr("sys.stdin", stream)
    tools, diags = load_tools_from_paths([Path("-"), tmp_path / "missing.json", Path("-")])

    assert tools == []
    assert [(d.code, d.source) for d in diags] == [("TSD001", "<stdin>")]
    assert stream.tell() == 0


@pytest.mark.parametrize("stdin_first", [True, False])
def test_loader_accepts_stdin_with_file(tmp_path: Path, monkeypatch, stdin_first: bool) -> None:
    schema = tmp_path / "tools.json"
    schema.write_text('{"name": "ping", "inputSchema": {"type": "object"}}', encoding="utf-8")
    stream = io.StringIO('{"name": "pong", "inputSchema": {"type": "object"}}')
    monkeypatch.setattr("sys.stdin", stream)
    paths = [Path("-"), schema] if stdin_first else [schema, Path("-")]

    tools, diags = load_tools_from_paths(paths)
    assert not diags
    assert sorted(tool.name for tool in tools) == ["ping", "pong"]


@pytest.mark.parametrize("stdin_first", [True, False])
def test_diff_accepts_stdin_on_either_side(tmp_path: Path, monkeypatch, stdin_first: bool) -> None:
    payload = json.dumps({
        "name": "list_cities",
        "description": "List available cities in the directory.",
        "inputSchema": {"type": "object", "properties": {}},
    })
    schema = tmp_path / "tools.json"
    schema.write_text(payload, encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    paths = ["-", str(schema)] if stdin_first else [str(schema), "-"]
    assert main(["diff", *paths]) == 0


def test_diff_rejects_two_stdin_inputs_before_reading(monkeypatch, capsys) -> None:
    stream = io.StringIO('{"tools": []}')
    monkeypatch.setattr("sys.stdin", stream)
    assert main(["diff", "-", "-"]) == 2
    assert "only one side of diff" in capsys.readouterr().err
    assert stream.tell() == 0


def test_source_file_preserves_windows_drive_letter() -> None:
    assert _source_file(r"C:\repo\tools.json:12") == r"C:\repo\tools.json"
    assert _source_file(r"C:\repo\tools.json") == r"C:\repo\tools.json"
    assert _source_file("src/tools.py:42") == "src/tools.py"
    assert _source_file("tools.json") == "tools.json"
    assert _source_file("<toolset>") == "<toolset>"


def test_format_github_keeps_windows_path() -> None:
    report = AuditReport(
        diagnostics=[
            Diagnostic(
                code="TSD001",
                severity="error",
                target="mcp",
                tool_name="demo",
                json_path="$",
                message="broken",
                source=r"C:\repo\tools.json:12",
            )
        ]
    )
    assert _format_github(report).startswith(r"::error file=C:\repo\tools.json::")


def test_invalid_cli_options_across_subcommands(tmp_path: Path) -> None:
    in_file = tmp_path / "tools.json"
    in_file.write_text('{"tools": []}', encoding="utf-8")
    # argparse choices reject an unknown normalize target.
    with pytest.raises(SystemExit) as excinfo:
        main(["normalize", str(in_file), "--target", "invalid-provider"])
    assert excinfo.value.code == 2
    # diff validates --targets the same way check does.
    assert main(["diff", str(in_file), str(in_file), "--targets", "invalid-provider"]) == 2
    # migrate rejects unknown providers.
    assert (
        main(
            [
                "migrate",
                "--from",
                "invalid-provider",
                "--to",
                "mcp",
                "--tools",
                str(in_file),
            ]
        )
        == 2
    )
    assert (
        main(
            [
                "migrate",
                "--from",
                "mcp",
                "--to",
                "invalid-provider",
                "--tools",
                str(in_file),
            ]
        )
        == 2
    )


@pytest.mark.parametrize(
    ("command", "status"),
    [
        (["check", "--targets", "mcp"], 1),
        (["normalize", "--target", "mcp"], 1),
        (["diff"], 2),
        (["budget"], 2),
        (["migrate", "--from", "openai", "--to", "mcp", "--tools"], 2),
    ],
)
@pytest.mark.parametrize("contents", ["{", "", '["invalid"]', "{}", None])
def test_cli_names_bad_input_alongside_valid_tool(
    tmp_path: Path, capsys, command: list[str], status: int, contents: str | None
) -> None:
    good = tmp_path / "valid.json"
    good.write_text(
        json.dumps({
            "name": "list_cities",
            "description": "List available cities in the directory.",
            "inputSchema": {"type": "object", "properties": {}},
        }),
        encoding="utf-8",
    )
    bad = tmp_path / "broken.json"
    if contents is not None:
        bad.write_text(contents, encoding="utf-8")

    assert main([*command, str(good), str(bad)]) == status
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert bad.name in output
    assert "Traceback" not in output


def test_cli_budget_missing_file_json_is_still_machine_readable(tmp_path: Path, capsys) -> None:
    missing = tmp_path / "absent.json"
    assert main(["budget", str(missing), "--json"]) == 2
    captured = capsys.readouterr()
    diagnostic = json.loads(captured.out)["diagnostics"][0]
    assert diagnostic["code"] == "TSD001"
    assert diagnostic["source"] == str(missing)
    assert not captured.err


def test_cli_budget_limit_is_not_a_load_error(tmp_path: Path, capsys) -> None:
    tool = tmp_path / "valid.json"
    tool.write_text(
        '{"name":"list_cities","inputSchema":{"type":"object","properties":{}}}',
        encoding="utf-8",
    )
    assert main(["budget", str(tool)]) == 0
    assert main(["budget", str(tool), "--max-tokens", "1"]) == 1
    assert not capsys.readouterr().err
