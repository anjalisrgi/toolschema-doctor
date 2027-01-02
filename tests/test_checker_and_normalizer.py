"""Tests for cross-provider schema auditing, token budgeting, and normalization."""

from __future__ import annotations

import json
from pathlib import Path

from toolschema_doctor import (
    audit_tool,
    audit_tools,
    compute_tool_budget,
    load_tools_from_data,
    normalize_schema,
    normalize_tool,
)
from toolschema_doctor.budget import measure_schema_stats


def test_openai_strict_detects_missing_additional_properties_and_required() -> None:
    payload = {
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "search_issues",
                    "description": "Search GitHub issues by query and state.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Search terms"},
                            "limit": {"type": "integer", "description": "Max items", "minimum": 1},
                        },
                        "required": ["query"],
                    },
                },
            }
        ]
    }
    tools, diags = load_tools_from_data(payload, source="tools.json")
    assert len(tools) == 1
    assert not diags

    report = audit_tools(tools, targets=("openai-strict",))
    codes = {d.code for d in report.diagnostics}
    assert "TSD004" in codes  # missing additionalProperties: false
    assert "TSD005" in codes  # limit missing from required
    assert "TSD006" in codes  # minimum disallowed in strict mode
    assert report.exit_code() == 1


def test_gemini_detects_unsupported_keywords_defs_and_empty_object() -> None:
    payload = {
        "functionDeclarations": [
            {
                "name": "create_ticket",
                "description": "Create a support ticket in the tracker.",
                "parameters": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "$defs": {
                        "Tag": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        }
                    },
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": ["string", "null"],
                            "default": "Untitled",
                            "description": "Ticket title",
                        },
                        "tag": {"$ref": "#/$defs/Tag", "description": "Optional tag"},
                    },
                    "required": ["title"],
                },
            }
        ]
    }
    tools, diags = load_tools_from_data(payload, source="gemini.json")
    assert len(tools) == 1
    assert not diags

    report = audit_tools(tools, targets=("gemini",))
    codes = {d.code for d in report.diagnostics}
    assert "TSD006" in codes
    assert "TSD007" in codes  # Tag has empty properties


def test_normalize_to_openai_strict_passes_openai_audit() -> None:
    raw = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {
            "Filter": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "description": "Field name"},
                    "exact": {"type": "boolean", "description": "Exact match", "default": False},
                },
                "required": ["field"],
            }
        },
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Query string", "minLength": 1},
            "filter": {"$ref": "#/$defs/Filter", "description": "Filter object"},
        },
        "required": ["query"],
    }
    normalized = normalize_schema(raw, target="openai-strict")
    assert normalized["additionalProperties"] is False
    assert normalized["required"] == ["query", "filter"]
    assert normalized["properties"]["filter"]["anyOf"][1] == {"type": "null"}
    inner_filter = normalized["properties"]["filter"]["anyOf"][0]
    assert inner_filter["additionalProperties"] is False
    assert inner_filter["required"] == ["field", "exact"]
    assert inner_filter["properties"]["exact"]["type"] == ["boolean", "null"]
    assert "minLength" not in normalized["properties"]["query"]

    spec_list, _ = load_tools_from_data(
        {
            "name": "run_search",
            "description": "Execute structured search.",
            "parameters": normalized,
        },
        source="normalized.json",
    )
    report = audit_tools(spec_list, targets=("openai-strict",))
    assert report.error_count == 0


def test_normalize_to_gemini_strips_unsupported_and_converts_nullable() -> None:
    raw = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$defs": {
            "Author": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "handle": {"type": "string", "default": "anon", "description": "User handle"}
                },
                "required": ["handle"],
            }
        },
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {"const": "issue", "description": "Kind discriminator"},
            "note": {"type": ["string", "null"], "description": "Optional note"},
            "author": {"$ref": "#/$defs/Author", "description": "Author object"},
        },
        "required": ["kind", "author"],
    }
    normalized = normalize_schema(raw, target="gemini")
    assert "$schema" not in normalized
    assert "$defs" not in normalized
    assert "additionalProperties" not in normalized
    assert normalized["properties"]["kind"]["enum"] == ["issue"]
    assert normalized["properties"]["note"]["type"] == "string"
    assert normalized["properties"]["note"]["nullable"] is True
    assert "additionalProperties" not in normalized["properties"]["author"]

    tools, _ = load_tools_from_data(
        {"name": "log_event", "description": "Record an event entry.", "parameters": normalized},
        source="gemini.json",
    )
    report = audit_tools(tools, targets=("gemini",))
    assert report.error_count == 0


def test_detects_duplicate_names_collisions_cycles_and_token_budget() -> None:
    tools, _ = load_tools_from_data(
        {
            "tools": [
                {
                    "name": "fetch-item",
                    "description": "Fetch item by ID from catalog.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "bad": {"$ref": "#/$defs/Missing", "description": "Broken ref"}
                        },
                    },
                },
                {
                    "name": "fetch_item",
                    "description": "Duplicate canonical name.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"id": {"type": "string", "description": "ID"}},
                    },
                },
            ]
        },
        source="mcp.json",
    )
    report = audit_tools(tools, targets=("mcp",), max_tokens=10, max_tool_tokens=5)
    codes = {d.code for d in report.diagnostics}
    assert "TSD008" in codes  # unresolved ref
    assert "TSD002" in codes  # canonical name collision
    assert "TSD011" in codes  # token budget warning

    budget = compute_tool_budget(tools[1])
    assert budget.total_tokens > 0
    assert budget.property_count == 1


def test_budget_counts_map_values_and_each_tuple_position() -> None:
    pair = {
        "type": "array",
        "prefixItems": [
            {"type": "object", "properties": {"id": {"type": "string"}}},
            {"type": "object", "properties": {"x": {}, "y": {}}},
        ],
        "items": {"type": "object", "properties": {"tag": {}}},
    }
    tools, diagnostics = load_tools_from_data(
        {
            "name": "locations",
            "inputSchema": {
                "type": "object",
                "properties": {"label": {"type": "string"}},
                "additionalProperties": pair,
            },
        },
        source="mcp.json",
    )
    assert not diagnostics
    budget = compute_tool_budget(tools[0])
    assert budget.property_count == 5  # label, id, x, y, tag
    assert budget.max_depth == 3  # map value -> tuple element -> property


def test_budget_tuple_depth_matches_legacy_items() -> None:
    element = {"properties": {"metadata": {"properties": {"x": {}}}}}
    assert measure_schema_stats({"prefixItems": [element]}) == (2, 3)
    assert measure_schema_stats({"items": [element]}) == (2, 3)


def test_budget_ignores_boolean_and_malformed_map_and_tuple_entries() -> None:
    for extra in (False, True, [{"properties": {"ignored": {}}}]):
        assert measure_schema_stats({"additionalProperties": extra}) == (0, 0)
    assert measure_schema_stats({"prefixItems": [False, True, None]}) == (0, 0)
    assert measure_schema_stats({"prefixItems": {"properties": {"ignored": {}}}}) == (0, 0)


def test_normalize_tool_wrapper_formats_and_sarif_export(tmp_path: Path) -> None:
    tools, _ = load_tools_from_data(
        {
            "name": "get_weather",
            "description": "Get forecast.",
            "input_schema": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
            },
        },
        source=str(tmp_path / "claude.json"),
    )
    diags, _ = audit_tool(tools[0], targets=("openai-strict",))
    assert any(d.code == "TSD004" for d in diags)

    exported_openai = normalize_tool(tools[0], target="openai-strict")
    assert exported_openai["function"]["strict"] is True
    exported_mcp = normalize_tool(tools[0], target="mcp")
    assert "inputSchema" in exported_mcp

    report = audit_tools(tools, targets=("openai-strict",))
    sarif = report.to_sarif()
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"][0]["results"]) >= 1
    assert json.loads(json.dumps(report.to_dict()))["summary"]["tools_checked"] == 1
