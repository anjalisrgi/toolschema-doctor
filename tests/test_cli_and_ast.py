"""Tests for Python AST static tool extraction and CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

from toolschema_doctor.cli import main
from toolschema_doctor.loader import load_tools_from_python


def test_load_tools_from_python_ast_extracts_types_without_import(tmp_path: Path) -> None:
    py_file = tmp_path / "agent_tools.py"
    py_file.write_text(
        "raise RuntimeError('should never execute at audit time')\n\n"
        "@tool\n"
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
