"""Differential testing against an independent JSON Schema Draft 2020-12 oracle."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from toolschema_doctor import diff_schemas, load_tools_from_paths

CORPUS_DIR = Path(__file__).resolve().parents[1] / "benchmarks" / "corpus"


def _is_valid_draft202012(schema: dict[str, Any], instance: Any) -> bool:
    """Validate an instance with the independent ``jsonschema`` reference validator."""
    return Draft202012Validator(schema).is_valid(instance)


def test_input_narrowing_rejects_old_valid_witness() -> None:
    scenarios: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = [
        (
            {
                "type": "object",
                "properties": {"amount": {"type": "integer", "minimum": 1, "maximum": 100}},
                "required": ["amount"],
            },
            {
                "type": "object",
                "properties": {"amount": {"type": "integer", "minimum": 1, "maximum": 50}},
                "required": ["amount"],
            },
            {"amount": 75},
        ),
        (
            {
                "type": "object",
                "properties": {"code": {"type": "string", "minLength": 2, "maxLength": 10}},
                "required": ["code"],
            },
            {
                "type": "object",
                "properties": {"code": {"type": "string", "pattern": "^[0-9]+$"}},
                "required": ["code"],
            },
            {"code": "abc"},
        ),
        (
            {
                "type": "object",
                "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
                "required": ["tags"],
            },
            {
                "type": "object",
                "properties": {
                    "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
                },
                "required": ["tags"],
            },
            {"tags": ["dup", "dup"]},
        ),
        (
            {
                "type": "object",
                "properties": {"step": {"type": "integer"}},
                "required": ["step"],
            },
            {
                "type": "object",
                "properties": {"step": {"type": "integer", "multipleOf": 5}},
                "required": ["step"],
            },
            {"step": 7},
        ),
    ]

    for old, new, witness in scenarios:
        assert _is_valid_draft202012(old, witness)
        assert not _is_valid_draft202012(new, witness)
        changes = diff_schemas(old, new, tool_name="oracle_tool", direction="input")
        assert any(c.severity == "breaking" for c in changes)


def test_output_widening_breaks_existing_consumer() -> None:
    scenarios: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = [
        (
            {
                "type": "object",
                "properties": {"amount": {"type": "integer", "minimum": 0, "maximum": 100}},
                "required": ["amount"],
            },
            {
                "type": "object",
                "properties": {"amount": {"type": "number", "minimum": 0, "maximum": 200}},
                "required": ["amount"],
            },
            {"amount": 150.5},
        ),
        (
            {
                "type": "object",
                "properties": {"status": {"type": "string", "enum": ["ok", "fail"]}},
                "required": ["status"],
            },
            {
                "type": "object",
                "properties": {"status": {"type": "string", "enum": ["ok", "fail", "pending"]}},
                "required": ["status"],
            },
            {"status": "pending"},
        ),
    ]

    for old, new, output_sample in scenarios:
        assert _is_valid_draft202012(new, output_sample)
        assert not _is_valid_draft202012(old, output_sample)

        output_changes = diff_schemas(old, new, tool_name="oracle_tool", direction="output")
        assert any(c.severity == "breaking" for c in output_changes)

        input_changes = diff_schemas(old, new, tool_name="oracle_tool", direction="input")
        assert not any(c.severity == "breaking" for c in input_changes)


def test_corpus_schemas_are_valid_draft202012() -> None:
    manifest = json.loads((CORPUS_DIR / "expected_results.json").read_text(encoding="utf-8"))
    for case in manifest["cases"]:
        for key in ("baseline", "candidate"):
            tools, diags = load_tools_from_paths([CORPUS_DIR / case[key]])
            assert not diags
            for tool in tools:
                Draft202012Validator.check_schema(tool.schema)


def _rand_prop_schema(rng: random.Random) -> tuple[dict[str, Any], list[Any]]:
    kind = rng.choice(["int_range", "number_range", "enum", "string_len", "string_array"])
    if kind == "int_range":
        lo = rng.choice([0, 5, 10])
        hi = lo + rng.choice([10, 25, 50])
        candidates = [lo - 1, lo, (lo + hi) // 2, hi, hi + 1, 1.5, "x"]
        return {"type": "integer", "minimum": lo, "maximum": hi}, candidates
    if kind == "number_range":
        lo = rng.choice([0.0, 5.0])
        hi = lo + rng.choice([20.0, 60.0])
        candidates = [lo - 0.5, lo, (lo + hi) / 2, hi, hi + 0.5, int(lo + 1), "x"]
        return {"type": "number", "minimum": lo, "maximum": hi}, candidates
    if kind == "enum":
        choices = [["a", "b"], ["a", "b", "c"], ["a"], ["b", "c"]]
        picked = rng.choice(choices)
        return {"type": "string", "enum": picked}, ["a", "b", "c", "d", 1]
    if kind == "string_len":
        lo = rng.choice([1, 3])
        hi = lo + rng.choice([4, 8])
        candidates = ["", "a" * lo, "b" * (lo + 2), "c" * hi, "d" * (hi + 2)]
        return {"type": "string", "minLength": lo, "maxLength": hi}, candidates

    lo = rng.choice([0, 1])
    hi = lo + rng.choice([2, 3])
    uniq = rng.choice([False, True])
    candidates = [[], ["x"], ["x", "x"], ["x", "y", "z"], ["a", "b", "c", "d", "e"]]
    schema: dict[str, Any] = {
        "type": "array",
        "items": {"type": "string"},
        "minItems": lo,
        "maxItems": hi,
    }
    if uniq:
        schema["uniqueItems"] = True
    return schema, candidates


def _make_widening_pair(
    rng: random.Random,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[Any]]]:
    """Generate a pair that is usually input-compatible (wider candidate) or output-compatible."""
    mode = rng.choice(["input_widen", "output_narrow"])
    lo_a, hi_a = rng.choice([(10, 50), (5, 25), (0, 20)])
    pool = [lo_a - 2, lo_a, (lo_a + hi_a) // 2, hi_a, hi_a + 10, lo_a + 0.5, "bad"]
    if mode == "input_widen":
        old_s: dict[str, Any] = {
            "type": "object",
            "properties": {
                "n": {"type": "integer", "minimum": lo_a, "maximum": hi_a},
                "status": {"type": "string", "enum": ["ok", "warn"]},
            },
            "required": ["n", "status"],
            "additionalProperties": False,
        }
        new_s: dict[str, Any] = {
            "type": "object",
            "properties": {
                "n": {
                    "type": rng.choice(["integer", "number"]),
                    "minimum": lo_a - 5,
                    "maximum": hi_a + 20,
                },
                "status": {"type": "string", "enum": ["ok", "warn", "info"]},
            },
            "required": ["n"] if rng.random() < 0.5 else ["n", "status"],
            "additionalProperties": rng.choice([True, False]),
        }
    else:
        old_s = {
            "type": "object",
            "properties": {
                "n": {"type": "number", "minimum": lo_a - 5, "maximum": hi_a + 20},
                "status": {"type": "string", "enum": ["ok", "warn", "info"]},
            },
            "required": ["n"],
            "additionalProperties": True,
        }
        new_s = {
            "type": "object",
            "properties": {
                "n": {"type": rng.choice(["integer", "number"]), "minimum": lo_a, "maximum": hi_a},
                "status": {"type": "string", "enum": ["ok", "warn"]},
            },
            "required": ["n", "status"],
            "additionalProperties": False,
        }
    return old_s, new_s, {"n": pool, "status": ["ok", "warn", "info", "other"]}


def test_randomized_bidirectional_oracle_differential() -> None:
    """Differential check using Draft202012Validator as an independent oracle."""
    rng = random.Random(20261229)
    compatible_input_checked = 0
    breaking_input_witnessed = 0
    compatible_output_checked = 0
    breaking_output_witnessed = 0

    for idx in range(300):
        samples: list[dict[str, Any]] = []
        if idx < 120:
            old_schema, new_schema, val_pool = _make_widening_pair(rng)
            for _ in range(16):
                obj: dict[str, Any] = {
                    "n": rng.choice(val_pool["n"]),
                    "status": rng.choice(val_pool["status"]),
                }
                if rng.random() < 0.25:
                    obj.pop("status", None)
                if rng.random() < 0.2:
                    obj["extra_field"] = "unexpected"
                samples.append(obj)
        else:
            keys = ["alpha", "beta", "gamma"]
            old_props: dict[str, Any] = {}
            new_props: dict[str, Any] = {}
            val_pool = {}

            for key in keys[: rng.randint(1, 3)]:
                s_old, c_old = _rand_prop_schema(rng)
                s_new, c_new = _rand_prop_schema(rng)
                old_props[key] = s_old
                new_props[key] = s_new
                val_pool[key] = c_old + c_new

            if rng.random() < 0.25 and "gamma" in old_props and len(old_props) > 1:
                new_props.pop("gamma", None)

            old_req = [k for k in old_props if rng.random() < 0.5]
            new_req = [k for k in new_props if rng.random() < 0.5]

            old_schema = {
                "type": "object",
                "properties": old_props,
                "required": old_req,
                "additionalProperties": rng.choice([True, False]),
            }
            new_schema = {
                "type": "object",
                "properties": new_props,
                "required": new_req,
                "additionalProperties": rng.choice([True, False]),
            }

            all_keys = list(set(old_props) | set(new_props))
            for _sample_idx in range(12):
                obj = {}
                for key in all_keys:
                    if key in old_req or key in new_req or rng.random() < 0.65:
                        pool = val_pool.get(key, ["x", 1])
                        obj[key] = rng.choice(pool)
                if rng.random() < 0.2:
                    obj["extra_field"] = "unexpected"
                samples.append(obj)

        # Input direction: compatible => every valid old witness must validate under new.
        in_changes = diff_schemas(old_schema, new_schema, tool_name="fuzz", direction="input")
        in_breaking = any(c.severity == "breaking" for c in in_changes)
        in_inconclusive = any(c.code == "TSD110" for c in in_changes)
        if not in_breaking and not in_inconclusive:
            compatible_input_checked += 1
            for sample in samples:
                if _is_valid_draft202012(old_schema, sample):
                    assert _is_valid_draft202012(new_schema, sample), (
                        f"Input false-compatible witness={sample!r} old={old_schema!r} "
                        f"new={new_schema!r}"
                    )
        else:
            for sample in samples:
                if _is_valid_draft202012(old_schema, sample) and not _is_valid_draft202012(
                    new_schema, sample
                ):
                    breaking_input_witnessed += 1
                    break

        # Output direction: compatible => every valid new witness must validate under old.
        out_changes = diff_schemas(old_schema, new_schema, tool_name="fuzz", direction="output")
        out_breaking = any(c.severity == "breaking" for c in out_changes)
        out_inconclusive = any(c.code == "TSD110" for c in out_changes)
        if not out_breaking and not out_inconclusive:
            compatible_output_checked += 1
            for sample in samples:
                if _is_valid_draft202012(new_schema, sample):
                    assert _is_valid_draft202012(old_schema, sample), (
                        f"Output false-compatible witness={sample!r} old={old_schema!r} "
                        f"new={new_schema!r}"
                    )
        else:
            for sample in samples:
                if _is_valid_draft202012(new_schema, sample) and not _is_valid_draft202012(
                    old_schema, sample
                ):
                    breaking_output_witnessed += 1
                    break

    assert compatible_input_checked >= 40
    assert compatible_output_checked >= 40
    assert breaking_input_witnessed >= 80
    assert breaking_output_witnessed >= 80


@pytest.mark.parametrize("shape", ["string", "object", "array"])
@pytest.mark.parametrize("old_nullable,new_nullable", [(True, True), (False, True), (True, False)])
@pytest.mark.parametrize("reverse_encoding", [False, True])
@pytest.mark.parametrize("direction", ["input", "output"])
def test_nullable_contract_encodings_match_reference_oracle(
    shape, old_nullable, new_nullable, reverse_encoding, direction
):
    value_schema = {
        "string": {"type": "string", "minLength": 2},
        "object": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
        "array": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    }[shape]
    array_encoding = {**value_schema, "type": [shape, "null"]}
    union_encoding = {"anyOf": [value_schema, {"type": "null"}]}
    encodings = (array_encoding, union_encoding)
    if reverse_encoding:
        encodings = encodings[::-1]
    old_leaf = encodings[0] if old_nullable else value_schema
    new_leaf = encodings[1] if new_nullable else value_schema

    def contract(leaf):
        return {
            "type": "object",
            "properties": {"result": leaf},
            "required": ["result"],
            "additionalProperties": False,
        }

    old, new = contract(old_leaf), contract(new_leaf)
    samples = [None, "", "ok", 1, {}, {"value": "ok"}, [], ["ok"], [1]]
    accepted, rejected = (old, new) if direction == "input" else (new, old)
    breaking = any(
        _is_valid_draft202012(accepted, {"result": value})
        and not _is_valid_draft202012(rejected, {"result": value})
        for value in samples
    )
    changes = diff_schemas(old, new, direction=direction)
    assert any(change.severity == "breaking" for change in changes) == breaking
    if breaking:
        assert any(
            change.code == "TSD104" and change.json_path == "$.properties.result.type"
            for change in changes
        )
    else:
        assert not changes


def test_nullable_union_preserves_non_null_constraints() -> None:
    old = {"anyOf": [{"type": "string", "minLength": 2}, {"type": "null"}]}
    new = {"type": ["null", "string"], "minLength": 3}
    assert _is_valid_draft202012(old, None) and _is_valid_draft202012(new, None)
    assert _is_valid_draft202012(old, "ab") and not _is_valid_draft202012(new, "ab")
    assert any(change.severity == "breaking" for change in diff_schemas(old, new))
    assert not diff_schemas(old, new, direction="output")
