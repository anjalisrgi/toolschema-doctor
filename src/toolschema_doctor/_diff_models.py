"""Data models and exit-code policies for contract schema diffing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from toolschema_doctor.models import ALL_TARGETS

ChangeSeverity = Literal["breaking", "warning", "info"]
DiffDirection = Literal["input", "output"]
OnInconclusivePolicy = Literal["warn", "pass", "fail"]


@dataclass(frozen=True, slots=True)
class SchemaChange:
    """Single schema contract change between a baseline and candidate version."""

    code: str
    severity: ChangeSeverity
    tool_name: str
    json_path: str
    message: str
    old_value: Any = None
    new_value: Any = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize schema change to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(slots=True)
class SchemaDiffReport:
    """Aggregated regression report comparing baseline vs candidate tool contracts."""

    baseline_count: int
    candidate_count: int
    baseline_tokens: int
    candidate_tokens: int
    changes: list[SchemaChange] = field(default_factory=list)
    targets: tuple[str, ...] = ALL_TARGETS
    direction: DiffDirection = "input"
    explanations: list[dict[str, Any]] | None = None
    explain_summary: dict[str, Any] | None = None

    @property
    def breaking_count(self) -> int:
        return sum(1 for c in self.changes if c.severity == "breaking")

    @property
    def warning_count(self) -> int:
        return sum(1 for c in self.changes if c.severity == "warning")

    @property
    def inconclusive_count(self) -> int:
        return sum(1 for c in self.changes if c.code == "TSD110")

    @property
    def token_delta(self) -> int:
        return self.candidate_tokens - self.baseline_tokens

    def exit_code(
        self,
        *,
        strict: bool = False,
        on_inconclusive: OnInconclusivePolicy = "warn",
    ) -> int:
        """Return 0 (compatible), 1 (breaking / strict warning), or 3 (inconclusive)."""
        if self.breaking_count > 0:
            return 1
        if self.inconclusive_count > 0 and on_inconclusive == "fail":
            return 3
        if strict:
            if on_inconclusive == "pass":
                has_non_inconclusive_warning = any(
                    c.severity == "warning" and c.code != "TSD110" for c in self.changes
                )
                return 1 if has_non_inconclusive_warning else 0
            if self.warning_count > 0:
                return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize full diff report to a JSON-compatible dict."""
        payload: dict[str, Any] = {
            "summary": {
                "direction": self.direction,
                "baseline_tools": self.baseline_count,
                "candidate_tools": self.candidate_count,
                "breaking": self.breaking_count,
                "warnings": self.warning_count,
                "inconclusive": self.inconclusive_count,
                "baseline_tokens": self.baseline_tokens,
                "candidate_tokens": self.candidate_tokens,
                "token_delta": self.token_delta,
                "targets": list(self.targets),
            },
            "changes": [c.to_dict() for c in self.changes],
        }
        if self.explanations is not None:
            payload["explanations"] = self.explanations
        if self.explain_summary is not None:
            payload["explain_summary"] = self.explain_summary
        return payload
