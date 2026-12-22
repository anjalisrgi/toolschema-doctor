"""Cross-provider linter, normalizer, and token-budget auditor for AI tool schemas."""

from toolschema_doctor.budget import compute_tool_budget, estimate_tokens
from toolschema_doctor.checker import audit_tool, audit_tools
from toolschema_doctor.diff import (
    DiffDirection,
    SchemaChange,
    SchemaDiffReport,
    diff_schemas,
    diff_tools,
)
from toolschema_doctor.loader import load_tools_from_data, load_tools_from_paths
from toolschema_doctor.models import ALL_TARGETS, AuditReport, Diagnostic, ToolBudget, ToolSpec
from toolschema_doctor.normalizer import normalize_schema, normalize_tool

__all__ = [
    "ALL_TARGETS",
    "AuditReport",
    "Diagnostic",
    "DiffDirection",
    "SchemaChange",
    "SchemaDiffReport",
    "ToolBudget",
    "ToolSpec",
    "audit_tool",
    "audit_tools",
    "compute_tool_budget",
    "diff_schemas",
    "diff_tools",
    "estimate_tokens",
    "load_tools_from_data",
    "load_tools_from_paths",
    "normalize_schema",
    "normalize_tool",
]

__version__ = "0.3.0"
