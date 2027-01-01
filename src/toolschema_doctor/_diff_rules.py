"""Direction-aware type, union, enum, and constraint compatibility rules."""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation
from typing import Any

from toolschema_doctor._diff_models import DiffDirection, SchemaChange
from toolschema_doctor.checker import _resolve_json_pointer

_MISSING = object()
_UNSUPPORTED_COMBINATORS = ("oneOf", "allOf", "not")
_NON_CONTRACT_KEYS = frozenset({"description", "title", "examples", "$comment", "default"})
_STRUCTURED_VARIANT_KEYS = (
    "properties",
    "items",
    "enum",
    "$ref",
    "anyOf",
    "oneOf",
    "allOf",
)


# These assertions apply only to their respective instance types, never null.
_TYPE_SPECIFIC_KEYS = frozenset({
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern",
    "items", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "additionalProperties", "dependentRequired",
})
_NON_NULL_TYPES = frozenset({"string", "integer", "number", "boolean", "object", "array"})


def _normalize_nullable_anyof(node: dict[str, Any]) -> dict[str, Any]:
    """Flatten a two-branch nullable union only when doing so preserves its assertions.

    Type-specific assertions do not apply to null, unlike enum/const or arbitrary
    compositions. Leave those forms and unions with sibling assertions untouched.
    """
    variants = node.get("anyOf")
    if (
        not isinstance(variants, list)
        or len(variants) != 2
        or set(node) - {"anyOf"} - _NON_CONTRACT_KEYS
    ):
        return node
    if not all(isinstance(variant, dict) for variant in variants):
        return node
    for null_branch, value_branch in (variants, variants[::-1]):
        if null_branch.get("type") != "null" or (
            set(null_branch) - {"type"} - _NON_CONTRACT_KEYS
        ):
            continue
        value_type = value_branch.get("type")
        if (
            isinstance(value_type, str)
            and value_type in _NON_NULL_TYPES
            and not (set(value_branch) - {"type"} - _TYPE_SPECIFIC_KEYS - _NON_CONTRACT_KEYS)
        ):
            return {**value_branch, "type": [value_type, "null"]}
    return node


def _infer_json_type(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "integer" if math.isfinite(val) and val.is_integer() else "number"
    if isinstance(val, str):
        return "string"
    if isinstance(val, list):
        return "array"
    if isinstance(val, dict):
        return "object"
    if val is None:
        return "null"
    return "unknown"


def _extract_type_info(node: dict[str, Any]) -> tuple[set[str], bool]:
    """Return ``(type_set, has_unsupported_composition)`` for a schema node."""
    if any(k in node for k in _UNSUPPORTED_COMBINATORS):
        return set(), True
    if "anyOf" in node and isinstance(node["anyOf"], list):
        combined: set[str] = set()
        for sub in node["anyOf"]:
            if not isinstance(sub, dict):
                return set(), True
            sub_types, sub_unknown = _extract_type_info(sub)
            if sub_unknown:
                return set(), True
            combined.update(sub_types)
        return combined, False

    raw_type = node.get("type")
    if isinstance(raw_type, str):
        return {raw_type}, False
    if isinstance(raw_type, list):
        return {str(t) for t in raw_type}, False
    if "enum" in node and isinstance(node["enum"], list) and node["enum"]:
        return {_infer_json_type(v) for v in node["enum"]}, False
    if "const" in node:
        return {_infer_json_type(node["const"])}, False
    return set(), False


def _is_type_subset(sub_types: set[str], sup_types: set[str]) -> bool:
    """Return True if every value permitted by ``sub_types`` is permitted by ``sup_types``."""
    if not sup_types:
        return True
    if not sub_types:
        return False
    for t in sub_types:
        if t in sup_types:
            continue
        if t == "integer" and "number" in sup_types:
            continue
        return False
    return True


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
            removed = [
                v for v in old_enum if not any(_json_equal(v, cand) for cand in new_enum)
            ]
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
            added = [
                v for v in new_enum if not any(_json_equal(v, cand) for cand in old_enum)
            ]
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


def _json_equal(a: Any, b: Any) -> bool:
    """Compare two JSON values strictly distinguishing bool from int (True != 1, 1 == 1.0)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _is_positive_number(val: Any) -> bool:
    return isinstance(val, int | float) and not isinstance(val, bool) and val > 0


def _is_exact_multiple(value: int | float, divisor: int | float) -> bool:
    try:
        return Decimal(str(value)) % Decimal(str(divisor)) == 0
    except (InvalidOperation, ZeroDivisionError):
        return False


def _is_num(val: Any) -> bool:
    return isinstance(val, int | float) and not isinstance(val, bool)


def _check_numeric_bounds(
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
            if _is_num(new_v) and (old_v is None or (_is_num(old_v) and new_v > old_v)):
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
        elif _is_num(old_v) and (new_v is None or (_is_num(new_v) and new_v < old_v)):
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
            if _is_num(new_v) and (old_v is None or (_is_num(old_v) and new_v < old_v)):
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
        elif _is_num(old_v) and (new_v is None or (_is_num(new_v) and new_v > old_v)):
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


def _check_scalar_constraints(
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
) -> None:
    old_pat, new_pat = old.get("pattern"), new.get("pattern")
    if direction == "input":
        if isinstance(new_pat, str) and old_pat != new_pat:
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.pattern",
                    message=(
                        f"Added regex pattern constraint {new_pat!r}"
                        if old_pat is None
                        else f"Changed regex pattern from {old_pat!r} to {new_pat!r}"
                    ),
                    old_value=old_pat,
                    new_value=new_pat,
                )
            )
    elif isinstance(old_pat, str) and old_pat != new_pat:
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.pattern",
                message=(
                    f"Removed output regex pattern constraint {old_pat!r}"
                    if new_pat is None
                    else f"Changed output regex pattern from {old_pat!r} to {new_pat!r}"
                ),
                old_value=old_pat,
                new_value=new_pat,
            )
        )

    old_mult, new_mult = old.get("multipleOf"), new.get("multipleOf")
    if direction == "input" and _is_positive_number(new_mult):
        if not _is_positive_number(old_mult) or not _is_exact_multiple(old_mult, new_mult):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.multipleOf",
                    message=(
                        f"Constraint 'multipleOf' narrowed or changed from "
                        f"{old_mult!r} to {new_mult!r}"
                    ),
                    old_value=old_mult,
                    new_value=new_mult,
                )
            )
    elif (
        direction == "output"
        and _is_positive_number(old_mult)
        and (not _is_positive_number(new_mult) or not _is_exact_multiple(new_mult, old_mult))
    ):
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.multipleOf",
                message=(
                    f"Output constraint 'multipleOf' relaxed or changed from "
                    f"{old_mult!r} to {new_mult!r}"
                ),
                old_value=old_mult,
                new_value=new_mult,
            )
        )

    old_const = old.get("const", _MISSING)
    new_const = new.get("const", _MISSING)
    if old_const is not _MISSING or new_const is not _MISSING:
        if (
            direction == "input"
            and new_const is not _MISSING
            and (old_const is _MISSING or not _json_equal(old_const, new_const))
        ):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.const",
                    message=(
                        f"Added fixed const constraint {new_const!r}"
                        if old_const is _MISSING
                        else f"Changed fixed const value from {old_const!r} to {new_const!r}"
                    ),
                    old_value=None if old_const is _MISSING else old_const,
                    new_value=new_const,
                )
            )
        elif (
            direction == "output"
            and old_const is not _MISSING
            and (new_const is _MISSING or not _json_equal(old_const, new_const))
        ):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.const",
                    message=(
                        f"Removed output const constraint {old_const!r}"
                        if new_const is _MISSING
                        else f"Changed output const value from {old_const!r} to {new_const!r}"
                    ),
                    old_value=old_const,
                    new_value=None if new_const is _MISSING else new_const,
                )
            )


def _check_collection_and_object_constraints(
    old: dict[str, Any],
    new: dict[str, Any],
    *,
    tool_name: str,
    path: str,
    direction: DiffDirection,
    changes: list[SchemaChange],
) -> None:
    old_uniq = bool(old.get("uniqueItems", False))
    new_uniq = bool(new.get("uniqueItems", False))
    if direction == "input" and not old_uniq and new_uniq:
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.uniqueItems",
                message="Added 'uniqueItems: true' constraint, rejecting duplicate elements",
                old_value=old_uniq,
                new_value=True,
            )
        )
    elif direction == "output" and old_uniq and not new_uniq:
        changes.append(
            SchemaChange(
                code="TSD105",
                severity="breaking",
                tool_name=tool_name,
                json_path=f"{path}.uniqueItems",
                message="Removed output 'uniqueItems: true'; duplicates may reach consumers",
                old_value=True,
                new_value=new_uniq,
            )
        )

    old_dr = old.get("dependentRequired") if isinstance(old.get("dependentRequired"), dict) else {}
    new_dr = new.get("dependentRequired") if isinstance(new.get("dependentRequired"), dict) else {}
    for trigger in sorted(set(old_dr) | set(new_dr)):
        old_deps = set(old_dr.get(trigger) or [])
        new_deps = set(new_dr.get(trigger) or [])
        if direction == "input":
            added_deps = sorted(new_deps - old_deps)
            if added_deps:
                changes.append(
                    SchemaChange(
                        code="TSD103",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.dependentRequired.{trigger}",
                        message=(
                            f"Added dependentRequired field(s) {added_deps!r} "
                            f"when '{trigger}' is present"
                        ),
                        old_value=sorted(old_deps),
                        new_value=sorted(new_deps),
                    )
                )
        else:
            removed_deps = sorted(old_deps - new_deps)
            if removed_deps:
                changes.append(
                    SchemaChange(
                        code="TSD103",
                        severity="breaking",
                        tool_name=tool_name,
                        json_path=f"{path}.dependentRequired.{trigger}",
                        message=(
                            f"Removed output dependentRequired field(s) "
                            f"{removed_deps!r} for '{trigger}'"
                        ),
                        old_value=sorted(old_deps),
                        new_value=sorted(new_deps),
                    )
                )

    old_ap = old.get("additionalProperties", True)
    new_ap = new.get("additionalProperties", True)
    if direction == "input":
        if old_ap is not False and new_ap is False:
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
        elif old_ap is True and isinstance(new_ap, dict):
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.additionalProperties",
                    message="Restricted 'additionalProperties' from unrestricted to typed schema",
                    old_value=True,
                    new_value=new_ap,
                )
            )
    else:
        if old_ap is False and new_ap is not False:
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
        elif isinstance(old_ap, dict) and new_ap is True:
            changes.append(
                SchemaChange(
                    code="TSD105",
                    severity="breaking",
                    tool_name=tool_name,
                    json_path=f"{path}.additionalProperties",
                    message=(
                        "Relaxed output 'additionalProperties' schema to allow arbitrary values"
                    ),
                    old_value=old_ap,
                    new_value=True,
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
    _check_numeric_bounds(
        old, new, tool_name=tool_name, path=path, direction=direction, changes=changes
    )
    _check_scalar_constraints(
        old, new, tool_name=tool_name, path=path, direction=direction, changes=changes
    )
    _check_collection_and_object_constraints(
        old, new, tool_name=tool_name, path=path, direction=direction, changes=changes
    )
