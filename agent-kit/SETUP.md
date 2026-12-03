# Quick start at a client site

About 15 minutes. You need: Git, Python 3.10+, VS Code with GitHub Copilot (agent mode), `curl` (bash) or PowerShell, and a read-only database login for the client (kept in your own secret store).

## 1. Get Flow and the kit
```bash
git clone https://github.com/DataStrategyPro/flow-app.git     # the kit is in agent-kit/
cd flow-app
```

## 2. Run Flow on this machine (see `docs/DEPLOYING-FLOW.md`)
```bash
./start-local.sh                                               # or: python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt && python main.py
export FLOWKB_MCP_TOKEN="$(cat data/mcp-token)"                # generated on first run; agents and the setup script need it
```
PowerShell: `py -m venv .venv ; .venv\Scripts\Activate.ps1 ; pip install -r requirements.txt ; python main.py`, then `$env:FLOWKB_MCP_TOKEN = (Get-Content data\mcp-token)`.
Flow opens on http://127.0.0.1:5001 (MCP at `/mcp`) with no login, and refuses to listen on anything other than this machine. To choose your own token instead, set `FLOWKB_MCP_TOKEN` (24+ random characters) before starting Flow.

## 3. Make the Flow process
Open Flow in the browser, **New process** (blank or skeleton) and give it a distinctive process name (Flow is deployed for one client, so there is no client to pick). Then find its id:
```bash
export FLOWKB_MCP_TOKEN='<token>'                              # in the shell you run the script from
./agent-kit/setup-client.sh --flow-url http://127.0.0.1:5001 --list-processes      # --list-projects is the same
```
```powershell
$env:FLOWKB_MCP_TOKEN = '<token>'
.\agent-kit\setup-client.ps1 -FlowUrl http://127.0.0.1:5001 -ListProcesses
```

## 4. Point the process repo at a data folder
Create (or clone) the client's repo, then run the script from the Flow repo. It verifies Flow (initialize, then reading the process) before it writes anything and never prints the token. **Default setup writes only `flow.project.json` in the repo** (the pointer). Period folders are created under the data folder you point at, never in the repo. The Copilot agent, skills, tools and `src/`/`sql/`/`tests/` folders are not copied unless you pass `--scaffold` / `-Scaffold`.
```bash
./agent-kit/setup-client.sh --repo ~/work/client-automation --flow-url http://127.0.0.1:5001 \
    --process-id 3 --process "Month End Claims" --period 202611 \
    --data-root "$HOME/OneDrive - Org/Site/Automated Processes" --yes
```
```powershell
.\agent-kit\setup-client.ps1 -Repo C:\work\client-automation -FlowUrl http://127.0.0.1:5001 `
    -ProcessId 3 -Process "Month End Claims" -Period 202611 `
    -DataRoot "%OneDrive%\Site\Automated Processes" -NonInteractive
```
`--data-root` / `-DataRoot` is required (or set `FLOWKB_DATA_ROOT` / `DATA_ROOT`). It must be a folder **outside** the repo, usually the OneDrive-mapped SharePoint library for the client; every process then gets the same structure under it: `<data root>/<Process>/<period>/{reference,validation,input,output,output/archive}`. The path may be absolute, and may use `~`, `$VAR`, `${VAR}` and `%VAR%`; the text you give is saved as `paths.data_root` in `flow.project.json`, so give a variable such as `%OneDrive%` where you can. A path that does not exist and has no existing parent (OneDrive not synced) is refused; add `--create-data-root` / `-CreateDataRoot` (or type `yes`) only if this really is a new folder. **Per machine**, set env var `FLOWKB_DATA_ROOT` (or `DATA_ROOT`) to override the saved value without editing the file: env var, then `paths.data_root`, then `Automated Processes` (the last is only for older repos that still keep data in the repo).
`--project-id` / `--project-name` still work as aliases. Existing `flow.project.json` is kept unless you add `--force` / `-Force`. Nothing is committed. `git status` in a new repo should show only `flow.project.json`.

**Optional: copy the kit into the repo.** If you want the Copilot agent, skills, tools, `.gitignore` and `src/`/`sql/`/`tests/` folders inside the process repo (the old behaviour), add `--scaffold` / `-Scaffold`. That flag also allows an in-repo data root (default `Automated Processes/`, gitignored). Prefer the default: keep the kit in the Flow repo and run tools from there, for example `python agent-kit/template/tools/scaffold_period.py --period 202612` with the process repo as the working directory.

## 5. Add the data and set secrets
1. Put the original workbook and any process notes in `<data root>/<Process>/<period>/reference/`. Monthly Excel inputs that cannot come from a database go in `input/`.
2. Set the read-only database connection string as env var `DB_DSN_READONLY` (or whatever `database.dsn_env_var` says), from your secret store, never in a file.
3. Tools stay in the Flow agent-kit unless you passed `--scaffold`. From the process repo: `pip install -r <flow-repo>/agent-kit/template/tools/requirements.txt` (plus the database driver; adapt `get_connection()` in the verification template). With `--scaffold`, `pip install -r tools/requirements.txt` in the process repo instead.
4. Optional, per client: to send hashed row keys instead of real ones, set `"hash_row_keys": true` under `row_results` in `flow.project.json` and put a secret of 16+ characters in env var `ROW_HASH_SALT` (the same value for every run of this client; keep it in your secret store, never in a file). See `docs/DEPLOYING-FLOW.md` for looking a key up locally. Also consider turning on **Row-result privacy** (masking) for the process in Flow's process settings panel.
5. Set `FLOWKB_MCP_TOKEN` as a **user** environment variable (Windows: `setx FLOWKB_MCP_TOKEN "<token>"`, then sign out and in or restart VS Code; macOS/Linux: start VS Code with `code .` from a shell that has it).

## 6. Open in VS Code and pick the agent
1. `code <client repo>`; trust the workspace.
2. Chat view: choose the **Copilot** harness. Open **Chat: Open Customizations > MCP Servers**, start `flowKb`, and confirm its tools list (44 allowed tools).
3. Pick agent **excel-decomposer** in the agent dropdown. Keep terminal auto-approve off.
4. Select the `excel-decomposer` agent, type `/decompose-workbook` followed by the workbook file name (the six workflows are agent skills: `/scaffold-period`, `/decompose-workbook`, `/replicate-input`, `/run-verification`, `/build-checks`, `/flow-status`). If `/` does not list them, ask the agent in plain words.

## 7. First-run checks (all must pass before real data is used)
- The agent prints the banner `Flow <url> | process <id> "<name>" | folder "<name>" | period <YYYYMM>` and it is the right Flow process. A deliberately wrong `process_id` in `flow.project.json` makes it print `STOP: Flow process mismatch` and stop.
- `git status` shows no spreadsheets or client data, and (in a new repo, without `--scaffold`) nothing except `flow.project.json`. There is no data folder in the repo (`flow.project.json` holds the data root path, a machine-specific value: prefer `%OneDrive%`-style variables or set `FLOWKB_DATA_ROOT` per machine). If you used `--scaffold` with an in-repo data root, nothing under `Automated Processes/` except README stubs should be tracked, and `git check-ignore -v "Automated Processes/<Process>/<period>/reference/x.xlsx"` names the `.gitignore` rule.
- `echo` of the token is not in any file: `git grep -n "Bearer " -- ':!*.md'` finds only `${...}` references.
- The database login is read-only: ask the DBA, or try a harmless `CREATE TABLE` in a scratch schema and expect a refusal.
- In Flow the agent's first nodes appear as **proposed** in the Review queue; approve them there.
- Setup refuses to create a missing external data root (an unsynced OneDrive folder) unless you pass `--create-data-root` (`-CreateDataRoot`) or answer `yes`; if it stops, check that the library is synced first.
- From the process repo, `python <flow-repo>/agent-kit/template/tools/profile_workbook.py "<workbook>"` writes `<data root>/<Process>/<period>/validation/workbook_profile.md` with no cell values (not next to the workbook, not in the repo). `python <flow-repo>/agent-kit/template/tools/audit_data_root.py` lists anything that should not be under the data root (code files, loose files, unexpected folders); it should print "clean". The agent never writes there itself: new periods come from `scaffold_period.py` in the kit (or `/scaffold-period` if you installed the kit with `--scaffold`).

## Troubleshooting
| Symptom | Fix |
| --- | --- |
| `flowKb` tools missing or 401 | `FLOWKB_MCP_TOKEN` not set where VS Code started, or does not match the server. Restart VS Code. |
| 404 from `/mcp` | The MCP package is not installed (`pip install -r requirements.txt`). |
| Setup says process not found | Wrong `--process-id` or wrong Flow instance; run `--list-processes`. |
| Agent says `STOP: Flow process mismatch` | Someone renamed the process in Flow or `flow.project.json` points elsewhere. Fix `flow.project.json`, do not override the check. |
| Agent not in the dropdown | Default setup does not copy the agent into the process repo. Pass `--scaffold` / `-Scaffold`, or open a workspace that includes the Flow `agent-kit/template` folder. Then check `.github/agents` is at the workspace root and the frontmatter parses. |
| `/` commands missing | Skills live in `.github/skills/<name>/SKILL.md` (in the kit template, or in the process repo only after `--scaffold`); check the folder name equals the `name` in the file. Older kit versions used `.github/prompts/*.prompt.md`, which the Copilot harness ignores: re-run setup with `--scaffold --remove-old-prompts` / `-Scaffold -RemoveOldPrompts` to delete the old files. |
| Agent cannot call `get_process_settings` or a mapping tool | Your `.mcp.json` predates these tools (setup never overwrites an existing one). Add `"get_process"`, `"get_process_settings"`, `"list_mappings"`, `"get_mapping"`, `"create_mapping"`, `"update_mapping"`, `"attach_mapping"`, `"find_mapping_candidates"` (and, for upstream systems, `"list_systems"`, `"create_system"`, `"update_system"`, `"connect_systems"`, `"link_sources_to_systems"`; and, for input maturity, `"get_input_maturity"`, `"set_input_maturity"`, `"list_input_maturity"`) to its `tools` list by hand. On a Flow older than 3.2 the agent uses `get_project` / `get_project_settings` and skips the mapping steps. |
