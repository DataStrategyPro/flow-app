# Flow agent kit

A reusable GitHub Copilot custom-agent kit for Data Strategy Limited. It sets up a **client automation repo** so that a Copilot agent (`excel-decomposer`) can decompose and clone a client's Excel workbook, replicate its inputs from read-only SQL, prove the clone matches, and record every step in the correct **Flow KB** process (Flow's word for one automated process; older docs and tool names say "project", and the old names still work).

Nothing here is client-specific.

```
agent-kit/
  README.md                this file
  SETUP.md                 quick-start for a client site
  setup-client.sh          point a process repo at a data folder; write flow.project.json; verify Flow (bash)
  setup-client.ps1         same for Windows PowerShell 5.1+ / 7
  docs/DEPLOYING-FLOW.md   running Flow locally, and pointing agents at the right one
  template/                kit files. Default setup does not copy these into the process repo (only flow.project.json is written). Pass --scaffold / -Scaffold to install them there.
    .github/agents/excel-decomposer.agent.md     the agent: phased loop, stop conditions, definition of done
    .github/copilot-instructions.md              always-on rules: folders, naming, data protection, Flow
    .github/instructions/{sql,python}.instructions.md   path-specific rules (applyTo)
    .github/skills/<name>/SKILL.md               agent skills (slash commands): decompose-workbook, replicate-input, run-verification, build-checks, scaffold-period, flow-status
    .mcp.json                                    Flow MCP server for Copilot (native format)
    .vscode/mcp.json                             same server in the editor-managed format (older VS Code)
    flow.project.json                            the one place that pins Flow URL, Flow process id/name, folder process, period
    gitignore.block                              managed block (appended to the client .gitignore): client data, spreadsheets, secrets
    Automated Processes/                         README stubs and an example period; created under the external data root (or, with --scaffold, an optional in-repo data root)
    src/ sql/ tests/verification/ docs/          code locations and the working log (copied only with --scaffold)
    tools/profile_workbook.py                    workbook profiler (openpyxl, read-only)
    tools/map_workbook.py                        workbook map for Flow drill-down (structure only, read-only): sheets / Power Query / VBA as sub-nodes, keyed data flows (VLOOKUP, SUMIFS, pivot, merge ...), external-source placeholders -> validation/workbook_map.json for apply_workbook_map (Flow 3.6+)
    tools/scaffold_period.py                     creates period folders and README stubs under the data root (the only agent-run writer outside output/validation)
    tools/audit_data_root.py                     read-only audit of the data root (no code, no loose files, no unexpected folders)
    tests/verification/verify_template.py        compare two sides, write results + Flow payload (verify_ scripts)
    tools/checks/                                check_ library: check_common.py, check_accounting.py (14 accounting checks), check_mapping_coverage.py (stale-mapping check), check_template.py (runner to copy to src/<slug>/check_<slug>.py)
    docs/github-coding-agent-mcp.json            optional: paste into GitHub repo settings for the cloud agent
```

## How the pieces fit
1. `flow.project.json` pins the Flow instance, the Flow process id and name (`flow.process_id` / `flow.process_name`; older files with `project_id` / `project_name` still work), the folder process and the period. `setup-client` writes it from values it has verified against Flow.
2. `.mcp.json` / `.vscode/mcp.json` connect VS Code to Flow's MCP endpoint (`flowKb`). The bearer token comes from env var `FLOWKB_MCP_TOKEN`; it is never in a file.
3. The agent starts by reading `flow.project.json`, checking it against `.mcp.json`, then calling `get_process` and refusing to write if the id or name differ (Phase 0). There is no client to choose in Flow: it is deployed for one client.
4. The agent works through the folder structure `<data_root>/<Process>/<YYYYMM>/reference|validation|input|output(+archive)` (the data root is an external folder pointed at by `FLOWKB_DATA_ROOT` or `paths.data_root` in `flow.project.json`; see *Data root and folder convention*): `reference` is read-only, comparison results go to `validation`, outputs go to `output` with older copies in `output/archive`.
5. Scripts follow a naming convention: `process_` (pipelines that replicate or transform data), `check_` (permanent reconciliation checks, including the accounting and stale-mapping checks), `report_` (outputs and reports), `verify_` (parallel-run verification). The agent records each script as a `code` link on the node of the matching type (process, check, output / delivery, verification); Flow warns, without blocking, when a file name does not match its node type.
6. For financial data the agent builds the accounting checks by default and a stale-mapping check for every lookup (see *Check library* below), each recorded as a check node with a run per period.
7. The profiler gives it structure (no cell values); verification scripts compare the full data locally and produce a capped, masked payload that the agent records in Flow with `record_run`. Everything the agent writes arrives in Flow's review queue as `proposed`; people approve, sign off and archive.

## Data root and folder convention
Client data does not have to live in the repo. One **data root** holds everything, and the same structure applies to every process under it:

```
<data_root>/                       e.g. C:\Users\me\OneDrive - Org\Client Site\Automated Processes   (OneDrive-mapped SharePoint)
  <Process Name>/                  one folder per Flow process (process.name in flow.project.json)
    <YYYYMM>/                      one per reporting period
      reference/                   original workbook + notes. READ-ONLY
      input/                       monthly Excel inputs that cannot come from a database yet. READ-ONLY for agents
      output/                      files the automation generates; only the latest copy of each
        archive/                   every older copy (<name>_<YYYYMMDD-HHMMSS>.<ext>)
      validation/                  verify_ and check_ results (unmasked CSV, capped and masked .flow.json, .md), workbook_profile.*
```
**A file's role is the folder it sits in.** There is no per-file configuration: `check_common.infer_role(path)` returns `reference`, `input`, `output`, `archive` or `validation` from the path, and `locate(path)` also returns the process and period. This is what keeps one SharePoint root usable for every process.

**Where the root comes from (precedence: env > config > default).**
| Order | Source | Notes |
| --- | --- | --- |
| 1 | env var `FLOWKB_DATA_ROOT` (primary) or `DATA_ROOT` (accepted alias; the primary wins if both are set) | per machine: the same repo runs against a different SharePoint mount without editing the config |
| 2 | `paths.data_root` in `flow.project.json` | written by `setup-client` from `--data-root` / `-DataRoot`, `FLOWKB_DATA_ROOT`, or its prompt |
| 3 | `Automated Processes` under the repo root | fallback for older repos that still keep data in the repo; new setup does not use this unless you pass `--scaffold` |

The value may be relative (resolved against the repo root) or absolute (used as is), and may use `~`, `$VAR`, `${VAR}` and `%VAR%` on every OS (an unset variable is an error, never a literal folder). Backslashes, spaces and `OneDrive - Org` style names are fine; setup JSON-escapes them. One shared resolver, `tools/checks/check_common.py` (`resolve_data_root`, `process_dir`, `validation_dir`), is used by the check_ runner, `verify_template.py`, `profile_workbook.py` and the scaffold skill.

**Data specs** (`csv:`, `xlsx:`, `sql:` in `check_template.py` and `verify_template.py`) take relative paths (repo root, as before), absolute paths, `~` and env vars, and the placeholders `{data_root}`, `{process_dir}` (= `<data_root>/<process>/<period>`) and `{period}`, e.g. `csv:{process_dir}/input/gl_lines.csv`.

**Safety.** An external root must already exist: a OneDrive or SharePoint folder that is not synced stops the script with a clear message instead of creating a stray tree. Unmasked validation results always land under the data root, so nothing row-level ever lands in a repo folder. Flow never receives a local absolute path: runs record a portable reference (`<data_root>/Process/202611/input/gl.csv`, or the repo-relative path for an in-repo root). Default setup writes only `flow.project.json` in the process repo and refuses an in-repo data root. Pass `--scaffold` / `-Scaffold` to copy the kit (agent, skills, tools, `.gitignore`, `src/`/`sql/`/`tests/`) and to allow an in-repo data root; then setup adds the data-root rule to `.gitignore` only when the root is inside the repo (it writes a path-free comment otherwise) and warns about an absolute path that points inside the repo. A `.xlsx`/`.csv` etc. rule stays in that block either way.
**Who writes where (the "never write to the data root" rule).** The agent never creates, edits, moves or deletes files under the data root itself. `reference/` and `input/` are read-only to the agent and to every script; files get there from people. Scripts write only to `output/`, `output/archive/` and `validation/`, plus `<process>/_history/` (the stale-mapping key history `<check>__keys.json`, local and never sent to Flow; kits before this change kept it at `<process>/<check>__keys.json`, which is still read when the new file does not exist). Code, SQL and notes live in the repo. The one exception is `/scaffold-period`, which runs `tools/scaffold_period.py` to create period folders and README stubs (built into the script, so it works for the first period of an external root). The rule is in the agent file, the copilot-instructions and the skills, and enforced in code: `check_common.guard_write` / `safe_open` / `safe_write_text` / `safe_mkdir` refuse any other place under the data root and any code file (`.py .sql .ps1 .sh ...`); `check_common` (results), `check_template`, `verify_template`, `profile_workbook` and `scaffold_period` all write through them. `tools/audit_data_root.py` is a read-only audit (code files, loose files, unexpected folders); the agent runs it before hand-off.

**Reason text sent to Flow.** When `row_results.hash_row_keys` or `mask_columns` is on, the reason text, notes and summary in a `.flow.json` have raw keys and amounts replaced (keys become the same hash as in the key column, amounts become `***`; the built-in checks word their reasons without the key). Set `row_results.redact_reason_text` to `true` or `false` to force it either way (default `null` = follow hashing / masking). The local `.csv` and `.md` in `validation/` keep full detail. The numeric left / right values of a row are row data and follow the existing masking, unchanged.

**Table bounds for `xlsx:` specs.** `xlsx:<path>#<sheet>!<bounds>`: `4` (header row, to the end), `4:blank` (stop at the first blank row, so a control block under the table is not read), `4:20` (last row), `A4:E8` (a range), `table:Name` (an Excel table) or `name:Name` (a defined name). Default unchanged: header on row 1, to the end of the sheet.

**Setup and a missing external root.** `setup-client` will not create a missing external data root silently (an unsynced OneDrive folder would become a stray local copy that never syncs): it warns and stops unless `--create-data-root` / `-CreateDataRoot` is given or you type `yes` at the prompt.

**Note:** `flow.project.json` may hold a local path (`paths.data_root`), the one machine-specific value in the file. If the file is committed, prefer a variable (`%OneDrive%\Site\Automated Processes`, `$OneDrive/...`) or set `FLOWKB_DATA_ROOT` on each machine. No other tracked file receives a data path, SharePoint site or client name.

**Setup usage (default: pointer only).**
```bash
./agent-kit/setup-client.sh --repo ~/work/client-automation --flow-url http://127.0.0.1:5001 \
    --process-id 3 --process "Month End Claims" --period 202611 \
    --data-root "$HOME/OneDrive - Org/Site/Automated Processes" --yes
# or: export FLOWKB_DATA_ROOT="$HOME/OneDrive - Org/Site/Automated Processes"
#     ./agent-kit/setup-client.sh --repo ... --flow-url ... --process-id 3 --process "..." --yes
```
`git status` in a new process repo should show only `flow.project.json`. Period folders are created under the data root. Tools stay in this kit: from the process repo run `python <flow-repo>/agent-kit/template/tools/scaffold_period.py --period YYYYMM`. Add `--scaffold` only if you want the old in-repo kit layout.

## Flow MCP tools (real, read from `mcp_server.py` on branch `feature/source-migration`, 84 tools)
Tool names below are **real**, not placeholders. The agent is allowed 45 of them (allowlist in the agent's `tools:` and in `.mcp.json`; keep both in sync).

| Use | Allowed tools |
| --- | --- |
| Orient | `health`, `get_schema`, `get_process` / `get_process_settings` (read-only: masking and row cap; `get_project` / `get_project_settings` are the same on every Flow, and the only ones on a Flow older than 3.2), `list_events` |
| Reusable mappings | `list_mappings`, `get_mapping`, `find_mapping_candidates` (the only cross-process reads: names, labels and descriptions, no data), `create_mapping`, `update_mapping`, `attach_mapping` |
| Upstream systems | `list_systems` (names, kinds, teams, counts: no data), `create_system`, `update_system`, `connect_systems`, `link_sources_to_systems` |
| Graph | `create_node`, `get_node`, `update_node`, `create_edge`, `update_edge`, `apply_workbook_map` (Flow 3.6+: the drill-down workbook map from `tools/map_workbook.py`) |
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
`.gitignore` managed block (client data, spreadsheets, CSV, parquet, databases, PDFs, `.env`, keys, `*.flow.json`); setup verifies it with `git check-ignore`. Agent rules: read-only database role and `SELECT`/`WITH` only (the verification script also refuses anything else), no credentials anywhere, no external services, masked samples in chat, staff names and work emails extracted for ownership, genuinely sensitive personal data means stop and ask. Row-level results to Flow are capped and masked by `row_results` in `flow.project.json` (`max_rows_to_flow` 500, `matches_sample` 25, `hash_row_keys` false by default, `mask_columns`, `mask_text_values`). Hashing needs a secret salt in the environment (`ROW_HASH_SALT`, or the env var named by `key_hash_salt_env_var`), never in a file. Flow adds its own server-side row cap and per-project masking as a second line of defence. Tool allowlists stop the agent approving, signing off, deleting or reading other projects. Instructions guide the model but are not a permission boundary: keep terminal auto-approve off, and use a database role that cannot write.

## Reference files: assessment and validation only
A period's `reference/` workbook is read to understand the process (profile, classify, decompose) and by `verify_` scripts to check the automation. It is never a runtime input, because once a process is automated there is no reference workbook. Two things may be taken from it, once: **mappings**, lifted into the Excel config workbook `<data_root>/<process>/_config/mappings.xlsx` by `tools/extract_mappings.py` (keys and labels; a numeric column only with `--allow-numeric` and a reason; columns named like figures and formula cells are refused; an `_about` sheet records the source), and **transformation rules**, written as code. Figures (amounts, totals, targets, period rates, adjustments) are never extracted: they come from live inputs (`input/` each period, or read-only SQL).
Enforced in code: `check_common.load_rows` and the `check_` runner refuse a `reference/` path and stop on a missing input instead of falling back (`assert_runtime_source`); `load_mapping()` and the `{config_dir}` placeholder read the config; the read-only SQL loader moved into `check_common` so runtime code never imports the verification template; `verify_template.py` reads the reference only on its left side, refuses it on the right, and exits 3 (validation skipped, nothing written) when a period has no reference; `tools/audit_reference_use.py` statically scans `src/` and `sql/` for reference paths, reference loaders, `allow_reference`, verification imports and literals that look like copied figures; `audit_data_root.py` accepts `_config/`.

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

## Tested, external data root (3 Dec 2026)
- `python agent-kit/selftest/test_check_library.py`: 19 earlier tests plus new ones for the data root: relative default unchanged, absolute external root in a temporary folder outside the repo (check_ runner and `verify_template.py` write `validation/` there, nothing under the repo), env var beats config (and `DATA_ROOT` alias, primary wins), a path with spaces, role and process/period inference, `{data_root}` / `{process_dir}` placeholders and absolute specs, an unset variable and a missing external root refused, Windows-style paths refused on a non-Windows machine, only portable references in the Flow payload, `profile_workbook.py` writing to `<data_root>/<process>/<period>/validation`, and `setup-client.sh` end to end into a temporary repo with an absolute `--data-root` non-interactively (also with a space and a backslash-escaped JSON value, re-run idempotent, gitignore rule absent for an external root and present and rewritten for an in-repo custom root).
- `setup-client.ps1` was run with PowerShell 7 on Linux (`-SkipVerify`, `-NonInteractive`, absolute and relative `-DataRoot`) and parse-checked. **Not tested:** Windows PowerShell 5.1, real `C:\...` OneDrive paths, and a live Copilot session using the new scaffold wording.

## Tested, fixes after the end-to-end mock run (3 Dec 2026)
- `python agent-kit/selftest/test_check_library.py`: 59 tests (34 before): reason-text redaction (stale-mapping, duplicate-journal, completeness, intercompany and a custom reason; hashing, masking only, default unchanged, forced on / off; the local CSV keeps detail), history file at `_history/` with the old location still read, the write guard (allowed and refused places, code files, scaffold exception, profiler `--out` into `reference/`), `scaffold_period.py` on an external root with no example folder, `audit_data_root.py`, xlsx table bounds (blank row, end row, range, Excel table, named range), the agent / skill / instruction text, and setup refusing a missing external root without `--create-data-root`.

## Tested, pointer-only setup (3 Dec 2026)
- Default `setup-client` (bash, and PowerShell 7 when `pwsh` is available) writes only `flow.project.json` in a new process repo, creates period folders under an external data root, and refuses an in-repo data root and a missing `--data-root` without a terminal. `--scaffold` / `-Scaffold` restores the previous in-repo kit layout. `python agent-kit/selftest/test_check_library.py` covers both paths.

## Tested, reference rule (12 Dec 2026)
- `python agent-kit/selftest/test_check_library.py`: 67 tests (62 before), all pass (PowerShell test skipped: no `pwsh`). New: `load_rows` and the check runner refuse reference specs, a missing input stops with no fallback; `extract_mappings.py` refuses numbers without consent, figure-named columns even with consent, formula cells, duplicates and overwriting without `--replace` (archives on replace); a synthetic process runs end to end (process, check, audit) with the `reference/` folder removed; verification exits 3 with no reference and matches with it; a right side in `reference/` is refused; the auditor flags reference paths, loaders, `allow_reference`, verification imports and figure-like literals.
- End-to-end mock (`dsl/e2e-mock-20261203`): the Monthly Sales Commission pipeline read three tabs of the reference workbook at run time and fell back to its FX tab; the check read Product_Map from it. Refactored to live inputs + `_config/mappings.xlsx` + rules in code; with the reference folder moved away the process, report and checks ran, and with it restored both verifications matched (32/32 and 16/16). Outputs were byte-identical to the earlier reference-fed run.
- **Not tested:** a live Copilot session following the new wording, `setup-client.ps1` (copy list only changed), SQL specs against a real database.
