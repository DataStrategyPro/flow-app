# sql

Read-only SQL that replicates each Excel input: `sql/<slug>/process_<input_slug>.sql`, with a header comment (Flow node id, tab, grain, key, filters). The `process_` prefix marks scripts that replicate or transform data; use `check_<name>.sql` for SQL behind a check and `report_<output>.sql` for SQL behind an output. Mapping tables the workbook hardcoded go in `sql/<slug>/mappings/` and are registered in Flow as reusable mappings.
