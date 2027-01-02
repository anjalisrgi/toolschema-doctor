"""Run randomized nested-contract differential evaluation against jsonschema Draft 2020-12."""

from __future__ import annotations

import argparse
import copy
import json
import platform
import random
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from toolschema_doctor import diff_schemas, find_counterexample  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _pkg_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not-installed"


def _random_leaf(rng: random.Random) -> tuple[dict[str, Any], list[Any]]:
    kind = rng.choice(["int", "number", "string", "enum", "bool_or_int", "array"])
    if kind == "int":
        lo = rng.choice([0, 5, 10])
        hi = lo + rng.choice([10, 30])
        return (
            {"type": "integer", "minimum": lo, "maximum": hi},
            [lo - 1, lo, lo + 5, hi, hi + 1, 1.5, "s"],
        )
    if kind == "number":
        lo = rng.choice([0.0, 2.5])
        hi = lo + rng.choice([10.0, 50.0])
        return (
            {"type": "number", "minimum": lo, "maximum": hi},
            [lo - 1, lo, lo + 1.5, hi, hi + 1, True],
        )
    if kind == "string":
        min_l = rng.choice([1, 3])
        max_l = min_l + rng.choice([4, 8])
        return (
            {"type": "string", "minLength": min_l, "maxLength": max_l},
            ["", "a" * min_l, "b" * (min_l + 2), "z" * (max_l + 1), 1],
        )
    if kind == "enum":
        opts = rng.sample(["open", "closed", "pending", "archived"], k=rng.randint(1, 3))
        return (
            {"type": "string", "enum": opts},
            ["open", "closed", "pending", "archived", "other", 1],
        )
    if kind == "bool_or_int":
        vals = rng.choice([[True], [False], [True, False], [1], [0], [1, 0]])
        return {"enum": vals}, [True, False, 1, 0, "true"]
    lo = rng.choice([0, 1])
    hi = lo + rng.choice([1, 3])
    uniq = rng.choice([False, True])
    s: dict[str, Any] = {
        "type": "array",
        "items": {"type": "string"},
        "minItems": lo,
        "maxItems": hi,
    }
    if uniq:
        s["uniqueItems"] = True
    return s, [[], ["a"], ["a", "a"], ["a", "b"], ["a", "b", "c", "d", "e"]]


def _build_nested_contract(
    rng: random.Random, depth: int = 0
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    keys = ["alpha", "beta", "gamma"]
    props: dict[str, Any] = {}
    pool: dict[str, list[Any]] = {}
    for k in keys[: rng.randint(1, 3)]:
        if depth < 1 and rng.random() < 0.35:
            sub_schema, sub_pool = _build_nested_contract(rng, depth + 1)
            props[k] = sub_schema
            sub_samples = []
            for _ in range(4):
                obj = {sk: rng.choice(sv) for sk, sv in sub_pool.items() if rng.random() < 0.8}
                sub_samples.append(obj)
            pool[k] = sub_samples
        else:
            leaf_s, leaf_vals = _random_leaf(rng)
            props[k] = leaf_s
            pool[k] = leaf_vals
    req = [k for k in props if rng.random() < 0.5]
    schema = {
        "type": "object",
        "properties": props,
        "required": req,
        "additionalProperties": rng.choice([True, False]),
    }
    return schema, pool


def _mutate_contract(
    rng: random.Random, base: dict[str, Any], pool: dict[str, list[Any]]
) -> dict[str, Any]:
    """Produce a plausible candidate evolution (widened, narrowed, or reordered)."""
    cand = copy.deepcopy(base)
    mode = rng.choice(["widen", "narrow", "reorder"])
    if mode == "reorder":
        cand["properties"] = dict(reversed(list(cand["properties"].items())))
        cand["required"] = list(reversed(cand.get("required", [])))
        return cand

    for _prop_name, prop_schema in cand["properties"].items():
        if prop_schema.get("type") == "integer":
            if mode == "widen":
                prop_schema["type"] = rng.choice(["integer", "number"])
                prop_schema["minimum"] = prop_schema["minimum"] - 2
                prop_schema["maximum"] = prop_schema["maximum"] + 5
            else:
                prop_schema["minimum"] = prop_schema["minimum"] + 2
        elif prop_schema.get("type") == "string" and "enum" in prop_schema:
            if mode == "widen" and "archived" not in prop_schema["enum"]:
                prop_schema["enum"] = [*prop_schema["enum"], "archived"]
            elif mode == "narrow" and len(prop_schema["enum"]) > 1:
                prop_schema["enum"] = prop_schema["enum"][:-1]
        elif prop_schema.get("type") == "string" and "minLength" in prop_schema:
            if mode == "widen":
                prop_schema["minLength"] = max(0, prop_schema["minLength"] - 1)
                prop_schema["maxLength"] = prop_schema["maxLength"] + 2
            else:
                prop_schema["minLength"] = prop_schema["minLength"] + 2
        elif "enum" in prop_schema and prop_schema["enum"] in ([True], [False]):
            if mode == "narrow":
                prop_schema["enum"] = [1] if prop_schema["enum"] == [True] else [0]
        elif (
            prop_schema.get("type") == "object"
            and isinstance(prop_schema.get("properties"), dict)
            and mode == "widen"
        ):
            prop_schema["additionalProperties"] = True
            prop_schema["required"] = []

    if mode == "widen":
        cand["required"] = cand["required"][:-1] if cand["required"] else []
        cand["additionalProperties"] = True
        if (
            base.get("additionalProperties", True) is False
            and rng.random() < 0.4
            and "extra_opt" not in cand["properties"]
        ):
            cand["properties"]["extra_opt"] = {"type": "string"}
            pool["extra_opt"] = ["opt", 1]
    else:
        if rng.random() < 0.4:
            cand["additionalProperties"] = False
    return cand


def _sample_objects(
    rng: random.Random, pool: dict[str, list[Any]], n: int = 16
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    ordered_keys = sorted(pool)
    for _ in range(n):
        obj: dict[str, Any] = {}
        for k in ordered_keys:
            if rng.random() < 0.75:
                obj[k] = rng.choice(pool[k])
        if rng.random() < 0.2:
            obj["extra"] = "unexpected"
        out.append(obj)
    return out


def _minimize_witness(
    witness: dict[str, Any],
    old_val: Any,
    new_val: Any,
    direction: str,
) -> dict[str, Any]:
    """Greedily drop irrelevant keys while keeping the witness separating old vs new."""
    def _separates(cand: dict[str, Any]) -> bool:
        if direction == "input":
            return bool(old_val.is_valid(cand) and not new_val.is_valid(cand))
        return bool(new_val.is_valid(cand) and not old_val.is_valid(cand))

    minimized = dict(witness)
    for key in sorted(list(minimized.keys())):
        trial = dict(minimized)
        trial.pop(key, None)
        if _separates(trial):
            minimized = trial
    return minimized


def run_differential_benchmark(
    pairs: int = 500,
    seed: int = 20261230,
    *,
    witness_budget: int = 256,
    witness_timeout: float = 0.25,
    unproven_out: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare diff_schemas against Draft202012Validator across random nested contracts."""
    from jsonschema import Draft202012Validator

    rng = random.Random(seed)
    stats: dict[str, dict[str, Any]] = {
        "input": {
            "total_pairs": pairs,
            "compatible_classified": 0,
            "breaking_classified": 0,
            "inconclusive_classified": 0,
            "false_compatible_witnessed": 0,
            "compatible_witness_verified": 0,
            "breaking_witnessed": 0,
            "breaking_witnessed_by_pool": 0,
            "breaking_witnessed_by_synthesizer": 0,
            "breaking_unproven": 0,
            "witness_rate": 0.0,
        },
        "output": {
            "total_pairs": pairs,
            "compatible_classified": 0,
            "breaking_classified": 0,
            "inconclusive_classified": 0,
            "false_compatible_witnessed": 0,
            "compatible_witness_verified": 0,
            "breaking_witnessed": 0,
            "breaking_witnessed_by_pool": 0,
            "breaking_witnessed_by_synthesizer": 0,
            "breaking_unproven": 0,
            "witness_rate": 0.0,
        },
    }
    counterexamples: list[dict[str, Any]] = []
    unproven_examples: list[dict[str, Any]] = []

    for idx in range(pairs):
        old_s, old_pool = _build_nested_contract(rng)
        if idx < pairs // 2:
            new_s, new_pool = _build_nested_contract(rng)
            combined_pool = {
                k: old_pool.get(k, []) + new_pool.get(k, [])
                for k in sorted(set(old_pool) | set(new_pool))
            }
        else:
            combined_pool = copy.deepcopy(old_pool)
            new_s = _mutate_contract(rng, old_s, combined_pool)

        samples = _sample_objects(rng, combined_pool, n=16)
        old_val = Draft202012Validator(old_s)
        new_val = Draft202012Validator(new_s)

        for direction in ("input", "output"):
            changes = diff_schemas(old_s, new_s, tool_name="fuzz", direction=direction)
            has_breaking = any(c.severity == "breaking" for c in changes)
            has_inconclusive = any(c.code == "TSD110" for c in changes)
            bucket = stats[direction]

            if has_breaking:
                bucket["breaking_classified"] += 1
                found_in_pool = False
                for s in samples:
                    if direction == "input":
                        if old_val.is_valid(s) and not new_val.is_valid(s):
                            found_in_pool = True
                            break
                    elif new_val.is_valid(s) and not old_val.is_valid(s):
                        found_in_pool = True
                        break
                if found_in_pool:
                    bucket["breaking_witnessed"] += 1
                    bucket["breaking_witnessed_by_pool"] += 1
                else:
                    synth_w, _, _ = find_counterexample(
                        old_s,
                        new_s,
                        direction=direction,
                        changes=changes,
                        seed=seed + idx,
                        budget=witness_budget,
                        timeout_seconds=witness_timeout,
                    )
                    if synth_w is not None and (
                        (
                            direction == "input"
                            and old_val.is_valid(synth_w)
                            and not new_val.is_valid(synth_w)
                        )
                        or (
                            direction == "output"
                            and new_val.is_valid(synth_w)
                            and not old_val.is_valid(synth_w)
                        )
                    ):
                        bucket["breaking_witnessed"] += 1
                        bucket["breaking_witnessed_by_synthesizer"] += 1
                    else:
                        bucket["breaking_unproven"] += 1
                        entry = {
                            "pair_index": idx,
                            "direction": direction,
                            "codes": sorted(
                                {c.code for c in changes if c.severity == "breaking"}
                            ),
                            "old_schema": old_s,
                            "new_schema": new_s,
                        }
                        if len(unproven_examples) < 5:
                            unproven_examples.append(entry)
                        if unproven_out is not None:
                            unproven_out.append(entry)
            elif has_inconclusive:
                bucket["inconclusive_classified"] += 1
            else:
                bucket["compatible_classified"] += 1
                counterexample = None
                for s in samples:
                    if direction == "input":
                        if old_val.is_valid(s) and not new_val.is_valid(s):
                            counterexample = s
                            break
                    elif new_val.is_valid(s) and not old_val.is_valid(s):
                        counterexample = s
                        break
                if counterexample is not None:
                    bucket["false_compatible_witnessed"] += 1
                    if len(counterexamples) < 5:
                        minimized = _minimize_witness(counterexample, old_val, new_val, direction)
                        counterexamples.append(
                            {
                                "pair_index": idx,
                                "direction": direction,
                                "witness": minimized,
                                "old_schema": old_s,
                                "new_schema": new_s,
                            }
                        )
                else:
                    bucket["compatible_witness_verified"] += 1

    for bucket in stats.values():
        b_total = bucket["breaking_classified"]
        bucket["witness_rate"] = (
            round(bucket["breaking_witnessed"] / b_total, 4) if b_total else 1.0
        )

    false_negative_analysis = {
        "input_false_compatible_witnessed": stats["input"]["false_compatible_witnessed"],
        "output_false_compatible_witnessed": stats["output"]["false_compatible_witnessed"],
        "interpretation": (
            "Any witnessed false-compatible case is a verified missed breaking change (FN). "
            "Zero witnessed cases does not prove absence of bugs outside sampled/synthesized space."
        ),
    }
    false_positive_analysis = {
        "input_breaking_unproven": stats["input"]["breaking_unproven"],
        "output_breaking_unproven": stats["output"]["breaking_unproven"],
        "interpretation": (
            "An unproven breaking prediction lacks a discovered counterexample within the search "
            "budget. It may reflect a genuine break with a hard-to-reach witness "
            "(e.g., unsatisfiable nested constraints) or a conservative rule "
            "(e.g., open-object property removal)."
        ),
    }

    return {
        "environment": {
            "python": platform.python_version(),
            "system": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "jsonschema": _pkg_version("jsonschema"),
            "seed": seed,
            "pairs_per_direction": pairs,
            "witness_budget": witness_budget,
            "witness_timeout_seconds": witness_timeout,
        },
        "reproducible_command": (
            f"python benchmarks/run_differential.py --pairs {pairs} --seed {seed} "
            f"--budget {witness_budget} --timeout {witness_timeout} --write"
        ),
        "directions": stats,
        "false_positive_analysis": false_positive_analysis,
        "false_negative_analysis": false_negative_analysis,
        "counterexamples": counterexamples,
        "unproven_examples": unproven_examples,
        "limitations": [
            "Bounded random and targeted search cannot prove equivalence or disprove "
            "all unproven breaks.",
            "Open-object property removal (additionalProperties: true) flags structural drift "
            "without a strict JSON Schema invalidity witness.",
            "Schemas using oneOf, allOf, or not combinators are treated as inconclusive "
            "rather than guessed.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run randomized Draft 2020-12 differential witness benchmark."
    )
    parser.add_argument("--pairs", type=int, default=500, help="Number of random pairs")
    parser.add_argument("--seed", type=int, default=20261230, help="Deterministic RNG seed")
    parser.add_argument("--budget", type=int, default=256, help="Witness search budget per pair")
    parser.add_argument(
        "--timeout", type=float, default=0.25, help="Witness search timeout in seconds per pair"
    )
    parser.add_argument("--write", action="store_true", help="Write differential_report.json")
    parser.add_argument(
        "--save-unproven",
        type=Path,
        default=None,
        help="Write all unproven breaking cases as deterministic JSON to this path",
    )
    args = parser.parse_args(argv)

    all_unproven: list[dict[str, Any]] | None = [] if args.save_unproven is not None else None
    report = run_differential_benchmark(
        pairs=args.pairs,
        seed=args.seed,
        witness_budget=args.budget,
        witness_timeout=args.timeout,
        unproven_out=all_unproven,
    )
    if args.save_unproven is not None:
        args.save_unproven.parent.mkdir(parents=True, exist_ok=True)
        args.save_unproven.write_text(
            json.dumps(all_unproven, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    if args.write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out = RESULTS_DIR / "differential_report.json"
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"Differential benchmark ({args.pairs} pairs/direction, seed={args.seed}, "
        f"jsonschema {report['environment']['jsonschema']}):"
    )
    for d, s in report["directions"].items():
        print(
            f"  {d:<6}: compatible={s['compatible_classified']} "
            f"(false_compatible={s['false_compatible_witnessed']}), "
            f"breaking={s['breaking_classified']} "
            f"(witnessed={s['breaking_witnessed']} [{s['witness_rate']:.1%}] "
            f"[pool={s['breaking_witnessed_by_pool']}, "
            f"synth={s['breaking_witnessed_by_synthesizer']}], "
            f"unproven={s['breaking_unproven']}), "
            f"inconclusive={s['inconclusive_classified']}"
        )
    if report["counterexamples"]:
        print("Counterexamples:")
        print(json.dumps(report["counterexamples"], indent=2))

    total_fc = sum(s["false_compatible_witnessed"] for s in report["directions"].values())
    return 0 if total_fc == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
