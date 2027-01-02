"""Offline regression tests for the Pydantic migration example fixtures."""

from __future__ import annotations

from pathlib import Path

from toolschema_doctor.cli import main

EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "pydantic-migration"
V1_PATH = EXAMPLE_DIR / "invoice-v1.json"
V2_PATH = EXAMPLE_DIR / "invoice-v2.json"


def test_pydantic_migration_check_matches_documented_findings(capsys) -> None:
    rc = main(["check", str(V1_PATH)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "Summary: 4 error(s), 0 warning(s)." in out
    assert "TSD006 (gemini)" in out
    assert "TSD006 (openai-strict)" in out
    assert "TSD005 (openai-strict)" in out


def test_pydantic_migration_diff_input_and_output_match_documented_findings(capsys) -> None:
    rc_in = main(["diff", str(V1_PATH), str(V2_PATH), "--direction", "input"])
    out_in = capsys.readouterr().out

    assert rc_in == 1
    assert "Summary: 2 breaking, 0 warning(s)." in out_in
    assert "TSD105 create_invoice at $.properties.amount_cents.minimum" in out_in
    assert "TSD103 create_invoice at $.properties.memo" in out_in

    rc_out = main(["diff", str(V1_PATH), str(V2_PATH), "--direction", "output"])
    out_out = capsys.readouterr().out

    assert rc_out == 1
    assert "Summary: 2 breaking, 0 warning(s)." in out_out
    assert "TSD105 create_invoice at $.properties.currency.enum" in out_out
    assert "TSD105 create_invoice at $.properties.memo" in out_out


def test_unchanged_invoice_contract_passes(capsys) -> None:
    for direction in ("input", "output"):
        assert main(["diff", str(V1_PATH), str(V1_PATH), "--direction", direction]) == 0
        assert "No contract regressions" in capsys.readouterr().out
