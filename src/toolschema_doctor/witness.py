"""Zero-dependency counterexample (witness) generation and verification for schema diffs."""

from __future__ import annotations

import math
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from toolschema_doctor._diff_models import DiffDirection, SchemaChange
from toolschema_doctor._diff_rules import _is_exact_multiple, _is_num, _json_equal
from toolschema_doctor.checker import _resolve_json_pointer

WitnessVerification = Literal["confirmed", "unproven"]
WitnessClassification = Literal["breaking", "inconclusive", "compatible", "info"]
SearchStatus = Literal[
    "confirmed",
    "completed_no_witness",
    "timed_out",
    "skipped_deadline",
    "budget_exhausted",
    "not_applicable",
]


def validate_explain_total_seconds(value: float) -> float:
    """Validate an opt-in total explanation deadline in seconds (finite and >= 0)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(
            f"explain_total_seconds must be a finite non-negative number (got {value!r})"
        )
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        raise ValueError(
            f"explain_total_seconds must be finite and >= 0 (got {value!r})"
        )
    return fval


@dataclass(frozen=True, slots=True)
class ExplainBatchResult:
    """Result of explaining a batch of schema diff findings under one monotonic deadline."""

    reports: list[WitnessReport]
    statuses: tuple[SearchStatus, ...]
    total_seconds_budget: float | None
    elapsed_seconds: float
    exhausted: bool

    @property
    def total_findings(self) -> int:
        return len(self.reports)

    @property
    def confirmed_count(self) -> int:
        return sum(1 for s in self.statuses if s == "confirmed")

    @property
    def completed_no_witness_count(self) -> int:
        return sum(1 for s in self.statuses if s == "completed_no_witness")

    @property
    def timed_out_count(self) -> int:
        return sum(1 for s in self.statuses if s == "timed_out")

    @property
    def skipped_deadline_count(self) -> int:
        return sum(1 for s in self.statuses if s == "skipped_deadline")

    @property
    def budget_exhausted_count(self) -> int:
        return sum(1 for s in self.statuses if s == "budget_exhausted")

    @property
    def not_applicable_count(self) -> int:
        return sum(1 for s in self.statuses if s == "not_applicable")

    @property
    def examined_count(self) -> int:
        return self.total_findings - self.skipped_deadline_count

    @property
    def incomplete_count(self) -> int:
        return self.timed_out_count + self.skipped_deadline_count

    def to_summary_dict(self) -> dict[str, Any]:
        """Serialize batch accounting summary to a JSON-compatible dictionary."""
        return {
            "schema_version": "1.0",
            "total_seconds_budget": self.total_seconds_budget,
            "elapsed_seconds": round(max(0.0, self.elapsed_seconds), 6),
            "exhausted": self.exhausted,
            "total_findings": self.total_findings,
            "examined_count": self.examined_count,
            "incomplete_count": self.incomplete_count,
            "confirmed_count": self.confirmed_count,
            "completed_no_witness_count": self.completed_no_witness_count,
            "timed_out_count": self.timed_out_count,
            "skipped_deadline_count": self.skipped_deadline_count,
            "budget_exhausted_count": self.budget_exhausted_count,
            "not_applicable_count": self.not_applicable_count,
        }

_MAX_VALIDATOR_DEPTH = 64
_UNSUPPORTED_COMBINATORS = ("oneOf", "allOf", "not")
_CONSTRAINT_LEAF_KEYS = frozenset(
    {
        "enum",
        "const",
        "type",
        "minimum",
        "exclusiveMinimum",
        "maximum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "pattern",
        "multipleOf",
        "minItems",
        "maxItems",
        "uniqueItems",
        "required",
        "anyOf",
        "additionalProperties",
    }
)
_OMIT = object()


@dataclass(frozen=True, slots=True)
class WitnessReport:
    """Structured explanation and optional verified counterexample for a diff finding."""

    classification: WitnessClassification
    direction: DiffDirection
    path: str
    reason: str
    witness: Any
    baseline_valid: bool | None
    candidate_valid: bool | None
    verification: WitnessVerification
    code: str = ""
    tool_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize witness explanation to a JSON-compatible dictionary."""
        return {
            "classification": self.classification,
            "direction": self.direction,
            "path": self.path,
            "reason": self.reason,
            "witness": self.witness,
            "baseline_valid": self.baseline_valid,
            "candidate_valid": self.candidate_valid,
            "verification": self.verification,
            "code": self.code,
            "tool_name": self.tool_name,
        }


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _deref_node(
    node: Any,
    root: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any] | None, bool]:
    """Resolve local ``#/`` ``$ref`` chains. Returns ``(resolved_dict, is_inconclusive)``."""
    if not isinstance(node, dict):
        return None, True
    current = node
    local_seen = set(seen)
    while isinstance(current, dict) and "$ref" in current:
        ref = current["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return None, True
        if ref in local_seen:
            return None, True
        local_seen.add(ref)
        resolved = _resolve_json_pointer(root, ref)
        if not isinstance(resolved, dict):
            return None, True
        merged = dict(resolved)
        for k, v in current.items():
            if k != "$ref":
                merged[k] = v
        current = merged
    return current, False


def _matches_type(instance: Any, json_type: str) -> bool:
    if json_type == "string":
        return isinstance(instance, str)
    if json_type == "integer":
        if isinstance(instance, bool):
            return False
        if isinstance(instance, int):
            return True
        if isinstance(instance, float) and math.isfinite(instance):
            return instance.is_integer()
        return False
    if json_type == "number":
        return (
            isinstance(instance, int | float)
            and not isinstance(instance, bool)
            and math.isfinite(instance)
        )
    if json_type == "boolean":
        return isinstance(instance, bool)
    if json_type == "array":
        return isinstance(instance, list)
    if json_type == "object":
        return isinstance(instance, dict)
    if json_type == "null":
        return instance is None
    return False


def _has_unique_json_items(items: list[Any]) -> bool:
    for i, item in enumerate(items):
        for prev in items[:i]:
            if _json_equal(item, prev):
                return False
    return True


def validate_schema_instance(
    schema: dict[str, Any],
    instance: Any,
    *,
    root: dict[str, Any] | None = None,
    _depth: int = 0,
) -> bool | None:
    """Validate an instance against the supported Draft 2020-12 JSON Schema subset.

    Returns ``True`` if valid, ``False`` if invalid, or ``None`` when the schema uses
    unsupported combinators, unresolvable references, invalid regex, or exceeds depth.
    """
    if _depth > _MAX_VALIDATOR_DEPTH:
        return None
    eff_root = root if root is not None else schema
    node, inconclusive = _deref_node(schema, eff_root)
    if inconclusive or node is None:
        return None

    if any(k in node for k in _UNSUPPORTED_COMBINATORS):
        return None

    if "anyOf" in node:
        variants = node["anyOf"]
        if not isinstance(variants, list):
            return None
        saw_unknown = False
        for variant in variants:
            if not isinstance(variant, dict):
                return None
            res = validate_schema_instance(variant, instance, root=eff_root, _depth=_depth + 1)
            if res is True:
                return True
            if res is None:
                saw_unknown = True
        if saw_unknown:
            return None
        return False

    raw_type = node.get("type")
    if raw_type is not None:
        allowed_types = [raw_type] if isinstance(raw_type, str) else raw_type
        if not isinstance(allowed_types, list) or not any(
            _matches_type(instance, str(t)) for t in allowed_types
        ):
            return False

    if "const" in node and not _json_equal(instance, node["const"]):
        return False

    if "enum" in node:
        enum_vals = node["enum"]
        if not isinstance(enum_vals, list):
            return None
        if not any(_json_equal(instance, candidate) for candidate in enum_vals):
            return False

    if isinstance(instance, str):
        min_len = node.get("minLength")
        if _is_num(min_len) and len(instance) < min_len:
            return False
        max_len = node.get("maxLength")
        if _is_num(max_len) and len(instance) > max_len:
            return False
        pattern = node.get("pattern")
        if isinstance(pattern, str):
            try:
                if re.search(pattern, instance) is None:
                    return False
            except re.error:
                return None

    if isinstance(instance, int | float) and not isinstance(instance, bool):
        dec_val = _to_decimal(instance)
        if dec_val is None:
            return False
        minimum = _to_decimal(node.get("minimum"))
        if minimum is not None and dec_val < minimum:
            return False
        excl_min = _to_decimal(node.get("exclusiveMinimum"))
        if excl_min is not None and dec_val <= excl_min:
            return False
        maximum = _to_decimal(node.get("maximum"))
        if maximum is not None and dec_val > maximum:
            return False
        excl_max = _to_decimal(node.get("exclusiveMaximum"))
        if excl_max is not None and dec_val >= excl_max:
            return False
        mult = node.get("multipleOf")
        if _is_num(mult) and mult > 0 and not _is_exact_multiple(instance, mult):
            return False

    if isinstance(instance, list):
        min_items = node.get("minItems")
        if _is_num(min_items) and len(instance) < min_items:
            return False
        max_items = node.get("maxItems")
        if _is_num(max_items) and len(instance) > max_items:
            return False
        if node.get("uniqueItems") and not _has_unique_json_items(instance):
            return False
        items_schema = node.get("items")
        if isinstance(items_schema, dict):
            saw_unknown = False
            for item in instance:
                res = validate_schema_instance(
                    items_schema, item, root=eff_root, _depth=_depth + 1
                )
                if res is False:
                    return False
                if res is None:
                    saw_unknown = True
            if saw_unknown:
                return None

    if isinstance(instance, dict):
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        for req in node.get("required") or ():
            if req not in instance:
                return False
        dep_req = node.get("dependentRequired")
        if isinstance(dep_req, dict):
            for trigger, deps in dep_req.items():
                if trigger in instance and any(d not in instance for d in (deps or ())):
                    return False
        ap = node.get("additionalProperties", True)
        saw_unknown = False
        for key, val in instance.items():
            if key in props:
                res = validate_schema_instance(
                    props[key], val, root=eff_root, _depth=_depth + 1
                )
            elif ap is False:
                return False
            elif isinstance(ap, dict):
                res = validate_schema_instance(ap, val, root=eff_root, _depth=_depth + 1)
            else:
                res = True
            if res is False:
                return False
            if res is None:
                saw_unknown = True
        if saw_unknown:
            return None

    return True


def detect_conflicting_constraints(
    schema: dict[str, Any],
    *,
    root: dict[str, Any] | None = None,
    path: str = "$",
    _seen: frozenset[str] = frozenset(),
    _depth: int = 0,
) -> list[str]:
    """Return human-readable diagnoses for locally unsatisfiable schema constraints."""
    if _depth > _MAX_VALIDATOR_DEPTH or not isinstance(schema, dict):
        return []
    eff_root = root if root is not None else schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in _seen:
            return []
        _seen = _seen | {ref}
    node, inconclusive = _deref_node(schema, eff_root)
    if inconclusive or node is None:
        return []

    conflicts: list[str] = []
    lo = _to_decimal(node.get("minimum"))
    hi = _to_decimal(node.get("maximum"))
    ex_lo = _to_decimal(node.get("exclusiveMinimum"))
    ex_hi = _to_decimal(node.get("exclusiveMaximum"))

    if lo is not None and hi is not None and lo > hi:
        conflicts.append(f"{path}: minimum ({lo}) exceeds maximum ({hi})")
    if ex_lo is not None and hi is not None and ex_lo >= hi:
        conflicts.append(f"{path}: exclusiveMinimum ({ex_lo}) >= maximum ({hi})")
    if lo is not None and ex_hi is not None and lo >= ex_hi:
        conflicts.append(f"{path}: minimum ({lo}) >= exclusiveMaximum ({ex_hi})")
    if ex_lo is not None and ex_hi is not None and ex_lo >= ex_hi:
        conflicts.append(f"{path}: exclusiveMinimum ({ex_lo}) >= exclusiveMaximum ({ex_hi})")

    min_len = node.get("minLength")
    max_len = node.get("maxLength")
    if _is_num(min_len) and _is_num(max_len) and min_len > max_len:
        conflicts.append(f"{path}: minLength ({min_len}) exceeds maxLength ({max_len})")

    min_items = node.get("minItems")
    max_items = node.get("maxItems")
    if _is_num(min_items) and _is_num(max_items) and min_items > max_items:
        conflicts.append(f"{path}: minItems ({min_items}) exceeds maxItems ({max_items})")

    raw_type = node.get("type")
    if (
        raw_type == "integer"
        and lo is not None
        and hi is not None
        and lo <= hi
        and math.ceil(lo) > math.floor(hi)
    ):
        conflicts.append(
            f"{path}: no integer exists between minimum ({lo}) and maximum ({hi})"
        )

    if isinstance(node.get("properties"), dict):
        for prop_name, prop_schema in sorted(node["properties"].items()):
            if isinstance(prop_schema, dict):
                conflicts.extend(
                    detect_conflicting_constraints(
                        prop_schema,
                        root=eff_root,
                        path=f"{path}.properties.{prop_name}",
                        _seen=_seen,
                        _depth=_depth + 1,
                    )
                )
    if isinstance(node.get("items"), dict):
        conflicts.extend(
            detect_conflicting_constraints(
                node["items"],
                root=eff_root,
                path=f"{path}.items",
                _seen=_seen,
                _depth=_depth + 1,
            )
        )
    if isinstance(node.get("additionalProperties"), dict):
        conflicts.extend(
            detect_conflicting_constraints(
                node["additionalProperties"],
                root=eff_root,
                path=f"{path}.additionalProperties",
                _seen=_seen,
                _depth=_depth + 1,
            )
        )
    return conflicts


def _synthesize_string(node: dict[str, Any]) -> str:
    min_len = int(node["minLength"]) if _is_num(node.get("minLength")) else 0
    max_len = int(node["maxLength"]) if _is_num(node.get("maxLength")) else max(min_len, 6)
    target = min(max(min_len, 1 if max_len >= 1 else 0), max_len)
    pattern = node.get("pattern")
    if isinstance(pattern, str):
        for sample in ("a" * target, "1" * target, "abc", "123", "a1", "ok", ""):
            if len(sample) < min_len or len(sample) > max_len:
                continue
            try:
                if re.search(pattern, sample) is not None:
                    return sample
            except re.error:
                break
    return "a" * target


def _synthesize_number(node: dict[str, Any], *, as_int: bool) -> int | float:
    lo = _to_decimal(node.get("minimum"))
    ex_lo = _to_decimal(node.get("exclusiveMinimum"))
    hi = _to_decimal(node.get("maximum"))
    ex_hi = _to_decimal(node.get("exclusiveMaximum"))
    mult = _to_decimal(node.get("multipleOf"))
    if mult is not None and mult <= 0:
        mult = None

    step_fallback = Decimal(1) if as_int else Decimal("0.5")
    if lo is not None:
        effective_lo = lo
    elif ex_lo is not None:
        effective_lo = ex_lo + step_fallback
    else:
        effective_lo = Decimal(0)
    if ex_lo is not None and (lo is None or ex_lo >= lo):
        effective_lo = ex_lo + step_fallback
    if hi is not None:
        effective_hi = hi
    elif ex_hi is not None:
        effective_hi = ex_hi - step_fallback
    else:
        effective_hi = effective_lo + Decimal(10)
    if ex_hi is not None and (hi is None or ex_hi <= hi):
        effective_hi = ex_hi - step_fallback

    if mult is not None:
        step = mult
        if as_int and step != step.to_integral_value():
            step = Decimal(1)
        start_k = math.ceil(effective_lo / step) if step > 0 else 0
        cand = start_k * step
        if cand <= effective_hi and (not as_int or cand == cand.to_integral_value()):
            val = int(cand) if as_int or cand == cand.to_integral_value() else float(cand)
            if validate_schema_instance(node, val) is True:
                return val

    if as_int:
        start = math.ceil(effective_lo)
        end = math.floor(effective_hi)
        for cand_int in (start, end, (start + end) // 2):
            if start <= cand_int <= end:
                return int(cand_int)
        return int(start)

    mid = (effective_lo + effective_hi) / Decimal(2)
    return int(mid) if mid == mid.to_integral_value() else float(mid)


def _synthesize_valid(
    schema: dict[str, Any],
    *,
    root: dict[str, Any],
    _depth: int = 0,
    _seen: frozenset[str] = frozenset(),
) -> Any:
    """Synthesize a best-effort valid instance satisfying ``schema``."""
    if _depth > 12 or not isinstance(schema, dict):
        return None
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in _seen:
            return None
        _seen = _seen | {ref}
    node, inconclusive = _deref_node(schema, root)
    if inconclusive or node is None:
        return None

    if "const" in node:
        return node["const"]
    if isinstance(node.get("enum"), list) and node["enum"]:
        return node["enum"][0]
    if isinstance(node.get("anyOf"), list) and node["anyOf"]:
        for sub in node["anyOf"]:
            if isinstance(sub, dict):
                cand = _synthesize_valid(sub, root=root, _depth=_depth + 1, _seen=_seen)
                if validate_schema_instance(node, cand, root=root) is True:
                    return cand

    raw_type = node.get("type")
    if isinstance(raw_type, list) and raw_type:
        t = str(raw_type[0])
    elif isinstance(raw_type, str):
        t = raw_type
    elif "properties" in node or "required" in node or "additionalProperties" in node:
        t = "object"
    elif "items" in node or "minItems" in node or "maxItems" in node:
        t = "array"
    else:
        t = "string"

    if t == "string":
        return _synthesize_string(node)
    if t == "integer":
        return _synthesize_number(node, as_int=True)
    if t == "number":
        return _synthesize_number(node, as_int=False)
    if t == "boolean":
        return True
    if t == "null":
        return None
    if t == "array":
        min_items = int(node["minItems"]) if _is_num(node.get("minItems")) else 0
        items_schema = node.get("items") if isinstance(node.get("items"), dict) else {}
        if min_items == 0:
            return []
        result: list[Any] = []
        base = _synthesize_valid(items_schema, root=root, _depth=_depth + 1, _seen=_seen)
        for i in range(min_items):
            if node.get("uniqueItems") and i > 0 and isinstance(base, str):
                result.append(f"{base}_{i}")
            elif (
                node.get("uniqueItems")
                and i > 0
                and isinstance(base, int)
                and not isinstance(base, bool)
            ):
                result.append(base + i)
            else:
                result.append(base)
        return result
    if t == "object":
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        required = list(node.get("required") or ())
        obj: dict[str, Any] = {}
        for key in required:
            if key in props and isinstance(props[key], dict):
                obj[key] = _synthesize_valid(props[key], root=root, _depth=_depth + 1, _seen=_seen)
            else:
                obj[key] = "sample"
        dep_req = node.get("dependentRequired")
        if isinstance(dep_req, dict):
            changed = True
            while changed:
                changed = False
                for trigger, deps in dep_req.items():
                    if trigger in obj:
                        for d in deps or ():
                            if d not in obj:
                                obj[d] = (
                                    _synthesize_valid(
                                        props[d],
                                        root=root,
                                        _depth=_depth + 1,
                                        _seen=_seen,
                                    )
                                    if d in props and isinstance(props[d], dict)
                                    else "sample"
                                )
                                changed = True
        return obj
    return "sample"


def _parse_schema_path(json_path: str) -> tuple[list[tuple[str, str]], str | None]:
    """Parse paths like ``$.properties.a.items.enum`` into navigation steps and leaf keyword."""
    if not json_path.startswith("$"):
        return [], None
    rest = json_path[1:].lstrip(".")
    if not rest:
        return [], None
    tokens = rest.split(".")
    steps: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "properties" and idx + 1 < len(tokens):
            steps.append(("property", tokens[idx + 1]))
            idx += 2
        elif tok == "items":
            steps.append(("items", ""))
            idx += 1
        elif tok == "additionalProperties":
            if idx == len(tokens) - 1:
                return steps, "additionalProperties"
            steps.append(("additionalProperties", ""))
            idx += 1
        elif tok == "dependentRequired" and idx + 1 < len(tokens):
            return steps, f"dependentRequired:{tokens[idx + 1]}"
        elif tok in _CONSTRAINT_LEAF_KEYS:
            return steps, tok
        else:
            break
    return steps, None


def _node_at_steps(
    schema: dict[str, Any],
    steps: list[tuple[str, str]],
    *,
    root: dict[str, Any],
) -> dict[str, Any]:
    cur, _ = _deref_node(schema, root)
    if cur is None:
        return {}
    for kind, key in steps:
        if kind == "property":
            props = cur.get("properties") if isinstance(cur.get("properties"), dict) else {}
            nxt = props.get(key)
        elif kind == "items":
            nxt = cur.get("items")
        elif kind == "additionalProperties":
            nxt = cur.get("additionalProperties")
        else:
            nxt = None
        if not isinstance(nxt, dict):
            return {}
        cur, _ = _deref_node(nxt, root)
        if cur is None:
            return {}
    return cur


def _embed_value_at_steps(
    accepting_schema: dict[str, Any],
    root: dict[str, Any],
    steps: list[tuple[str, str]],
    value: Any,
) -> Any:
    """Wrap ``value`` in a valid container object/array matching ``accepting_schema``."""
    if not steps:
        return value
    kind, key = steps[0]
    node, _ = _deref_node(accepting_schema, root)
    if node is None:
        node = {}
    if kind == "property":
        base = _synthesize_valid(node, root=root)
        obj = dict(base) if isinstance(base, dict) else {}
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        sub_schema = props.get(key) if isinstance(props.get(key), dict) else {}
        if len(steps) == 1 and value is _OMIT:
            obj.pop(key, None)
            return obj
        obj[key] = _embed_value_at_steps(sub_schema, root, steps[1:], value)
        return obj
    if kind == "items":
        sub_schema = node.get("items") if isinstance(node.get("items"), dict) else {}
        elem = _embed_value_at_steps(sub_schema, root, steps[1:], value)
        arr = [elem]
        min_items = int(node["minItems"]) if _is_num(node.get("minItems")) else 0
        if min_items > 1:
            pad_val = _synthesize_valid(sub_schema, root=root)
            for idx in range(1, min_items):
                if node.get("uniqueItems") and isinstance(pad_val, str):
                    arr.append(f"{pad_val}_pad_{idx}")
                elif (
                    node.get("uniqueItems")
                    and isinstance(pad_val, int)
                    and not isinstance(pad_val, bool)
                ):
                    arr.append(pad_val + idx + 1)
                else:
                    arr.append(pad_val)
        return arr
    if kind == "additionalProperties":
        base = _synthesize_valid(node, root=root)
        obj = dict(base) if isinstance(base, dict) else {}
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        extra_key = "__extra__"
        while extra_key in props or extra_key in obj:
            extra_key += "_"
        sub_schema = (
            node.get("additionalProperties")
            if isinstance(node.get("additionalProperties"), dict)
            else {}
        )
        obj[extra_key] = _embed_value_at_steps(sub_schema, root, steps[1:], value)
        return obj
    return value


def _candidate_values_for_node(
    acc_node: dict[str, Any],
    rej_node: dict[str, Any],
    leaf: str | None,
    *,
    acc_root: dict[str, Any],
    rej_root: dict[str, Any],
    change: SchemaChange,
    direction: DiffDirection,
) -> list[Any]:
    """Produce candidate values likely accepted by ``acc_node`` and rejected by ``rej_node``."""
    candidates: list[Any] = []

    def _add(*vals: Any) -> None:
        for v in vals:
            if v is _OMIT:
                if not any(existing is _OMIT for existing in candidates):
                    candidates.append(v)
            elif not any(
                _json_equal(v, existing) for existing in candidates if existing is not _OMIT
            ):
                candidates.append(v)

    if leaf == "enum":
        acc_enum = acc_node.get("enum")
        rej_enum = rej_node.get("enum")
        if isinstance(acc_enum, list):
            for v in acc_enum:
                if not isinstance(rej_enum, list) or not any(_json_equal(v, r) for r in rej_enum):
                    _add(v)
        if isinstance(rej_enum, list):
            probes = (
                "__unexpected__", "invalid", "", 0, 1, 999999, -1, 1.5, True, False, None, [], {}
            )
            for probe in probes:
                if not any(_json_equal(probe, r) for r in rej_enum):
                    _add(probe)

    if leaf == "const":
        if "const" in acc_node:
            _add(acc_node["const"])
        if "const" in rej_node:
            c = rej_node["const"]
            if isinstance(c, str):
                _add(f"{c}_other", "other")
            elif isinstance(c, bool):
                _add(not c, 1 if c else 0)
            elif isinstance(c, int | float):
                _add(c + 1, c - 1, c == 1)
            else:
                _add("__other__", 0)

    if leaf == "type":
        for sample in ("sample", 0, 1, 1.5, True, False, None, [], {}):
            _add(sample)

    if leaf in ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum", "multipleOf"):
        nums: list[int | float] = []
        deltas = (
            Decimal("-2"), Decimal("-1"), Decimal("-0.5"), Decimal(0),
            Decimal("0.5"), Decimal(1), Decimal(2),
        )
        for kw in ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"):
            for node_src in (acc_node, rej_node):
                d = _to_decimal(node_src.get(kw))
                if d is not None:
                    for delta in deltas:
                        val = d + delta
                        nums.append(int(val) if val == val.to_integral_value() else float(val))
        nums.extend([0, 1, 2, 3, 5, 7, 10, 1.5, -1, 100, 1000])
        if _is_num(acc_node.get("minimum")) and _is_num(acc_node.get("maximum")):
            lo_d = Decimal(str(acc_node["minimum"]))
            hi_d = Decimal(str(acc_node["maximum"]))
            mid = (lo_d + hi_d) / Decimal(2)
            nums.append(int(mid) if mid == mid.to_integral_value() else float(mid))
        _add(*nums)

    if leaf in ("minLength", "maxLength"):
        lengths = {0, 1, 2, 3, 5, 10, 20, 64}
        for kw in ("minLength", "maxLength"):
            for node_src in (acc_node, rej_node):
                v = node_src.get(kw)
                if _is_num(v):
                    iv = int(v)
                    lengths.update({max(0, iv - 1), iv, iv + 1})
        for n in sorted(lengths):
            _add("a" * n)

    if leaf == "pattern":
        _add("", "abc", "ABC", "123", "abc123", "a-b_c", "!", " ", "hello world", "0000", "zzz")

    if leaf in ("minItems", "maxItems", "uniqueItems"):
        item_schema = acc_node.get("items") if isinstance(acc_node.get("items"), dict) else {}
        base_item = _synthesize_valid(item_schema, root=acc_root)
        if isinstance(base_item, str):
            other_item: Any = f"{base_item}_2"
        elif isinstance(base_item, int) and not isinstance(base_item, bool):
            other_item = base_item + 1
        else:
            other_item = "alt"
        lengths = {0, 1, 2, 3, 4}
        for kw in ("minItems", "maxItems"):
            for node_src in (acc_node, rej_node):
                v = node_src.get(kw)
                if _is_num(v):
                    iv = int(v)
                    lengths.update({max(0, iv - 1), iv, iv + 1})
        if leaf == "uniqueItems":
            _add([base_item, base_item])
        for n in sorted(lengths):
            if n == 0:
                _add([])
            else:
                _add([base_item if i % 2 == 0 else other_item for i in range(n)])
                _add([base_item for _ in range(n)])

    if leaf == "required":
        match = re.search(r"'([^']+)'", change.message)
        if match:
            prop_name = match.group(1)
            base_obj = _synthesize_valid(acc_node, root=acc_root)
            if isinstance(base_obj, dict):
                omitted = dict(base_obj)
                omitted.pop(prop_name, None)
                _add(omitted)

    if leaf and leaf.startswith("dependentRequired:"):
        trigger = leaf.split(":", 1)[1]
        base_obj = _synthesize_valid(acc_node, root=acc_root)
        props = acc_node.get("properties") if isinstance(acc_node.get("properties"), dict) else {}
        obj = dict(base_obj) if isinstance(base_obj, dict) else {}
        if trigger not in obj:
            obj[trigger] = (
                _synthesize_valid(props[trigger], root=acc_root)
                if trigger in props and isinstance(props[trigger], dict)
                else "sample"
            )
        rej_deps = (rej_node.get("dependentRequired") or {}).get(trigger) or []
        for dep in rej_deps:
            obj.pop(dep, None)
        _add(obj)

    if leaf == "additionalProperties":
        base_obj = _synthesize_valid(acc_node, root=acc_root)
        obj = dict(base_obj) if isinstance(base_obj, dict) else {}
        props = set((acc_node.get("properties") or {}).keys()) | set(
            (rej_node.get("properties") or {}).keys()
        )
        extra_key = "__extra__"
        while extra_key in props or extra_key in obj:
            extra_key += "_"
        for extra_val in ("extra", 1, True, None, [], {}):
            cand_obj = dict(obj)
            cand_obj[extra_key] = extra_val
            _add(cand_obj)

    if leaf == "anyOf":
        for branch in acc_node.get("anyOf") or ():
            if isinstance(branch, dict):
                _add(_synthesize_valid(branch, root=acc_root))
        for branch in rej_node.get("anyOf") or ():
            if isinstance(branch, dict):
                _add(_synthesize_valid(branch, root=rej_root))

    if leaf is None and change.code in ("TSD102", "TSD103", "TSD105"):
        _add(_OMIT)
        _add(_synthesize_valid(acc_node, root=acc_root))
        if change.code == "TSD102":
            # Property removed: candidate might reject it when additionalProperties is false.
            _add(_synthesize_valid(acc_node, root=acc_root))

    _ = direction
    return candidates


def _random_value_for_node(
    node: dict[str, Any],
    rng: random.Random,
    *,
    root: dict[str, Any],
    depth: int = 0,
) -> Any:
    if depth > 4:
        return rng.choice(["x", 1, True, None])
    node_resolved, inconclusive = _deref_node(node, root)
    if inconclusive or node_resolved is None:
        return rng.choice(["x", 1, 1.5, True, False, None])
    if (
        "enum" in node_resolved
        and isinstance(node_resolved["enum"], list)
        and node_resolved["enum"]
    ):
        return rng.choice([*node_resolved["enum"], "__other__", 1, True])
    if "const" in node_resolved:
        return rng.choice([node_resolved["const"], "__other__", 0, 1, True, False])
    raw_type = node_resolved.get("type")
    if isinstance(raw_type, list) and raw_type:
        t = str(rng.choice(raw_type))
    elif isinstance(raw_type, str):
        t = raw_type
    elif "properties" in node_resolved:
        t = "object"
    elif "items" in node_resolved:
        t = "array"
    else:
        t = rng.choice(["string", "integer", "number", "boolean", "null", "array", "object"])

    if t == "integer":
        lo = _to_decimal(node_resolved.get("minimum"))
        hi = _to_decimal(node_resolved.get("maximum"))
        lo_i = int(lo) - 2 if lo is not None else -5
        hi_i = int(hi) + 2 if hi is not None else 20
        if lo_i > hi_i:
            lo_i, hi_i = hi_i, lo_i
        return rng.randint(lo_i, min(hi_i, lo_i + 100))
    if t == "number":
        lo = _to_decimal(node_resolved.get("minimum"))
        hi = _to_decimal(node_resolved.get("maximum"))
        lo_f = float(lo) - 1.0 if lo is not None else -5.0
        hi_f = float(hi) + 1.0 if hi is not None else 20.0
        if lo_f > hi_f:
            lo_f, hi_f = hi_f, lo_f
        return round(rng.uniform(lo_f, min(hi_f, lo_f + 100.0)), 2)
    if t == "string":
        min_l = int(node_resolved["minLength"]) if _is_num(node_resolved.get("minLength")) else 0
        max_l = int(node_resolved["maxLength"]) if _is_num(node_resolved.get("maxLength")) else 8
        lo_s = max(0, min_l - 1)
        hi_s = min(max_l + 2, 32)
        if lo_s > hi_s:
            lo_s, hi_s = hi_s, lo_s
        size = rng.randint(max(0, lo_s), max(0, hi_s))
        return rng.choice(["a" * size, "1" * size, "abc", "x-y", ""])
    if t == "boolean":
        return rng.choice([True, False])
    if t == "null":
        return None
    if t == "array":
        raw_items = node_resolved.get("items")
        items_schema = raw_items if isinstance(raw_items, dict) else {}
        count = rng.randint(0, 4)
        if count == 0:
            return []
        if rng.random() < 0.35:
            val = _random_value_for_node(items_schema, rng, root=root, depth=depth + 1)
            return [val, val]
        return [
            _random_value_for_node(items_schema, rng, root=root, depth=depth + 1)
            for _ in range(count)
        ]
    if t == "object":
        raw_props = node_resolved.get("properties")
        props = raw_props if isinstance(raw_props, dict) else {}
        obj: dict[str, Any] = {}
        for k, sub in props.items():
            if rng.random() < 0.75 and isinstance(sub, dict):
                obj[k] = _random_value_for_node(sub, rng, root=root, depth=depth + 1)
        if rng.random() < 0.25:
            obj["__extra__"] = rng.choice(["x", 1])
        return obj
    return "x"


def _human_reason(change: SchemaChange, direction: DiffDirection) -> str:
    if change.code == "TSD105" and change.json_path.endswith(".enum"):
        return (
            "Previously accepted value removed"
            if direction == "input"
            else "New output enum value added"
        )
    if change.code == "TSD110":
        return change.message
    return change.message


def _generate_witness_with_status(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    change: SchemaChange,
    *,
    direction: DiffDirection = "input",
    seed: int = 0,
    budget: int = 256,
    timeout_seconds: float = 0.5,
    outer_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[WitnessReport, SearchStatus]:
    """Construct a witness report plus one exact search accounting status."""
    if change.code == "TSD110":
        return (
            WitnessReport(
                classification="inconclusive",
                direction=direction,
                path=change.json_path,
                reason=_human_reason(change, direction),
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "not_applicable",
        )

    if change.severity != "breaking":
        return (
            WitnessReport(
                classification="info" if change.severity == "info" else "compatible",
                direction=direction,
                path=change.json_path,
                reason=change.message,
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "not_applicable",
        )

    if change.code == "TSD101":
        return (
            WitnessReport(
                classification="breaking",
                direction=direction,
                path=change.json_path,
                reason=change.message,
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "not_applicable",
        )

    now = clock()
    if outer_deadline is not None and now >= outer_deadline:
        return (
            WitnessReport(
                classification="breaking",
                direction=direction,
                path=change.json_path,
                reason="Counterexample search skipped: total explanation deadline reached",
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "skipped_deadline",
        )

    if budget <= 0:
        return (
            WitnessReport(
                classification="inconclusive",
                direction=direction,
                path=change.json_path,
                reason="Counterexample search exhausted its budget",
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "budget_exhausted",
        )

    if timeout_seconds <= 0:
        return (
            WitnessReport(
                classification="inconclusive",
                direction=direction,
                path=change.json_path,
                reason="Counterexample search exhausted its budget",
                witness=None,
                baseline_valid=None,
                candidate_valid=None,
                verification="unproven",
                code=change.code,
                tool_name=change.tool_name,
            ),
            "timed_out",
        )

    effective_timeout = (
        min(timeout_seconds, outer_deadline - now)
        if outer_deadline is not None
        else timeout_seconds
    )
    deadline = now + effective_timeout
    conflicts = detect_conflicting_constraints(old_schema) + detect_conflicting_constraints(
        new_schema
    )
    acc_schema, rej_schema = (
        (old_schema, new_schema) if direction == "input" else (new_schema, old_schema)
    )
    steps, leaf = _parse_schema_path(change.json_path)
    acc_node = _node_at_steps(acc_schema, steps, root=acc_schema)
    rej_node = _node_at_steps(rej_schema, steps, root=rej_schema)

    checks = 0
    hit_deadline = False

    def _try_candidate(candidate: Any) -> WitnessReport | None:
        nonlocal checks, hit_deadline
        if checks >= budget:
            return None
        if clock() >= deadline:
            hit_deadline = True
            return None
        checks += 1
        base_ok = validate_schema_instance(old_schema, candidate)
        cand_ok = validate_schema_instance(new_schema, candidate)
        if base_ok is None or cand_ok is None:
            return None
        is_witness = (
            (base_ok is True and cand_ok is False)
            if direction == "input"
            else (base_ok is False and cand_ok is True)
        )
        if is_witness:
            return WitnessReport(
                classification="breaking",
                direction=direction,
                path=change.json_path,
                reason=_human_reason(change, direction),
                witness=candidate,
                baseline_valid=base_ok,
                candidate_valid=cand_ok,
                verification="confirmed",
                code=change.code,
                tool_name=change.tool_name,
            )
        return None

    targeted = _candidate_values_for_node(
        acc_node,
        rej_node,
        leaf,
        acc_root=acc_schema,
        rej_root=rej_schema,
        change=change,
        direction=direction,
    )
    for val in targeted:
        if checks >= budget:
            break
        if clock() >= deadline:
            hit_deadline = True
            break
        embedded = _embed_value_at_steps(acc_schema, acc_schema, steps, val)
        hit = _try_candidate(embedded)
        if hit is not None:
            return hit, "confirmed"

    # Fall back to deterministic seeded random probing at root and parent node.
    rng = random.Random(seed)
    while checks < budget and not hit_deadline:
        if clock() >= deadline:
            hit_deadline = True
            break
        cand = _random_value_for_node(acc_schema, rng, root=acc_schema)
        hit = _try_candidate(cand)
        if hit is not None:
            return hit, "confirmed"
        if steps and checks < budget and not hit_deadline:
            if clock() >= deadline:
                hit_deadline = True
                break
            sub_val = _random_value_for_node(acc_node or acc_schema, rng, root=acc_schema)
            embedded = _embed_value_at_steps(acc_schema, acc_schema, steps, sub_val)
            hit = _try_candidate(embedded)
            if hit is not None:
                return hit, "confirmed"

    if conflicts:
        reason = f"Conflicting constraints prevent witness synthesis: {'; '.join(conflicts)}"
        status: SearchStatus = "completed_no_witness"
        classification: WitnessClassification = "inconclusive"
    elif hit_deadline:
        reason = (
            "Counterexample search timed out before finding a witness"
            if outer_deadline is not None
            else "Counterexample search exhausted its budget"
        )
        status = "timed_out"
        classification = "breaking"
    elif checks >= budget:
        reason = "Counterexample search exhausted its budget"
        status = "budget_exhausted"
        classification = "breaking"
    else:
        reason = _human_reason(change, direction)
        status = "completed_no_witness"
        classification = "breaking"

    return (
        WitnessReport(
            classification=classification,
            direction=direction,
            path=change.json_path,
            reason=reason,
            witness=None,
            baseline_valid=None,
            candidate_valid=None,
            verification="unproven",
            code=change.code,
            tool_name=change.tool_name,
        ),
        status,
    )


def generate_witness_for_change(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    change: SchemaChange,
    *,
    direction: DiffDirection = "input",
    seed: int = 0,
    budget: int = 256,
    timeout_seconds: float = 0.5,
) -> WitnessReport:
    """Attempt to construct and verify a concrete counterexample for one ``SchemaChange``."""
    report, _ = _generate_witness_with_status(
        old_schema,
        new_schema,
        change,
        direction=direction,
        seed=seed,
        budget=budget,
        timeout_seconds=timeout_seconds,
    )
    return report


def find_counterexample(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    *,
    direction: DiffDirection = "input",
    changes: list[SchemaChange] | None = None,
    seed: int = 0,
    budget: int = 256,
    timeout_seconds: float = 0.5,
) -> tuple[Any, bool | None, bool | None]:
    """Search for any concrete witness separating ``old_schema`` and ``new_schema``."""
    deadline = time.monotonic() + timeout_seconds
    if changes:
        per_change_budget = max(8, budget // max(1, len(changes)))
        for ch in changes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None, None, None
            if ch.severity == "breaking":
                res = generate_witness_for_change(
                    old_schema,
                    new_schema,
                    ch,
                    direction=direction,
                    seed=seed,
                    budget=per_change_budget,
                    timeout_seconds=remaining,
                )
                if res.verification == "confirmed":
                    return res.witness, res.baseline_valid, res.candidate_valid

    acc_schema = old_schema if direction == "input" else new_schema
    rng = random.Random(seed)
    for _ in range(budget):
        if time.monotonic() >= deadline:
            return None, None, None
        cand = _random_value_for_node(acc_schema, rng, root=acc_schema)
        base_ok = validate_schema_instance(old_schema, cand)
        cand_ok = validate_schema_instance(new_schema, cand)
        if base_ok is None or cand_ok is None:
            continue
        if (direction == "input" and base_ok and not cand_ok) or (
            direction == "output" and not base_ok and cand_ok
        ):
            return cand, base_ok, cand_ok
    return None, None, None


def explain_schema_diff_batch(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    changes: list[SchemaChange],
    *,
    direction: DiffDirection = "input",
    seed: int = 0,
    budget: int = 256,
    timeout_seconds: float = 0.5,
    total_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
    start_time: float | None = None,
) -> ExplainBatchResult:
    """Explain findings under one cooperative monotonic deadline.

    NOTE: This deadline is cooperative in Python and cannot forcibly interrupt a
    single blocking validator call already in progress.
    """
    if total_seconds is not None:
        total_seconds = validate_explain_total_seconds(total_seconds)
    started = clock() if start_time is None else start_time
    eff_deadline = (
        deadline
        if deadline is not None
        else (started + total_seconds if total_seconds is not None else None)
    )

    reports: list[WitnessReport] = []
    statuses: list[SearchStatus] = []
    for change in changes:
        report, status = _generate_witness_with_status(
            old_schema,
            new_schema,
            change,
            direction=direction,
            seed=seed,
            budget=budget,
            timeout_seconds=timeout_seconds,
            outer_deadline=eff_deadline,
            clock=clock,
        )
        reports.append(report)
        statuses.append(status)

    elapsed = clock() - started
    exhausted = any(s in ("skipped_deadline", "timed_out") for s in statuses)
    return ExplainBatchResult(
        reports=reports,
        statuses=tuple(statuses),
        total_seconds_budget=total_seconds,
        elapsed_seconds=elapsed,
        exhausted=exhausted,
    )


def explain_schema_diff(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    changes: list[SchemaChange],
    *,
    direction: DiffDirection = "input",
    seed: int = 0,
    budget: int = 256,
    timeout_seconds: float = 0.5,
) -> list[WitnessReport]:
    """Build structured explanations and optional witnesses for every schema diff finding."""
    return explain_schema_diff_batch(
        old_schema,
        new_schema,
        changes,
        direction=direction,
        seed=seed,
        budget=budget,
        timeout_seconds=timeout_seconds,
    ).reports
