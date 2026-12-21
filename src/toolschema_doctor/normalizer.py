"""Schema normalization/compiler for OpenAI Strict Mode, Gemini, Claude, and MCP."""

from __future__ import annotations

import copy
from typing import Any

from toolschema_doctor.models import ToolSpec

_GEMINI_STRIP_KEYS = frozenset(
    {
        "$schema",
        "$id",
        "$comment",
        "$defs",
        "definitions",
        "$ref",
        "additionalProperties",
        "default",
        "examples",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "patternProperties",
        "unevaluatedProperties",
        "title",
    }
)

_OPENAI_STRICT_STRIP_KEYS = frozenset(
    {
        "$schema",
        "$id",
        "$comment",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "patternProperties",
        "uniqueItems",
        "minItems",
        "maxItems",
        "contains",
        "dependentSchemas",
        "dependentRequired",
        "unevaluatedProperties",
        "default",
    }
)


def _resolve_pointer(root: dict[str, Any], ref: str) -> Any | None:
    if not ref.startswith("#/"):
        return None
    curr: Any = root
    for token in ref[2:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(curr, dict) and key in curr:
            curr = curr[key]
        else:
            return None
    return curr


def _inline_refs(node: Any, root: dict[str, Any], seen: frozenset[str]) -> Any:
    if isinstance(node, list):
        return [_inline_refs(item, root, seen) for item in node]
    if not isinstance(node, dict):
        return node

    out = dict(node)
    ref = out.pop("$ref", None)
    if isinstance(ref, str) and ref not in seen:
        resolved = _resolve_pointer(root, ref)
        if isinstance(resolved, dict):
            expanded = _inline_refs(resolved, root, seen | {ref})
            if isinstance(expanded, dict):
                merged = dict(expanded)
                merged.update(out)
                out = merged

    result: dict[str, Any] = {}
    for k, v in out.items():
        if k in ("$defs", "definitions"):
            continue
        result[k] = _inline_refs(v, root, seen)
    return result


def _make_openai_nullable(schema: dict[str, Any]) -> dict[str, Any]:
    """Wrap a property schema as nullable while keeping OpenAI strict structure valid."""
    t = schema.get("type")
    if t == "object" or "properties" in schema:
        return {"anyOf": [schema, {"type": "null"}]}
    if isinstance(t, str):
        if t == "null":
            return schema
        updated = dict(schema)
        updated["type"] = [t, "null"]
        return updated
    if isinstance(t, list):
        if "null" in t:
            return schema
        updated = dict(schema)
        updated["type"] = [*t, "null"]
        return updated
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        if any(isinstance(v, dict) and v.get("type") == "null" for v in schema["anyOf"]):
            return schema
        updated = dict(schema)
        updated["anyOf"] = [*schema["anyOf"], {"type": "null"}]
        return updated
    return {"anyOf": [schema, {"type": "null"}]}


def _transform_openai_strict(node: Any) -> Any:
    if isinstance(node, list):
        return [_transform_openai_strict(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {
        k: _transform_openai_strict(v)
        for k, v in node.items()
        if k not in _OPENAI_STRICT_STRIP_KEYS
    }

    node_type = out.get("type")
    if node_type == "object" or "properties" in out:
        props = out.get("properties")
        if not isinstance(props, dict):
            props = {}
            out["properties"] = props
        existing_req = set(out.get("required") or [])
        new_props: dict[str, Any] = {}
        new_req: list[str] = []
        for name, prop_schema in props.items():
            transformed = _transform_openai_strict(prop_schema)
            if name not in existing_req and isinstance(transformed, dict):
                transformed = _make_openai_nullable(transformed)
            new_props[name] = transformed
            new_req.append(name)
        out["properties"] = new_props
        out["required"] = new_req
        out["additionalProperties"] = False

    return out


def _transform_gemini(node: Any) -> Any:
    if isinstance(node, list):
        return [_transform_gemini(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {
        k: _transform_gemini(v)
        for k, v in node.items()
        if k not in _GEMINI_STRIP_KEYS
    }

    if "const" in out:
        const_val = out.pop("const")
        out.setdefault("enum", [const_val])

    if isinstance(out.get("type"), list):
        types = [t for t in out["type"] if t != "null"]
        has_null = "null" in out["type"]
        if types:
            out["type"] = types[0]
        if has_null:
            out["nullable"] = True

    for comb in ("anyOf", "oneOf"):
        variants = out.get(comb)
        if isinstance(variants, list):
            non_null = [
                v
                for v in variants
                if not (isinstance(v, dict) and v.get("type") == "null")
            ]
            has_null = len(non_null) < len(variants)
            if len(non_null) == 1 and isinstance(non_null[0], dict):
                out.pop(comb, None)
                merged = dict(non_null[0])
                merged.update(out)
                if has_null:
                    merged["nullable"] = True
                out = merged

    return out


def _transform_claude_or_mcp(node: Any, *, is_root: bool = False) -> Any:
    if not isinstance(node, dict):
        return node
    out = {k: v for k, v in node.items() if k != "$schema"}
    if is_root and "type" not in out and "properties" in out:
        out["type"] = "object"
    return out


def normalize_schema(schema: dict[str, Any], *, target: str) -> dict[str, Any]:
    """Normalize a JSON Schema for a specific provider target."""
    expanded = _inline_refs(copy.deepcopy(schema), schema, frozenset())
    if target == "openai-strict":
        return _transform_openai_strict(expanded)
    if target == "gemini":
        return _transform_gemini(expanded)
    if target in ("claude", "mcp"):
        return _transform_claude_or_mcp(expanded, is_root=True)
    raise ValueError(f"Unsupported normalization target: {target!r}")


def normalize_tool(tool: ToolSpec, *, target: str) -> dict[str, Any]:
    """Export a ``ToolSpec`` normalized into the native wrapper shape for ``target``."""
    schema = normalize_schema(tool.schema, target=target)
    if target == "openai-strict":
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "strict": True,
                "parameters": schema,
            },
        }
    if target == "gemini":
        decl: dict[str, Any] = {
            "name": tool.name,
            "description": tool.description,
        }
        if schema:
            decl["parameters"] = schema
        return decl
    if target == "claude":
        return {
            "name": tool.name,
            "description": tool.description,
            "input_schema": schema,
        }
    if target == "mcp":
        return {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": schema,
        }
    raise ValueError(f"Unsupported target: {target!r}")
