"""Agent Migration Doctor: cross-provider schema & historical call replay analysis."""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from toolschema_doctor._diff_rules import _json_equal
from toolschema_doctor._markdown import _markdown_cell
from toolschema_doctor.budget import estimate_tokens
from toolschema_doctor.checker import audit_tool
from toolschema_doctor.models import ProviderTarget, ToolSpec
from toolschema_doctor.normalizer import normalize_tool

_PROVIDER_ALIASES: dict[str, ProviderTarget] = {
    "openai": "openai-strict",
    "openai-strict": "openai-strict",
    "anthropic": "claude",
    "claude": "claude",
    "gemini": "gemini",
    "mcp": "mcp",
}


def resolve_provider_alias(name: str) -> ProviderTarget:
    """Resolve user-facing provider names (e.g., ``openai``, ``anthropic``) to targets."""
    normalized = name.strip().lower()
    if normalized not in _PROVIDER_ALIASES:
        valid = ", ".join(sorted(_PROVIDER_ALIASES))
        raise ValueError(f"Unknown provider {name!r}. Choose from: {valid}")
    return _PROVIDER_ALIASES[normalized]


def _matches_json_type(value: Any, json_type: str) -> bool:
    """Return True if a Python value matches the given JSON Schema primitive type."""
    if json_type == "string":
        return isinstance(value, str)
    if json_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if json_type == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if json_type == "boolean":
        return isinstance(value, bool)
    if json_type == "array":
        return isinstance(value, list)
    if json_type == "object":
        return isinstance(value, dict)
    if json_type == "null":
        return value is None
    return False


def _validate_value(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate a historical argument value against a JSON Schema subset."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors

    if (
        "anyOf" in schema
        and isinstance(schema["anyOf"], list)
        and not any(not _validate_value(value, opt, path) for opt in schema["anyOf"])
    ):
        errors.append(f"{path}: value did not match anyOf variants")
        return errors

    expected_type = schema.get("type")
    if expected_type is not None:
        allowed_types = [expected_type] if isinstance(expected_type, str) else list(expected_type)
        if not any(_matches_json_type(value, str(t)) for t in allowed_types):
            errors.append(f"{path}: expected type {expected_type!r}, got {type(value).__name__}")
            return errors

    if "const" in schema and not _json_equal(value, schema["const"]):
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
    if isinstance(schema.get("enum"), list) and not any(
        _json_equal(value, item) for item in schema["enum"]
    ):
        errors.append(f"{path}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, str):
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            errors.append(f"{path}: length < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            errors.append(f"{path}: length > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str) and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: string failed pattern /{schema['pattern']}/")

    if isinstance(value, int | float) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), int | float) and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), int | float) and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if schema.get("uniqueItems") and any(
            _json_equal(value[i], value[j])
            for i in range(len(value))
            for j in range(i + 1, len(value))
        ):
            errors.append(f"{path}: duplicate array items violate uniqueItems")
        if isinstance(schema.get("items"), dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_value(item, schema["items"], f"{path}[{idx}]"))

    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for req in schema.get("required") or []:
            if req not in value:
                errors.append(f"{path}.{req}: missing required field")
        dr = schema.get("dependentRequired")
        if isinstance(dr, dict):
            for trig, deps in dr.items():
                if trig in value:
                    for dep in deps or []:
                        if dep not in value:
                            errors.append(f"{path}.{dep}: missing dependent field for '{trig}'")
        ap = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                errors.extend(_validate_value(v, props[k], f"{path}.{k}"))
            elif ap is False:
                errors.append(
                    f"{path}.{k}: unexpected extra property (additionalProperties: false)"
                )
            elif isinstance(ap, dict):
                errors.extend(_validate_value(v, ap, f"{path}.{k}"))
    return errors


def _extract_normalized_schema(normalized_payload: dict[str, Any]) -> dict[str, Any]:
    if "function" in normalized_payload and isinstance(normalized_payload["function"], dict):
        return dict(normalized_payload["function"].get("parameters") or {})
    for key in ("input_schema", "inputSchema", "parameters"):
        if isinstance(normalized_payload.get(key), dict):
            return dict(normalized_payload[key])
    return {}


@dataclass(frozen=True)
class ToolMigrationItem:
    """Migration readiness assessment for one tool."""

    tool_name: str
    status: str  # "Compatible" | "Review" | "Breaking"
    from_tokens: int
    to_tokens: int
    token_delta: int
    historical_total: int = 0
    historical_compatible: int = 0
    target_errors: tuple[str, ...] = ()
    target_warnings: tuple[str, ...] = ()
    suggested_modifications: tuple[str, ...] = ()
    sample_call_failures: tuple[str, ...] = ()

    @property
    def historical_summary(self) -> str:
        if self.historical_total == 0:
            return "n/a"
        return f"{self.historical_compatible}/{self.historical_total}"

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "historical_summary": self.historical_summary,
        }


@dataclass(frozen=True)
class MigrationReport:
    """Full cross-provider migration assessment and normalized tool export."""

    source_provider: str
    target_provider: str
    tools: tuple[ToolMigrationItem, ...]
    normalized_tools: tuple[dict[str, Any], ...] = ()

    @property
    def breaking_count(self) -> int:
        return sum(1 for t in self.tools if t.status == "Breaking")

    @property
    def review_count(self) -> int:
        return sum(1 for t in self.tools if t.status == "Review")

    @property
    def compatible_count(self) -> int:
        return sum(1 for t in self.tools if t.status == "Compatible")

    @property
    def total_token_delta(self) -> int:
        return sum(t.token_delta for t in self.tools)

    @property
    def exit_code(self) -> int:
        return 1 if self.breaking_count > 0 else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_provider": self.source_provider,
            "target_provider": self.target_provider,
            "summary": {
                "tools": len(self.tools),
                "compatible": self.compatible_count,
                "review": self.review_count,
                "breaking": self.breaking_count,
                "total_token_delta": self.total_token_delta,
            },
            "tools": [t.to_dict() for t in self.tools],
            "normalized_tools": list(self.normalized_tools),
        }


def analyze_migration(
    tools: list[ToolSpec],
    *,
    from_provider: str,
    to_provider: str,
    historical_calls: list[dict[str, Any]] | None = None,
) -> MigrationReport:
    """Analyze provider-to-provider migration readiness and historical call compatibility."""
    src_target = resolve_provider_alias(from_provider)
    dst_target = resolve_provider_alias(to_provider)

    calls_by_tool: dict[str, list[dict[str, Any]]] = {}
    for entry in historical_calls or []:
        if not isinstance(entry, dict):
            continue
        tname = str(entry.get("tool_name") or entry.get("name") or "")
        args = entry.get("arguments") if "arguments" in entry else entry.get("args", {})
        if tname and isinstance(args, dict):
            calls_by_tool.setdefault(tname, []).append(args)

    items: list[ToolMigrationItem] = []
    normalized_bundle: list[dict[str, Any]] = []

    for tool in tools:
        target_diags, _ = audit_tool(tool, targets=(dst_target,))
        errors = tuple(
            f"{d.code} ({d.json_path}): {d.message}"
            for d in target_diags
            if d.severity == "error"
        )
        warnings = tuple(
            f"{d.code} ({d.json_path}): {d.message}"
            for d in target_diags
            if d.severity == "warning"
        )
        suggestions = tuple(
            d.message for d in target_diags if d.fixable
        )

        src_norm = normalize_tool(tool, target=src_target)
        dst_norm = normalize_tool(tool, target=dst_target)
        normalized_bundle.append(dst_norm)

        from_tok = estimate_tokens(json.dumps(src_norm, separators=(",", ":")))
        to_tok = estimate_tokens(json.dumps(dst_norm, separators=(",", ":")))
        dst_schema = _extract_normalized_schema(dst_norm)

        hist_calls = calls_by_tool.get(tool.name, [])
        compat_count = 0
        sample_fails: list[str] = []
        for idx, call_args in enumerate(hist_calls):
            errs = _validate_value(call_args, dst_schema)
            if not errs:
                compat_count += 1
            elif len(sample_fails) < 3:
                sample_fails.append(f"call[{idx}]: {errs[0]}")

        # Re-audit normalized schema so structural gaps (e.g. empty Gemini object) surface.
        post_spec = ToolSpec(
            name=tool.name,
            description=tool.description,
            schema=dst_schema,
            source=tool.source,
            source_format=tool.source_format,
        )
        post_diags, _ = audit_tool(post_spec, targets=(dst_target,))
        post_errors = [d for d in post_diags if d.severity == "error"]

        if (hist_calls and compat_count < len(hist_calls)) or post_errors:
            status = "Breaking"
        elif errors or warnings:
            status = "Review"
        else:
            status = "Compatible"

        items.append(
            ToolMigrationItem(
                tool_name=tool.name,
                status=status,
                from_tokens=from_tok,
                to_tokens=to_tok,
                token_delta=to_tok - from_tok,
                historical_total=len(hist_calls),
                historical_compatible=compat_count,
                target_errors=errors,
                target_warnings=warnings,
                suggested_modifications=suggestions,
                sample_call_failures=tuple(sample_fails),
            )
        )

    return MigrationReport(
        source_provider=src_target,
        target_provider=dst_target,
        tools=tuple(items),
        normalized_tools=tuple(normalized_bundle),
    )


def format_migration_text(report: MigrationReport) -> str:
    """Render concise CLI migration readiness report."""
    lines = [
        f"toolschema-doctor migrate ({report.source_provider} -> {report.target_provider}): "
        f"{len(report.tools)} tool(s), token delta {report.total_token_delta:+d}",
        "",
        f"{'Tool':<28} {'Schema Status':<14} {'Historical Compat':<18} {'Tokens'}",
        "-" * 74,
    ]
    for t in report.tools:
        lines.append(
            f"{t.tool_name[:28]:<28} {t.status:<14} {t.historical_summary:<18} "
            f"{t.from_tokens} -> {t.to_tokens} ({t.token_delta:+d})"
        )
    for t in report.tools:
        for fail in t.sample_call_failures:
            lines.append(f"  [TRACE] {t.tool_name}: {fail}")
        for err in t.target_errors:
            lines.append(f"  [MIGRATION] {t.tool_name}: {err}")
    return "\n".join(lines)


def format_migration_markdown(report: MigrationReport) -> str:
    """Render migration readiness and replay findings for a pull request."""
    source = _markdown_cell(report.source_provider)
    target = _markdown_cell(report.target_provider)
    lines = [
        f"## toolschema-doctor migrate ({source} -> {target})",
        "",
        f"**Compatible:** {report.compatible_count} | **Review:** {report.review_count} | "
        f"**Breaking:** {report.breaking_count} | **Token delta:** {report.total_token_delta:+d}",
        "",
        "| Tool | Schema status | Historical compatibility | Tokens | Findings |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for tool in report.tools:
        findings = [
            f"{label}: {_markdown_cell(message)}"
            for label, messages in (
                ("Trace", tool.sample_call_failures),
                ("Error", tool.target_errors),
                ("Warning", tool.target_warnings),
            )
            for message in messages
        ]
        tokens = f"{tool.from_tokens} -> {tool.to_tokens} ({tool.token_delta:+d})"
        notes = "<br>".join(findings) or "-"
        lines.append(
            f"| {_markdown_cell(tool.tool_name)} | {_markdown_cell(tool.status)} | "
            f"{tool.historical_summary} | {tokens} | {notes} |"
        )
    return "\n".join(lines)


def render_migration_html(report: MigrationReport) -> str:
    """Render standalone HTML migration compatibility report."""
    rows = []
    for t in report.tools:
        cls = "ok" if t.status == "Compatible" else ("warn" if t.status == "Review" else "bad")
        notes = (
            "; ".join([*t.sample_call_failures, *t.target_errors, *t.target_warnings]) or "Ready"
        )
        rows.append(
            f"<tr>"
            f"<td><strong>{html.escape(t.tool_name)}</strong></td>"
            f"<td><span class='badge {cls}'>{html.escape(t.status)}</span></td>"
            f"<td>{html.escape(t.historical_summary)}</td>"
            f"<td>{t.from_tokens} &rarr; {t.to_tokens} ({t.token_delta:+d})</td>"
            f"<td>{html.escape(notes)}</td>"
            f"</tr>"
        )
    css = (
        "body{font-family:system-ui,-apple-system,sans-serif;margin:2rem;"
        "background:#0f172a;color:#e2e8f0;}"
        ".card{background:#1e293b;border-radius:10px;padding:1.25rem;border:1px solid #334155;}"
        "table{width:100%;border-collapse:collapse;margin-top:1rem;}"
        "th,td{text-align:left;padding:0.6rem 0.75rem;border-bottom:1px solid #334155;}"
        "th{color:#93c5fd;}"
        ".badge{padding:0.15rem 0.55rem;border-radius:999px;font-weight:600;font-size:0.8rem;}"
        ".ok{background:#14532d;color:#86efac;}"
        ".warn{background:#78350f;color:#fde68a;}"
        ".bad{background:#7f1d1d;color:#fca5a5;}"
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Agent Migration Doctor · toolschema-doctor</title>
<style>{css}</style>
</head>
<body>
  <h1>Agent Migration Doctor:
    {html.escape(report.source_provider)} &rarr; {html.escape(report.target_provider)}
  </h1>
  <p>Compatible: {report.compatible_count} &middot; Review: {report.review_count} &middot;
     Breaking: {report.breaking_count} &middot; Token delta: {report.total_token_delta:+d}</p>
  <div class="card">
    <table>
      <thead>
        <tr>
          <th>Tool</th><th>Schema Status</th>
          <th>Historical Compatibility</th><th>Tokens</th><th>Details</th>
        </tr>
      </thead>
      <tbody>{"".join(rows)}</tbody>
    </table>
  </div>
</body>
</html>
"""
