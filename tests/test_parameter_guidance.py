"""Regression tests for the two TSD012 parameter guidance warnings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from toolschema_doctor.cli import main

OBJECT = {"type": "object", "properties": {}}


@pytest.mark.parametrize(
    ("schema", "description", "target", "path", "guidance"),
    [
        ({}, "List files", "mcp", "$", "zero parameter guidance"),
        (OBJECT, "List file", "general", "$.description", "expand usage guidance"),
    ],
)
def test_tsd012_warning_and_strict_exit(
    tmp_path: Path, capsys, schema, description, target, path, guidance
) -> None:
    tool = {"name": "list_files", "description": description, "inputSchema": schema}
    source = tmp_path / "tools.json"
    source.write_text(json.dumps({"tools": [tool]}), encoding="utf-8")
    args = ["check", str(source), "--targets", "mcp", "--format", "json"]

    assert main(args) == 0
    (warning,) = json.loads(capsys.readouterr().out)["diagnostics"]
    assert warning["code"] == "TSD012"
    assert warning["severity"] == "warning"
    assert warning["target"] == target
    assert warning["json_path"] == path
    assert guidance in warning["message"]
    assert main([*args, "--strict"]) == 1


def test_object_with_ten_character_description_passes_strict_check(tmp_path: Path, capsys) -> None:
    tool = {"name": "list_files", "description": "List files", "inputSchema": OBJECT}
    source = tmp_path / "tools.json"
    source.write_text(json.dumps({"tools": [tool]}), encoding="utf-8")

    assert main(["check", str(source), "--targets", "mcp", "--format", "json", "--strict"]) == 0
    assert json.loads(capsys.readouterr().out)["diagnostics"] == []
