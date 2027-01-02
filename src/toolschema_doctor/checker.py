"""Cross-provider schema checker for OpenAI Strict Mode, Gemini, Claude, and MCP."""

from __future__ import annotations

import difflib
import re
from typing import Any

from toolschema_doctor.budget import compute_tool_budget
from toolschema_doctor.models import (
    ALL_TARGETS,
    DEFAULT_MAX_TOOL_TOKENS,
    DEFAULT_MAX_TOTAL_TOKENS,
    AuditReport,
    Diagnostic,
    ToolBudget,
    ToolSpec,
)

_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

_OPENAI_STRICT_DISALLOWED_KEYWORDS = frozenset(
    {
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
        "if",
        "then",
        "else",
        "not",
        "unevaluatedProperties",
    }
)

_GEMINI_UNSUPPORTED_KEYWORDS = frozenset(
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
        "const",
        "oneOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
    }
)


def _resolve_json_pointer(root: dict[str, Any], ref: str) -> Any | None:
    """Resolve an internal JSON Pointer reference like ``#/$defs/Foo``."""
    if not ref.startswith("#/"):
        return None
    curr: Any = root
    for token in ref[2:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(curr, dict) and key in curr:
            curr = curr[key]
        elif isinstance(curr, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            # Longer tokens cannot be in bounds; avoid converting arbitrarily large integers.
            if len(key) > len(str(len(curr))) or (index := int(key)) >= len(curr):
                return None
            curr = curr[index]
        else:
            return None
    return curr


def _nearest_ref_suggestions(root: dict[str, Any], ref: str) -> list[str]:
    """Nearest existing ``#/$defs`` or ``#/definitions`` targets for a mistyped ref."""
    parts = ref[2:].split("/") if ref.startswith("#/") else []
    if len(parts) != 2 or parts[0] not in ("$defs", "definitions"):
        return []
    section = root.get(parts[0])
    if not isinstance(section, dict):
        return []
    name = parts[1].replace("~1", "/").replace("~0", "~")
    close = difflib.get_close_matches(name, list(section), n=3, cutoff=0.6)
    return [f"#/{parts[0]}/{match}" for match in close]


def _suggestion_suffix(root: dict[str, Any], ref: str) -> str:
    suggestions = _nearest_ref_suggestions(root, ref)
    if not suggestions:
        return ""
    listed = ", ".join(repr(item) for item in suggestions)
    return f"; did you mean {listed}?"


def _is_bound_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _check_contradictory_bounds(
    node: dict[str, Any],
    path: str,
    tool: ToolSpec,
    diags: list[Diagnostic],
) -> None:
    """Emit TSD013 when numeric, length, or item-count bounds on one node contradict."""
    pairs = (
        ("minLength", "maxLength", False),
        ("minItems", "maxItems", False),
        ("minimum", "maximum", False),
        ("exclusiveMinimum", "maximum", True),
        ("minimum", "exclusiveMaximum", True),
        ("exclusiveMinimum", "exclusiveMaximum", True),
    )
    for lo_key, hi_key, strict in pairs:
        if lo_key not in node or hi_key not in node:
            continue
        lo, hi = node[lo_key], node[hi_key]
        if not (_is_bound_number(lo) and _is_bound_number(hi)):
            continue
        contradicts = lo >= hi if strict else lo > hi
        if contradicts:
            op = ">=" if strict else ">"
            diags.append(
                Diagnostic(
                    code="TSD013",
                    severity="error",
                    target="general",
                    tool_name=tool.name,
                    json_path=path,
                    message=(
                        f"Contradictory bounds: {lo_key} ({lo}) {op} {hi_key} ({hi}) "
                        "makes the schema unsatisfiable"
                    ),
                    source=tool.source,
                )
            )


def _walk_schema_node(
    node: Any,
    root: dict[str, Any],
    path: str,
    depth: int,
    *,
    tool: ToolSpec,
    targets: tuple[str, ...],
    seen_refs: frozenset[str],
    state: dict[str, Any],
    diags: list[Diagnostic],
) -> None:
    if not isinstance(node, dict):
        return

    if depth > state["max_depth"]:
        state["max_depth"] = depth

    if not node:
        if "mcp" in targets and path == "$":
            diags.append(
                Diagnostic(
                    code="TSD012",
                    severity="warning",
                    target="mcp",
                    tool_name=tool.name,
                    json_path=path,
                    message="Empty {} parameter schema gives the model zero parameter guidance",
                    source=tool.source,
                )
            )
        return

    # Follow and validate internal $ref
    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            diags.append(
                Diagnostic(
                    code="TSD008",
                    severity="error",
                    target="general",
                    tool_name=tool.name,
                    json_path=f"{path}.$ref",
                    message=f"External or invalid $ref {ref!r} cannot be resolved statically",
                    source=tool.source,
                )
            )
        elif ref in seen_refs:
            diags.append(
                Diagnostic(
                    code="TSD008",
                    severity="error",
                    target="general",
                    tool_name=tool.name,
                    json_path=f"{path}.$ref",
                    message=f"Circular $ref detected ({ref})",
                    source=tool.source,
                )
            )
        else:
            target_node = _resolve_json_pointer(root, ref)
            if target_node is None:
                diags.append(
                    Diagnostic(
                        code="TSD008",
                        severity="error",
                        target="general",
                        tool_name=tool.name,
                        json_path=f"{path}.$ref",
                        message=f"Unresolved internal $ref target {ref!r}"
                        + _suggestion_suffix(root, ref),
                        source=tool.source,
                    )
                )
            else:
                _walk_schema_node(
                    target_node,
                    root,
                    path,
                    depth,
                    tool=tool,
                    targets=targets,
                    seen_refs=seen_refs | {ref},
                    state=state,
                    diags=diags,
                )

        if "gemini" in targets:
            diags.append(
                Diagnostic(
                    code="TSD006",
                    severity="error",
                    target="gemini",
                    tool_name=tool.name,
                    json_path=f"{path}.$ref",
                    message="Gemini FunctionDeclaration requires $ref/$defs to be inlined",
                    source=tool.source,
                    fixable=True,
                )
            )

    # Check target-specific unsupported keywords
    if "gemini" in targets:
        for kw in sorted(_GEMINI_UNSUPPORTED_KEYWORDS):
            if kw in node and kw != "$ref":
                diags.append(
                    Diagnostic(
                        code="TSD006",
                        severity="error",
                        target="gemini",
                        tool_name=tool.name,
                        json_path=f"{path}.{kw}",
                        message=f"Gemini rejects JSON Schema keyword '{kw}'",
                        source=tool.source,
                        fixable=True,
                    )
                )
        if isinstance(node.get("type"), list):
            diags.append(
                Diagnostic(
                    code="TSD006",
                    severity="error",
                    target="gemini",
                    tool_name=tool.name,
                    json_path=f"{path}.type",
                    message=(
                        f"Gemini does not accept array type {node['type']!r}; "
                        "use single type + nullable: true"
                    ),
                    source=tool.source,
                    fixable=True,
                )
            )

    if "openai-strict" in targets:
        for kw in sorted(_OPENAI_STRICT_DISALLOWED_KEYWORDS):
            if kw in node:
                diags.append(
                    Diagnostic(
                        code="TSD006",
                        severity="error",
                        target="openai-strict",
                        tool_name=tool.name,
                        json_path=f"{path}.{kw}",
                        message=f"OpenAI strict mode rejects JSON Schema keyword '{kw}'",
                        source=tool.source,
                        fixable=True,
                    )
                )

    # Enum checks
    if "enum" in node:
        enum_vals = node["enum"]
        if not isinstance(enum_vals, list) or len(enum_vals) == 0:
            diags.append(
                Diagnostic(
                    code="TSD010",
                    severity="warning",
                    target="general",
                    tool_name=tool.name,
                    json_path=f"{path}.enum",
                    message="Enum must be a non-empty list of allowed values",
                    source=tool.source,
                )
            )
        else:
            state["enum_values"] += len(enum_vals)
            types_present = {type(v).__name__ for v in enum_vals}
            if len(types_present) > 1:
                diags.append(
                    Diagnostic(
                        code="TSD010",
                        severity="warning",
                        target="general",
                        tool_name=tool.name,
                        json_path=f"{path}.enum",
                        message=(
                        f"Mixed enum value types ({sorted(types_present)}) "
                        "degrade provider reliability"
                    ),
                        source=tool.source,
                    )
                )

    _check_contradictory_bounds(node, path, tool, diags)

    # Claude root check
    node_type = node.get("type")
    if path == "$" and "claude" in targets and node_type != "object":
        diags.append(
            Diagnostic(
                code="TSD006",
                severity="error",
                target="claude",
                tool_name=tool.name,
                json_path=path,
                message="Claude input_schema root must have \"type\": \"object\"",
                source=tool.source,
                fixable=True,
            )
        )

    # Object rules (OpenAI strict & Gemini empty object)
    is_object = node_type == "object" or (
        isinstance(node_type, list) and "object" in node_type
    ) or "properties" in node
    if is_object:
        props = node.get("properties")
        if not isinstance(props, dict) or len(props) == 0:
            if "gemini" in targets:
                diags.append(
                    Diagnostic(
                        code="TSD007",
                        severity="error",
                        target="gemini",
                        tool_name=tool.name,
                        json_path=path,
                        message="Gemini rejects object schemas without non-empty 'properties'",
                        source=tool.source,
                    )
                )
        else:
            state["property_count"] += len(props)
            if "openai-strict" in targets:
                if node.get("additionalProperties") is not False:
                    diags.append(
                        Diagnostic(
                            code="TSD004",
                            severity="error",
                            target="openai-strict",
                            tool_name=tool.name,
                            json_path=path,
                            message=(
                                'OpenAI strict mode requires "additionalProperties": false '
                                "on every object"
                            ),
                            source=tool.source,
                            fixable=True,
                        )
                    )
                req = set(node.get("required") or [])
                missing_req = sorted(k for k in props if k not in req)
                if missing_req:
                    diags.append(
                        Diagnostic(
                            code="TSD005",
                            severity="error",
                            target="openai-strict",
                            tool_name=tool.name,
                            json_path=f"{path}.required",
                            message=(
                                "OpenAI strict mode requires all properties in 'required' "
                                f"(missing: {', '.join(missing_req)})"
                            ),
                            source=tool.source,
                            fixable=True,
                        )
                    )

            for prop_name, prop_schema in props.items():
                prop_path = f"{path}.properties.{prop_name}"
                if (
                    isinstance(prop_schema, dict)
                    and not (prop_schema.get("description") or "").strip()
                    and "$ref" not in prop_schema
                ):
                    diags.append(
                        Diagnostic(
                            code="TSD003",
                            severity="warning",
                            target="general",
                            tool_name=tool.name,
                            json_path=prop_path,
                            message=f"Parameter '{prop_name}' has no 'description'",
                            source=tool.source,
                        )
                    )
                _walk_schema_node(
                    prop_schema,
                    root,
                    prop_path,
                    depth + 1,
                    tool=tool,
                    targets=targets,
                    seen_refs=seen_refs,
                    state=state,
                    diags=diags,
                )

    items = node.get("items")
    if isinstance(items, dict):
        _walk_schema_node(
            items,
            root,
            f"{path}.items",
            depth + 1,
            tool=tool,
            targets=targets,
            seen_refs=seen_refs,
            state=state,
            diags=diags,
        )

    for comb in ("anyOf", "oneOf", "allOf"):
        variants = node.get(comb)
        if isinstance(variants, list):
            for idx, variant in enumerate(variants):
                _walk_schema_node(
                    variant,
                    root,
                    f"{path}.{comb}[{idx}]",
                    depth + 1,
                    tool=tool,
                    targets=targets,
                    seen_refs=seen_refs,
                    state=state,
                    diags=diags,
                )


def audit_tool(
    tool: ToolSpec,
    *,
    targets: tuple[str, ...] = ALL_TARGETS,
    max_tool_tokens: int = DEFAULT_MAX_TOOL_TOKENS,
) -> tuple[list[Diagnostic], ToolBudget]:
    """Audit one ``ToolSpec`` against requested providers and measure its token budget."""
    diags: list[Diagnostic] = []

    if not tool.name or not _TOOL_NAME_RE.match(tool.name):
        diags.append(
            Diagnostic(
                code="TSD002",
                severity="error",
                target="general",
                tool_name=tool.name or "<unnamed>",
                json_path="$.name",
                message=(
                    f"Tool name {tool.name!r} must match ^[a-zA-Z0-9_-]{{1,64}}$ "
                    "for cross-provider compatibility"
                ),
                source=tool.source,
            )
        )

    desc = tool.description.strip()
    if not desc:
        diags.append(
            Diagnostic(
                code="TSD003",
                severity="warning",
                target="general",
                tool_name=tool.name,
                json_path="$.description",
                message="Tool is missing a description",
                source=tool.source,
            )
        )
    elif len(desc) < 10:
        diags.append(
            Diagnostic(
                code="TSD012",
                severity="warning",
                target="general",
                tool_name=tool.name,
                json_path="$.description",
                message=(
                    f"Tool description is very short ({len(desc)} chars); "
                    "expand usage guidance"
                ),
                source=tool.source,
            )
        )

    state: dict[str, Any] = {"max_depth": 0, "property_count": 0, "enum_values": 0}
    _walk_schema_node(
        tool.schema,
        tool.schema,
        "$",
        0,
        tool=tool,
        targets=targets,
        seen_refs=frozenset(),
        state=state,
        diags=diags,
    )

    if state["max_depth"] > 5:
        diags.append(
            Diagnostic(
                code="TSD009",
                severity="error" if "openai-strict" in targets else "warning",
                target="openai-strict" if "openai-strict" in targets else "general",
                tool_name=tool.name,
                json_path="$",
                message=f"Schema nesting depth {state['max_depth']} exceeds 5 levels",
                source=tool.source,
            )
        )
    if state["property_count"] > 100:
        diags.append(
            Diagnostic(
                code="TSD009",
                severity="warning",
                target="openai-strict" if "openai-strict" in targets else "general",
                tool_name=tool.name,
                json_path="$",
                message=(
                    f"Total property count {state['property_count']} exceeds 100 "
                    "(OpenAI strict limit)"
                ),
                source=tool.source,
            )
        )
    if state["enum_values"] > 500:
        diags.append(
            Diagnostic(
                code="TSD009",
                severity="warning",
                target="openai-strict" if "openai-strict" in targets else "general",
                tool_name=tool.name,
                json_path="$",
                message=f"Total enum values {state['enum_values']} exceeds 500",
                source=tool.source,
            )
        )

    budget = compute_tool_budget(tool)
    if budget.total_tokens > max_tool_tokens:
        diags.append(
            Diagnostic(
                code="TSD011",
                severity="warning",
                target="budget",
                tool_name=tool.name,
                json_path="$",
                message=(
                    f"Tool schema consumes ~{budget.total_tokens} tokens "
                    f"(exceeds per-tool budget of {max_tool_tokens})"
                ),
                source=tool.source,
            )
        )

    return diags, budget


def audit_tools(
    tools: list[ToolSpec],
    *,
    targets: tuple[str, ...] = ALL_TARGETS,
    max_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    max_tool_tokens: int = DEFAULT_MAX_TOOL_TOKENS,
    initial_diagnostics: list[Diagnostic] | None = None,
) -> AuditReport:
    """Audit a collection of tools, including cross-tool collisions and total token budget."""
    diags: list[Diagnostic] = list(initial_diagnostics or [])
    budgets: list[ToolBudget] = []

    seen_exact: dict[str, str] = {}
    seen_canonical: dict[str, str] = {}

    for tool in tools:
        t_diags, budget = audit_tool(
            tool, targets=targets, max_tool_tokens=max_tool_tokens
        )
        diags.extend(t_diags)
        budgets.append(budget)

        if tool.name:
            if tool.name in seen_exact:
                diags.append(
                    Diagnostic(
                        code="TSD002",
                        severity="error",
                        target="general",
                        tool_name=tool.name,
                        json_path="$.name",
                        message=(
                        f"Duplicate tool name {tool.name!r} "
                        f"(first seen in {seen_exact[tool.name]})"
                    ),
                        source=tool.source,
                    )
                )
            else:
                seen_exact[tool.name] = tool.source
                canonical = tool.name.lower().replace("-", "_")
                if canonical in seen_canonical and seen_canonical[canonical] != tool.name:
                    diags.append(
                        Diagnostic(
                            code="TSD002",
                            severity="warning",
                            target="general",
                            tool_name=tool.name,
                            json_path="$.name",
                            message=(
                                f"Tool name {tool.name!r} collides semantically with "
                                f"{seen_canonical[canonical]!r}"
                            ),
                            source=tool.source,
                        )
                    )
                else:
                    seen_canonical[canonical] = tool.name

    report = AuditReport(
        tools=tools,
        diagnostics=diags,
        budgets=budgets,
        targets=targets,
        max_tokens=max_tokens,
    )
    if report.total_tokens > max_tokens:
        report.diagnostics.append(
            Diagnostic(
                code="TSD011",
                severity="warning",
                target="budget",
                tool_name="<toolset>",
                json_path="$",
                message=(
                    f"Combined toolset consumes ~{report.total_tokens} tokens "
                    f"(exceeds budget of {max_tokens} tokens across {len(tools)} tool(s))"
                ),
                source="<toolset>",
            )
        )
    # Include both caller-supplied diagnostics and the combined budget warning.
    severity_rank = {"error": 0, "warning": 1, "info": 2}
    report.diagnostics.sort(
        key=lambda d: (
            severity_rank[d.severity],
            d.tool_name,
            d.json_path,
            d.code,
            d.message,
            d.target,
            d.source,
            d.fixable,
        )
    )
    return report
