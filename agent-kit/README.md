# Flow agent kit

A reusable GitHub Copilot custom-agent kit for Data Strategy Limited. It sets up a **client automation repo** so that a Copilot agent (`excel-decomposer`) can decompose and clone a client's Excel workbook, replicate its inputs from read-only SQL, prove the clone matches, and record every step in the correct **Flow KB** process (Flow's word for one automated process; older docs and tool names say "project", and the old names still work).

Nothing here is client-specific.

```
agent-kit/
  README.md                this file
  SETUP.md                 quick-start for a client site
  setup-client.sh          copy the kit into a client repo, write flow.project.json, verify Flow (bash)
  setup-client.ps1         same for Windows PowerShell 5.1+ / 7
  docs/DEPLOYING-FLOW.md   running Flow locally, and pointing agents at the right one
  template/                everything below is copied into the CLIENT repo
    .github/agents/excel-decomposer.agent.md     the agent: phased loop, stop conditions, definition of done
    .github/copilot-instructions.md              always-on rules: folders, naming, data protection, Flow
    .github/instructions/{sql,python}.instructions.md   path-specific rules (applyTo)
    .github/skills/<name>/SKILL.md               agent skills (slash commands): decompose-workbook, replicate-input, run-verification, build-checks, scaffold-period, flow-status
    .mcp.json                                    Flow MCP server for Copilot (native format)
    .vscode/mcp.json                             same server in the editor-managed format (older VS Code)
    flow.project.json                            the one place that pins Flow URL, Flow process id/name, folder process, period
    gitignore.block                              managed block (appended to the client .gitignore): client data, spreadsheets, secrets
    Automated Processes/                         data root (gitignored) with README stubs and an example period
    src/ sql/ tests/verification/ docs/          code locations and the working log
    tools/profile_workbook.py                    workbook profiler (openpyxl, read-only)
    tests/verification/verify_template.py        compare two sides, write results + Flow payload (verify_ scripts)
    tools/checks/                                check_ library: check_common.py, check_accounting.py (14 accounting checks), check_mapping_coverage.py (stale-mapping check), check_template.py (runner to copy to src/<slug>/check_<slug>.py)
    docs/github-coding-agent-mcp.json            optional: paste into GitHub repo settings for the cloud agent
```

## How the pieces fit
1. `flow.project.json` pins the Flow instance, the Flow process id and name (`flow.process_id` / `flow.process_name`; older files with `project_id` / `project_name` still work), the folder process and the period. `setup-client` writes it from values it has verified against Flow.
2. `.mcp.json` / `.vscode/mcp.json` connect VS Code to Flow's MCP endpoint (`flowKb`). The bearer token comes from env var `FLOWKB_MCP_TOKEN`; it is never in a file.
3. The agent starts by reading `flow.project.json`, checking it against `.mcp.json`, then calling `get_process` and refusing to write if the id or name differ (Phase 0). There is no client to choose in Flow: it is deployed for one client.
4. The agent works through the folder structure `Automated Processes/<Process>/<YYYYMM>/reference|validation|input|output(+archive)`: `reference` is read-only, comparison results go to `validation`, outputs go to `output` with older copies in `output/archive`.
5. Scripts follow a naming convention: `process_` (pipelines that replicate or transform data), `check_` (permanent reconciliation checks, including the accounting and stale-mapping checks), `report_` (outputs and reports), `verify_` (parallel-run verification). The agent records each script as a `code` link on the node of the matching type (process, check, output / delivery, verification); Flow warns, without blocking, when a file name does not match its node type.
6. For financial data the agent builds the accounting checks by default and a stale-mapping check for every lookup (see *Check library* below), each recorded as a check node with a run per period.
7. The profiler gives it structure (no cell values); verification scripts compare the full data locally and produce a capped, masked payload that the agent records in Flow with `record_run`. Everything the agent writes arrives in Flow's review queue as `proposed`; people approve, sign off and archive.

## Flow MCP tools (real, read from `mcp_server.py` on branch `feature/source-migration`, 84 tools)
Tool names below are **real**, not placeholders. The agent is allowed 44 of them (allowlist in the agent's `tools:` and in `.mcp.json`; keep both in sync).

| Use | Allowed tools |
| --- | --- |
| Orient | `health`, `get_schema`, `get_process` / `get_process_settings` (read-only: masking and row cap; `get_project` / `get_project_settings` are the same on every Flow, and the only ones on a Flow older than 3.2), `list_events` |
| Reusable mappings | `list_mappings`, `get_mapping`, `find_mapping_candidates` (the only cross-process reads: names, labels and descriptions, no data), `create_mapping`, `update_mapping`, `attach_mapping` |
| Upstream systems | `list_systems` (names, kinds, teams, counts: no data), `create_system`, `update_system`, `connect_systems`, `link_sources_to_systems` |
| Graph | `create_node`, `get_node`, `update_node`, `create_edge`, `update_edge` |
| Files and code links | `list_links`, `add_link`, `update_link` |
| Sources | `list_sources`, `get_source`, `create_source`, `update_source`, `replace_source`, `eliminate_source`, `migration_status` |
| Input maturity (red / amber / green) | `get_input_maturity`, `set_input_maturity` (the agent records red and amber, never green), `list_input_maturity` (always with the pinned `process_id`). `maturity_summary` is withheld: it is cross-process |
| Runs | `list_runs`, `record_run`, `get_run`, `get_run_rows` |
| Delivery | `add_delivery`, `list_recipients`, `add_recipient`, `update_recipient` |

Withheld on purpose (people only, or cross-process): `list_projects` / `list_processes`, `create_project` / `create_process`, `update_project` / `update_process`, `update_project_settings` / `update_process_settings` (agents can only add masking, never remove it, but the agent has no reason to change it), `delete_*`, `duplicate_project` / `duplicate_process`, `delete_mapping`, `detach_mapping`, `system_rollup`, `get_system`, `delete_system`, `disconnect_systems`, `list_source_usage`, `confirm_source_match`, `unlink_source_match`, `update_source_group`, `get_process_overview`, `signoff_verification`, `archive_verification`, `reopen_verification`, `approve_event`, `approve_all_events`, `export_project`, `export_all`, `import_project`, `search`, `sql_query`, `delete_run`. `list_projects` is used only by the setup script (`--list-processes`, alias `--list-projects`). If the tool registry changes, update `.github/agents/excel-decomposer.agent.md`, `.mcp.json` and this table together.

Flow rejects credentials in any field, link or run message, and records agent changes as `proposed` with actor `copilot-excel-decomposer` (header `X-FlowKB-Actor`). On the server, `record_run` stores at most `FLOWKB_MAX_RUN_ROWS` rows per run (default 5000, failures first, counts stay complete, the run is flagged *truncated*) and applies the process's masking (value fields and/or row keys) before anything is stored; see `docs/DEPLOYING-FLOW.md`.

## Format notes (checked against current docs, 2 Dec 2026)
- **Custom agent** `.github/agents/*.agent.md`: YAML `name`, `description` (required), `tools` (aliases `read`, `search`, `edit`, `execute`, `todo`, `agent`, `web`; MCP tools as `server/tool` or `server/*`), `model`, `disable-model-invocation`, `user-invocable`, `argument-hint` (VS Code only), `target`. The body can be up to 30,000 characters (this one is about 12,000). `handoffs` work only in VS Code's deprecated Local harness and are ignored on GitHub.com, so the agent uses phases and skills instead. `mcp-servers:` in the frontmatter is not used by IDE agents. `model` is left unset so the picker's model is used; add `model: ["<id>", "<fallback>"]` if you want to pin one.
- **MCP config:** for the Copilot harness VS Code now documents a top-level `mcpServers` object in workspace-root `.mcp.json`, with `type: http`, `url`, `headers`, `tools`, and `${NAME}` environment references. `.vscode/mcp.json` (`servers`, `inputs`, `${env:NAME}`) belongs to the Local harness, which VS Code says will be removed in February 2027. The kit ships both (`.mcp.json` first). It uses an environment variable, not `inputs`, because the Copilot harness rejects `${input:...}` configs. Start VS Code from an environment that has `FLOWKB_MCP_TOKEN`.
- **Cloud agent on GitHub:** repository MCP JSON is pasted into Settings > Copilot > MCP servers, secrets must be Agents secrets named `COPILOT_MCP_*`, remote OAuth servers are unsupported, and tools run without approval (hence the allowlist). `docs/github-coding-agent-mcp.json` is that JSON. Not recommended for this job: the workbooks and databases are on the client machine, not in the repo.
- **Instructions:** `.github/copilot-instructions.md` (no frontmatter) and `.github/instructions/*.instructions.md` with `applyTo` globs relative to the repo root.
- **Agent skills** `.github/skills/<name>/SKILL.md` (frontmatter `name` = directory name, lowercase letters, digits and hyphens, max 64; `description` max 1024; optional `argument-hint`, `user-invocable`, `disable-model-invocation`). They work in the Copilot harness and the Local one, show up as `/name` slash commands, and take no `agent`/`model`/`tools` or `${input:}` variables: the text typed after the command is the input, and the six skills tell the user to select the `excel-decomposer` agent first (its tool allowlist is what constrains them). All six set `disable-model-invocation: true`, so they run only when invoked.
- **Prompt files** `.github/prompts/*.prompt.md` run only in the Local harness, which VS Code removes in **February 2027**; the Copilot harness does not load them. The kit's five prompt files were converted to the skills above and **removed** (keeping both would list every command twice in the Local harness). `setup-client` warns when an older client repo still has them and deletes them with `--remove-old-prompts` / `-RemoveOldPrompts`.

Docs used:
- Custom agents in VS Code: https://code.visualstudio.com/docs/copilot/customization/custom-agents
- Custom agent file reference: https://code.visualstudio.com/docs/agents/reference/custom-agent-file-reference
- GitHub custom agents configuration: https://docs.github.com/en/copilot/reference/custom-agents-configuration
- MCP configuration reference (VS Code): https://code.visualstudio.com/docs/copilot/reference/mcp-configuration
- Cloud agent MCP: https://docs.github.com/en/copilot/how-tos/use-copilot-agents/coding-agent/extend-coding-agent-with-mcp
- Custom instructions reference: https://github.com/microsoft/vscode-docs/blob/main/docs/agents/reference/custom-instructions-reference.md
- Repository instructions in the IDE: https://docs.github.com/en/copilot/how-tos/copilot-in-your-ide/customize-copilot/configure-custom-instructions/add-repository-instructions-in-your-ide
- Agent skills: https://code.visualstudio.com/docs/copilot/customization/agent-skills
- Agent skills reference: https://code.visualstudio.com/docs/agents/reference/agent-skills-reference
- Migrate prompt files to skills: https://code.visualstudio.com/docs/agent-customization/migrate-customizations

## Data protection, in one place
`.gitignore` managed block (client data, spreadsheets, CSV, parquet, databases, PDFs, `.env`, keys, `*.flow.json`); setup verifies it with `git check-ignore`. Agent rules: read-only database role and `SELECT`/`WITH` only (the verification script also refuses anything else), no credentials anywhere, no external services, masked samples in chat, PII means stop and ask. Row-level results to Flow are capped and masked by `row_results` in `flow.project.json` (`max_rows_to_flow` 500, `matches_sample` 25, `hash_row_keys` false by default, `mask_columns`, `mask_text_values`). Hashing needs a secret salt in the environment (`ROW_HASH_SALT`, or the env var named by `key_hash_salt_env_var`), never in a file. Flow adds its own server-side row cap and per-project masking as a second line of defence. Tool allowlists stop the agent approving, signing off, deleting or reading other projects. Instructions guide the model but are not a permission boundary: keep terminal auto-approve off, and use a database role that cannot write.

## Tested
`setup-client.sh` and `setup-client.ps1` (PowerShell 7 only; 5.1 not available here) against a throw-away Flow instance built from the `feature/source-migration` code on a temporary database: initialize, `get_project`, `list_projects`, wrong id, wrong name, wrong token, missing token, remote http refused, re-run (idempotent), gitignore check. `profile_workbook.py` and `verify_template.py` against a synthetic workbook, including hash/mask mode, the SQL read-only refusal, and a real `record_run` of the generated payload. Not tested: the agent itself in VS Code with Copilot, a real client database driver (`get_connection()` is a stub for `pyodbc`), PowerShell 5.1.

## Check library
`template/tools/checks/` holds the standing checks. Each check is a function over rows that returns one result per compared item (key, left, right, status, reason) in exactly the shape of Flow's `record_run`; `check_template.py` runs the configured checks for a period and writes `validation/<check>__<period>__runNN.{csv,flow.json,md}`, and the agent records each `.flow.json` on its Flow `check` node. Nothing here contacts Flow or the network.

| Check (function in `check_accounting.py`) | Proves |
| --- | --- |
| `debits_equal_credits` | debits = credits per journal / entity / period; a signed trial balance nets to zero |
| `balance_sheet_balances` | assets = liabilities + equity per entity and period |
| `month_on_month_movement` | movement vs prior period within configurable % and absolute thresholds, per-account overrides, new / vanished accounts |
| `opening_consistent_across_periods` | opening and prior-year figures are the same in every reporting period of a year |
| `roll_forward` | closing = next period's opening, and opening + movement = closing |
| `subledger_to_gl` | subledger totals = GL control accounts |
| `detail_sums_to_totals` | details add to subtotals and totals at every level of a hierarchy |
| `intercompany_eliminates` | intercompany balances between each entity pair net to zero |
| `pnl_ties_to_retained_earnings` | net income = movement in retained earnings less other movements |
| `completeness` | no missing periods or accounts; row counts vs minimum and prior period |
| `duplicate_journals` | repeated journal lines and identical lines posted under different journals |
| `sign_conventions` | balances carry the sign their account class expects (abnormal balances listed) |
| `fx_translation_consistency` | reporting = local x rate; one rate per currency and period |
| `rounding_within_tolerance` | differences are rounding only, and cumulative drift is bounded |
| `mapping_coverage` (`check_mapping_coverage.py`) | the stale-mapping check: unmapped source values with row counts and amounts, new keys since last period, entries no longer used, ambiguous and blank entries |

The agent builds all of the accounting checks the data supports by default whenever the data is financial, and a stale-mapping check for every mapping; it states which it skipped and why. Attach a mapping to its check node (`attach_mapping`, `role: coverage_check`) and Flow's mappings library shows the mapping's latest stale-mapping result and pass rate (also in `list_mappings` / `get_mapping`). Self-tests: `python agent-kit/selftest/test_check_library.py` (synthetic data only).

## Tested (update, 2 Dec 2026, Flow schema 4)
`setup-client.sh` against a throw-away Flow (schema 4, 50 tools; the schema 5 / 71-tool run is under *Tested, schema 5* below): installs the five skills and no prompt files, warns about old prompt files and deletes them with `--remove-old-prompts`, idempotent re-run. `verify_template.py` with `hash_row_keys` off (plain keys, no `keys_hashed`) and on (hashed keys, `keys_hashed` and `key_hash_alg` in the payload, no real key or salt in it), a missing or short salt refused before any file is written, a bad `key_hash_length` refused, `--lookup-key` and `--lookup-hash` against the local CSVs, and a real `record_run` of a hashed payload into Flow. Skill frontmatter checked against the current VS Code rules (name = folder, lowercase and hyphens, description under 1024 characters). **Not tested:** `setup-client.ps1` changes (no PowerShell on the build box; the edits mirror the shell script), and the skills in a live VS Code Copilot session.

## Tested, schema 5 (2 Dec 2026)
- `setup-client.sh` against a throw-away Flow (schema 5, 80 tools, synthetic data only): `--list-processes` lists processes without a client column; `--process-id` (and the old `--project-id` / `--project-name`) work; a wrong `--process-name` is refused; the new skill (`build-checks`) and `tools/checks/` are installed; a re-run changes nothing; `flow.project.json` carries `process_id` / `process_name`.
- `python agent-kit/selftest/test_check_library.py`: 19 tests (a passing and a failing case for each of the 14 accounting checks, the stale-mapping check, key hashing and masking in the payload, and the `check_template.py` runner end to end in a temporary repo, including the local key history for "new since last period").
- A payload written by the stale-mapping check was recorded through the MCP `record_run` tool on a check node; the mapping attached with `role: coverage_check` showed that run as its latest stale-mapping result in `list_mappings` and the library view.
- **Not tested:** `setup-client.ps1` (no PowerShell on the build box; edits mirror the shell script), the agent and skills in a live VS Code Copilot session, and the `sql:` data specs of the check template against a real database.

## Tested, upstream systems (2 Dec 2026, Flow 3.3.0, schema 5)
- `setup-client.sh` against a throw-away Flow (80 tools): the installed `.mcp.json` and the agent's `tools:` list carry the same 41 tools (the five new ones are `list_systems`, `create_system`, `update_system`, `connect_systems`, `link_sources_to_systems`) and every name exists in the server's tool list; a re-run changes nothing. `python agent-kit/selftest/test_check_library.py`: 19 tests still pass.
- Through MCP as `copilot-excel-decomposer`: `create_system` (flagged *added by agent*, `feeds_from`), a loop refused, `connect_systems`, `create_source` with `systems`, `provided_by` and `extract_method`, `link_sources_to_systems`, and `replace_source` with `via_system` keeping the lineage back to the original system. The withheld cross-process reads (`system_rollup`, `get_system`) are people-only on purpose.
- **Not tested:** the agent's new Phase 1 / Phase 3 wording in a live Copilot session, and `setup-client.ps1` (unchanged by this release).
