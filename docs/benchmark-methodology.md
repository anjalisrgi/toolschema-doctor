# Benchmark Methodology

All benchmarks live in `benchmarks/` and run completely offline without network calls or LLM APIs:

1. **Performance & Memory (`benchmarks/run_performance.py`):**
   - Environment: Python 3.12+ stdlib `time.perf_counter()` and `tracemalloc` peak memory tracking.
   - Protocol: `3` warmup iterations followed by `20` timed trials.
   - Percentile definition: nearest-rank percentile (`math.ceil(p / 100 * n) - 1`, so index `18` out of `20` for `p95`, avoiding off-by-one maximum bias).
   - Workloads: 100 synthetic schemas (`audit_tools`, `normalize_tool`, `diff_tools`) and all labeled pairs in `benchmarks/corpus/`.
   - `schema_diff` measures input-direction `diff_schemas` independently on two object-property chains (leaf depths 32 and 64; root depth 0) and a local `$defs/Node` with a `next` property pointing back to itself. Each pair changes one string leaf to an integer. Fixtures are built before timing; the reported peak is from one separate traced call, not the latency trials. Use `python benchmarks/run_performance.py --write` to include these rows in `benchmarks/results/performance_report.json`.
2. **Contract Regression Corpus (`benchmarks/run_accuracy.py` & `benchmarks/corpus/`):**
   - Consists of **56 author-labeled schema pairs** (`40` multi-provider cases across OpenAI, Claude, Gemini, and MCP + `16` adversarial false-positive traps, false-negative traps, bool-vs-int distinction cases, recursive `$ref` constraint tightening, and depth-limit `>64` / `oneOf` / `allOf` / `not` / unresolved `$ref` cases).
   - Metrics reported via a full **3×3 confusion matrix** (`compatible` / `breaking` / `inconclusive`): `breaking_precision`, `breaking_recall`, `false_compatible_rate` (missed breaking regressions), `inconclusive_rate`, `analysis_coverage`, `conservative_inconclusive` (compatible cases flagged inconclusive rather than breaking), failure JSON-path location accuracy, and explicit `TSD110` detection rate.
   - Scope disclaimer: All 56 corpus pairs are author-curated regression/adversarial cases (`benchmarks/corpus/expected_results.json`); external production validation across third-party registries remains ongoing work.
3. **Property, Witness Synthesizer & External Reference Oracle (`benchmarks/run_differential.py`, `tests/test_differential_and_properties.py`, `tests/test_external_reference_oracle.py`, `tests/test_witness_and_regression.py`):**
   - Verifies reflexivity (`diff(S, S) == []`), property/required permutation invariance, corpus schema validity, and bidirectional witness soundness across **500 randomized nested contract pairs per direction** (`1,000` directed checks in `benchmarks/results/differential_report.json`) plus `300` randomized unit-test pairs against `jsonschema.Draft202012Validator` (`4.26.0`) as an independent standards-based reference oracle.
   - Latest run (`seed=20261230`, `budget=256`, `timeout=0.25s`):
     - `input`: `296/297` (**99.7%**) breaking predictions confirmed by an independent `Draft202012Validator` witness (`149` pool + `147` synthesizer; `1` unproven open-object `TSD102` case at `pair_index=117`), `0` false-compatible witnesses.
     - `output`: `339/339` (**100.0%**) breaking predictions confirmed (`183` pool + `156` synthesizer; `0` unproven), `0` false-compatible witnesses.
   - Reproduce: `python benchmarks/run_differential.py --pairs 500 --seed 20261230 --budget 256 --timeout 0.25 --write`.
