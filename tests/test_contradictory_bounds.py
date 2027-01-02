"""Tests for contradictory schema bound detection (TSD013)."""

from __future__ import annotations

from typing import Any

import pytest

from toolschema_doctor import ToolSpec, audit_tools


def _audit_param(schema: dict[str, Any], targets: tuple[str, ...] = ("mcp",)):
    tool = ToolSpec(
        name="check_bounds",
        description="Validate numeric, string, and array bound constraints.",
        schema={
            "type": "object",
            "properties": {"value": schema},
            "required": ["value"],
            "additionalProperties": False,
        },
        source="bounds.json",
        source_format="mcp",
    )
    return audit_tools([tool], targets=targets)


@pytest.mark.parametrize(
    ("schema", "expected_fragment"),
    [
        ({"type": "string", "minLength": 10, "maxLength": 5, "description": "s"}, "minLength"),
        ({"type": "integer", "minimum": 100, "maximum": 10, "description": "i"}, "minimum"),
        (
            {"type": "number", "exclusiveMinimum": 5, "maximum": 5, "description": "n"},
            "exclusiveMinimum",
        ),
        (
            {"type": "number", "minimum": 5, "exclusiveMaximum": 5, "description": "n"},
            "exclusiveMaximum",
        ),
        (
            {
                "type": "number",
                "exclusiveMinimum": 5,
                "exclusiveMaximum": 5,
                "description": "n",
            },
            "exclusiveMinimum",
        ),
        ({"type": "array", "minItems": 4, "maxItems": 2, "description": "a"}, "minItems"),
        (
            {"type": "object", "minProperties": 5, "maxProperties": 2, "description": "o"},
            "minProperties (5) > maxProperties (2)",
        ),
    ],
)
def test_contradictory_bounds_emit_tsd013(
    schema: dict[str, Any], expected_fragment: str
) -> None:
    report = _audit_param(schema)
    tsd013 = [d for d in report.diagnostics if d.code == "TSD013"]
    assert len(tsd013) == 1
    diag = tsd013[0]
    assert diag.severity == "error"
    assert diag.target == "general"
    assert diag.json_path == "$.properties.value"
    assert expected_fragment in diag.message
    assert report.exit_code() == 1


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "minLength": 5, "maxLength": 5, "description": "equal lengths"},
        {"type": "integer", "minimum": 5, "maximum": 5, "description": "equal inclusive"},
        {"type": "array", "minItems": 2, "maxItems": 2, "description": "equal items"},
        {"type": "object", "minProperties": 2, "maxProperties": 2, "description": "o"},
        {"type": "object", "minProperties": 1, "maxProperties": 2, "description": "o"},
        {"type": "object", "minProperties": True, "maxProperties": 0, "description": "o"},
        {"type": "object", "minProperties": 2, "maxProperties": False, "description": "o"},
        {"type": "object", "minProperties": "5", "maxProperties": 2, "description": "o"},
        {"type": "object", "minProperties": 5, "maxProperties": "2", "description": "o"},
        {"type": "number", "exclusiveMinimum": 5, "maximum": 6, "description": "valid range"},
        {"type": "number", "minimum": True, "maximum": False, "description": "booleans ignored"},
        {"type": "string", "minLength": True, "maxLength": False, "description": "bool length"},
        {"type": "array", "minItems": True, "maxItems": False, "description": "bool items"},
        {"type": "number", "minimum": "10", "maximum": "2", "description": "non-numeric ignored"},
    ],
)
def test_valid_or_non_numeric_bounds_do_not_emit_tsd013(schema: dict[str, Any]) -> None:
    report = _audit_param(schema)
    assert not [d for d in report.diagnostics if d.code == "TSD013"]
    assert report.exit_code() == 0
