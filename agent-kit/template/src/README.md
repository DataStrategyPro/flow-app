# src

Process code, one folder per process: `src/<slug>/`. Code only, no data, no credentials. Name each script by its job:

| Prefix | For | Flow node type for its `code` link |
| --- | --- | --- |
| `process_` | pipelines that replicate or transform data | process |
| `check_` | permanent reconciliation and integrity checks, incl. accounting and stale-mapping checks (copy `tools/checks/check_template.py`) | check |
| `report_` | scripts that build outputs, reports or deliveries into the period's `output/` folder (archiving the previous copy) | output (and delivery) |
| `verify_` | parallel-run verification (these live in `tests/verification/<slug>/`) | verification |
