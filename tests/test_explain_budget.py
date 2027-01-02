"""Tests for opt-in total explanation budget and cooperative monotonic deadline."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator

from toolschema_doctor import (
    diff_schemas,
    diff_tools,
    explain_schema_diff,
    explain_schema_diff_batch,
    load_tools_from_data,
)
from toolschema_doctor.cli import main


class _FakeClock:
    def __init__(self, values: list[float], *, default: float | None = None) -> None:
        self._values = list(values)
        self._idx = 0
        self._default = default if default is not None else (values[-1] if values else 0.0)

    def __call__(self) -> float:
        if self._idx < len(self._values):
            val = self._values[self._idx]
            self._idx += 1
            return val
        return self._default


def _write_tools(path: Path, tools: list[dict]) -> Path:
    path.write_text(json.dumps({"tools": tools}), encoding="utf-8")
    return path


def _enum_pair(count: int, direction: str) -> tuple[dict, dict]:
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


def test_required_currency_input_and_pending_output_verified_by_oracle() -> None:
    old_in = {"type": "object", "properties": {"currency": {"type": "string"}}}
    new_in = {
        "type": "object",
        "properties": {"currency": {"type": "string"}},
        "required": ["currency"],
    }
    ch_in = diff_schemas(old_in, new_in, tool_name="pay", direction="input")
    batch_in = explain_schema_diff_batch(
        old_in, new_in, ch_in, direction="input", total_seconds=2.0
    )
    assert batch_in.confirmed_count == 1
    assert batch_in.statuses == ("confirmed",)
    w_in = batch_in.reports[0].witness
    assert Draft202012Validator(old_in).is_valid(w_in)
    assert not Draft202012Validator(new_in).is_valid(w_in)

    old_out = {"type": "object", "properties": {"status": {"type": "string", "enum": ["paid"]}}}
    new_out = {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": ["paid", "pending"]}},
    }
    ch_out = diff_schemas(old_out, new_out, tool_name="pay", direction="output")
    batch_out = explain_schema_diff_batch(
        old_out, new_out, ch_out, direction="output", total_seconds=2.0
    )
    assert batch_out.confirmed_count == 1
    w_out = batch_out.reports[0].witness
    assert not Draft202012Validator(old_out).is_valid(w_out)
    assert Draft202012Validator(new_out).is_valid(w_out)


def test_compatible_unchanged_and_unsupported_constructs() -> None:
    # Compatible input expansion
    old_in = {"type": "object", "properties": {"x": {"type": "integer"}}}
    new_in = {
        "type": "object",
        "properties": {"x": {"type": "number"}, "note": {"type": "string"}},
    }
    assert all(c.severity != "breaking" for c in diff_schemas(old_in, new_in, direction="input"))
    # Compatible output narrowing
    old_out = {"type": "object", "properties": {"s": {"type": "string", "enum": ["paid", "void"]}}}
    new_out = {"type": "object", "properties": {"s": {"type": "string", "enum": ["paid"]}}}
    assert diff_schemas(old_out, new_out, direction="output") == []
    # Unchanged
    assert diff_schemas(old_in, old_in, direction="input") == []
    # Unsupported construct
    u1 = {"type": "object", "properties": {"cfg": {"oneOf": [{"type": "string"}]}}}
    u2 = {"type": "object", "properties": {"cfg": {"oneOf": [{"type": "integer"}]}}}
    ch_u = diff_schemas(u1, u2, direction="input")
    batch_u = explain_schema_diff_batch(u1, u2, ch_u, total_seconds=1.0)
    assert batch_u.statuses == ("not_applicable",)
    assert batch_u.reports[0].classification == "inconclusive"
    assert batch_u.reports[0].verification == "unproven"


def test_empty_single_and_hundred_findings_accounting() -> None:
    empty_batch = explain_schema_diff_batch({}, {}, [], total_seconds=1.0)
    assert empty_batch.total_findings == 0
    assert empty_batch.examined_count == 0
    assert empty_batch.incomplete_count == 0
    assert not empty_batch.exhausted

    old_1, new_1 = _enum_pair(1, "input")
    ch_1 = diff_schemas(old_1, new_1, tool_name="t1", direction="input")
    b1 = explain_schema_diff_batch(old_1, new_1, ch_1, total_seconds=1.0)
    assert b1.total_findings == 1
    assert b1.confirmed_count == 1
    assert b1.examined_count == 1
    assert b1.incomplete_count == 0

    old_100, new_100 = _enum_pair(100, "input")
    ch_100 = diff_schemas(old_100, new_100, tool_name="t100", direction="input")
    b100 = explain_schema_diff_batch(old_100, new_100, ch_100, total_seconds=5.0, seed=7)
    assert b100.total_findings == 100
    assert b100.confirmed_count == 100
    assert b100.examined_count + b100.skipped_deadline_count == b100.total_findings
    assert b100.reports == explain_schema_diff(old_100, new_100, ch_100, seed=7)


def test_fake_clock_deadline_before_first_exact_equality_and_during_last() -> None:
    old_s, new_s = _enum_pair(3, "input")
    changes = diff_schemas(old_s, new_s, tool_name="fc", direction="input")

    # Zero budget -> deadline == start_time (exact equality) before first finding
    zero_clock = _FakeClock([10.0, 10.0, 10.0, 10.0, 10.0])
    with patch("toolschema_doctor.witness.validate_schema_instance") as mock_val:
        batch_zero = explain_schema_diff_batch(
            old_s, new_s, changes, total_seconds=0.0, clock=zero_clock
        )
    assert mock_val.call_count == 0
    assert batch_zero.statuses == ("skipped_deadline", "skipped_deadline", "skipped_deadline")
    assert batch_zero.skipped_deadline_count == 3
    assert batch_zero.examined_count == 0
    assert batch_zero.incomplete_count == 3
    assert batch_zero.exhausted is True
    assert all(r.classification == "breaking" for r in batch_zero.reports)

    # Deadline crossed during last finding (findings 1 & 2 succeed; finding 3 times out mid-loop)
    # Calls: start=0.0; f1 entry=0.1, loop=0.1, try=0.1; f2 entry=0.2, loop=0.2, try=0.2;
    # f3 entry=0.5 (<1.0), loop=1.0 (>=1.0 -> timed_out!)
    mid_clock = _FakeClock([0.0, 0.1, 0.1, 0.1, 0.2, 0.2, 0.2, 0.5, 1.0, 1.0])
    batch_mid = explain_schema_diff_batch(
        old_s, new_s, changes, total_seconds=1.0, timeout_seconds=0.5, clock=mid_clock
    )
    assert batch_mid.statuses == ("confirmed", "confirmed", "timed_out")
    assert batch_mid.confirmed_count == 2
    assert batch_mid.timed_out_count == 1
    assert batch_mid.skipped_deadline_count == 0
    assert batch_mid.incomplete_count == 1
    assert batch_mid.exhausted is True
    assert batch_mid.reports[2].classification == "breaking"
    assert batch_mid.reports[2].verification == "unproven"


def test_completed_no_witness_distinct_from_timed_out() -> None:
    old_s = {"type": "object", "properties": {"a": {"type": "string", "pattern": "^foo$"}}}
    new_s = {"type": "object", "properties": {"a": {"type": "string", "pattern": "^bar$"}}}
    changes = diff_schemas(old_s, new_s, tool_name="p", direction="input")

    # Small candidate budget exhausts count cleanly before deadline
    b_count = explain_schema_diff_batch(
        old_s, new_s, changes, budget=1, timeout_seconds=5.0, total_seconds=5.0
    )
    assert b_count.statuses == ("budget_exhausted",)
    assert b_count.timed_out_count == 0
    assert b_count.incomplete_count == 0

    # Immediate deadline exhaustion inside search yields timed_out
    clock_to = _FakeClock([0.0, 0.0, 2.0, 2.0])
    b_time = explain_schema_diff_batch(
        old_s, new_s, changes, budget=50, timeout_seconds=0.5, total_seconds=1.0, clock=clock_to
    )
    assert b_time.statuses == ("timed_out",)
    assert b_time.timed_out_count == 1
    assert b_time.incomplete_count == 1


@pytest.mark.parametrize("bad_value", [-0.1, -1, float("nan"), float("inf"), float("-inf")])
def test_invalid_explain_total_seconds_rejected_in_api_and_cli(
    tmp_path: Path, capsys, bad_value: float
) -> None:
    with pytest.raises(ValueError, match="explain_total_seconds"):
        explain_schema_diff_batch({}, {}, [], total_seconds=bad_value)
    with pytest.raises(ValueError, match="explain_total_seconds"):
        diff_tools([], [], explain_total_seconds=bad_value)

    f1 = _write_tools(tmp_path / "a.json", [])
    f2 = _write_tools(tmp_path / "b.json", [])
    rc = main(
        [
            "diff",
            str(f1),
            str(f2),
            "--generate-witness",
            f"--explain-total-seconds={bad_value}",
        ]
    )
    assert rc == 2
    assert "explain_total_seconds" in capsys.readouterr().err


def test_omitted_flag_preserves_legacy_snapshot_and_multi_tool_budget_shares_deadline() -> None:
    old_s, new_s = _enum_pair(2, "input")
    base_tools, _ = load_tools_from_data(
        [
            {"name": "tool_a", "inputSchema": old_s},
            {"name": "tool_b", "inputSchema": old_s},
        ],
        source="base.json",
    )
    cand_tools, _ = load_tools_from_data(
        [
            {"name": "tool_a", "inputSchema": new_s},
            {"name": "tool_b", "inputSchema": new_s},
        ],
        source="cand.json",
    )
    legacy = diff_tools(base_tools, cand_tools, generate_witness=True, targets=()).to_dict()
    assert "explain_summary" not in legacy
    assert all("search_status" not in item for item in legacy["explanations"])

    # Shared deadline runs out after tool_a's findings -> tool_b findings skipped_deadline
    # Zero budget skips all 4 breaking changes across both tools while keeping exit code 1.
    bounded = diff_tools(
        base_tools,
        cand_tools,
        generate_witness=True,
        explain_total_seconds=0.0,
        targets=(),
    )
    assert bounded.exit_code() == 1
    assert bounded.breaking_count == 4
    assert bounded.explain_summary is not None
    assert bounded.explain_summary["total_findings"] == 4
    assert bounded.explain_summary["skipped_deadline_count"] == 4
    assert bounded.explain_summary["examined_count"] == 0
    assert bounded.explain_summary["incomplete_count"] == 4
    assert all(e["search_status"] == "skipped_deadline" for e in bounded.explanations)


def test_cli_two_invocations_and_all_output_formats(tmp_path: Path, capsys) -> None:
    old_s, new_s = _enum_pair(2, "input")
    f_old = _write_tools(tmp_path / "old.json", [{"name": "charge", "inputSchema": old_s}])
    f_new = _write_tools(tmp_path / "new.json", [{"name": "charge", "inputSchema": new_s}])

    # Invocation 1: zero total seconds (partial/skipped) across text, json, markdown, github, sarif
    for fmt, marker in (
        ("text", "examined=0/2 | incomplete=2"),
        ("markdown", "examined `0/2`"),
        ("github", "examined=0/2, incomplete=2"),
    ):
        rc = main(
            [
                "diff",
                str(f_old),
                str(f_new),
                "--generate-witness",
                "--explain-total-seconds",
                "0",
                "--targets",
                "mcp",
                "--format",
                fmt,
            ]
        )
        assert rc == 1
        out = capsys.readouterr().out
        assert marker in out

    rc_json = main(
        [
            "diff",
            str(f_old),
            str(f_new),
            "--generate-witness",
            "--explain-total-seconds",
            "0",
            "--targets",
            "mcp",
            "--format",
            "json",
        ]
    )
    assert rc_json == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["breaking"] == 2
    assert payload["explain_summary"]["skipped_deadline_count"] == 2

    rc_sarif = main(
        [
            "diff",
            str(f_old),
            str(f_new),
            "--generate-witness",
            "--explain-total-seconds",
            "0",
            "--targets",
            "mcp",
            "--format",
            "sarif",
        ]
    )
    assert rc_sarif == 1
    sarif = json.loads(capsys.readouterr().out)
    assert sarif["runs"][0]["properties"]["explainSummary"]["incomplete_count"] == 2

    # Invocation 2: complete search with positive total budget
    rc_full = main(
        [
            "diff",
            str(f_old),
            str(f_new),
            "--generate-witness",
            "--explain-total-seconds",
            "5",
            "--targets",
            "mcp",
            "--format",
            "json",
        ]
    )
    assert rc_full == 1
    full_payload = json.loads(capsys.readouterr().out)
    assert full_payload["explain_summary"]["confirmed_count"] == 2
    assert full_payload["explain_summary"]["incomplete_count"] == 0
