# toolschema-doctor

[![CI](https://github.com/anjalisrgi/toolschema-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/anjalisrgi/toolschema-doctor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A **zero-dependency** Python CLI and library that audits, normalizes, and budgets **AI agent & MCP tool JSON Schemas** across **OpenAI Strict Mode**, **Google Gemini**, **Anthropic Claude**, and **MCP**.

## Why `toolschema-doctor`?

Shipping the same agent tools across providers or MCP clients fails in subtle, undocumented ways:

1. **OpenAI Structured Outputs / `strict: true`** rejects every object missing `"additionalProperties": false`, rejects any optional property omitted from `"required"`, and rejects range/length constraints like `minimum` / `minLength`.
2. **Google Gemini (`FunctionDeclaration`)** rejects `$schema`, `$defs`, `$ref`, `additionalProperties`, `default`, `const`, array `type: ["string", "null"]`, and empty `{}` object properties.
3. **Anthropic Claude (`input_schema`)** requires a root `"type": "object"` schema and clear parameter documentation.
4. **MCP (`tools/list`)** tool catalogs silently accumulate 1,000s of schema tokens, duplicate/shadowed tool names (`fetch-item` vs `fetch_item`), and unresolved `$ref`s.

`toolschema-doctor` catches every incompatibility statically **and** can auto-normalize schemas into provider-ready output (`normalize`) or scan `@tool` functions directly from Python `.py` source files via AST **without importing or executing your code**.

## Supported Inputs & Targets

- **Input formats:** OpenAI Chat/Responses tools, OpenAI `response_format` JSON Schema, Anthropic `input_schema`, Gemini `functionDeclarations`, MCP `tools/list` (including JSON-RPC envelopes), raw JSON Schema files, and static Python `@tool` AST extraction.
- **Provider targets:** `openai-strict`, `gemini`, `claude`, `mcp`
- **CI formats:** Human text (`text`), JSON (`json`), GitHub Actions annotations (`github`), and GitHub Code Scanning SARIF 2.1.0 (`sarif`).

## Diagnostic Rules

| Code | Severity | What it catches |
|---|---|---|
| `TSD001` | error | Invalid JSON/Python syntax or unrecognized tool definition shape |
| `TSD002` | error/warning | Invalid tool name (`^[a-zA-Z0-9_-]{1,64}$`), duplicate names, or `-` vs `_` collisions |
| `TSD003` | warning | Missing tool description or missing parameter descriptions |
| `TSD004` | error | Missing `"additionalProperties": false` (`openai-strict`, auto-fixable) |
| `TSD005` | error | Optional properties omitted from `"required"` (`openai-strict`, auto-fixable) |
| `TSD006` | error | Provider-rejected JSON Schema keywords, array `type`, or root type (`gemini`, `openai-strict`, `claude`, auto-fixable) |
| `TSD007` | error | Empty `"type": "object"` with empty/missing `properties` (`gemini`) |
| `TSD008` | error | Unresolved or circular `$ref` references |
| `TSD009` | error/warning | Nesting depth > 5, > 100 properties, or > 500 enum values |
| `TSD010` | warning | Empty enums or mixed enum value types |
| `TSD011` | warning | Per-tool or combined context-window token budget overrun |
| `TSD012` | warning | Empty `{}` root schema (`mcp`) or terse tool descriptions |

## Architecture

```mermaid
flowchart LR
    CLI["cli.py (check / normalize / budget)"] --> LOAD["loader.py (OpenAI, Gemini, Claude, MCP, Python AST)"]
    LOAD --> SPEC["models.py (ToolSpec, Diagnostic, ToolBudget)"]
    SPEC --> CHECK["checker.py (TSD001-TSD012 provider compatibility & refs)"]
    SPEC --> BUDGET["budget.py (token & depth/property footprint)"]
    CLI -->|"normalize --target"| NORM["normalizer.py ($ref inliner + provider transforms)"]
    CHECK --> REPORT["AuditReport (text / json / github / sarif)"]
    BUDGET --> REPORT
```

## Design Decisions & Limitations

- **Static Python `@tool` AST inspection:** Parses `@tool` Python functions with `ast.parse()` so repositories are audited with zero arbitrary code execution; dynamically constructed Pydantic models at runtime should be exported to JSON before scanning.
- **Zero runtime dependencies:** Uses Python 3.10+ stdlib (`argparse`, `ast`, `json`) so CI and `pre-commit` run cleanly offline; token counts use a deterministic character heuristic (`~3.8` chars/token) rather than bundling provider-specific tokenizers.
- **Targeted `normalize` rules:** Resolves internal `#/$defs` / `#/definitions` references before transforming schemas into `openai-strict`, `gemini`, `claude`, or `mcp` envelopes.

## Performance & Test Coverage

Measured locally on Python 3.12.10 (Windows 11) with `pytest --cov=toolschema_doctor`:

| Metric | Measured Result |
|---|---|
| Test suite | **8 passed in 0.61s** |
| Statement coverage (`src/toolschema_doctor`) | **76%** (`705` stmts — `models.py` 99%, `checker.py` 86%, `budget.py` 80%, `normalizer.py` 75%, `cli.py` 71%) |

## Installation

Install directly from GitHub:

```bash
pip install git+https://github.com/anjalisrgi/toolschema-doctor.git
```

Or run from a local clone:

```bash
pip install -e .
```

## Quick Start

### 1. Audit tool schemas across all providers

```bash
toolschema-doctor check tools.json
```

Target specific providers or emit GitHub SARIF:

```bash
toolschema-doctor check tools/ --targets openai-strict,gemini --format sarif > results.sarif
```

### 2. Auto-normalize schemas for OpenAI Strict or Gemini

```bash
# Expand $defs/$ref, set additionalProperties: false, and wrap optional fields for OpenAI strict mode
toolschema-doctor normalize mcp_tools.json --target openai-strict -o openai_tools.json

# Strip $schema/additionalProperties/default and convert nullable types for Gemini FunctionDeclaration
toolschema-doctor normalize mcp_tools.json --target gemini -o gemini_tools.json
```

### 3. Measure tool context-window token budget

```bash
toolschema-doctor budget tools/ --max-tokens 4000
```

## Python Library API

```python
from pathlib import Path
from toolschema_doctor import load_tools_from_paths, audit_tools, normalize_tool

tools, load_errors = load_tools_from_paths([Path("tools.json")])
report = audit_tools(tools, targets=("openai-strict", "gemini"), initial_diagnostics=load_errors)
print(report.error_count, report.total_tokens)

gemini_tools = [normalize_tool(t, target="gemini") for t in tools]
```

## Pre-commit & GitHub Action

`.pre-commit-config.yaml`:

```yaml
- repo: https://github.com/anjalisrgi/toolschema-doctor
  rev: v0.1.0
  hooks:
    - id: toolschema-doctor
      args: [--targets, "openai-strict,gemini,claude,mcp"]
```

GitHub Actions workflow step:

```yaml
- uses: anjalisrgi/toolschema-doctor@v0.1.0
  with:
    paths: tools/
    targets: openai-strict,gemini
```
