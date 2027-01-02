"""Cross-provider linter, normalizer, and token-budget auditor for AI tool schemas."""

from toolschema_doctor.budget import compute_tool_budget, estimate_tokens
from toolschema_doctor.checker import audit_tool, audit_tools
from toolschema_doctor.diff import (
    DiffDirection,
    OnInconclusivePolicy,
    SchemaChange,
    SchemaDiffReport,
    diff_schemas,
    diff_tools,
)
from toolschema_doctor.loader import load_tools_from_data, load_tools_from_paths
from toolschema_doctor.migrate import (
    MigrationReport,
    ToolMigrationItem,
    analyze_migration,
    render_migration_html,
    resolve_provider_alias,
)
from toolschema_doctor.models import ALL_TARGETS, AuditReport, Diagnostic, ToolBudget, ToolSpec
from toolschema_doctor.normalizer import normalize_schema, normalize_tool
from toolschema_doctor.witness import (
    ExplainBatchResult,
    WitnessReport,
    detect_conflicting_constraints,
    explain_schema_diff,
    explain_schema_diff_batch,
    find_counterexample,
    generate_witness_for_change,
    validate_schema_instance,
)

__all__ = [
    "ALL_TARGETS",
    "AuditReport",
    "Diagnostic",
    "DiffDirection",
    "ExplainBatchResult",
    "MigrationReport",
    "OnInconclusivePolicy",
    "SchemaChange",
    "SchemaDiffReport",
    "ToolBudget",
    "ToolMigrationItem",
    "ToolSpec",
    "WitnessReport",
    "analyze_migration",
    "audit_tool",
    "audit_tools",
    "compute_tool_budget",
    "detect_conflicting_constraints",
    "diff_schemas",
    "diff_tools",
    "estimate_tokens",
    "explain_schema_diff",
    "explain_schema_diff_batch",
    "find_counterexample",
    "generate_witness_for_change",
    "load_tools_from_data",
    "load_tools_from_paths",
    "normalize_schema",
    "normalize_tool",
    "render_migration_html",
    "resolve_provider_alias",
    "validate_schema_instance",
]

__version__ = "0.6.0"
