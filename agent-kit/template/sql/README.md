# sql

Read-only SQL that replicates each Excel input: `sql/<slug>/process_<input_slug>.sql`, with a header comment (Flow node id, tab, grain, key, filters). The `process_` prefix marks scripts that replicate or transform data; use `check_<name>.sql` for SQL behind a check and `report_<output>.sql` for SQL behind an output. Mapping tables the workbook hardcoded go in the Excel config `<data_root>/<process>/_config/mappings.xlsx` (`tools/extract_mappings.py`) and are registered in Flow as reusable mappings; never as SQL literals. No SQL reads or copies figures from the reference workbook.
