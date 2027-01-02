"""Benchmark unbounded per-change witness timeout vs shared --explain-total-seconds budget."""

from __future__ import annotations

import json
import math
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from toolschema_doctor import diff_schemas, explain_schema_diff, explain_schema_diff_batch  # noqa: E402


def _nearest_rank_p95(values: list[float]) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[idx]


def _make_enum_pair(count: int, direction: str) -> tuple[dict, dict]:
    old_props: dict[str, dict] = {}
    new_props: dict[str, dict] = {}
    for i in range(count):
        if direction == "input":
            old_props[f"p{i}"] = {"type": "string", "enum": ["USD", "EUR", "INR"]}
            new_props[f"p{i}"] = {"type": "string", "enum": ["USD", "EUR"]}
        else:
            old_props[f"p{i}"] = {"type": "string", "enum": ["paid", "failed"]}
            new_props[f"p{i}"] = {"type": "string", "enum": ["paid", "failed", "pending"]}
    return (
        {"type": "object", "properties": old_props},
        {"type": "object", "properties": new_props},
    )


def _measure(fn, *, warmup: int = 3, trials: int = 20) -> tuple[float, float, float, object]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    last = None
    for _ in range(trials):
        t0 = time.perf_counter()
        last = fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    tracemalloc.start()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return statistics.median(samples), _nearest_rank_p95(samples), peak / 1024.0, last


def main() -> None:
    rev = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True
    ).strip()
    rows: list[dict] = []
    for direction in ("input", "output"):
        for n in (1, 10, 100):
            old_s, new_s = _make_enum_pair(n, direction)
            changes = diff_schemas(old_s, new_s, tool_name="bench", direction=direction)
            b_med, b_p95, b_mem, b_res = _measure(
                lambda o=old_s, nw=new_s, ch=changes, d=direction: explain_schema_diff(
                    o, nw, ch, direction=d, seed=0, budget=256, timeout_seconds=0.5
                )
            )
            c_med, c_p95, c_mem, c_res = _measure(
                lambda o=old_s, nw=new_s, ch=changes, d=direction: explain_schema_diff_batch(
                    o,
                    nw,
                    ch,
                    direction=d,
                    seed=0,
                    budget=256,
                    timeout_seconds=0.5,
                    total_seconds=5.0,
                )
            )
            mismatches = sum(
                1
                for br, cr in zip(b_res, c_res.reports, strict=True)
                if (br.classification, br.verification, br.witness)
                != (cr.classification, cr.verification, cr.witness)
            )
            rows.append(
                {
                    "direction": direction,
                    "changes": len(changes),
                    "baseline_median_ms": round(b_med, 2),
                    "baseline_p95_ms": round(b_p95, 2),
                    "baseline_peak_kib": round(b_mem, 1),
                    "bounded_median_ms": round(c_med, 2),
                    "bounded_p95_ms": round(c_p95, 2),
                    "bounded_peak_kib": round(c_mem, 1),
                    "checked_fraction": round(
                        c_res.examined_count / max(1, c_res.total_findings), 3
                    ),
                    "skipped_deadline": c_res.skipped_deadline_count,
                    "verdict_mismatches": mismatches,
                }
            )

    # Hard-to-witness 10-change comparison (timeout=0.1s/change vs total_seconds=0.25s)
    old_h = {
        "type": "object",
        "properties": {
            f"p{i}": {"type": "string", "pattern": "^AAA[0-9]{6}ZZZ$"} for i in range(10)
        },
    }
    new_h = {
        "type": "object",
        "properties": {
            f"p{i}": {"type": "string", "pattern": "^BBB[0-9]{6}ZZZ$"} for i in range(10)
        },
    }
    ch_h = diff_schemas(old_h, new_h, tool_name="hard", direction="input")
    t0 = time.perf_counter()
    res_unbounded = explain_schema_diff(
        old_h, new_h, ch_h, direction="input", seed=0, budget=1_000_000, timeout_seconds=0.1
    )
    unbounded_ms = (time.perf_counter() - t0) * 1000.0
    t1 = time.perf_counter()
    res_bounded = explain_schema_diff_batch(
        old_h,
        new_h,
        ch_h,
        direction="input",
        seed=0,
        budget=1_000_000,
        timeout_seconds=0.1,
        total_seconds=0.25,
    )
    bounded_ms = (time.perf_counter() - t1) * 1000.0

    payload = {
        "revision": rev,
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "seed": 0,
        "warmup": 3,
        "trials": 20,
        "fast_enum_rows": rows,
        "hard_pattern_10_changes_1_trial": {
            "unbounded_elapsed_ms": round(unbounded_ms, 1),
            "unbounded_unproven": sum(1 for r in res_unbounded if r.verification == "unproven"),
            "bounded_total_seconds": 0.25,
            "bounded_elapsed_ms": round(bounded_ms, 1),
            "checked_fraction": round(
                res_bounded.examined_count / max(1, res_bounded.total_findings), 3
            ),
            "timed_out": res_bounded.timed_out_count,
            "skipped_deadline": res_bounded.skipped_deadline_count,
        },
    }
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
