"""Local JSON Pointer references can traverse both objects and arrays."""

import pytest

from toolschema_doctor import audit_tools, load_tools_from_data
from toolschema_doctor.checker import _resolve_json_pointer


def test_array_refs_resolve_in_audit() -> None:
    schema = {
        "type": "object",
        "properties": {
            "first": {"$ref": "#/$defs/a~1b~0c/anyOf/0"},
            "second": {"$ref": "#/prefixItems/1"},
        },
        "$defs": {"a/b~c": {"anyOf": [{"type": "boolean"}]}},
        "prefixItems": [{"type": "integer"}, {"type": "string"}],
    }
    tools, diagnostics = load_tools_from_data(
        {"name": "probe", "description": "Check array references.", "inputSchema": schema},
        source="test.json",
    )
    assert not diagnostics
    assert not [d for d in audit_tools(tools, targets=("mcp",)).diagnostics if d.code == "TSD008"]
    assert _resolve_json_pointer(schema, "#/prefixItems/1") == {"type": "string"}


@pytest.mark.parametrize(
    "token", ["-1", "01", "abc", "2", "-", "", "+1", "١", pytest.param("9" * 5000, id="huge")]
)
def test_invalid_tokens_do_not_index_arrays(token: str) -> None:
    assert _resolve_json_pointer({"array": [10, 20]}, f"#/array/{token}") is None


def test_digit_like_object_key_is_not_an_array_index() -> None:
    assert _resolve_json_pointer({"01": "literal key"}, "#/01") == "literal key"
