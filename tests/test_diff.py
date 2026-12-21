"""Tests for schema regression detection (diff command and API)."""

from __future__ import annotations

import json
from pathlib import Path

from toolschema_doctor import diff_schemas, diff_tools, load_tools_from_data
from toolschema_doctor.cli import main


def test_diff_detects_breaking_changes_removed_props_narrowed_types_and_enum_loss() -> None:
    baseline = {
        "tools": [
            {
                "name": "search_issues",
                "description": "Search repository issues.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {"type": "string", "description": "Search keywords"},
                        "state": {
                            "type": "string",
                            "enum": ["open", "closed", "all"],
                            "description": "Issue state",
                        },
                        "limit": {"type": "integer", "maximum": 100, "description": "Page size"},
                        "legacy": {"type": "string", "description": "Deprecated flag"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "delete_draft",
                "description": "Delete a draft record.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"id": {"type": "string", "description": "Draft ID"}},
                    "required": ["id"],
                },
            },
        ]
    }
    candidate = {
        "tools": [
            {
                "name": "search_issues",
                "description": "Search repository issues.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {"type": "string", "description": "Search keywords"},
                        "state": {
                            "type": "string",
                            "enum": ["open", "closed"],
                            "description": "Issue state",
                        },
                        "limit": {"type": "integer", "maximum": 50, "description": "Page size"},
                        "repo": {"type": "string", "description": "New required repo"},
                    },
                    "required": ["query", "state", "repo"],
                },
            }
        ]
    }

    old_tools, _ = load_tools_from_data(baseline, source="v1.json")
    new_tools, _ = load_tools_from_data(candidate, source="v2.json")

    report = diff_tools(old_tools, new_tools)
    codes = {c.code for c in report.changes}
    assert "TSD101" in codes  # delete_draft removed
    assert "TSD102" in codes  # legacy removed
    assert "TSD103" in codes  # state became required + new required repo
    assert "TSD105" in codes  # enum value 'all' removed & maximum lowered 100 -> 50
    assert report.breaking_count >= 5
    assert report.exit_code() == 1


def test_diff_allows_additive_optional_changes_and_widening() -> None:
    old_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "count": {"type": "integer", "description": "Item count"},
        },
        "required": ["count"],
    }
    new_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "count": {"type": "number", "description": "Item count"},
            "tag": {"type": "string", "description": "Optional filter tag"},
        },
        "required": ["count"],
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="list_items")
    assert all(c.severity != "breaking" for c in changes)
    assert any(c.code == "TSD109" for c in changes)


def test_cli_diff_reports_text_json_and_github_annotations(tmp_path: Path, capsys) -> None:
    v1 = tmp_path / "v1.json"
    v2 = tmp_path / "v2.json"
    v1.write_text(
        json.dumps(
            {
                "name": "run_query",
                "description": "Execute SQL query.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "sql": {"type": "string", "description": "Query string"},
                        "dry_run": {"type": ["boolean", "null"], "description": "Preview only"},
                    },
                    "required": ["sql"],
                },
            }
        ),
        encoding="utf-8",
    )
    v2.write_text(
        json.dumps(
            {
                "name": "run_query",
                "description": "Execute SQL query.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "sql": {"type": "string", "description": "Query string"},
                        "dry_run": {"type": "boolean", "description": "Preview only"},
                    },
                    "required": ["sql", "dry_run"],
                },
            }
        ),
        encoding="utf-8",
    )

    rc = main(["diff", str(v1), str(v2), "--format", "json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["breaking"] >= 2  # TSD103 (required) + TSD104 (nullable narrowed)

    rc_gh = main(["diff", str(v1), str(v2), "--format", "github"])
    assert rc_gh == 1
    assert "::error::TSD103" in capsys.readouterr().out

    # Comparing v1 with itself passes cleanly
    assert main(["diff", str(v1), str(v1)]) == 0
