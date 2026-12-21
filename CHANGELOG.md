# Changelog

All notable changes to `toolschema-doctor` are documented in this file.

## [Unreleased]

### Added
- Provider compatibility matrix, invalid -> normalized JSON examples, and expanded edge-case coverage (`TSD008` circular `$ref`, `TSD009` depth/property/enum limits, `TSD010` mixed/empty enums, Claude/MCP/SARIF/GitHub outputs).
- Added `SECURITY.md`, issue template, and PR template.

## [0.1.0] - 2026-12-21

### Added
- Initial zero-dependency CLI & Python library (`check`, `normalize`, `budget`).
- Cross-provider JSON Schema diagnostics (`TSD001`–`TSD012`) across OpenAI Strict Mode, Google Gemini, Anthropic Claude, and MCP `tools/list`.
- Static Python `@tool` AST schema extractor without executing target code.
- SARIF v2.1.0 report export, GitHub Actions composite action (`action.yml`), and `.pre-commit-hooks.yaml`.
