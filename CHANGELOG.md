# Changelog

All notable changes to `toolschema-doctor` are documented in this file.

## [Unreleased]

## [0.3.0] - 2026-12-22

### Added
- **Contract direction support (`--direction input|output`)**: `diff_schemas`, `diff_tools`, `SchemaDiffReport`, and CLI `toolschema-doctor diff` now distinguish contravariant input contracts from covariant output contracts (e.g., `integer` -> `number` is compatible for inputs and breaking for outputs).
- **Structured `anyOf` branch diffing & explicit uncertainty counts**: detects removed/added structured `anyOf` branches (`TSD104`) and tracks `inconclusive_count` (`TSD110`) in `SchemaDiffReport`.
- **Versioned accuracy & performance benchmark corpus (`benchmarks/corpus/`)**: 22 labeled real-world schema pairs across OpenAI, Claude, Gemini, and MCP with `benchmarks/run_accuracy.py` and `benchmarks/run_performance.py`.
- Expanded regression suite (`38` tests) covering input/output directions, enum additions, nested array item narrowing, mutually recursive `$defs`, unresolved `$ref`, `anyOf` branch removal, `oneOf`/`allOf`/`not` uncertainty, and nearest-rank `p95`.

### Fixed
- Fixed nearest-rank `p95` percentile index calculation in `benchmarks/benchmark_suite.py` (`math.ceil(0.95 * n) - 1`).
- Updated GitHub Actions workflows and `action.yml` to `actions/checkout@v7` and `actions/setup-python@v7`.

## [0.2.0] - 2026-12-21

### Added
- **Schema contract regression detection (`diff`)**: added `toolschema_doctor.diff` (`diff_tools`, `diff_schemas`, `SchemaDiffReport`, `SchemaChange`) and CLI `toolschema-doctor diff <baseline> <candidate>` detecting removed tools (`TSD101`), removed properties (`TSD102`), optional-to-required tightening (`TSD103`), type narrowing (`TSD104`), enum/constraint tightening (`TSD105`), newly introduced provider errors (`TSD106`), and token growth (`TSD107`).
- Provider compatibility matrix, invalid -> normalized JSON examples, `Why vs Existing Tools` comparison, and expanded edge-case tests (`test_diff.py`, `test_provider_matrix_and_edge_cases.py`).
- Added `SECURITY.md`, issue template, and PR template.

### Fixed
- Stripped `$schema`, `$id`, and `$comment` during `openai-strict` normalization (`normalizer.py`).

## [0.1.0] - 2026-12-21

### Added
- Initial zero-dependency CLI & Python library (`check`, `normalize`, `budget`).
- Cross-provider JSON Schema diagnostics (`TSD001`–`TSD012`) across OpenAI Strict Mode, Google Gemini, Anthropic Claude, and MCP `tools/list`.
- Static Python `@tool` AST schema extractor without executing target code.
- SARIF v2.1.0 report export, GitHub Actions composite action (`action.yml`), and `.pre-commit-hooks.yaml`.
