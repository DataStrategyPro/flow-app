# input (read-only for agents)

Excel or CSV input files supplied each month (by the team that owns them) that cannot be pulled through a database or other data connector. These, SQL and the `_config` mappings are the only inputs of the automation; it never reads `reference/`. As sources move to a database connection, files stop appearing here; Flow tracks which are left.
