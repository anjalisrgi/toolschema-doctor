"""Context-window token cost and structural complexity analysis for tool schemas."""

from __future__ import annotations

import json
import math
from typing import Any

from toolschema_doctor.models import ToolBudget, ToolSpec


def estimate_tokens(text: str) -> int:
    """Estimate LLM token count without external tokenizer dependencies.

    Uses a calibrated JSON/prose heuristic (~3.8 characters per token) so budgets
    stay deterministic across Python environments with zero network downloads.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 3.8))


def measure_schema_stats(node: Any, depth: int = 0) -> tuple[int, int]:
    """Return ``(total_property_count, max_depth)`` across a JSON Schema tree."""
    if not isinstance(node, dict):
        return 0, depth

    prop_count = 0
    max_depth = depth

    props = node.get("properties")
    if isinstance(props, dict):
        prop_count += len(props)
        for child in props.values():
            child_props, child_depth = measure_schema_stats(child, depth + 1)
            prop_count += child_props
            if child_depth > max_depth:
                max_depth = child_depth

    for key in ("items", "additionalProperties"):
        child = node.get(key)
        if isinstance(child, dict):
            child_props, child_depth = measure_schema_stats(child, depth + 1)
            prop_count += child_props
            if child_depth > max_depth:
                max_depth = child_depth

    # Older drafts use an items array for tuples. In 2020-12, prefixItems
    # describes the tuple and items can still describe its trailing elements.
    for key in ("items", "prefixItems", "anyOf", "oneOf", "allOf"):
        variants = node.get(key)
        if isinstance(variants, list):
            for variant in variants:
                if key == "prefixItems" and not isinstance(variant, dict):
                    continue
                child_props, child_depth = measure_schema_stats(variant, depth + 1)
                prop_count += child_props
                if child_depth > max_depth:
                    max_depth = child_depth

    defs = node.get("$defs") or node.get("definitions")
    if isinstance(defs, dict):
        for child in defs.values():
            child_props, _ = measure_schema_stats(child, depth)
            prop_count += child_props

    return prop_count, max_depth


def compute_tool_budget(tool: ToolSpec) -> ToolBudget:
    """Compute token footprint and structural metrics for a single ``ToolSpec``."""
    desc_tokens = estimate_tokens(tool.description)
    schema_json = json.dumps(tool.schema, separators=(",", ":"), sort_keys=True)
    schema_tokens = estimate_tokens(schema_json)
    name_tokens = estimate_tokens(tool.name) + 6  # wrapper JSON overhead
    prop_count, max_depth = measure_schema_stats(tool.schema)
    return ToolBudget(
        name=tool.name,
        source=tool.source,
        total_tokens=name_tokens + desc_tokens + schema_tokens,
        description_tokens=desc_tokens,
        schema_tokens=schema_tokens,
        property_count=prop_count,
        max_depth=max_depth,
    )
