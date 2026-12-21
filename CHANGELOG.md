# Changelog

All notable changes to `toolschema-doctor` are documented in this file.

## [Unreleased]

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
