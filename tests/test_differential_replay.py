"""Offline deterministic replay tests for benchmarks/run_differential.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType


def _load_differential_module() -> ModuleType:
    bench_path = Path(__file__).resolve().parents[1] / "benchmarks" / "run_differential.py"
    spec = importlib.util.spec_from_file_location("run_differential", bench_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_differential_seed_replay_and_save_unproven(tmp_path: Path) -> None:
    bench = _load_differential_module()
    out_a = tmp_path / "run_a" / "unproven.json"
    out_b = tmp_path / "run_b" / "unproven.json"

    code_a = bench.main(
        ["--pairs", "20", "--seed", "12345", "--budget", "32", "--save-unproven", str(out_a)]
    )
    code_b = bench.main(
        ["--pairs", "20", "--seed", "12345", "--budget", "32", "--save-unproven", str(out_b)]
    )
    assert code_a == code_b == 0
    assert out_a.exists() and out_b.exists()

    text_a = out_a.read_text(encoding="utf-8")
    text_b = out_b.read_text(encoding="utf-8")
    assert text_a == text_b

    unproven = json.loads(text_a)
    assert isinstance(unproven, list)
    for entry in unproven:
        assert {"pair_index", "direction", "codes", "old_schema", "new_schema"} <= set(entry)
        assert entry["direction"] in ("input", "output")

    report = bench.run_differential_benchmark(pairs=20, seed=12345, witness_budget=32)
    report_b = bench.run_differential_benchmark(pairs=20, seed=12345, witness_budget=32)
    assert report["directions"] == report_b["directions"]
    assert report["unproven_examples"] == report_b["unproven_examples"]

    total_unproven = sum(bucket["breaking_unproven"] for bucket in report["directions"].values())
    assert len(unproven) == total_unproven
    assert len(report["unproven_examples"]) == min(total_unproven, 5)


def test_save_unproven_is_not_capped_at_five(tmp_path: Path, monkeypatch) -> None:
    bench = _load_differential_module()
    monkeypatch.setattr(bench, "find_counterexample", lambda *a, **kw: (None, "forced", 0))
    out = tmp_path / "all_unproven.json"
    report = bench.run_differential_benchmark(pairs=20, seed=12345, witness_budget=1)
    total_unproven = sum(bucket["breaking_unproven"] for bucket in report["directions"].values())
    assert total_unproven > 5

    bench.main(
        ["--pairs", "20", "--seed", "12345", "--budget", "1", "--save-unproven", str(out)]
    )
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(saved) == total_unproven
    assert len(report["unproven_examples"]) == 5
    assert [
        json.loads(json.dumps(item, sort_keys=True)) for item in report["unproven_examples"]
    ] == saved[:5]
