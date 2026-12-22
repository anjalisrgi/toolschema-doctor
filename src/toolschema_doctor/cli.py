"""Command-line interface for toolschema-doctor."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from toolschema_doctor.checker import audit_tools
from toolschema_doctor.diff import SchemaDiffReport, diff_tools
from toolschema_doctor.loader import load_tools_from_paths
from toolschema_doctor.models import (
    ALL_TARGETS,
    DEFAULT_MAX_TOOL_TOKENS,
    DEFAULT_MAX_TOTAL_TOKENS,
    AuditReport,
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


def _format_github(report: AuditReport) -> str:
    lines: list[str] = []
    for diag in report.diagnostics:
        level = "error" if diag.severity == "error" else "warning"
        source = diag.source.split(":")[0]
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
    lines.append("")
    lines.append(
        f"Summary: {report.breaking_count} breaking, {report.warning_count} warning(s)."
    )
    return "\n".join(lines)


def _format_diff_github(report: SchemaDiffReport) -> str:
    lines: list[str] = []
    for ch in report.changes:
        if ch.severity == "info":
            continue
        level = "error" if ch.severity == "breaking" else "warning"
        lines.append(f"::{level}::{ch.code} [{ch.tool_name}] ({ch.json_path}): {ch.message}")
    return "\n".join(lines) if lines else "toolschema-doctor diff: no contract regressions."


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``toolschema-doctor`` CLI."""
    parser = argparse.ArgumentParser(
        prog="toolschema-doctor",
        description="Audit, normalize, and measure AI agent & MCP tool JSON Schemas.",
    )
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
        choices=("text", "json", "github", "sarif"),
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
        "--format",
        choices=("text", "json", "github"),
        default="text",
        help="Output format.",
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
        return 1 if report.total_tokens > args.max_tokens or load_diags else 0

    if args.command == "diff":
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

        diff_report = diff_tools(
            base_tools,
            cand_tools,
            targets=targets,
            direction=args.direction,
        )
        if args.format == "json":
            print(json.dumps(diff_report.to_dict(), indent=2))
        elif args.format == "github":
            print(_format_diff_github(diff_report))
        else:
            print(_format_diff_text(diff_report))
        return diff_report.exit_code(strict=args.strict)

    return 2
