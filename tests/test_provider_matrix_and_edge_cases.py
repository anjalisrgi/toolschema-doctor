"""Edge-case and cross-provider compatibility matrix tests."""

from __future__ import annotations

import json
from pathlib import Path

from toolschema_doctor import audit_tools, load_tools_from_data, normalize_tool
from toolschema_doctor.cli import main


def test_nesting_depth_property_count_enum_limits_and_circular_ref() -> None:
    deep = {"type": "string", "description": "Leaf"}
    for _ in range(7):
        deep = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"child": deep},
            "required": ["child"],
        }
    many_props = {
        f"field_{i}": {"type": "string", "description": f"Field {i}"} for i in range(105)
    }

    tools, _ = load_tools_from_data(
        [
            {
                "name": "deep_and_wide",
                "description": "Stress schema depth and property counts.",
                "parameters": {
                    "$defs": {
                        "Node": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "next": {"$ref": "#/$defs/Node", "description": "Next node"},
                            },
                            "required": ["next"],
                        }
                    },
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        **many_props,
                        "deep": deep,
                        "ring": {"$ref": "#/$defs/Node", "description": "Circular ref"},
                        "mixed_enum": {
                            "enum": ["low", 1, True],
                            "description": "Mixed enum types",
                        },
                        "empty_enum": {"enum": [], "description": "Empty enum list"},
                    },
                    "required": ["deep", "ring", "mixed_enum", "empty_enum", *many_props.keys()],
                },
            }
        ],
        source="edge.json",
    )

    report = audit_tools(tools, targets=("openai-strict", "gemini", "claude", "mcp"))
    codes = {d.code for d in report.diagnostics}
    assert "TSD008" in codes  # Circular $ref detected without RecursionError
    assert "TSD009" in codes  # Depth > 5 and > 100 properties
    assert "TSD010" in codes  # Empty enum + mixed enum types


def test_normalize_exports_claude_and_mcp_and_cli_formats(tmp_path: Path, capsys) -> None:
    src_file = tmp_path / "tools.json"
    src_file.write_text(
        json.dumps(
            {
                "name": "run_sql",
                "description": "Execute read-only SQL query against analytics warehouse.",
                "parameters": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "properties": {
                        "sql": {"type": "string", "description": "Select statement"},
                    },
                    "required": ["sql"],
                },
            }
        ),
        encoding="utf-8",
    )

    tools, _ = load_tools_from_data(json.loads(src_file.read_text()), source=str(src_file))
    claude_tool = normalize_tool(tools[0], target="claude")
    assert "input_schema" in claude_tool
    assert "$schema" not in claude_tool["input_schema"]
    assert claude_tool["input_schema"]["type"] == "object"

    mcp_tool = normalize_tool(tools[0], target="mcp")
    assert "inputSchema" in mcp_tool

    # CLI github and sarif formats on OpenAI Strict failure
    assert main(["check", str(src_file), "--targets", "openai-strict", "--format", "github"]) == 1
    gh_out = capsys.readouterr().out
    assert "::error file=" in gh_out
    assert "TSD004" in gh_out

    assert main(["check", str(src_file), "--targets", "openai-strict", "--format", "sarif"]) == 1
    sarif_out = json.loads(capsys.readouterr().out)
    assert sarif_out["version"] == "2.1.0"
    assert len(sarif_out["runs"][0]["results"]) >= 1
