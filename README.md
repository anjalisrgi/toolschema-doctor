# toolschema-doctor

[![CI](https://github.com/anjalisrgi/toolschema-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/anjalisrgi/toolschema-doctor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Catch breaking AI tool schema changes across OpenAI, Claude, Gemini, and MCP. Python CLI for contract regression testing in CI (`toolschema-doctor`).

## Why `toolschema-doctor`?

Shipping the same agent tools across providers or MCP clients fails in subtle, undocumented ways:

1. **OpenAI Structured Outputs / `strict: true`** rejects every object missing `"additionalProperties": false`, rejects any optional property omitted from `"required"`, and rejects range/length constraints like `minimum` / `minLength`.
2. **Google Gemini (`FunctionDeclaration`)** rejects `$schema`, `$defs`, `$ref`, `additionalProperties`, `default`, `const`, array `type: ["string", "null"]`, and empty `{}` object properties.
3. **Anthropic Claude (`input_schema`)** requires a root `"type": "object"` schema and clear parameter documentation.
4. **MCP (`tools/list`)** tool catalogs silently accumulate 1,000s of schema tokens, duplicate/shadowed tool names (`fetch-item` vs `fetch_item`), and unresolved `$ref`s.

`toolschema-doctor` catches common provider schema incompatibilities statically, can auto-normalize schemas into provider-ready output (`normalize`), scan `@tool` functions directly from Python `.py` source files via AST **without executing your code**, and enforce backwards-compatibility via **`diff` breaking-change regression gates**.

## Why `toolschema-doctor` vs Existing Tools?

| Tool | What it handles well | Where it falls short for AI tool schemas |
|---|---|---|
| `jsonschema` / AJV | Validates generic Draft-07 / 2020-12 syntax | Does not know OpenAI `strict: true` rules (`additionalProperties: false`, all fields in `required`) or Gemini's banned keyword list (`$defs`, `$ref`, `default`, array `type`) |
| Pydantic / TypeScript Zod | Generates a single framework schema at runtime | Executes application code, differs per framework, and lacks CI cross-provider diff/regression checks across MCP/Claude/OpenAI/Gemini |
| **toolschema-doctor** | Audits, diffs, normalizes, and budgets tool schemas across all 4 targets statically | Designed specifically as a zero-dependency CI/pre-commit quality gate and contract diff tool (`SARIF`, GitHub annotations, JSON) |

**Who should use it:** AI platform engineers, GenAI QA architects, and MCP server maintainers shipping shared tool definitions across OpenAI, Gemini, Claude, and MCP harnesses.

## Supported Inputs & Targets

- **Input formats:** OpenAI Chat/Responses tools, OpenAI `response_format` JSON Schema, Anthropic `input_schema`, Gemini `functionDeclarations`, MCP `tools/list` (including JSON-RPC envelopes), raw JSON Schema files, and static Python `@tool` AST extraction.
- **Provider targets:** `openai-strict`, `gemini`, `claude`, `mcp`
- **CI formats:** Human text (`text`), JSON (`json`), Markdown (`markdown`), GitHub Actions annotations (`github`), and GitHub Code Scanning SARIF 2.1.0 (`sarif`).
- **Contract diffing:** `toolschema-doctor diff <baseline> <candidate>` blocks breaking contract changes (`TSD101`–`TSD109`) before agent tool updates ship.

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
| `TSD101`–`TSD105` | breaking | Contract regression (`diff`): tool removed, property removed, optional -> required, type narrowed, enum/constraint tightened |
| `TSD106`–`TSD110` | warning/info | Contract drift (`diff`): new provider error introduced, >=25% / +50 token growth, new tool or optional property added, or unsupported combinator (`oneOf`/`allOf`/`not`) / unresolved `$ref` (`TSD110`) |

## Provider Compatibility Matrix

| Rule / Feature | OpenAI Strict (`strict: true`) | Google Gemini (`FunctionDeclaration`) | Anthropic Claude (`input_schema`) | MCP (`tools/list`) |
|---|---|---|---|---|
| Root `"type": "object"` | Required on objects | Required on objects | Required (`TSD006`) | Recommended |
| `"additionalProperties": false` | Required on every object (`TSD004`) | Rejected (`TSD006`) | Allowed | Allowed |
| Optional properties omitted from `"required"` | Rejected (`TSD005`; must be nullable + listed) | Allowed | Allowed | Allowed |
| `$schema`, `$defs`, `$ref`, `default` | `$defs`/`$ref` inlined cleanly; constraints stripped | Rejected (`TSD006`; must inline/strip) | `$ref` allowed (stripped on export) | Allowed |
| Nullable fields | `"type": ["string", "null"]` or `anyOf` + `null` | Single `"type"` + `"nullable": true` (`TSD006`) | Standard JSON Schema | Standard JSON Schema |
| Empty `"properties": {}` object | Valid with `additionalProperties: false` | Rejected (`TSD007`) | Valid | Warn if root `{}` (`TSD012`) |

## Before / After Normalization Example

Input schema containing `$schema`, an optional field `labels` with `type: ["array", "null"]` and `default: []`, and missing `additionalProperties: false`:

```json
{
  "name": "create_issue",
  "description": "Create an issue in a repository.",
  "inputSchema": {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
      "repo": { "type": "string", "description": "owner/name" },
      "labels": {
        "type": ["array", "null"],
        "items": { "type": "string" },
        "default": [],
        "description": "Optional label names"
      }
    },
    "required": ["repo"]
  }
}
```

Output from `toolschema-doctor normalize tools.json --target openai-strict`:

```json
{
  "type": "function",
  "function": {
    "name": "create_issue",
    "description": "Create an issue in a repository.",
    "strict": true,
    "parameters": {
      "type": "object",
      "properties": {
        "repo": { "type": "string", "description": "owner/name" },
        "labels": {
          "type": ["array", "null"],
          "items": { "type": "string" },
          "description": "Optional label names"
        }
      },
      "required": ["repo", "labels"],
      "additionalProperties": false
    }
  }
}
```

Output from `toolschema-doctor normalize tools.json --target gemini`:

```json
{
  "name": "create_issue",
  "description": "Create an issue in a repository.",
  "parameters": {
    "type": "object",
    "properties": {
      "repo": { "type": "string", "description": "owner/name" },
      "labels": {
        "type": "array",
        "items": { "type": "string" },
        "description": "Optional label names",
        "nullable": true
      }
    },
    "required": ["repo"]
  }
}
```

## Architecture

```mermaid
flowchart LR
    CLI["cli.py (check / normalize / diff / migrate / budget)"] --> LOAD["loader.py (OpenAI, Gemini, Claude, MCP, Python AST)"]
    LOAD --> SPEC["models.py (ToolSpec, Diagnostic, ToolBudget)"]
    SPEC --> CHECK["checker.py (TSD001-TSD012 provider compatibility & refs)"]
    SPEC --> BUDGET["budget.py (token & depth/property footprint)"]
    CLI -->|"normalize --target"| NORM["normalizer.py ($ref inliner + provider transforms)"]
    CLI -->|"diff --direction input|output"| DIFF["diff.py (TSD101-TSD110 + exit code 3)"]
    CLI -->|"migrate --from --to"| MIG["migrate.py (migration replay & HTML report)"]
    CHECK --> REPORT["AuditReport (text / json / github / sarif / markdown)"]
    BUDGET --> REPORT
```

See detailed engineering docs: [Architecture](docs/architecture.md) · [ADRs](docs/design-decisions.md) · [Failure Modes](docs/failure-modes.md) · [Benchmark Methodology](docs/benchmark-methodology.md) · [Limitations](docs/limitations.md) · [Release Policy](docs/release-policy.md) · [Sample Migration HTML](docs/migration_report.html)

## Design Decisions & Limitations

- **Static Python inspection** uses `ast.parse()` to find functions decorated with `@tool`, `@function_tool` or `@tool_plain` without executing the file. The scanner matches the last name in a decorator, so `@agent.tool_plain` and `@function_tool(...)` also work. Export dynamically constructed Pydantic models to JSON before scanning.
- **Zero runtime dependencies:** Uses Python 3.10+ stdlib (`argparse`, `ast`, `json`) so CI and `pre-commit` run cleanly offline; token counts use a deterministic character heuristic (`~3.8` chars/token) rather than bundling provider-specific tokenizers.
- **Targeted `normalize` rules:** Resolves internal `#/$defs` / `#/definitions` references before transforming schemas into `openai-strict`, `gemini`, `claude`, or `mcp` envelopes.

## Performance & Accuracy Benchmarks

Measured locally on Python 3.12.10 (Windows 11 AMD64, `pytest 9.2.0`, `jsonschema 4.26.0`, `3` warmup + `20` timed trials, nearest-rank `p95`) with raw JSON reports saved under [`benchmarks/results/`](benchmarks/results/):

### Latency & Memory

| Workload | Median | p95 (nearest-rank) | Peak Memory |
|---|---|---|---|
| Test suite (`pytest -q`) | **108 passed** | — | — |
| 100 synthetic schemas audit (`audit_tools`) | **3.63 ms** | **4.90 ms** | **137.9 KiB** |
| 100 synthetic schemas normalize (`openai-strict`) | **2.54 ms** | **3.04 ms** | **134.4 KiB** |
| 100 synthetic schemas regression diff (`diff_tools`) | **16.87 ms** | **20.83 ms** | **58.3 KiB** |
| 56 multi-provider & adversarial corpus pairs (`diff_tools`) | **15.61 ms** | **16.69 ms** | **284.4 KiB** |

### Contract Regression Corpus (`benchmarks/corpus/`, 56 Cases) & Draft 2020-12 Oracle

Evaluated using a **3×3 confusion matrix** (`compatible`, `breaking`, `inconclusive`) in [`benchmarks/results/accuracy_report.json`](benchmarks/results/accuracy_report.json) across **56 labeled pairs** (40 multi-provider OpenAI/Claude/Gemini/MCP pairs + 16 adversarial false-positive, false-negative, bool-vs-int, recursive-`$ref`, and depth-limit `TSD110` traps):

- **Breaking precision / recall:** `100.00%` / `100.00%` (`35 / 35` breaking, `13 / 13` compatible, `0` false positives, `0` false-compatible missed regressions)
- **Unsupported / depth-limit inconclusive (`TSD110`):** `8 / 8` (`14.29%` inconclusive rate, `85.71%` analysis coverage, `100.00%` JSON-path location accuracy)
- **Randomized Draft 2020-12 differential benchmark (`benchmarks/results/differential_report.json`, 500 nested pairs/direction vs `jsonschema 4.26.0`):** `203` input-compatible (`0` false-compatible witnesses), `297` input-breaking (`149` witnessed), `161` output-compatible (`0` false-compatible witnesses), `339` output-breaking (`183` witnessed)

Reproduce locally:

```bash
python benchmarks/run_accuracy.py --write
python benchmarks/run_differential.py --pairs 500 --write
python benchmarks/run_performance.py --write
python benchmarks/benchmark_suite.py
```

## Installation

```bash
pip install toolschema-doctor
```

Or install directly from GitHub:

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

Use `-` to read JSON from standard input. For `diff`, either the baseline or the candidate can come from stdin. Supply the other as a file or directory.

```bash
toolschema-doctor check - < tools.json
toolschema-doctor diff - candidate.json < baseline.json
toolschema-doctor diff baseline.json - < candidate.json
```

Generate a Markdown summary or a SARIF report for specific providers:

```bash
toolschema-doctor check tools/ --format markdown > summary.md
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

### 4. Block breaking schema regressions in CI (`diff`)

Compare a released baseline against a PR candidate explicitly in `input` (caller-to-tool, default) or `output` (tool-to-consumer) direction, and fail CI with exit code `3` when unsupported compositions (`oneOf`/`allOf`/`not`/unresolved `$ref`) prevent conclusive analysis:

```bash
toolschema-doctor diff v1_tools.json v2_tools.json --direction input --on-inconclusive fail
toolschema-doctor diff v1_tools.json v2_tools.json --direction output --format github --strict
toolschema-doctor diff v1_tools.json v2_tools.json --format sarif > changes.sarif
toolschema-doctor diff v1_tools.json v2_tools.json --format markdown > changes.md
toolschema-doctor diff v1_tools.json v2_tools.json --direction input --explain --generate-witness --format json
```

Markdown output includes direction, tool/token counts and changes in tables for
a PR or CI summary. It uses the same exit codes as the other formats.

Pass `--explain --generate-witness` (with optional `--seed`, `--witness-budget`,
`--witness-timeout`, and `--explain-total-seconds`) to attach concrete counterexample
verification to each finding. `--explain-total-seconds` sets one opt-in cooperative
monotonic deadline across all findings in the comparison (`0` disables example search
without dropping any structural finding or softening exit codes; negative, `NaN`, and
infinite values exit `2`). When omitted, legacy output and defaults are unchanged.
Because Python cannot forcibly interrupt a blocking regex or validator call already in
progress, the deadline is cooperative.

See [`examples/explain-budget/`](examples/explain-budget/README.md) for runnable
fixtures and [`docs/design-note-explain-budget.md`](docs/design-note-explain-budget.md)
for alternatives, limitations, and rollback notes.

#### What if a payment tool adds `refunded`?

An old caller sends `{"amount": 12, "status": "paid"}`. The new version still accepts it.
But what happens when that caller gets back `{"amount": 12.50, "status": "refunded"}`?
It expects whole dollars and only knows about `pending` and `paid`.

Run both checks from the repo root. Keep the files in the same order.
The CLI compares the same `inputSchema` in both runs. The direction tells it
whether the tool accepts those values or returns them.

```sh
toolschema-doctor diff examples/payment-before.json examples/payment-after.json --direction input
toolschema-doctor diff examples/payment-before.json examples/payment-after.json --direction output
```

| Change | Input (exit 0) | Output (exit 1) |
| --- | --- | --- |
| `amount` changes from `integer` to `number` | Every integer still works | `TSD104` flags the new possibility of fractional dollars |
| `status` adds `refunded` | Both original values still work | `TSD105` flags a value the caller may not handle |

### 5. Analyze cross-provider migration readiness & replay traces (`migrate`)

Compare schemas across providers, compute normalized token deltas, and replay historical production tool calls against the target provider rules:

```bash
toolschema-doctor migrate \
  --from openai \
  --to anthropic \
  --tools tools.json \
  --traces historical_calls.json \
  --html migration_report.html \
  -o migrated_claude.json
```

Try it with the files in [`examples/`](examples), from a copy of this repository:

```bash
toolschema-doctor migrate \
  --from openai \
  --to gemini \
  --tools examples/migration-openai-tools.json \
  --traces examples/migration-traces.json
```

Add `--format markdown` to include the readiness table and replay findings in a pull request.
The default text output looks like this:

```text
Tool                         Schema Status  Historical Compat  Tokens
--------------------------------------------------------------------------
track_order                  Compatible     2/2                106 -> 87 (-19)
list_warehouses              Breaking       n/a                58 -> 39 (-19)
refund_order                 Breaking       1/2                103 -> 83 (-20)
```

`list_warehouses` breaks because Gemini rejects an object schema without properties. `refund_order` breaks because one past call sent `amount_cents` as text. The command exits with `1` because at least one tool is breaking.

## Python Library API

```python
from pathlib import Path
from toolschema_doctor import audit_tools, diff_tools, load_tools_from_paths, normalize_tool

tools, load_errors = load_tools_from_paths([Path("tools.json")])
report = audit_tools(tools, targets=("openai-strict", "gemini"), initial_diagnostics=load_errors)
print(report.error_count, report.total_tokens)

gemini_tools = [normalize_tool(t, target="gemini") for t in tools]
diff_report = diff_tools(tools, updated_tools)
```

`audit_tools()` orders diagnostics by severity (error, warning, info), then by tool name,
JSON path, code and message. Target, source and fixability break remaining ties.
`diff_tools()` orders changes by severity (breaking, warning, info), then by the same
tool name, path, code and message fields. Paths retain the original array indices.

## Pre-commit & GitHub Action

`.pre-commit-config.yaml`:

```yaml
- repo: https://github.com/anjalisrgi/toolschema-doctor
  rev: v0.4.0
  hooks:
    - id: toolschema-doctor
      args: [--targets, "openai-strict,gemini,claude,mcp"]
```

GitHub Actions workflow step:

```yaml
- uses: anjalisrgi/toolschema-doctor@v0.4.0
  with:
    paths: tools/
    targets: openai-strict,gemini
```

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for the 5-minute setup (Windows/macOS/Linux), module overview, and starter walkthrough, or browse open [`good first issue`](https://github.com/anjalisrgi/toolschema-doctor/labels/good%20first%20issue) tasks.

