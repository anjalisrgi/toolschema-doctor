# Design Note: Opt-in Total Explanation Budget (`--explain-total-seconds`)

## Problem

Previously `explain_schema_diff()` passed a fresh `timeout_seconds=0.5` budget to
every finding independently. On a 100-finding diff where witness synthesis cannot
finish quickly, nominal timeout budgets can accumulate linearly (~50s). A local
baseline measurement on 10 hard regex-pattern changes with `timeout_seconds=0.1`
took `1093.1 ms` (> 1.0s nominal budget) with zero witnesses found.

## Decision

Add an opt-in `--explain-total-seconds` flag on `toolschema-doctor diff` and a
separate `explain_schema_diff_batch()` API backed by a single cooperative
monotonic deadline (`clock` injectable for deterministic CI tests).

- Omitting `--explain-total-seconds` preserves legacy behavior, list-returning
  `explain_schema_diff()`, and JSON/text/Markdown/GitHub outputs verbatim.
- Supplying `0` skips example search immediately while preserving every
  structural finding and exit code.
- Each finding receives `min(remaining_total, per_change_cap)` and exactly one
  `search_status`: `confirmed`, `completed_no_witness`, `timed_out`,
  `skipped_deadline`, `budget_exhausted`, or `not_applicable`.
- Negative, `NaN`, and infinite durations are rejected with exit code `2`.

## Alternatives Considered

1. **Multiprocessing / worker threads:** Rejected because schema validation is
   CPU-light for typical payloads and worker pools add startup overhead, IPC
   complexity, and platform-specific Windows spawn quirks without evidence of need.
2. **Changing the default timeout unconditionally:** Rejected to avoid altering
   existing CI reports or silently reducing witness coverage for current callers.
3. **Signal-based preemption (`SIGALRM`):** Rejected because it is Unix-only and
   not thread-safe.

## Benchmark Summary (Interleaved A/B, Windows 11, Python 3.12.10)

- **Fast enum diffs (`5` warmups + `30` interleaved trials, `seed=0`):** Median latency delta ranged from `-2.3%` to `+2.1%` across 1, 10, and 100 changes in both directions, with identical peak memory (`3.0`, `5.4`, `28.5 KiB`). On `output` `n=100`, median was `157.19 ms` unbounded vs `157.87 ms` bounded (`+0.4%`; `p95` `167.71` vs `168.46 ms`).
- **Follow-up `n=100` P95 investigation (`50` interleaved pairs, `perf_counter_ns` + `process_time_ns` + GC counters, Windows 11 / Python 3.12.10):**
  - `gc_events_total` was `0` across all runs (GC ruled out).
  - Median process CPU was identical (`171.88 ms`) on both paths in every run (`median_paired_cpu_delta_ms = 0.0`).
  - `input` `n=100` wall P95 was `204.36 ms` unbounded vs `227.62 ms` bounded (GC on) and `207.79 ms` vs `217.14 ms` (GC off); `output` `n=100` wall P95 was `231.74 ms` unbounded vs `222.39 ms` bounded (`0.9596x`). Non-CPU wait spikes (`wall - cpu` of `42.58`–`106.54 ms`) appeared on **both** paths (e.g., unbounded `output` trial `288.26 ms` wall / `187.50 ms` CPU; bounded `input` trial `278.53 ms` wall / `218.75 ms` CPU), while `input` CPU P95 differed by exactly `15.625 ms` (one Windows timer quantum: `203.12` vs `218.75 ms`; `output` CPU P95 tied at `218.75 ms`).
  - Order-swapped `tracemalloc` check showed `28.50 KiB` peak unbounded vs `28.52 KiB` bounded (`+0.02 KiB` peak; `+0.92 KiB` retained for `ExplainBatchResult`).
- **Hard 10-change regex diff (`timeout_seconds=0.1`, `5` interleaved trials):** Unbounded median `1093.6 ms` (`p95` `1094.0 ms`, `10` unproven) vs bounded `total_seconds=0.25` median `250.1 ms` (`p95` `250.4 ms`, `timed_out=3`, `skipped_deadline=7`, `checked_fraction=0.30`).
- **Boundary:** Do not generalize this as a universal speedup; speed gains occur only on slow/unproven searches by trading witness coverage for a bounded deadline.

## Limitations

- The deadline is **cooperative**: Python cannot forcibly interrupt a single
  blocking regex match or validator call already in progress.
- Bounded witness search proves the presence of a counterexample when
  `verification == "confirmed"`, never the absence of one when unproven.

## Rollback

Remove `--explain-total-seconds` from callers (or omit the argument to
`diff_tools()`). Legacy output keys, exit codes, and `explain_schema_diff()` are
unchanged when the option is omitted.
