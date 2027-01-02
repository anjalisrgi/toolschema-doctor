import json
from pathlib import Path

from toolschema_doctor.cli import main
from toolschema_doctor.migrate import (
    MigrationReport,
    ToolMigrationItem,
    format_migration_markdown,
)


def test_migration_example_markdown_replays_traces(capsys):
    examples = Path(__file__).resolve().parents[1] / "examples"
    args = [
        "migrate",
        "--from",
        "openai",
        "--to",
        "gemini",
        "--tools",
        str(examples / "migration-openai-tools.json"),
        "--traces",
        str(examples / "migration-traces.json"),
    ]
    for output_format in ("text", "json", "markdown"):
        assert main([*args, "--format", output_format]) == 1
        output = capsys.readouterr().out
    assert "**Breaking:** 2" in output
    assert "| track&#95;order | Compatible | 2/2 |" in output
    assert "| list&#95;warehouses | Breaking | n/a |" in output
    assert "Error: TSD007" in output
    assert "| refund&#95;order | Breaking | 1/2 |" in output
    assert "Trace:" in output and "$.amount&#95;cents" in output


def test_migration_markdown_keeps_findings_in_one_row():
    item = ToolMigrationItem(
        "find|item\nnext",
        "Breaking",
        7,
        8,
        1,
        target_errors=("bad|value\r\nnext",),
        target_warnings=("<tag>",),
        sample_call_failures=(r"path\to|item",),
    )
    output = format_migration_markdown(MigrationReport("openai", "gemini", (item,)))
    rows = [line for line in output.splitlines() if line.startswith("|")]
    assert len(rows) == 3
    assert rows[-1].count("|") == 6
    assert "find&#124;item next" in rows[-1]
    assert "Trace: path&#92;to&#124;item<br>Error: bad&#124;value next" in rows[-1]
    assert "Warning: &lt;tag&gt;" in rows[-1]


def test_compatible_migration_markdown_exits_zero(tmp_path, capsys):
    examples = Path(__file__).resolve().parents[1] / "examples"
    bundle = json.loads((examples / "migration-openai-tools.json").read_text(encoding="utf-8"))
    path = tmp_path / "compatible.json"
    path.write_text(json.dumps({"tools": bundle["tools"][:1]}), encoding="utf-8")
    args = ["migrate", "--from", "openai", "--to", "gemini", "--tools", str(path)]
    assert main([*args, "--format", "markdown"]) == 0
    assert "| track&#95;order | Compatible | n/a |" in capsys.readouterr().out
