"""Tests for schema regression detection (diff command and API)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from toolschema_doctor import diff_schemas, diff_tools, load_tools_from_data
from toolschema_doctor._diff_rules import _normalize_nullable_anyof
from toolschema_doctor.cli import main
from toolschema_doctor.diff import _types_compatible

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
from benchmark_suite import nearest_rank_percentile  # noqa: E402
from run_accuracy import evaluate_corpus, summarize_classifications  # noqa: E402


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


def test_cli_diff_sarif_locations_and_direction(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    schema = {"type": "object", "properties": {}}
    baseline = [{"name": name, "inputSchema": schema} for name in ("old", "removed")]
    Path("previous.json").write_text(json.dumps(baseline), encoding="utf-8")
    Path("new tools.py").write_text("@tool\ndef search():\n    pass\n", encoding="utf-8")
    args = ["diff", "previous.json", "new tools.py", "--format", "sarif", "--direction", "output"]
    assert main(args) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "toolschema-doctor"
    assert sorted(r["id"] for r in run["tool"]["driver"]["rules"]) == ["TSD101", "TSD108"]
    assert [(r["ruleId"], r["level"]) for r in run["results"]] == [
        ("TSD101", "error"), ("TSD101", "error"), ("TSD108", "note")
    ]
    for result in run["results"]:
        assert result["properties"]["direction"] == "output"
        location = result["locations"][0]["physicalLocation"]
        if result["ruleId"] == "TSD101":
            assert location["artifactLocation"]["uri"] == "previous.json"
        else:
            assert location["artifactLocation"]["uri"] == "new%20tools.py"
            assert location["region"]["startLine"] == 2


def test_cli_diff_sarif_clean_and_inconclusive(tmp_path: Path, capsys) -> None:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    tool = {"name": "read", "inputSchema": {"type": "object", "properties": {}}}
    old.write_text(json.dumps(tool), encoding="utf-8")
    new.write_text(json.dumps(tool), encoding="utf-8")
    args = ["diff", str(old), str(new), "--format", "sarif", "--on-inconclusive", "fail"]
    assert main(args) == 0
    run = json.loads(capsys.readouterr().out)["runs"][0]
    assert run["results"] == []
    assert run["properties"]["direction"] == "input"

    tool["inputSchema"]["allOf"] = [{"type": "object"}]
    new.write_text(json.dumps([tool]), encoding="utf-8")
    assert main(args) == 3
    results = json.loads(capsys.readouterr().out)["runs"][0]["results"]
    finding = next(r for r in results if r["ruleId"] == "TSD110")
    assert finding["level"] == "warning"
    assert finding["properties"]["direction"] == "input"
    location = finding["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == new.as_uri()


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


def test_payment_examples_in_both_directions(capsys) -> None:
    examples = Path(__file__).resolve().parents[1] / "examples"
    before = str(examples / "payment-before.json")
    after = str(examples / "payment-after.json")

    assert main(["diff", before, after, "--direction", "input"]) == 0
    assert main(["diff", before, before, "--direction", "output"]) == 0
    capsys.readouterr()

    assert main(["diff", before, after, "--direction", "output", "--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["breaking"] == 2
    breaking = [c for c in report["changes"] if c["severity"] == "breaking"]
    assert {(c["code"], c["json_path"]) for c in breaking} == {
        ("TSD104", "$.properties.amount.type"),
        ("TSD105", "$.properties.status.enum"),
    }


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
    assert report["total_cases"] >= 40
    assert summary["breaking_precision"] == 1.0
    assert summary["breaking_recall"] == 1.0
    assert summary["false_compatible"] == 0
    assert summary["false_compatible_rate"] == 0.0
    assert summary["conservative_inconclusive"] == 0
    assert summary["precision"] == 1.0
    assert summary["recall"] == 1.0
    assert summary["false_positives"] == 0
    assert summary["false_negatives"] == 0
    assert summary["unsupported_detected"] == summary["unsupported_expected"]
    assert summary["location_accuracy"] == 1.0


def test_three_class_confusion_matrix_separates_conservative_inconclusive() -> None:
    records = [
        {"expected": "breaking", "predicted": "breaking", "matched_location": True},
        {"expected": "breaking", "predicted": "compatible", "matched_location": False},
        {"expected": "compatible", "predicted": "compatible", "matched_location": False},
        {"expected": "compatible", "predicted": "inconclusive", "matched_location": False},
        {"expected": "inconclusive", "predicted": "inconclusive", "matched_location": True},
    ]
    summary = summarize_classifications(records)
    cm = summary["confusion_matrix"]
    assert cm["compatible"]["inconclusive"] == 1
    assert summary["conservative_inconclusive"] == 1
    # Compatible->inconclusive must not inflate breaking false positives.
    assert summary["false_positives"] == 0
    assert summary["breaking_precision"] == 1.0
    assert summary["breaking_recall"] == 0.5
    assert summary["false_compatible"] == 1
    assert summary["false_compatible_rate"] == 0.5
    assert summary["inconclusive_rate"] == 0.4
    assert summary["analysis_coverage"] == 0.6


def _nested_object_schema(depth: int, leaf_schema: dict) -> dict:
    node = leaf_schema
    for _ in range(depth):
        node = {"type": "object", "properties": {"child": node}}
    return node


@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize(
    ("limit", "code", "path"),
    [
        (0, "TSD110", "$.properties.entries"),
        (1, "TSD110", "$.properties.entries.items"),
        (2, "TSD110", "$.properties.entries.items.additionalProperties"),
        (3, "TSD104", "$.properties.entries.items.additionalProperties.type"),
        (4, "TSD104", "$.properties.entries.items.additionalProperties.type"),
    ],
)
def test_configurable_diff_depth(direction, limit, code, path) -> None:
    def schema(leaf_type):
        entry = {"type": "object", "additionalProperties": {"type": leaf_type}}
        return {"type": "object", "properties": {"entries": {"type": "array", "items": entry}}}

    old, new = schema("integer"), schema("string")
    changes = diff_schemas(old, new, tool_name="entries", direction=direction, max_depth=limit)
    assert [(change.code, change.json_path) for change in changes] == [(code, path)]

    def tools(parameters):
        raw = {"name": "entries", "inputSchema": parameters}
        return load_tools_from_data(raw, source="test")[0]

    report = diff_tools(tools(old), tools(new), direction=direction, max_depth=limit, targets=())
    assert report.changes == changes
    assert report.inconclusive_count == int(code == "TSD110")


@pytest.mark.parametrize(
    ("invalid", "error"), [(-1, ValueError), (65, ValueError), (False, TypeError), (1.5, TypeError)]
)
def test_invalid_comparison_depth(invalid, error) -> None:
    with pytest.raises(error, match="max_depth"):
        diff_schemas({}, {}, max_depth=invalid)
    with pytest.raises(error, match="max_depth"):
        diff_tools([], [], max_depth=invalid)


def test_depth_limit_returns_inconclusive() -> None:
    old_schema = _nested_object_schema(70, {"type": "string"})
    new_schema = _nested_object_schema(70, {"type": "integer"})
    old_tools, _ = load_tools_from_data(
        {"name": "deep_op", "description": "Deep schema.", "inputSchema": old_schema},
        source="v1.json",
    )
    new_tools, _ = load_tools_from_data(
        {"name": "deep_op", "description": "Deep schema.", "inputSchema": new_schema},
        source="v2.json",
    )
    report = diff_tools(old_tools, new_tools)
    assert report.inconclusive_count >= 1
    assert any(c.code == "TSD110" and c.severity == "warning" for c in report.changes)
    assert report.exit_code(on_inconclusive="fail") == 3


def test_input_enum_expansion_is_safe() -> None:
    old_schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["success", "failed"]}},
    }
    new_schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["success", "failed", "pending"]}},
    }
    assert diff_schemas(old_schema, new_schema, tool_name="job", direction="input") == []


def test_output_enum_expansion_is_breaking() -> None:
    old_schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["success", "failed"]}},
    }
    new_schema = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["success", "failed", "pending"]}},
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="job", direction="output")
    assert any(
        c.code == "TSD105"
        and c.severity == "breaking"
        and c.json_path == "$.properties.status.enum"
        for c in changes
    )


def test_recursive_ref_constraint_change() -> None:
    def _build(min_len: int) -> dict:
        return {
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "minLength": min_len},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                    "required": ["label"],
                }
            },
            "$ref": "#/$defs/Node",
        }

    changes = diff_schemas(_build(2), _build(8), tool_name="tree", direction="input")
    assert any(
        c.code == "TSD105"
        and c.severity == "breaking"
        and c.json_path == "$.properties.label.minLength"
        for c in changes
    )


def test_unknown_ref_never_reports_safe() -> None:
    old_tools, _ = load_tools_from_data(
        {
            "name": "lookup",
            "description": "Lookup item.",
            "inputSchema": {"type": "object", "properties": {"item": {"$ref": "#/$defs/MissingA"}}},
        },
        source="v1.json",
    )
    new_tools, _ = load_tools_from_data(
        {
            "name": "lookup",
            "description": "Lookup item.",
            "inputSchema": {"type": "object", "properties": {"item": {"$ref": "#/$defs/MissingB"}}},
        },
        source="v2.json",
    )
    report = diff_tools(old_tools, new_tools)
    assert report.inconclusive_count >= 1
    assert report.exit_code(on_inconclusive="fail") == 3


def test_equivalent_schema_reordering() -> None:
    s1 = {
        "type": "object",
        "properties": {"alpha": {"type": "string"}, "beta": {"type": "integer"}},
        "required": ["alpha", "beta"],
    }
    s2 = {
        "type": "object",
        "properties": {"beta": {"type": "integer"}, "alpha": {"type": "string"}},
        "required": ["beta", "alpha"],
    }
    assert diff_schemas(s1, s2, tool_name="reordered", direction="input") == []
    assert diff_schemas(s1, s2, tool_name="reordered", direction="output") == []


def test_boolean_and_integer_enum_distinction() -> None:
    bool_true = {"type": "object", "properties": {"flag": {"enum": [True]}}}
    int_one = {"type": "object", "properties": {"flag": {"enum": [1]}}}
    bool_false = {"type": "object", "properties": {"flag": {"enum": [False]}}}
    int_zero = {"type": "object", "properties": {"flag": {"enum": [0]}}}

    assert any(
        c.code == "TSD105" and c.severity == "breaking"
        for c in diff_schemas(bool_true, int_one, tool_name="flags", direction="input")
    )
    assert any(
        c.code == "TSD105" and c.severity == "breaking"
        for c in diff_schemas(bool_false, int_zero, tool_name="flags", direction="output")
    )
    assert diff_schemas(bool_true, bool_true, tool_name="flags", direction="input") == []


def test_output_added_property_breaks_strict_additional_properties_false() -> None:
    old_schema = {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
        "additionalProperties": False,
    }
    new_schema = {
        "type": "object",
        "properties": {"id": {"type": "string"}, "trace_id": {"type": "string"}},
        "required": ["id"],
        "additionalProperties": False,
    }
    changes = diff_schemas(old_schema, new_schema, tool_name="get_item", direction="output")
    assert any(
        c.code == "TSD105" and c.severity == "breaking" and c.json_path == "$.properties.trace_id"
        for c in changes
    )


@pytest.mark.parametrize(
    "node",
    [
        {"anyOf": [{"type": "string", "enum": ["ok"]}, {"type": "null"}]},
        {"anyOf": [{"type": "string", "const": "ok"}, {"type": "null"}]},
        {"anyOf": [{"type": "string"}, {"type": "null"}], "enum": ["ok"]},
        {"anyOf": [{"$ref": "#/$defs/Value"}, {"type": "null"}]},
        {"anyOf": [{"type": "string"}, {"type": "null"}, {"type": "integer"}]},
    ],
)
def test_nullable_normalization_leaves_other_compositions_untouched(node) -> None:
    assert _normalize_nullable_anyof(node) is node


@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize("old_nullable,new_nullable", [(True, True), (False, True), (True, False)])
def test_nullable_diff_cli_exit_codes(tmp_path, capsys, direction, old_nullable, new_nullable):
    value = {
        "type": "object",
        "properties": {"label": {"type": "string"}},
        "required": ["label"],
    }
    old_value = {**value, "type": ["object", "null"]} if old_nullable else value
    new_value = {"anyOf": [{"type": "null"}, value]} if new_nullable else value
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    for path, field in zip(paths, [old_value, new_value], strict=True):
        path.write_text(json.dumps({
            "name": "example",
            "inputSchema": {"type": "object", "properties": {"result": field}},
        }), encoding="utf-8")
    breaking = old_nullable and not new_nullable if direction == "input" else (
        new_nullable and not old_nullable
    )
    code = main(["diff", *map(str, paths), "--targets", "", "--direction", direction,
                 "--format", "json", "--on-inconclusive", "fail"])
    payload = json.loads(capsys.readouterr().out)
    assert code == int(breaking)
    assert payload["summary"]["breaking"] == int(breaking)
    assert payload["summary"]["inconclusive"] == 0
