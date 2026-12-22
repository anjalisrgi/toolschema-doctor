"""Reproducible micro-benchmarks for toolschema-doctor audit, normalize, and diff."""

from __future__ import annotations

import math
import platform
import statistics
import time
import tracemalloc

from toolschema_doctor import (
    ALL_TARGETS,
    audit_tools,
    diff_tools,
    load_tools_from_data,
    normalize_tool,
)


def build_synthetic_tools(count: int = 100, *, mutate: bool = False) -> list[dict]:
    """Build ``count`` synthetic nested tool schemas for reproducible timing."""
    tools = []
    for idx in range(count):
        props: dict[str, dict] = {
            "query": {"type": "string", "description": "Search expression"},
            "limit": {"type": ["integer", "null"], "description": "Max records", "default": 10},
        }
        req = ["query", "limit"] if mutate else ["query"]
        if not mutate:
            props["legacy_tag"] = {"type": "string", "description": "Optional tag"}
        tools.append(
            {
                "name": f"search_records_{idx}",
                "description": f"Synthetic tool #{idx} for benchmark testing.",
                "inputSchema": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": props,
                    "required": req,
                },
            }
        )
    return tools


def nearest_rank_percentile(values: list[float], percentile: float) -> float:
    """Compute the nearest-rank percentile (0 < percentile <= 100) for non-empty values."""
    if not values:
        raise ValueError("values must not be empty")
    if not 0 < percentile <= 100:
        raise ValueError("percentile must be in (0, 100]")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((percentile / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def _measure(fn, *, warmup: int = 3, trials: int = 20) -> tuple[float, float, float]:
    for _ in range(warmup):
        fn()
    durations_ms: list[float] = []
    for _ in range(trials):
        t0 = time.perf_counter()
        fn()
        durations_ms.append((time.perf_counter() - t0) * 1000.0)
    tracemalloc.start()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return (
        statistics.median(durations_ms),
        nearest_rank_percentile(durations_ms, 95.0),
        peak / 1024.0,
    )


def main() -> None:
    baseline_raw, _ = load_tools_from_data({"tools": build_synthetic_tools(100)}, source="v1.json")
    candidate_raw, _ = load_tools_from_data(
        {"tools": build_synthetic_tools(100, mutate=True)}, source="v2.json"
    )

    audit_med, audit_p95, audit_mem = _measure(
        lambda: audit_tools(baseline_raw, targets=ALL_TARGETS)
    )
    norm_med, norm_p95, norm_mem = _measure(
        lambda: [normalize_tool(t, target="openai-strict") for t in baseline_raw]
    )
    diff_med, diff_p95, diff_mem = _measure(
        lambda: diff_tools(baseline_raw, candidate_raw, targets=ALL_TARGETS)
    )

    sys_info = (
        f"Python {platform.python_version()} | "
        f"{platform.system()} {platform.release()} ({platform.machine()})"
    )
    print(sys_info)
    print(
        f"audit_tools (100 schemas):    "
        f"median={audit_med:.2f} ms | p95={audit_p95:.2f} ms | peak={audit_mem:.1f} KiB"
    )
    print(
        f"normalize_tool (100 schemas): "
        f"median={norm_med:.2f} ms | p95={norm_p95:.2f} ms | peak={norm_mem:.1f} KiB"
    )
    print(
        f"diff_tools (100 schemas):     "
        f"median={diff_med:.2f} ms | p95={diff_p95:.2f} ms | peak={diff_mem:.1f} KiB"
    )


if __name__ == "__main__":
    main()
