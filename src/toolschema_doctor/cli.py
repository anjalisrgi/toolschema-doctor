"""Command-line interface for toolschema-doctor."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

from toolschema_doctor import __version__
from toolschema_doctor._markdown import _markdown_cell
from toolschema_doctor.checker import audit_tools
from toolschema_doctor.diff import SchemaDiffReport, diff_tools
from toolschema_doctor.loader import load_tools_from_paths
from toolschema_doctor.migrate import (
    analyze_migration,
    format_migration_markdown,
    format_migration_text,
    render_migration_html,
)
from toolschema_doctor.models import (
    ALL_TARGETS,
    DEFAULT_MAX_TOOL_TOKENS,
    DEFAULT_MAX_TOTAL_TOKENS,
    AuditReport,
    _sarif_document,
)
from toolschema_doctor.normalizer import normalize_tool


def _parse_targets(raw: str) -> tuple[str, ...]:
    items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    invalid = [t for t in items if t not in ALL_TARGETS]
    if invalid:
        raise ValueError(
            f"Unknown target(s): {', '.join(invalid)}. Choose from: {', '.join(ALL_TARGETS)}"
        )
    return tuple(dict.fromkeys(items))


def _format_text(report: AuditReport) -> str:
    lines: list[str] = [
        f"toolschema-doctor: checked {len(report.tools)} tool(s) "
        f"against [{', '.join(report.targets)}]",
        f"Context token budget: ~{report.total_tokens} / {report.max_tokens} tokens",
    ]
    if not report.diagnostics:
        lines.append("PASS: No compatibility or schema budget issues found.")
        return "\n".join(lines)

    lines.append("")
    for diag in report.diagnostics:
        badge = diag.severity.upper()
        fix_hint = " [auto-fixable]" if diag.fixable else ""
        lines.append(
            f"[{badge}] {diag.code} ({diag.target}) {diag.tool_name} "
            f"at {diag.json_path}: {diag.message}{fix_hint} ({diag.source})"
        )
    lines.append("")
    lines.append(
        f"Summary: {report.error_count} error(s), {report.warning_count} warning(s)."
    )
    return "\n".join(lines)


def _source_file(source: str) -> str:
    """Return the file part of a diagnostic source.

    Sources may carry a trailing ``:<line>`` suffix (from Python AST
    extraction). Only strip that suffix: splitting on the first colon
    would truncate Windows drive-letter paths such as
    ``C:\\repo\\tools.json:12`` to ``"C"``.
    """
    return re.sub(r":\d+$", "", source)


def _format_github(report: AuditReport) -> str:
    lines: list[str] = []
    for diag in report.diagnostics:
        level = "error" if diag.severity == "error" else "warning"
        source = _source_file(diag.source)
        lines.append(
            f"::{level} file={source}::{diag.code} [{diag.target}] {diag.tool_name} "
            f"({diag.json_path}): {diag.message}"
        )
    return "\n".join(lines) if lines else "toolschema-doctor: all checks passed."


def _format_budget_table(report: AuditReport) -> str:
    lines = [
        f"{'Tool':<30} {'Tokens':>8} {'Desc':>6} {'Schema':>8} {'Props':>6} {'Depth':>6}",
        "-" * 68,
    ]
    for b in sorted(report.budgets, key=lambda x: x.total_tokens, reverse=True):
        lines.append(
            f"{b.name[:30]:<30} {b.total_tokens:>8} {b.description_tokens:>6} "
            f"{b.schema_tokens:>8} {b.property_count:>6} {b.max_depth:>6}"
        )
    lines.append("-" * 68)
    lines.append(
        f"Total across {len(report.budgets)} tool(s): "
        f"~{report.total_tokens} / {report.max_tokens} tokens"
    )
    return "\n".join(lines)


def _export_normalized_bundle(normalized: list[dict[str, Any]], target: str) -> Any:
    if target == "gemini":
        return {"functionDeclarations": normalized}
    if target in ("openai-strict", "mcp"):
        return {"tools": normalized}
    return normalized


def _format_diff_text(report: SchemaDiffReport) -> str:
    sign = "+" if report.token_delta > 0 else ""
    lines = [
        f"toolschema-doctor diff ({report.direction}): "
        f"{report.baseline_count} -> {report.candidate_count} tool(s) "
        f"(tokens: {report.baseline_tokens} -> {report.candidate_tokens}, "
        f"{sign}{report.token_delta})",
    ]
    if not report.changes:
        lines.append("PASS: No contract regressions detected.")
        return "\n".join(lines)
    lines.append("")
    for ch in report.changes:
        badge = ch.severity.upper()
        lines.append(f"[{badge}] {ch.code} {ch.tool_name} at {ch.json_path}: {ch.message}")
    if report.explanations:
        lines.append("")
        lines.append("Witness verification:")
        for exp in report.explanations:
            witness_json = json.dumps(exp["witness"], sort_keys=True)
            lines.append(
                f"  - [{exp['verification']}] {exp['classification']} "
                f"{exp['tool_name']} {exp['path']}: {exp['reason']} "
                f"(witness={witness_json}, baseline_valid={exp['baseline_valid']}, "
                f"candidate_valid={exp['candidate_valid']})"
            )
    if report.explain_summary is not None:
        es = report.explain_summary
        lines.append(
            f"Explanation budget: {es['total_seconds_budget']}s | "
            f"examined={es['examined_count']}/{es['total_findings']} | "
            f"incomplete={es['incomplete_count']} "
            f"(timed_out={es['timed_out_count']}, skipped_deadline={es['skipped_deadline_count']})"
        )
    lines.append("")
    lines.append(
        f"Summary: {report.breaking_count} breaking, {report.warning_count} warning(s)."
    )
    return "\n".join(lines)


def _format_markdown(report: AuditReport) -> str:
    lines = [
        "## toolschema-doctor check",
        "",
        f"Checked {len(report.tools)} tool(s) against {', '.join(report.targets)}. "
        f"Token budget: ~{report.total_tokens} / {report.max_tokens}.",
        "",
    ]
    if not report.diagnostics:
        lines.append("**PASS**: No compatibility or schema budget issues found.")
        return "\n".join(lines)

    lines.extend([
        f"**Summary:** {report.error_count} error(s), {report.warning_count} warning(s).",
        "",
        "| Severity | Code | Target | Tool | Path | Message | Source |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for diag in report.diagnostics:
        cells = (
            diag.severity.upper(), diag.code, diag.target, diag.tool_name, diag.json_path,
            diag.message + (" [auto-fixable]" if diag.fixable else ""), diag.source,
        )
        lines.append("| " + " | ".join(_markdown_cell(cell) for cell in cells) + " |")
    return "\n".join(lines)


def _format_diff_markdown(report: SchemaDiffReport) -> str:
    tool_delta = report.candidate_count - report.baseline_count
    token_delta = report.token_delta
    tool_sign = "+" if tool_delta > 0 else ""
    token_sign = "+" if token_delta > 0 else ""
    lines = [
        f"## toolschema-doctor diff ({report.direction})",
        "",
        "| Metric | Baseline | Candidate | Delta |",
        "| --- | ---: | ---: | ---: |",
        f"| Tools | {report.baseline_count} | {report.candidate_count} | "
        f"{tool_sign}{tool_delta} |",
        f"| Tokens | {report.baseline_tokens} | {report.candidate_tokens} | "
        f"{token_sign}{token_delta} |",
        "",
        f"**Summary:** {report.breaking_count} breaking, {report.warning_count} warning(s), "
        f"{report.inconclusive_count} inconclusive (included in warnings).",
        "",
    ]
    if not report.changes:
        lines.append("PASS: No contract regressions detected.")
        return "\n".join(lines)

    lines.extend([
        "| Severity | Code | Tool | JSON path | Message |",
        "| --- | --- | --- | --- | --- |",
    ])
    for change in report.changes:
        cells = (change.severity, change.code, change.tool_name, change.json_path, change.message)
        lines.append("| " + " | ".join(_markdown_cell(cell) for cell in cells) + " |")
    if report.explanations:
        lines.extend([
            "",
            "### Witness verification",
            "",
            "| Classification | Verification | Tool | JSON path | Witness | Reason |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for exp in report.explanations:
            w_text = json.dumps(exp["witness"], sort_keys=True)
            w_cells = (
                str(exp["classification"]),
                str(exp["verification"]),
                str(exp["tool_name"]),
                str(exp["path"]),
                w_text,
                str(exp["reason"]),
            )
            lines.append("| " + " | ".join(_markdown_cell(c) for c in w_cells) + " |")
    if report.explain_summary is not None:
        es = report.explain_summary
        lines.extend([
            "",
            f"**Explanation budget:** {es['total_seconds_budget']}s · "
            f"examined `{es['examined_count']}/{es['total_findings']}` · "
            f"incomplete `{es['incomplete_count']}` "
            f"(timed_out `{es['timed_out_count']}`, "
            f"skipped_deadline `{es['skipped_deadline_count']}`).",
        ])
    return "\n".join(lines)


def _format_diff_github(report: SchemaDiffReport) -> str:
    lines: list[str] = []
    for ch in report.changes:
        if ch.severity == "info":
            continue
        level = "error" if ch.severity == "breaking" else "warning"
        lines.append(f"::{level}::{ch.code} [{ch.tool_name}] ({ch.json_path}): {ch.message}")
    if report.explain_summary is not None:
        es = report.explain_summary
        lvl = "warning" if es["incomplete_count"] else "notice"
        lines.append(
            f"::{lvl}::explain-budget ({es['total_seconds_budget']}s): "
            f"examined={es['examined_count']}/{es['total_findings']}, "
            f"incomplete={es['incomplete_count']} "
            f"(timed_out={es['timed_out_count']}, skipped_deadline={es['skipped_deadline_count']})"
        )
    return "\n".join(lines) if lines else "toolschema-doctor diff: no contract regressions."


def _diff_location(source: str) -> dict[str, Any]:
    """Turn the loader's indexed JSON or Python source label into a file location."""
    line = 1
    if match := re.fullmatch(r"(.+\.py):(\d+)", source):
        source, line = match[1], int(match[2])
    else:
        # JSON arrays and nested provider wrappers append [i] or #tools[i][j].
        source = re.sub(r"(?:#\w+\[\d+\])*\[\d+\]$", "", source)
    path = Path(source)
    uri = path.as_uri() if path.is_absolute() else quote(path.as_posix())
    return {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": line}}}


def _format_diff_sarif(report: SchemaDiffReport, sources: dict[str, str]) -> dict[str, Any]:
    levels = {"breaking": "error", "warning": "warning", "info": "note"}
    rules = {change.code: {"id": change.code} for change in report.changes}
    results = [
        {
            "ruleId": ch.code,
            "level": levels[ch.severity],
            "message": {
                "text": f"[{report.direction}] {ch.tool_name} ({ch.json_path}): {ch.message}"
            },
            "properties": {
                "direction": report.direction,
                "tool_name": ch.tool_name,
                "json_path": ch.json_path,
            },
            "locations": [_diff_location(sources[ch.tool_name])],
        }
        for ch in report.changes
    ]
    document = _sarif_document(rules, results)
    run_props: dict[str, Any] = {"direction": report.direction}
    if report.explain_summary is not None:
        run_props["explainSummary"] = report.explain_summary
    document["runs"][0]["properties"] = run_props
    return document


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``toolschema-doctor`` CLI."""
    parser = argparse.ArgumentParser(
        prog="toolschema-doctor",
        description="Audit, normalize, and measure AI agent & MCP tool JSON Schemas.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check tool schemas against provider targets.")
    p_check.add_argument("paths", nargs="*", default=["."], help="Files or directories to scan.")
    p_check.add_argument(
        "--targets",
        default=",".join(ALL_TARGETS),
        help="Comma-separated targets (openai-strict,gemini,claude,mcp).",
    )
    p_check.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOTAL_TOKENS)
    p_check.add_argument("--max-tool-tokens", type=int, default=DEFAULT_MAX_TOOL_TOKENS)
    p_check.add_argument("--strict", action="store_true", help="Treat warnings as failures.")
    p_check.add_argument(
        "--format",
        choices=("text", "json", "github", "sarif", "markdown"),
        default="text",
        help="Output format.",
    )

    p_norm = sub.add_parser(
        "normalize",
        help="Convert/normalize tool schemas for one provider target.",
    )
    p_norm.add_argument("paths", nargs="+", help="Input JSON or Python file(s).")
    p_norm.add_argument("--target", required=True, choices=ALL_TARGETS)
    p_norm.add_argument("-o", "--output", type=Path, default=None, help="Output JSON file path.")

    p_budget = sub.add_parser("budget", help="Measure token cost per tool schema.")
    p_budget.add_argument("paths", nargs="*", default=["."], help="Files or directories to scan.")
    p_budget.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOTAL_TOKENS)
    p_budget.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_diff = sub.add_parser(
        "diff",
        help="Detect breaking contract changes and token regressions between two tool specs.",
    )
    p_diff.add_argument("baseline", help="Baseline JSON/Python tool file or directory.")
    p_diff.add_argument("candidate", help="Candidate JSON/Python tool file or directory.")
    p_diff.add_argument(
        "--targets",
        default=",".join(ALL_TARGETS),
        help="Comma-separated targets for compatibility drift checks.",
    )
    p_diff.add_argument(
        "--direction",
        choices=("input", "output"),
        default="input",
        help="Contract direction: 'input' (caller-to-tool) or 'output' (tool-to-consumer).",
    )
    p_diff.add_argument("--strict", action="store_true", help="Treat warnings as failures.")
    p_diff.add_argument(
        "--on-inconclusive",
        choices=("warn", "pass", "fail"),
        default="warn",
        help="CI policy when TSD110 inconclusive changes appear ('fail' exits 3).",
    )
    p_diff.add_argument(
        "--format",
        choices=("text", "json", "github", "sarif", "markdown"),
        default="text",
        help="Output format.",
    )
    p_diff.add_argument(
        "--explain",
        action="store_true",
        help="Include structured explanations and verification status for each change.",
    )
    p_diff.add_argument(
        "--generate-witness",
        action="store_true",
        help="Synthesize and verify concrete counterexample witnesses for breaking changes.",
    )
    p_diff.add_argument(
        "--seed",
        type=int,
        default=0,
        help="Deterministic random seed for reproducible witness search.",
    )
    p_diff.add_argument(
        "--witness-budget",
        type=int,
        default=256,
        help="Maximum candidate instances evaluated per finding during witness search.",
    )
    p_diff.add_argument(
        "--witness-timeout",
        type=float,
        default=0.5,
        help="Per-finding timeout in seconds during witness search.",
    )
    p_diff.add_argument(
        "--explain-total-seconds",
        type=float,
        default=None,
        help=(
            "Optional total cooperative deadline in seconds across all findings in one "
            "diff comparison (0 disables example search without dropping findings; "
            "cannot interrupt a single blocking validator call already in progress)."
        ),
    )

    p_mig = sub.add_parser(
        "migrate",
        help="Analyze cross-provider schema migration readiness and replay historical calls.",
    )
    p_mig.add_argument(
        "--from",
        dest="from_provider",
        required=True,
        help="Source provider (openai, anthropic, gemini, mcp).",
    )
    p_mig.add_argument(
        "--to",
        dest="to_provider",
        required=True,
        help="Target provider (openai-strict, claude, gemini, mcp).",
    )
    p_mig.add_argument(
        "--tools",
        nargs="+",
        required=True,
        help="Tool schema file(s) or directories.",
    )
    p_mig.add_argument(
        "--traces",
        type=Path,
        default=None,
        help="Optional JSON file with historical tool calls.",
    )
    p_mig.add_argument(
        "--format",
        choices=("text", "json", "markdown"),
        default="text",
        help="Output format.",
    )
    p_mig.add_argument(
        "--html",
        type=Path,
        default=None,
        help="Optional standalone HTML report output.",
    )
    p_mig.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Optional normalized target bundle output JSON.",
    )

    args = parser.parse_args(argv)

    if args.command == "check":
        try:
            targets = _parse_targets(args.targets)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        tools, load_diags = load_tools_from_paths([Path(p) for p in args.paths])
        report = audit_tools(
            tools,
            targets=targets,
            max_tokens=args.max_tokens,
            max_tool_tokens=args.max_tool_tokens,
            initial_diagnostics=load_diags,
        )
        if args.format == "json":
            print(json.dumps(report.to_dict(), indent=2))
        elif args.format == "github":
            print(_format_github(report))
        elif args.format == "sarif":
            print(json.dumps(report.to_sarif(), indent=2))
        elif args.format == "markdown":
            print(_format_markdown(report))
        else:
            print(_format_text(report))
        return report.exit_code(strict=args.strict)

    if args.command == "normalize":
        tools, load_diags = load_tools_from_paths([Path(p) for p in args.paths])
        if load_diags:
            for d in load_diags:
                print(f"[ERROR] {d.source}: {d.message}", file=sys.stderr)
            return 1
        normalized = [normalize_tool(t, target=args.target) for t in tools]
        payload = json.dumps(_export_normalized_bundle(normalized, args.target), indent=2)
        if args.output is not None:
            args.output.write_text(payload + "\n", encoding="utf-8")
        else:
            print(payload)
        return 0

    if args.command == "budget":
        tools, load_diags = load_tools_from_paths([Path(p) for p in args.paths])
        report = audit_tools(
            tools,
            targets=(),
            max_tokens=args.max_tokens,
            initial_diagnostics=load_diags,
        )
        if args.json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(_format_budget_table(report))
            for d in load_diags:
                print(f"[ERROR] {d.source}: {d.message}", file=sys.stderr)
        if load_diags:
            return 2
        return 1 if report.total_tokens > args.max_tokens else 0

    if args.command == "diff":
        if args.baseline == args.candidate == "-":
            print("error: only one side of diff can read from stdin (-)", file=sys.stderr)
            return 2

        try:
            targets = _parse_targets(args.targets)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        base_tools, base_diags = load_tools_from_paths([Path(args.baseline)])
        cand_tools, cand_diags = load_tools_from_paths([Path(args.candidate)])
        for d in (*base_diags, *cand_diags):
            print(f"[ERROR] {d.source}: {d.message}", file=sys.stderr)
        if base_diags or cand_diags:
            return 2

        if args.explain_total_seconds is not None:
            from toolschema_doctor.witness import validate_explain_total_seconds

            try:
                validate_explain_total_seconds(args.explain_total_seconds)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2

        diff_report = diff_tools(
            base_tools,
            cand_tools,
            targets=targets,
            direction=args.direction,
            explain=args.explain,
            generate_witness=args.generate_witness,
            seed=args.seed,
            witness_budget=args.witness_budget,
            witness_timeout=args.witness_timeout,
            explain_total_seconds=args.explain_total_seconds,
        )
        if args.format == "json":
            print(json.dumps(diff_report.to_dict(), indent=2))
        elif args.format == "github":
            print(_format_diff_github(diff_report))
        elif args.format == "sarif":
            # Prefer the candidate source, falling back to the baseline for removed tools.
            sources = {t.name: t.source for t in (*base_tools, *cand_tools)}
            print(json.dumps(_format_diff_sarif(diff_report, sources), indent=2))
        elif args.format == "markdown":
            print(_format_diff_markdown(diff_report))
        else:
            print(_format_diff_text(diff_report))
        return diff_report.exit_code(strict=args.strict, on_inconclusive=args.on_inconclusive)

    if args.command == "migrate":
        tools, load_diags = load_tools_from_paths([Path(p) for p in args.tools])
        for d in load_diags:
            print(f"[ERROR] {d.source}: {d.message}", file=sys.stderr)
        if load_diags:
            return 2

        traces_data = None
        if args.traces is not None:
            try:
                raw_traces = json.loads(args.traces.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"error: failed to load traces: {exc}", file=sys.stderr)
                return 2
            traces_data = raw_traces.get("calls") if isinstance(raw_traces, dict) else raw_traces
            if not isinstance(traces_data, list):
                print(
                    "error: --traces JSON must be a list of tool calls or {'calls': [...]}.",
                    file=sys.stderr,
                )
                return 2

        try:
            mig_report = analyze_migration(
                tools,
                from_provider=args.from_provider,
                to_provider=args.to_provider,
                historical_calls=traces_data,
            )
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

        if args.output is not None:
            bundle = _export_normalized_bundle(
                list(mig_report.normalized_tools),
                mig_report.target_provider,
            )
            args.output.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
        if args.html is not None:
            args.html.write_text(render_migration_html(mig_report), encoding="utf-8")

        if args.format == "json":
            print(json.dumps(mig_report.to_dict(), indent=2))
        elif args.format == "markdown":
            print(format_migration_markdown(mig_report))
        else:
            print(format_migration_text(mig_report))
        return mig_report.exit_code

    return 2
