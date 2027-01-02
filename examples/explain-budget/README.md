# Total Explanation Budget Example

These fixtures show how `--explain-total-seconds` bounds witness search across a
schema diff without ever turning a breaking change into a pass.

## Complete witness run

```bash
toolschema-doctor diff examples/explain-budget/baseline.json examples/explain-budget/candidate.json \
  --direction input --generate-witness --explain-total-seconds 5 --targets mcp --format text
```

Expected verdict: exit code `1` (`TSD103` breaking: newly required `currency`),
`examined=1/1 | incomplete=0` (with one confirmed input witness missing `currency`).

## Partial / zero-budget run (structural findings preserved)

```bash
toolschema-doctor diff examples/explain-budget/baseline.json examples/explain-budget/candidate.json \
  --direction input --generate-witness --explain-total-seconds 0 --targets mcp --format json
```

Expected verdict: exit code `1` (`summary.breaking == 1`), `explain_summary.examined_count == 0`,
`explain_summary.skipped_deadline_count == 1` (`TSD103` kept as `classification: "breaking"`,
`verification: "unproven"`, `search_status: "skipped_deadline"`).

## Output direction check

```bash
toolschema-doctor diff examples/explain-budget/baseline.json examples/explain-budget/candidate.json \
  --direction output --generate-witness --explain-total-seconds 5 --targets mcp
```

Expected verdict: exit code `1` (`TSD105` breaking: output enum added `"pending"`).
