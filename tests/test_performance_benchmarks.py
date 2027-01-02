"""Check performance fixtures and report wiring without asserting machine-specific timings."""

import json
import sys
from pathlib import Path

import pytest

from toolschema_doctor import diff_schemas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import run_performance as perf  # noqa: E402


@pytest.mark.parametrize("depth", [32, 64])
def test_chain_reaches_changed_leaf_at_declared_depth(depth):
    old, new = perf._schema_diff_pairs()[f"depth_{depth}"]
    path = "$" + ".properties.child" * depth
    changes = diff_schemas(old, new)
    assert [(c.code, c.json_path) for c in changes] == [("TSD104", path + ".type")]
    limited = diff_schemas(old, new, max_depth=depth - 1)
    assert [(c.code, c.json_path) for c in limited] == [("TSD110", path)]


def test_recursive_ref_reaches_changed_sibling_and_terminates():
    old, new = perf._schema_diff_pairs()["recursive_ref"]
    for schema in (old, new):
        assert schema["$ref"] == "#/$defs/Node"
        assert schema["$defs"]["Node"]["properties"]["next"] == {"$ref": "#/$defs/Node"}
    assert diff_schemas(old, old) == []
    assert [(c.code, c.json_path) for c in diff_schemas(old, new)] == [
        ("TSD104", "$.properties.value.type")
    ]


def test_write_and_print_schema_diff_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(perf, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(perf, "_measure", lambda fn: (1.25, 3.5, 8.0))
    assert perf.main(["--write"]) == 0
    report = json.loads((tmp_path / "performance_report.json").read_text(encoding="utf-8"))
    assert {"synthetic_100", "corpus", "environment"} <= report.keys()
    rows = report["schema_diff"]
    assert set(rows) == {"depth_32", "depth_64", "recursive_ref"}
    stdout = capsys.readouterr().out
    for label, row in rows.items():
        assert row == {"median_ms": 1.25, "p95_ms": 3.5, "peak_kib": 8.0}
        assert f"schema_diff.{label}:" in stdout
