# src

Process code, one folder per process: `src/<slug>/`. Code only, no data, no credentials. Name each script by its job:

| Prefix | For | Flow node type for its `code` link |
| --- | --- | --- |
| `process_` | pipelines that replicate or transform data | process |
| `check_` | permanent reconciliation and integrity checks, incl. accounting and stale-mapping checks (copy `tools/checks/check_template.py`) | check |
| `report_` | scripts that build outputs, reports or deliveries into the period's `output/` folder (archiving the previous copy) | output (and delivery) |
| `verify_` | parallel-run verification (these live in `tests/verification/<slug>/`) | verification |

The runtime path (`process_`, `report_`, `check_`) is self-contained: live inputs (`input/` files supplied each period, read-only SQL) in, the Excel mapping config (`<data_root>/<process>/_config/mappings.xlsx`) and the rules in this code applied, outputs to `output/`. It never reads a period's `reference/` folder, which will not exist once the process is automated; only `verify_` scripts do. `python tools/audit_reference_use.py` checks this.
