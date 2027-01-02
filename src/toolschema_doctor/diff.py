"""Backwards-compatibility and breaking-change regression diffing for AI tool schemas."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from toolschema_doctor._diff_models import (
    ChangeSeverity,
    DiffDirection,
    OnInconclusivePolicy,
    SchemaChange,
    SchemaDiffReport,
)
from toolschema_doctor._diff_rules import (
    _check_constraint_changes,
    _check_enum_changes,
    _check_structured_anyof,
    _extract_type_info,
    _normalize_nullable_anyof,
    _types_compatible,
)
from toolschema_doctor.budget import compute_tool_budget
from toolschema_doctor.checker import _resolve_json_pointer, _suggestion_suffix, audit_tools
from toolschema_doctor.models import ALL_TARGETS, ToolSpec

_MAX_DIFF_DEPTH = 64

__all__ = [
    "ChangeSeverity",
    "DiffDirection",
    "OnInconclusivePolicy",
    "SchemaChange",
    "SchemaDiffReport",
    "diff_schemas",
    "diff_tools",
]


def _deref(
    node: Any,
    root: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], tuple[str, ...], str | None]:
    """Resolve local JSON Pointer ``$ref`` targets with ref-chain and missing-ref tracking."""
    if not isinstance(node, dict):
        return {}, (), None
    current = node
    refs: list[str] = []
    local_seen = set(seen)
    while isinstance(current, dict) and "$ref" in current:
        ref = current["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return current, tuple(refs), str(ref)
        refs.append(ref)
        if ref in local_seen:
            return current, tuple(refs), None
        local_seen.add(ref)
        resolved = _resolve_json_pointer(root, ref)
        if not isinstance(resolved, dict):
            return current, tuple(refs), ref
        merged = dict(resolved)
        for k, v in current.items():
            if k != "$ref":
                merged[k] = v
        current = merged
    return current if isinstance(current, dict) else {}, tuple(refs), None


def _validate_max_depth(max_depth: int) -> None:
    if not isinstance(max_depth, int) or isinstance(max_depth, bool):
        raise TypeError("max_depth must be an integer")
    if not 0 <= max_depth <= _MAX_DIFF_DEPTH:
        raise ValueError(f"max_depth must be between 0 and {_MAX_DIFF_DEPTH}")


def _diff_node(
    old_raw: dict[str, Any],
    new_raw: dict[str, Any],
    old_root: dict[str, Any],
    new_root: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
    max_depth: int,
    visited: frozenset[tuple[Any, Any]] = frozenset(),
    depth: int = 0,
) -> None:
    if depth > max_depth:
        changes.append(
            SchemaChange(
                code="TSD110",
                severity="warning",
                tool_name=tool_name,
                json_path=path,
                message=(
                    "Maximum comparison depth exceeded. "
                    "Compatibility could not be determined."
                ),
            )
        )
        return

    old, old_refs, old_missing_ref = _deref(old_raw, old_root)
    new, new_refs, new_missing_ref = _deref(new_raw, new_root)

    visit_key: tuple[Any, Any] = (
        old_refs[0] if old_refs else id(old_raw),
        new_refs[0] if new_refs else id(new_raw),
    )
    if (old_refs or new_refs) and visit_key in visited:
        return
    next_visited = visited | {visit_key} if (old_refs or new_refs) else visited

    if old_missing_ref or new_missing_ref:
        missing = old_missing_ref or new_missing_ref
        changes.append(
            SchemaChange(
                code="TSD110",
                severity="warning",
                tool_name=tool_name,
                json_path=f"{path}.$ref",
                message=(
                    f"Unresolvable '$ref' ({missing!r})"
                    + _suggestion_suffix(old_root if old_missing_ref else new_root, missing)
                    + "; contract compatibility is uncertain"
                ),
                old_value=old_missing_ref,
                new_value=new_missing_ref,
            )
        )
        return

    old = _normalize_nullable_anyof(old)
    new = _normalize_nullable_anyof(new)

    old_types, old_unknown = _extract_type_info(old)
    new_types, new_unknown = _extract_type_info(new)
    if old_unknown or new_unknown:
        if old != new:
            changes.append(
                SchemaChange(
                    code="TSD110",
                    severity="warning",
                    tool_name=tool_name,
                    json_path=path,
                    message=(
                        "Schema uses unsupported composition keywords (oneOf/allOf/not) "
                        "or dynamic subschemas; contract compatibility is uncertain"
                    ),
                    old_value=old,
                    new_value=new,
                )
            )
    else:
        if not _types_compatible(old_types, new_types, direction=direction):
            verb = (
                "widened or changed on output"
                if direction == "output"
                else "narrowed or changed"
            )
            old_sorted = sorted(old_types)
            new_sorted = sorted(new_types)
            changes.append(
                SchemaChange(
                    code="TSD104",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.type",
                    message=f"Parameter type {verb} from {old_sorted} to {new_sorted}",
                    old_value=old_sorted,
                    new_value=new_sorted,
                )
            )
        _check_structured_anyof(
            old,
            new,
            old_root,
            new_root,
            tool_name=tool_name,
            path=path,
            direction=direction,
            changes=changes,
        )

    _check_enum_changes(
        old, new, tool_name=tool_name, path=path, direction=direction, changes=changes
    )
    _check_constraint_changes(
        old, new, tool_name=tool_name, path=path, direction=direction, changes=changes
    )

    old_props = old.get("properties") if isinstance(old.get("properties"), dict) else {}
    new_props = new.get("properties") if isinstance(new.get("properties"), dict) else {}
    old_req = set(old.get("required") or [])
    new_req = set(new.get("required") or [])

    for prop_name in sorted(old_props):
        prop_path = f"{path}.properties.{prop_name}"
        if prop_name not in new_props:
            changes.append(
                SchemaChange(
                    code="TSD102",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=prop_path,
                    message=f"Removed property '{prop_name}'",
                    old_value=old_props[prop_name],
                    new_value=None,
                )
            )
            continue

        if direction == "input" and prop_name not in old_req and prop_name in new_req:
            changes.append(
                SchemaChange(
                    code="TSD103",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.required",
                    message=f"Optional property '{prop_name}' became required",
                    old_value=False,
                    new_value=True,
                )
            )
        elif direction == "output" and prop_name in old_req and prop_name not in new_req:
            changes.append(
                SchemaChange(
                    code="TSD103",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.required",
                    message=f"Required output property '{prop_name}' became optional",
                    old_value=True,
                    new_value=False,
                )
            )

        _diff_node(
            old_props[prop_name],
            new_props[prop_name],
            old_root,
            new_root,
            tool_name=tool_name,
            path=prop_path,
            direction=direction,
            changes=changes,
            visited=next_visited,
            max_depth=max_depth,
            depth=depth + 1,
        )

    for prop_name in sorted(new_props):
        if prop_name not in old_props:
            prop_path = f"{path}.properties.{prop_name}"
            if direction == "input" and prop_name in new_req:
                changes.append(
                    SchemaChange(
                        code="TSD103",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=prop_path,
                        message=f"Added new required property '{prop_name}'",
                        old_value=None,
                        new_value=new_props[prop_name],
                    )
                )
            elif direction == "output" and old.get("additionalProperties", True) is False:
                changes.append(
                    SchemaChange(
                        code="TSD105",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=prop_path,
                        message=(
                            f"Added output property '{prop_name}' rejected by "
                            "baseline 'additionalProperties: false'"
                        ),
                        old_value=None,
                        new_value=new_props[prop_name],
                    )
                )
            else:
                changes.append(
                    SchemaChange(
                        code="TSD109",
                        severity="info",
                        tool_name=tool_name,
                        json_path=prop_path,
                        message=(
                            f"Added optional property '{prop_name}'"
                            if direction == "input"
                            else f"Added output property '{prop_name}'"
                        ),
                        old_value=None,
                        new_value=new_props[prop_name],
                    )
                )

    if isinstance(old.get("additionalProperties"), dict) and isinstance(
        new.get("additionalProperties"), dict
    ):
        _diff_node(
            old["additionalProperties"],
            new["additionalProperties"],
            old_root,
            new_root,
            tool_name=tool_name,
            path=f"{path}.additionalProperties",
            direction=direction,
            changes=changes,
            visited=next_visited,
            max_depth=max_depth,
            depth=depth + 1,
        )

    if isinstance(old.get("items"), dict) and isinstance(new.get("items"), dict):
        _diff_node(
            old["items"],
            new["items"],
            old_root,
            new_root,
            tool_name=tool_name,
            path=f"{path}.items",
            direction=direction,
            changes=changes,
            visited=next_visited,
            max_depth=max_depth,
            depth=depth + 1,
        )


def diff_schemas(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    *,
    tool_name: str = "<schema>",
    direction: DiffDirection = "input",
    max_depth: int = _MAX_DIFF_DEPTH,
) -> list[SchemaChange]:
    """Compare two raw JSON Schemas and return breaking/warning/info contract changes.

    The root is at depth zero. Recursive comparisons of properties, array items,
    and additional properties beyond ``max_depth`` yield a TSD110 warning.
    Set a smaller limit for a shallower comparison (0 through 64 inclusive).
    """
    if direction not in ("input", "output"):
        raise ValueError(f"Unsupported diff direction: {direction!r}")
    _validate_max_depth(max_depth)
    changes: list[SchemaChange] = []
    _diff_node(
        old_schema,
        new_schema,
        old_schema,
        new_schema,
        tool_name=tool_name,
        path="$",
        direction=direction,
        changes=changes,
        max_depth=max_depth,
    )
    return changes


def diff_tools(
    baseline: list[ToolSpec],
    candidate: list[ToolSpec],
    *,
    targets: tuple[str, ...] = ALL_TARGETS,
    direction: DiffDirection = "input",
    max_depth: int = _MAX_DIFF_DEPTH,
    explain: bool = False,
    generate_witness: bool = False,
    seed: int = 0,
    witness_budget: int = 256,
    witness_timeout: float = 0.5,
    explain_total_seconds: float | None = None,
    clock: Callable[[], float] | None = None,
) -> SchemaDiffReport:
    """Compare toolsets for contract, budget, and provider drift.

    ``max_depth`` applies to schema comparison as in ``diff_schemas``, not token
    estimation or provider audits. Set ``explain=True`` or ``generate_witness=True``
    to attach structured counterexample verification reports without dropping
    independently proven structural findings. Pass ``explain_total_seconds`` to
    bound total witness-search time across the entire comparison using one
    cooperative monotonic deadline.
    """
    if direction not in ("input", "output"):
        raise ValueError(f"Unsupported diff direction: {direction!r}")
    _validate_max_depth(max_depth)
    eff_total_seconds: float | None = None
    if explain_total_seconds is not None:
        from toolschema_doctor.witness import validate_explain_total_seconds

        eff_total_seconds = validate_explain_total_seconds(explain_total_seconds)

    changes: list[SchemaChange] = []
    explanations: list[dict[str, Any]] | None = [] if (explain or generate_witness) else None
    batch_statuses: list[str] = []
    clock_fn = clock or time.monotonic
    batch_start = clock_fn() if eff_total_seconds is not None else 0.0
    shared_deadline = (
        batch_start + eff_total_seconds if eff_total_seconds is not None else None
    )
    old_by_name = {t.name: t for t in baseline if t.name}
    new_by_name = {t.name: t for t in candidate if t.name}

    if explanations is not None:
        from toolschema_doctor.witness import (
            explain_schema_diff,
            explain_schema_diff_batch,
            generate_witness_for_change,
        )

    baseline_tokens = sum(compute_tool_budget(t).total_tokens for t in baseline)
    candidate_tokens = sum(compute_tool_budget(t).total_tokens for t in candidate)

    for name in sorted(old_by_name):
        if name not in new_by_name:
            removed = SchemaChange(
                code="TSD101",
                severity="breaking",
                tool_name=name,
                json_path="$",
                message=f"Tool '{name}' was removed",
                old_value=name,
                new_value=None,
            )
            changes.append(removed)
            if explanations is not None:
                eff_budget = witness_budget if generate_witness else 0
                if eff_total_seconds is not None:
                    item_dict = generate_witness_for_change(
                        old_by_name[name].schema,
                        {},
                        removed,
                        direction=direction,
                        seed=seed,
                        budget=eff_budget,
                        timeout_seconds=witness_timeout,
                    ).to_dict()
                    item_dict["search_status"] = "not_applicable"
                    explanations.append(item_dict)
                    batch_statuses.append("not_applicable")
                else:
                    explanations.append(
                        generate_witness_for_change(
                            old_by_name[name].schema,
                            {},
                            removed,
                            direction=direction,
                            seed=seed,
                            budget=eff_budget,
                            timeout_seconds=witness_timeout,
                        ).to_dict()
                    )
            continue

        old_tool = old_by_name[name]
        new_tool = new_by_name[name]
        tool_changes = diff_schemas(
            old_tool.schema,
            new_tool.schema,
            tool_name=name,
            direction=direction,
            max_depth=max_depth,
        )
        changes.extend(tool_changes)
        if explanations is not None and tool_changes:
            if generate_witness:
                if eff_total_seconds is not None:
                    batch = explain_schema_diff_batch(
                        old_tool.schema,
                        new_tool.schema,
                        tool_changes,
                        direction=direction,
                        seed=seed,
                        budget=witness_budget,
                        timeout_seconds=witness_timeout,
                        total_seconds=eff_total_seconds,
                        clock=clock_fn,
                        deadline=shared_deadline,
                        start_time=batch_start,
                    )
                    for item, status in zip(batch.reports, batch.statuses, strict=True):
                        item_dict = item.to_dict()
                        item_dict["search_status"] = status
                        explanations.append(item_dict)
                        batch_statuses.append(status)
                else:
                    tool_explanations = explain_schema_diff(
                        old_tool.schema,
                        new_tool.schema,
                        tool_changes,
                        direction=direction,
                        seed=seed,
                        budget=witness_budget,
                        timeout_seconds=witness_timeout,
                    )
                    explanations.extend(item.to_dict() for item in tool_explanations)
            else:
                from toolschema_doctor.witness import detect_conflicting_constraints

                conflicts = detect_conflicting_constraints(
                    old_tool.schema
                ) + detect_conflicting_constraints(new_tool.schema)
                for ch in tool_changes:
                    classification = (
                        "inconclusive"
                        if ch.code == "TSD110" or (conflicts and ch.severity == "breaking")
                        else (
                            "breaking"
                            if ch.severity == "breaking"
                            else ("info" if ch.severity == "info" else "compatible")
                        )
                    )
                    reason = (
                        f"Conflicting constraints detected: {'; '.join(conflicts)}"
                        if conflicts and ch.severity == "breaking"
                        else ch.message
                    )
                    item_dict = {
                        "classification": classification,
                        "direction": direction,
                        "path": ch.json_path,
                        "reason": reason,
                        "witness": None,
                        "baseline_valid": None,
                        "candidate_valid": None,
                        "verification": "unproven",
                        "code": ch.code,
                        "tool_name": ch.tool_name,
                    }
                    if eff_total_seconds is not None:
                        item_dict["search_status"] = "not_applicable"
                        batch_statuses.append("not_applicable")
                    explanations.append(item_dict)

        old_budget = compute_tool_budget(old_tool)
        new_budget = compute_tool_budget(new_tool)
        delta = new_budget.total_tokens - old_budget.total_tokens
        if delta >= 50 or (old_budget.total_tokens > 0 and delta / old_budget.total_tokens >= 0.25):
            changes.append(
                SchemaChange(
                    code="TSD107",
                    severity="warning",
                    tool_name=name,
                    json_path="$",
                    message=(
                        f"Token footprint grew by +{delta} tokens "
                        f"({old_budget.total_tokens} -> {new_budget.total_tokens})"
                    ),
                    old_value=old_budget.total_tokens,
                    new_value=new_budget.total_tokens,
                )
            )

        if targets:
            old_rep = audit_tools([old_tool], targets=targets)
            new_rep = audit_tools([new_tool], targets=targets)
            old_err_keys = {
                (d.code, d.target) for d in old_rep.diagnostics if d.severity == "error"
            }
            for diag in new_rep.diagnostics:
                if diag.severity == "error" and (diag.code, diag.target) not in old_err_keys:
                    changes.append(
                        SchemaChange(
                            code="TSD106",
                            severity="warning",
                            tool_name=name,
                            json_path=diag.json_path,
                            message=(
                                f"Introduced new {diag.target} incompatibility "
                                f"({diag.code}): {diag.message}"
                            ),
                            old_value=None,
                            new_value=diag.code,
                        )
                    )

    for name in sorted(new_by_name):
        if name not in old_by_name:
            changes.append(
                SchemaChange(
                    code="TSD108",
                    severity="info",
                    tool_name=name,
                    json_path="$",
                    message=f"Added new tool '{name}'",
                    old_value=None,
                    new_value=name,
                )
            )

    severity_rank = {"breaking": 0, "warning": 1, "info": 2}
    changes.sort(
        key=lambda c: (severity_rank[c.severity], c.tool_name, c.json_path, c.code, c.message)
    )
    explain_summary: dict[str, Any] | None = None
    if eff_total_seconds is not None:
        elapsed = max(0.0, clock_fn() - batch_start)
        skipped = sum(1 for s in batch_statuses if s == "skipped_deadline")
        timed_out = sum(1 for s in batch_statuses if s == "timed_out")
        total_items = len(batch_statuses)
        explain_summary = {
            "schema_version": "1.0",
            "total_seconds_budget": eff_total_seconds,
            "elapsed_seconds": round(elapsed, 6),
            "exhausted": bool(skipped or timed_out),
            "total_findings": total_items,
            "examined_count": total_items - skipped,
            "incomplete_count": skipped + timed_out,
            "confirmed_count": sum(1 for s in batch_statuses if s == "confirmed"),
            "completed_no_witness_count": sum(
                1 for s in batch_statuses if s == "completed_no_witness"
            ),
            "timed_out_count": timed_out,
            "skipped_deadline_count": skipped,
            "budget_exhausted_count": sum(
                1 for s in batch_statuses if s == "budget_exhausted"
            ),
            "not_applicable_count": sum(
                1 for s in batch_statuses if s == "not_applicable"
            ),
        }

    return SchemaDiffReport(
        baseline_count=len(baseline),
        candidate_count=len(candidate),
        baseline_tokens=baseline_tokens,
        candidate_tokens=candidate_tokens,
        changes=changes,
        targets=targets,
        direction=direction,
        explanations=explanations,
        explain_summary=explain_summary,
    )
