"""Backwards-compatibility and breaking-change regression diffing for AI tool schemas."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from toolschema_doctor.budget import compute_tool_budget
from toolschema_doctor.checker import _resolve_json_pointer, audit_tools
from toolschema_doctor.models import ALL_TARGETS, ToolSpec

ChangeSeverity = Literal["breaking", "warning", "info"]
DiffDirection = Literal["input", "output"]


@dataclass(frozen=True, slots=True)
class SchemaChange:
    """Single schema contract change between a baseline and candidate version."""

    code: str
    severity: ChangeSeverity
    tool_name: str
    json_path: str
    message: str
    old_value: Any = None
    new_value: Any = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize schema change to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(slots=True)
class SchemaDiffReport:
    """Aggregated regression report comparing baseline vs candidate tool contracts."""

    baseline_count: int
    candidate_count: int
    baseline_tokens: int
    candidate_tokens: int
    changes: list[SchemaChange] = field(default_factory=list)
    targets: tuple[str, ...] = ALL_TARGETS
    direction: DiffDirection = "input"

    @property
    def breaking_count(self) -> int:
        return sum(1 for c in self.changes if c.severity == "breaking")

    @property
    def warning_count(self) -> int:
        return sum(1 for c in self.changes if c.severity == "warning")

    @property
    def inconclusive_count(self) -> int:
        return sum(1 for c in self.changes if c.code == "TSD110")

    @property
    def token_delta(self) -> int:
        return self.candidate_tokens - self.baseline_tokens

    def exit_code(self, *, strict: bool = False) -> int:
        """Return 1 when breaking changes exist (or warnings with strict=True)."""
        if self.breaking_count > 0:
            return 1
        if strict and self.warning_count > 0:
            return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize full diff report to a JSON-compatible dict."""
        return {
            "summary": {
                "direction": self.direction,
                "baseline_tools": self.baseline_count,
                "candidate_tools": self.candidate_count,
                "breaking": self.breaking_count,
                "warnings": self.warning_count,
                "inconclusive": self.inconclusive_count,
                "baseline_tokens": self.baseline_tokens,
                "candidate_tokens": self.candidate_tokens,
                "token_delta": self.token_delta,
                "targets": list(self.targets),
            },
            "changes": [c.to_dict() for c in self.changes],
        }


_UNSUPPORTED_COMBINATORS = ("oneOf", "allOf", "not")
_MAX_DIFF_DEPTH = 64
_NON_CONTRACT_KEYS = frozenset({"description", "title", "examples", "$comment", "default"})


def _deref(
    node: Any,
    root: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], tuple[str, ...], str | None]:
    """Resolve local JSON Pointer ``$ref`` targets with ref-chain and missing-ref tracking."""
    if not isinstance(node, dict):
        return {}, (), None
    ref = node.get("$ref")
    if isinstance(ref, str):
        if not ref.startswith("#/"):
            return node, (), ref
        if ref in seen:
            return node, (ref,), None
        resolved = _resolve_json_pointer(root, ref)
        if not isinstance(resolved, dict):
            return node, (ref,), ref
        resolved_target, tail_chain, missing = _deref(resolved, root, seen | {ref})
        merged = dict(resolved_target)
        for k, v in node.items():
            if k != "$ref":
                merged[k] = v
        return merged, (ref, *tail_chain), missing
    return node, (), None


def _extract_type_info(node: dict[str, Any]) -> tuple[set[str], bool]:
    """Return ``(primitive_types, is_unsupported_or_unknown)`` for a schema node."""
    if any(kw in node for kw in _UNSUPPORTED_COMBINATORS):
        return set(), True
    raw = node.get("type")
    if isinstance(raw, str):
        return {raw}, False
    if isinstance(raw, list):
        return {str(x) for x in raw}, False
    if isinstance(node.get("anyOf"), list):
        out: set[str] = set()
        for variant in node["anyOf"]:
            if not isinstance(variant, dict):
                return set(), True
            sub_types, sub_unknown = _extract_type_info(variant)
            if sub_unknown or not sub_types:
                return set(), True
            out.update(sub_types)
        return (out, False) if out else (set(), True)
    return set(), False


def _is_type_subset(sub_types: set[str], sup_types: set[str]) -> bool:
    """Return True if every value in ``sub_types`` is accepted by ``sup_types``."""
    if not sup_types:
        return True
    if not sub_types:
        return False
    return all(
        t in sup_types or (t == "integer" and "number" in sup_types)
        for t in sub_types
    )


def _types_compatible(
    old_types: set[str],
    new_types: set[str],
    *,
    direction: DiffDirection = "input",
) -> bool:
    """Compare primitive type sets under input (contravariant) or output (covariant) rules."""
    if direction == "output":
        return _is_type_subset(new_types, old_types)
    return _is_type_subset(old_types, new_types)


def _canonical_variant(
    node: Any,
    root: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> Any:
    """Build a metadata-stripped canonical representation for structured ``anyOf`` variants."""
    if isinstance(node, list):
        return [_canonical_variant(item, root, seen) for item in node]
    if not isinstance(node, dict):
        return node

    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in seen:
            return {"$recursiveRef": ref}
        resolved = _resolve_json_pointer(root, ref)
        if isinstance(resolved, dict):
            merged = dict(resolved)
            for k, v in node.items():
                if k != "$ref":
                    merged[k] = v
            return _canonical_variant(merged, root, seen | {ref})
        return {"$unresolvedRef": ref}

    out: dict[str, Any] = {}
    for k in sorted(node):
        if k in _NON_CONTRACT_KEYS:
            continue
        v = node[k]
        if k == "required" and isinstance(v, list):
            out[k] = sorted(str(x) for x in v)
        else:
            out[k] = _canonical_variant(v, root, seen)
    return out


_STRUCTURED_VARIANT_KEYS = (
    "properties",
    "items",
    "enum",
    "$ref",
    "anyOf",
    "oneOf",
    "allOf",
)


def _has_structured_anyof(node: dict[str, Any]) -> bool:
    variants = node.get("anyOf")
    if not isinstance(variants, list):
        return False
    for variant in variants:
        if not isinstance(variant, dict):
            return True
        if any(k in variant for k in _STRUCTURED_VARIANT_KEYS):
            return True
    return False


def _anyof_variant_keys(node: dict[str, Any], root: dict[str, Any]) -> list[str]:
    variants = node.get("anyOf")
    if not isinstance(variants, list):
        return []
    return [
        json.dumps(_canonical_variant(v, root), sort_keys=True, separators=(",", ":"))
        for v in variants
    ]


def _check_structured_anyof(
    old: dict[str, Any],
    new: dict[str, Any],
    old_root: dict[str, Any],
    new_root: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
) -> None:
    """Detect removed or added structured ``anyOf`` branches across versions."""
    if not (_has_structured_anyof(old) or _has_structured_anyof(new)):
        return
    old_keys = set(_anyof_variant_keys(old, old_root))
    new_keys = set(_anyof_variant_keys(new, new_root))
    if not old_keys or not new_keys or old_keys == new_keys:
        return

    removed = sorted(old_keys - new_keys)
    added = sorted(new_keys - old_keys)
    if direction == "input" and removed:
        changes.append(
            SchemaChange(
                code="TSD104",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.anyOf",
                message=f"Removed {len(removed)} anyOf branch(es) from input schema",
                old_value=len(old_keys),
                new_value=len(new_keys),
            )
        )
    elif direction == "output" and added:
        changes.append(
            SchemaChange(
                code="TSD104",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.anyOf",
                message=f"Added {len(added)} new anyOf branch(es) to output schema",
                old_value=len(old_keys),
                new_value=len(new_keys),
            )
        )


def _check_enum_changes(
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
) -> None:
    old_enum = old.get("enum")
    new_enum = new.get("enum")
    if isinstance(old_enum, list) and isinstance(new_enum, list):
        if direction == "input":
            removed = [v for v in old_enum if v not in new_enum]
            if removed:
                changes.append(
                    SchemaChange(
                        code="TSD105",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.enum",
                        message=f"Removed allowed enum value(s): {removed!r}",
                        old_value=old_enum,
                        new_value=new_enum,
                    )
                )
        else:
            added = [v for v in new_enum if v not in old_enum]
            if added:
                changes.append(
                    SchemaChange(
                        code="TSD105",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.enum",
                        message=f"Added new output enum value(s): {added!r}",
                        old_value=old_enum,
                        new_value=new_enum,
                    )
                )
    elif old_enum is None and isinstance(new_enum, list):
        if direction == "input":
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.enum",
                    message=f"Added restrictive enum constraint {new_enum!r}",
                    old_value=None,
                    new_value=new_enum,
                )
            )
    elif isinstance(old_enum, list) and new_enum is None and direction == "output":
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.enum",
                message="Removed output enum constraint; unrestricted values may break consumers",
                old_value=old_enum,
                new_value=None,
            )
        )


def _check_constraint_changes(
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
) -> None:
    for lower_kw in ("minimum", "exclusiveMinimum", "minLength", "minItems"):
        old_v, new_v = old.get(lower_kw), new.get(lower_kw)
        if direction == "input":
            if isinstance(new_v, int | float) and (
                old_v is None or (isinstance(old_v, int | float) and new_v > old_v)
            ):
                changes.append(
                    SchemaChange(
                        code="TSD105",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.{lower_kw}",
                        message=f"Constraint '{lower_kw}' tightened from {old_v!r} to {new_v!r}",
                        old_value=old_v,
                        new_value=new_v,
                    )
                )
        elif isinstance(old_v, int | float) and (
            new_v is None or (isinstance(new_v, int | float) and new_v < old_v)
        ):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.{lower_kw}",
                    message=f"Output constraint '{lower_kw}' relaxed from {old_v!r} to {new_v!r}",
                    old_value=old_v,
                    new_value=new_v,
                )
            )

    for upper_kw in ("maximum", "exclusiveMaximum", "maxLength", "maxItems"):
        old_v, new_v = old.get(upper_kw), new.get(upper_kw)
        if direction == "input":
            if isinstance(new_v, int | float) and (
                old_v is None or (isinstance(old_v, int | float) and new_v < old_v)
            ):
                changes.append(
                    SchemaChange(
                        code="TSD105",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.{upper_kw}",
                        message=f"Constraint '{upper_kw}' tightened from {old_v!r} to {new_v!r}",
                        old_value=old_v,
                        new_value=new_v,
                    )
                )
        elif isinstance(old_v, int | float) and (
            new_v is None or (isinstance(new_v, int | float) and new_v > old_v)
        ):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.{upper_kw}",
                    message=f"Output constraint '{upper_kw}' relaxed from {old_v!r} to {new_v!r}",
                    old_value=old_v,
                    new_value=new_v,
                )
            )

    if direction == "input":
        if (
            old.get("additionalProperties") is not False
            and new.get("additionalProperties") is False
        ):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.additionalProperties",
                    message=(
                        "Object switched to 'additionalProperties: false', "
                        "rejecting extra fields"
                    ),
                    old_value=old.get("additionalProperties"),
                    new_value=False,
                )
            )
    elif old.get("additionalProperties") is False and new.get("additionalProperties") is not False:
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.additionalProperties",
                message=(
                    "Output object relaxed 'additionalProperties: false', "
                    "allowing unexpected fields"
                ),
                old_value=False,
                new_value=new.get("additionalProperties"),
            )
        )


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
    visited: frozenset[tuple[Any, Any]] = frozenset(),
    depth: int = 0,
) -> None:
    if depth > _MAX_DIFF_DEPTH:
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
                message=f"Unresolvable '$ref' ({missing!r}); contract compatibility is uncertain",
                old_value=old_missing_ref,
                new_value=new_missing_ref,
            )
        )
        return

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
            changes.append(
                SchemaChange(
                    code="TSD104",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.type",
                    message=(
                        f"Parameter type {verb} from {sorted(old_types)} "
                        f"to {sorted(new_types)}"
                    ),
                    old_value=sorted(old_types),
                    new_value=sorted(new_types),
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
            else:
                changes.append(
                    SchemaChange(
                        code="TSD109",
                        severity="info",
                        tool_name=tool_name,
                        json_path=prop_path,
                        message=f"Added optional property '{prop_name}'"
                        if direction == "input"
                        else f"Added output property '{prop_name}'",
                        old_value=None,
                        new_value=new_props[prop_name],
                    )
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
            depth=depth + 1,
        )


def diff_schemas(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    *,
    tool_name: str = "<schema>",
    direction: DiffDirection = "input",
) -> list[SchemaChange]:
    """Compare two raw JSON Schemas and return breaking/warning/info contract changes."""
    if direction not in ("input", "output"):
        raise ValueError(f"Unsupported diff direction: {direction!r}")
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
    )
    return changes


def diff_tools(
    baseline: list[ToolSpec],
    candidate: list[ToolSpec],
    *,
    targets: tuple[str, ...] = ALL_TARGETS,
    direction: DiffDirection = "input",
) -> SchemaDiffReport:
    """Compare baseline vs candidate toolsets for contract, budget, and provider drift."""
    if direction not in ("input", "output"):
        raise ValueError(f"Unsupported diff direction: {direction!r}")
    changes: list[SchemaChange] = []
    old_by_name = {t.name: t for t in baseline if t.name}
    new_by_name = {t.name: t for t in candidate if t.name}

    baseline_tokens = sum(compute_tool_budget(t).total_tokens for t in baseline)
    candidate_tokens = sum(compute_tool_budget(t).total_tokens for t in candidate)

    for name in sorted(old_by_name):
        if name not in new_by_name:
            changes.append(
                SchemaChange(
                    code="TSD101",
                    severity="breaking",
                    tool_name=name,
                    json_path="$",
                    message=f"Tool '{name}' was removed",
                    old_value=name,
                    new_value=None,
                )
            )
            continue

        old_tool = old_by_name[name]
        new_tool = new_by_name[name]
        changes.extend(
            diff_schemas(
                old_tool.schema,
                new_tool.schema,
                tool_name=name,
                direction=direction,
            )
        )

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

    return SchemaDiffReport(
        baseline_count=len(baseline),
        candidate_count=len(candidate),
        baseline_tokens=baseline_tokens,
        candidate_tokens=candidate_tokens,
        changes=changes,
        targets=targets,
        direction=direction,
    )
