# Changelog

All notable changes to `toolschema-doctor` are documented in this file.

## [Unreleased]

### Added
- **Opt-in total explanation budget (`--explain-total-seconds`)**: bounds witness search across all findings in a single `diff` comparison using one cooperative monotonic deadline (`explain_schema_diff_batch()`, `ExplainBatchResult`), preserving all structural findings and legacy output when omitted.
- Distinguish `confirmed`, `completed_no_witness`, `timed_out`, `skipped_deadline`, `budget_exhausted`, and `not_applicable` via opt-in `explain_summary` / `search_status` fields across text, JSON, Markdown, GitHub annotations, and SARIF output.
- Added runnable fixtures (`examples/explain-budget/`), design note (`docs/design-note-explain-budget.md`), and benchmark script (`benchmarks/run_explain_budget.py`).
- **CI**: add explicit `permissions: contents: read` to `.github/workflows/ci.yml` and include `benchmarks` in `ruff check src tests benchmarks`.
- **Packaging**: migrate `pyproject.toml` to PEP 639 (`setuptools>=77.0.0`, `license = "MIT"`, `license-files = ["LICENSE"]`, remove deprecated license classifier).

## [0.6.0] - 2027-01-02

### Added
- **Contradictory bound detection (`TSD013`)**: flags unsatisfiable numeric, string-length, and item-count bounds on the same schema object while excluding booleans and non-numeric values (#48, @gogobi-projects).
- **Standard input (`-`) support**: read tool contracts from stdin in `loader.py` / `check` / `diff`, rejecting double-stdin (`diff - -`) with exit code `2` before reading stdin, plus edge-case tests and README documentation (#30, @SARTH-SINGH; #42, @NamanGarg2075).
- **Nearest `#/$defs` / `#/definitions` suggestions**: unresolved local `$ref` diagnostics in `checker.py` and `TSD110` in `diff.py` suggest close matches using `difflib` (#33, @arry043).
- **Deterministic report ordering**: `audit_tools()`, `diff_tools()`, and `TSD005` missing-required lists now emit deterministic sorted output (#34, @liufei53434-ai).
- **Runnable examples & CI workflows**:
  - OpenAI-to-Gemini migration example (`examples/migration-openai-tools.json`, `examples/migration-traces.json`) with README walkthrough (#32, @SumitPandey-cloud).
  - Offline Pydantic v2 migration fixtures (`examples/pydantic-migration/`) and contract-diff walkthrough (#46, @gogobi-projects).
  - GitHub Actions PR-comment workflow example (`examples/pr-comment-diff.yml`) (#29, @SARTH-SINGH).
- **Benchmarks & CI verification**:
  - Installed-wheel smoke test matrix (`wheel-smoke` job + `tests/smoke_installed_wheel.py`) across Ubuntu/Windows and Python 3.10–3.13 (#31, @Zephyrex21).
  - Deep-nesting (depths 32 and 64) and recursive `$defs` diff benchmarks in `benchmarks/run_performance.py` (#43, @MeteHanYilmaz0).
  - `--save-unproven` export flag and deterministic seed replay tests in `benchmarks/run_differential.py` (#47, @gogobi-projects).
- **Expanded regression coverage**:
  - Unicode and whitespace CLI file path tests (#28, @SARTH-SINGH).
  - Exclusive numeric bound (`exclusiveMinimum` / `exclusiveMaximum`) bidirectional witness tests (#44, @gavloz-dev).
  - Numeric equivalence (`1` vs `1.0`, `0` vs `-0.0`, `100` vs `1e2`) and `bool` vs `int` witness separation tests (#45, @Imraanabdalla).
- **Documentation**: updated `CONTRIBUTING.md` for the `v0.5.0` corpus, witness engine, and benchmarks.

### Fixed
- **Nullable `anyOf` contract normalization**: two-branch nullable `anyOf` unions with type-specific assertions now compare equivalently to `type: [T, "null"]` without spurious warnings, while leaving `enum`/`const`/`$ref` and multi-branch compositions untouched (#35, @9jaDevo).
- **Migration token estimation**: `migrate` previously passed a dict instead of serialized JSON text to `estimate_tokens()`, causing every tool to show `1 -> 1 (+0)` (#32, @SumitPandey-cloud).

## [0.5.0] - 2026-12-31

### Added
- **Counterexample witness engine (`witness.py`)**: zero-dependency Draft 2020-12 subset validator and deterministic witness synthesizer supporting `--explain`, `--generate-witness`, `--seed`, `--witness-budget`, and `--witness-timeout` on `toolschema-doctor diff`. Reports `verification: confirmed|unproven`, explicit `inconclusive` outcomes on exhausted budgets or conflicting nested constraints, and preserves all structural findings even when witness search fails.
- **Expanded differential witness benchmark (`benchmarks/run_differential.py`)**: reports concrete witness discovery rate (`pool` vs `synthesizer`), explicit unproven breaking counts, separate false-positive / false-negative analysis, minimal failing examples, reproducible command, and limitations.
- **Regression suite (`tests/test_witness_and_regression.py`)**: covers enum witnesses (input removal and output addition), reordered and recursive schemas, strict `bool` vs `int` and `1` vs `1.0` equality, conflicting nested bounds, exhausted budgets/timeouts, unsupported combinators, and deterministic seed reproducibility.
- **Community contributions**:
  - Markdown output (`diff --format markdown`) for PR and CI summaries (#18, @9jaDevo).
  - Top-level `--version` flag (#19, @SuNeK9).
  - Configurable keyword-only `max_depth` on `diff_schemas` and `diff_tools` (#20, @MeteHanYilmaz0).

### Fixed
- Depth-limit `TSD110` handling, structured `anyOf` sibling validation, and strict bool/int JSON equality (carried forward from `main` since `v0.4.0`).

## [0.4.0] - 2026-12-29

### Added
- **Extended schema constraint compatibility (`diff.py`)**: direction-aware rules for `pattern`, `multipleOf` (exact `Decimal` divisibility), `const` (bool vs int distinct + inferred type), `uniqueItems`, `dependentRequired`, and schema-valued `additionalProperties` recursion.
- **Explicit inconclusive CI policy (`--on-inconclusive {warn,pass,fail}`)**: returns dedicated exit code `3` when `--on-inconclusive fail` encounters `TSD110` warnings (`oneOf`/`allOf`/`not` or unresolved `$ref`) instead of silently passing default CI gates.
- **Agent Migration Doctor (`toolschema-doctor migrate`)**: cross-provider migration analyzer (`--from openai|anthropic|gemini|mcp --to ...`) checking target compatibility, token budget deltas, normalized bundle export (`-o`), historical tool-call trace replay (`--traces`), and standalone HTML dashboard output (`--html`).
- **Expanded regression corpus (`40` labeled cases)** plus deterministic property/permutation invariance and differential witness soundness tests (`tests/test_differential_and_properties.py`).
- **Engineering documentation (`docs/`)**: added architecture, ADRs, failure modes, benchmark methodology, limitations, and release policy guides.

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
