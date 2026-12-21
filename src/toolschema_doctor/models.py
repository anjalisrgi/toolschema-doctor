"""Data models for cross-provider AI agent & MCP tool schema auditing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Severity = Literal["error", "warning", "info"]
ProviderTarget = Literal["openai-strict", "gemini", "claude", "mcp"]

ALL_TARGETS: tuple[ProviderTarget, ...] = ("openai-strict", "gemini", "claude", "mcp")
DEFAULT_MAX_TOTAL_TOKENS = 4000
DEFAULT_MAX_TOOL_TOKENS = 600


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """Single compatibility, quality, or budget finding on a tool schema."""

    code: str
    severity: Severity
    target: str
    tool_name: str
    json_path: str
    message: str
    source: str
    fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostic to a JSON-compatible dict."""
        return asdict(self)


@dataclass(slots=True)
class ToolSpec:
    """Normalized representation of a tool definition extracted from JSON or Python AST."""

    name: str
    description: str
    schema: dict[str, Any]
    source: str
    source_format: str
    strict: bool | None = None
    raw: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ToolBudget:
    """Context-window footprint breakdown for a single tool definition."""

    name: str
    source: str
    total_tokens: int
    description_tokens: int
    schema_tokens: int
    property_count: int
    max_depth: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize budget metrics to a JSON-compatible dict."""
        return asdict(self)


@dataclass(slots=True)
class AuditReport:
    """Aggregated findings and token-budget metrics across inspected tools."""

    tools: list[ToolSpec] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    budgets: list[ToolBudget] = field(default_factory=list)
    targets: tuple[str, ...] = ALL_TARGETS
    max_tokens: int = DEFAULT_MAX_TOTAL_TOKENS

    @property
    def error_count(self) -> int:
        return sum(1 for d in self.diagnostics if d.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for d in self.diagnostics if d.severity == "warning")

    @property
    def total_tokens(self) -> int:
        return sum(b.total_tokens for b in self.budgets)

    def exit_code(self, *, strict: bool = False) -> int:
        """Return 1 if errors exist (or warnings when strict=True), else 0."""
        if self.error_count > 0:
            return 1
        if strict and self.warning_count > 0:
            return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full report to JSON-compatible form."""
        return {
            "summary": {
                "tools_checked": len(self.tools),
                "targets": list(self.targets),
                "errors": self.error_count,
                "warnings": self.warning_count,
                "total_tokens": self.total_tokens,
                "max_tokens": self.max_tokens,
            },
            "diagnostics": [d.to_dict() for d in self.diagnostics],
            "budgets": [b.to_dict() for b in self.budgets],
        }

    def to_sarif(self) -> dict[str, Any]:
        """Render findings as a SARIF v2.1.0 document for GitHub Code Scanning."""
        rules: dict[str, dict[str, Any]] = {}
        results: list[dict[str, Any]] = []
        level_map = {"error": "error", "warning": "warning", "info": "note"}

        for diag in self.diagnostics:
            if diag.code not in rules:
                rules[diag.code] = {
                    "id": diag.code,
                    "shortDescription": {"text": f"{diag.code} ({diag.target})"},
                }
            results.append(
                {
                    "ruleId": diag.code,
                    "level": level_map[diag.severity],
                    "message": {
                        "text": (
                            f"[{diag.target}] {diag.tool_name} "
                            f"({diag.json_path}): {diag.message}"
                        )
                    },
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": diag.source.replace("\\", "/")},
                                "region": {"startLine": 1},
                            }
                        }
                    ],
                }
            )

        return {
            "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "toolschema-doctor",
                            "informationUri": "https://github.com/anjalisrgi/toolschema-doctor",
                            "rules": list(rules.values()),
                        }
                    },
                    "results": results,
                }
            ],
        }
