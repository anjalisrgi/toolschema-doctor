"""Evaluate toolschema-doctor diff accuracy against the versioned multi-provider corpus."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from toolschema_doctor import diff_tools, load_tools_from_paths  # noqa: E402

CORPUS_DIR = Path(__file__).resolve().parent / "corpus"
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def evaluate_corpus(corpus_dir: Path = CORPUS_DIR) -> dict:
    """Run ``diff_tools`` across all labeled corpus cases and compute accuracy metrics."""
    manifest = json.loads((corpus_dir / "expected_results.json").read_text(encoding="utf-8"))
    cases = manifest["cases"]

    tp = 0
    fp = 0
    tn = 0
    fn = 0
    unsupported_expected = 0
    unsupported_detected_correctly = 0
    location_hits = 0
    per_case: list[dict] = []

    for case in cases:
        base_tools, base_diags = load_tools_from_paths([corpus_dir / case["baseline"]])
        cand_tools, cand_diags = load_tools_from_paths([corpus_dir / case["candidate"]])
        if base_diags or cand_diags:
            raise RuntimeError(
                f"Corpus case {case['id']} failed to load: {base_diags + cand_diags}"
            )

        t0 = time.perf_counter()
        report = diff_tools(
            base_tools,
            cand_tools,
            direction=case.get("direction", "input"),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if report.breaking_count > 0:
            predicted = "breaking"
        elif report.inconclusive_count > 0:
            predicted = "inconclusive"
        else:
            predicted = "compatible"

        expected = case["expected_classification"]
        matched_location = False

        if expected == "breaking":
            if predicted == "breaking":
                tp += 1
                exp_code = case.get("expected_code")
                exp_tool = case.get("expected_tool")
                exp_path = case.get("expected_json_path")
                matched_location = any(
                    c.severity == "breaking"
                    and (exp_code is None or c.code == exp_code)
                    and (exp_tool is None or c.tool_name == exp_tool)
                    and (exp_path is None or c.json_path == exp_path)
                    for c in report.changes
                )
                if matched_location:
                    location_hits += 1
            else:
                fn += 1
        elif expected == "compatible":
            if predicted == "breaking":
                fp += 1
            elif predicted == "compatible":
                tn += 1
            else:
                fp += 1
        elif expected == "inconclusive":
            unsupported_expected += 1
            if predicted == "inconclusive":
                unsupported_detected_correctly += 1
                exp_tool = case.get("expected_tool")
                exp_path = case.get("expected_json_path")
                matched_location = any(
                    c.code == "TSD110"
                    and (exp_tool is None or c.tool_name == exp_tool)
                    and (exp_path is None or c.json_path == exp_path)
                    for c in report.changes
                )
                if matched_location:
                    location_hits += 1

        per_case.append(
            {
                "id": case["id"],
                "provider": case["provider"],
                "direction": case.get("direction", "input"),
                "expected": expected,
                "predicted": predicted,
                "matched_location": matched_location,
                "latency_ms": round(elapsed_ms, 3),
                "detected_codes": [c.code for c in report.changes],
            }
        )

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    loc_denom = tp + unsupported_detected_correctly
    location_accuracy = location_hits / loc_denom if loc_denom else 1.0

    return {
        "corpus_version": manifest.get("version", "1.0"),
        "total_cases": len(cases),
        "summary": {
            "true_positives": tp,
            "false_positives": fp,
            "true_negatives": tn,
            "false_negatives": fn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "unsupported_expected": unsupported_expected,
            "unsupported_detected": unsupported_detected_correctly,
            "location_accuracy": round(location_accuracy, 4),
        },
        "cases": per_case,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run accuracy benchmark on real-world tool corpus."
    )
    parser.add_argument(
        "--write", action="store_true", help="Write results/accuracy_report.json"
    )
    args = parser.parse_args(argv)

    report = evaluate_corpus()
    if args.write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = RESULTS_DIR / "accuracy_report.json"
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    s = report["summary"]
    print(f"Corpus cases:        {report['total_cases']}")
    print(f"Precision:           {s['precision']:.2%}")
    print(f"Recall:              {s['recall']:.2%}")
    print(f"False positives:     {s['false_positives']}")
    print(f"False negatives:     {s['false_negatives']}")
    print(f"Unsupported (TSD110): {s['unsupported_detected']}/{s['unsupported_expected']}")
    print(f"Location accuracy:   {s['location_accuracy']:.2%}")
    return 0 if (s["false_positives"] == 0 and s["false_negatives"] == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
