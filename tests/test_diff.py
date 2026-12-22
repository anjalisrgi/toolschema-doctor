"""Tests for schema regression detection (diff command and API)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from toolschema_doctor import diff_schemas, diff_tools, load_tools_from_data
from toolschema_doctor.cli import main
from toolschema_doctor.diff import _types_compatible

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
from benchmark_suite import nearest_rank_percentile  # noqa: E402
from run_accuracy import evaluate_corpus  # noqa: E402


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


@pytest.mark.parametrize(
    "baseline,candidate,expected",
    [
        ({"integer"}, {"number"}, True),
        ({"number"}, {"integer"}, False),
        ({"integer", "null"}, {"number", "null"}, True),
        ({"number", "null"}, {"integer", "null"}, False),
        ({"string", "null"}, {"string"}, False),
        ({"string"}, {"string", "null"}, True),
        (set(), {"string"}, False),
        ({"string"}, set(), True),
        (set(), set(), True),
    ],
)
def test_primitive_type_compatibility(
    baseline: set[str],
    candidate: set[str],
    expected: bool,
) -> None:
    assert _types_compatible(baseline, candidate) is expected


def test_recursive_ref_terminates() -> None:
    tree_v1 = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "integer"},
                    "next": {"$ref": "#/$defs/Node"},
                },
                "required": ["value"],
            }
        },
        "$ref": "#/$defs/Node",
    }
    tree_v2 = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "number"},
                    "next": {"$ref": "#/$defs/Node"},
                },
                "required": ["value"],
            }
        },
        "$ref": "#/$defs/Node",
    }
    changes = diff_schemas(tree_v1, tree_v2, tool_name="walk_tree")
    assert all(c.severity != "breaking" for c in changes)


def test_unconstrained_to_string_breaks() -> None:
    changes = diff_schemas(
        {"type": "object", "properties": {"payload": {"description": "Any JSON"}}},
        {"type": "object", "properties": {"payload": {"type": "string"}}},
        tool_name="ingest",
    )
    assert any(c.code == "TSD104" and c.severity == "breaking" for c in changes)


def test_unsupported_composition_is_explicit() -> None:
    changes = diff_schemas(
        {
            "type": "object",
            "properties": {
                "mode": {"oneOf": [{"type": "string"}, {"type": "integer"}]}
            },
        },
        {"type": "object", "properties": {"mode": {"oneOf": [{"type": "string"}]}}},
        tool_name="configure",
    )
    assert any(c.code == "TSD110" and c.severity == "warning" for c in changes)


def test_identical_schema_is_idempotent() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
        "required": ["a"],
    }
    assert diff_schemas(schema, schema, tool_name="echo") == []


def test_property_reordering_is_compatible() -> None:
    s1 = {
        "type": "object",
        "properties": {"alpha": {"type": "string"}, "beta": {"type": "integer"}},
        "required": ["alpha"],
    }
    s2 = {
        "type": "object",
        "properties": {"beta": {"type": "integer"}, "alpha": {"type": "string"}},
        "required": ["alpha"],
    }
    assert diff_schemas(s1, s2, tool_name="ordered") == []


def test_input_integer_to_number_is_compatible() -> None:
    old_schema = {
        "type": "object",
        "properties": {"limit": {"type": "integer"}},
        "required": ["limit"],
    }
    new_schema = {
        "type": "object",
        "properties": {"limit": {"type": "number"}},
        "required": ["limit"],
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="score", direction="input")
    assert all(c.severity != "breaking" for c in changes)


def test_output_integer_to_number_is_breaking() -> None:
    old_schema = {
        "type": "object",
        "properties": {"score": {"type": "integer"}},
        "required": ["score"],
    }
    new_schema = {
        "type": "object",
        "properties": {"score": {"type": "number"}},
        "required": ["score"],
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="score", direction="output")
    assert any(
        c.code == "TSD104" and c.severity == "breaking" and c.json_path == "$.properties.score.type"
        for c in changes
    )


def test_cli_diff_direction_output_and_json_summary(tmp_path: Path, capsys) -> None:
    v1 = tmp_path / "out_v1.json"
    v2 = tmp_path / "out_v2.json"
    v1.write_text(
        json.dumps(
            {
                "name": "get_metrics",
                "description": "Return metrics snapshot.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer", "description": "Record count"},
                        "status": {
                            "type": "string",
                            "enum": ["ok", "degraded"],
                            "description": "Health state",
                        },
                    },
                    "required": ["count", "status"],
                },
            }
        ),
        encoding="utf-8",
    )
    v2.write_text(
        json.dumps(
            {
                "name": "get_metrics",
                "description": "Return metrics snapshot.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "number", "description": "Record count"},
                        "status": {
                            "type": "string",
                            "enum": ["ok", "degraded", "failed"],
                            "description": "Health state",
                        },
                    },
                    "required": ["count"],
                },
            }
        ),
        encoding="utf-8",
    )

    assert main(["diff", str(v1), str(v2), "--direction", "input"]) == 0
    _ = capsys.readouterr()

    rc_out = main(["diff", str(v1), str(v2), "--direction", "output", "--format", "json"])
    assert rc_out == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["direction"] == "output"
    codes = {c["code"] for c in payload["changes"] if c["severity"] == "breaking"}
    assert {"TSD103", "TSD104", "TSD105"}.issubset(codes)


def test_enum_added_to_unrestricted_string() -> None:
    old_schema = {"type": "object", "properties": {"mode": {"type": "string"}}}
    new_schema = {
        "type": "object",
        "properties": {"mode": {"type": "string", "enum": ["fast", "accurate"]}},
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="run_job", direction="input")
    assert any(
        c.code == "TSD105" and c.severity == "breaking" and c.json_path == "$.properties.mode.enum"
        for c in changes
    )


def test_nested_array_item_narrowing() -> None:
    old_schema = {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"priority": {"type": ["integer", "null"]}},
                },
            }
        },
    }
    new_schema = {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"priority": {"type": "integer"}},
                },
            }
        },
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="batch_upsert")
    assert any(
        c.code == "TSD104"
        and c.severity == "breaking"
        and c.json_path == "$.properties.records.items.properties.priority.type"
        for c in changes
    )


def test_mutually_recursive_schema_terminates() -> None:
    def _build(leaf_type: str) -> dict:
        return {
            "$defs": {
                "Expr": {
                    "type": "object",
                    "properties": {
                        "literal": {"type": leaf_type},
                        "call": {"$ref": "#/$defs/CallExpr"},
                    },
                },
                "CallExpr": {
                    "type": "object",
                    "properties": {
                        "fn": {"type": "string"},
                        "arg": {"$ref": "#/$defs/Expr"},
                    },
                },
            },
            "$ref": "#/$defs/Expr",
        }

    changes = diff_schemas(_build("integer"), _build("number"), tool_name="eval_ast")
    assert all(c.severity != "breaking" for c in changes)

    breaking = diff_schemas(_build("number"), _build("integer"), tool_name="eval_ast")
    assert any(c.code == "TSD104" and c.severity == "breaking" for c in breaking)


def test_unresolved_ref_returns_inconclusive() -> None:
    old_tools, _ = load_tools_from_data(
        {
            "name": "query_graph",
            "description": "Query entity graph.",
            "inputSchema": {
                "type": "object",
                "properties": {"filter": {"$ref": "#/$defs/Filter"}},
            },
        },
        source="v1.json",
    )
    new_tools, _ = load_tools_from_data(
        {
            "name": "query_graph",
            "description": "Query entity graph.",
            "inputSchema": {
                "type": "object",
                "properties": {"filter": {"$ref": "#/$defs/MissingFilter"}},
            },
        },
        source="v2.json",
    )
    report = diff_tools(old_tools, new_tools)
    assert report.inconclusive_count >= 1
    assert any(c.code == "TSD110" and c.json_path.endswith(".$ref") for c in report.changes)


def test_anyof_branch_removal() -> None:
    old_prim = {
        "type": "object",
        "properties": {"target": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
    }
    new_prim = {
        "type": "object",
        "properties": {"target": {"anyOf": [{"type": "string"}]}},
    }
    prim_changes = diff_schemas(old_prim, new_prim, tool_name="lookup", direction="input")
    assert any(c.code == "TSD104" and c.severity == "breaking" for c in prim_changes)

    old_obj = {
        "type": "object",
        "properties": {
            "auth": {
                "anyOf": [
                    {"type": "object", "properties": {"token": {"type": "string"}}},
                    {"type": "object", "properties": {"api_key": {"type": "string"}}},
                ]
            }
        },
    }
    new_obj = {
        "type": "object",
        "properties": {
            "auth": {
                "anyOf": [
                    {"type": "object", "properties": {"token": {"type": "string"}}},
                ]
            }
        },
    }
    obj_changes = diff_schemas(old_obj, new_obj, tool_name="connect", direction="input")
    assert any(
        c.code == "TSD104" and c.severity == "breaking" and c.json_path == "$.properties.auth.anyOf"
        for c in obj_changes
    )


def test_unsupported_composition_never_silently_passes() -> None:
    for kw in ("oneOf", "allOf"):
        old_s = {
            "type": "object",
            "properties": {"cfg": {kw: [{"type": "string"}, {"type": "integer"}]}},
        }
        new_s = {
            "type": "object",
            "properties": {"cfg": {kw: [{"type": "string"}]}},
        }
        changes = diff_schemas(old_s, new_s, tool_name="apply_cfg")
        assert any(c.code == "TSD110" and c.severity == "warning" for c in changes)

    old_not = {"type": "object", "properties": {"x": {"not": {"type": "null"}}}}
    new_not = {"type": "object", "properties": {"x": {"not": {"type": "boolean"}}}}
    not_changes = diff_schemas(old_not, new_not, tool_name="negate")
    assert any(c.code == "TSD110" and c.severity == "warning" for c in not_changes)


def test_p95_nearest_rank_twenty_samples() -> None:
    samples = [float(i + 1) for i in range(20)]
    # Nearest-rank 95th percentile of 20 items: ceil(0.95 * 20) - 1 = 18 -> value 19.0
    assert nearest_rank_percentile(samples, 95.0) == 19.0
    assert nearest_rank_percentile(list(reversed(samples)), 95.0) == 19.0
    assert nearest_rank_percentile(samples, 50.0) == 10.0


def test_corpus_accuracy_regression_suite() -> None:
    report = evaluate_corpus()
    summary = report["summary"]
    assert report["total_cases"] >= 20
    assert summary["precision"] == 1.0
    assert summary["recall"] == 1.0
    assert summary["false_positives"] == 0
    assert summary["false_negatives"] == 0
    assert summary["unsupported_detected"] == summary["unsupported_expected"]
    assert summary["location_accuracy"] == 1.0
