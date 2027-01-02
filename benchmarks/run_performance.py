"""Run reproducible p50/p95 latency and peak memory benchmarks on synthetic and corpus workloads."""

from __future__ import annotations

import argparse
import json
import platform
import sys
from functools import partial
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark_suite import _measure, build_synthetic_tools  # noqa: E402

from toolschema_doctor import (  # noqa: E402
    ALL_TARGETS,
    audit_tools,
    diff_schemas,
    diff_tools,
    load_tools_from_data,
    load_tools_from_paths,
    normalize_tool,
)

CORPUS_DIR = Path(__file__).resolve().parent / "corpus"
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _load_corpus_pairs(corpus_dir: Path = CORPUS_DIR) -> list[tuple[str, list, list]]:
    manifest = json.loads((corpus_dir / "expected_results.json").read_text(encoding="utf-8"))
    pairs = []
    for case in manifest["cases"]:
        base_tools, _ = load_tools_from_paths([corpus_dir / case["baseline"]])
        cand_tools, _ = load_tools_from_paths([corpus_dir / case["candidate"]])
        pairs.append((case.get("direction", "input"), base_tools, cand_tools))
    return pairs


def _schema_diff_pairs() -> dict[str, tuple[dict, dict]]:
    """Build input-schema pairs outside the measured region; only the leaf type differs."""

    def chain(depth: int, leaf_type: str) -> dict:
        node = {"type": leaf_type}
        for _ in range(depth):
            node = {"type": "object", "properties": {"child": node}}
        return node

    def recursive_node(leaf_type: str) -> dict:
        ref = "#/$defs/Node"
        return {
            "$ref": ref,
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {"next": {"$ref": ref}, "value": {"type": leaf_type}},
                }
            },
        }

    pairs = {f"depth_{d}": (chain(d, "string"), chain(d, "integer")) for d in (32, 64)}
    pairs["recursive_ref"] = (recursive_node("string"), recursive_node("integer"))
    return pairs


def _measure_schema_diffs() -> dict:
    results = {}
    for name, (old, new) in _schema_diff_pairs().items():
        median, p95, peak = _measure(partial(diff_schemas, old, new))
        results[name] = {
            "median_ms": round(median, 2),
            "p95_ms": round(p95, 2),
            "peak_kib": round(peak, 1),
        }
    return results


def run_benchmarks() -> dict:
    """Measure synthetic toolsets, corpus workloads, and deep/recursive schema diffs."""
    baseline_raw, _ = load_tools_from_data({"tools": build_synthetic_tools(100)}, source="v1.json")
    candidate_raw, _ = load_tools_from_data(
        {"tools": build_synthetic_tools(100, mutate=True)}, source="v2.json"
    )
    corpus_pairs = _load_corpus_pairs()
    corpus_all_tools = [tool for _, base, _ in corpus_pairs for tool in base]

    audit_med, audit_p95, audit_mem = _measure(
        lambda: audit_tools(baseline_raw, targets=ALL_TARGETS)
    )
    norm_med, norm_p95, norm_mem = _measure(
        lambda: [normalize_tool(t, target="openai-strict") for t in baseline_raw]
    )
    diff_med, diff_p95, diff_mem = _measure(
        lambda: diff_tools(baseline_raw, candidate_raw, targets=ALL_TARGETS)
    )
    corpus_diff_med, corpus_diff_p95, corpus_diff_mem = _measure(
        lambda: [
            diff_tools(base, cand, targets=ALL_TARGETS, direction=direction)
            for direction, base, cand in corpus_pairs
        ]
    )
    corpus_audit_med, corpus_audit_p95, corpus_audit_mem = _measure(
        lambda: audit_tools(corpus_all_tools, targets=ALL_TARGETS)
    )

    return {
        "environment": {
            "python": platform.python_version(),
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "percentile_method": "nearest_rank",
            "warmup_trials": 3,
            "timed_trials": 20,
        },
        "synthetic_100": {
            "audit_tools": {
                "median_ms": round(audit_med, 2),
                "p95_ms": round(audit_p95, 2),
                "peak_kib": round(audit_mem, 1),
            },
            "normalize_openai_strict": {
                "median_ms": round(norm_med, 2),
                "p95_ms": round(norm_p95, 2),
                "peak_kib": round(norm_mem, 1),
            },
            "diff_tools": {
                "median_ms": round(diff_med, 2),
                "p95_ms": round(diff_p95, 2),
                "peak_kib": round(diff_mem, 1),
            },
        },
        "schema_diff": _measure_schema_diffs(),
        "corpus": {
            "case_pairs": len(corpus_pairs),
            "baseline_tools": len(corpus_all_tools),
            "audit_all_corpus_tools": {
                "median_ms": round(corpus_audit_med, 2),
                "p95_ms": round(corpus_audit_p95, 2),
                "peak_kib": round(corpus_audit_mem, 1),
            },
            "diff_all_corpus_pairs": {
                "median_ms": round(corpus_diff_med, 2),
                "p95_ms": round(corpus_diff_p95, 2),
                "peak_kib": round(corpus_diff_mem, 1),
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run performance benchmarks for toolschema-doctor."
    )
    parser.add_argument(
        "--write", action="store_true", help="Write results/performance_report.json"
    )
    args = parser.parse_args(argv)

    report = run_benchmarks()
    if args.write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        (RESULTS_DIR / "performance_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )

    env = report["environment"]
    s100 = report["synthetic_100"]
    corp = report["corpus"]
    print(f"Python {env['python']} | {env['system']} {env['release']} ({env['machine']})")
    for label, entry in s100.items():
        print(
            f"synthetic_100.{label}: median={entry['median_ms']:.2f} ms | "
            f"p95={entry['p95_ms']:.2f} ms | peak={entry['peak_kib']:.1f} KiB"
        )
    print(
        f"corpus.diff ({corp['case_pairs']} pairs): "
        f"median={corp['diff_all_corpus_pairs']['median_ms']:.2f} ms | "
        f"p95={corp['diff_all_corpus_pairs']['p95_ms']:.2f} ms | "
        f"peak={corp['diff_all_corpus_pairs']['peak_kib']:.1f} KiB"
    )
    for label, entry in report["schema_diff"].items():
        print(
            f"schema_diff.{label}: median={entry['median_ms']:.2f} ms | "
            f"p95={entry['p95_ms']:.2f} ms | peak={entry['peak_kib']:.1f} KiB"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
