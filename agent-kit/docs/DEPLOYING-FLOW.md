# Running Flow at a client (local-only build), and pointing agents at it

This public build of Flow runs **only on the consultant's machine**: no login, no hosting config, and it refuses to listen on anything but a loopback address. **An agent reaches only the instance and Flow process named in `flow.project.json`.**

| | Local-only build |
| --- | --- |
| Where | the consultant's machine, `http://127.0.0.1:5001` |
| Browser access | this machine only (no login; requests with a non-loopback `Host` header are refused) |
| MCP | `/mcp`, always behind a bearer token; remote agents cannot reach it |
| Where data sits | `data/flowkb.db` on this machine |
| Best for | client sites with data restrictions, working offline, discovery |

## Local-only mode
1. Clone the Flow repo, create a venv, `pip install -r requirements.txt` (or run `./start-local.sh`).
2. Start it with `python main.py`. It prints `Flow KB: listening on 127.0.0.1:5001 (local only)`. Setting `FLOWKB_HOST` to anything other than `127.0.0.1`, `localhost` or `::1` makes it refuse to start. Change the port with `FLOWKB_PORT`.
3. MCP is always on and always needs a token. If `FLOWKB_MCP_TOKEN` is set (24+ random characters) that is the token; otherwise Flow generates one into `data/mcp-token` on first run (owner-only permissions) and keeps it. Export it for agents and the setup scripts: `export FLOWKB_MCP_TOKEN="$(cat data/mcp-token)"` (PowerShell: `$env:FLOWKB_MCP_TOKEN = (Get-Content data\mcp-token)`). Never paste it into chat or a file in a repo.
4. Backups: copy `data/flowkb.db` (and use **Export > Backup of all processes**) before upgrades; the app also writes a pre-upgrade backup next to the database.
5. Stop it when you leave; do not expose it through a tunnel or port-forward.

## Site display name (optional)
Flow is deployed for one client per site, so the app has no client selector. To show the site's name in the header and the overview, set `FLOWKB_CLIENT_NAME` in the server's environment (display only; it is not used for access control, and each process keeps its own hidden client value for old data).

## Upgrading Flow to schema 5
Starting a Flow build with schema 5 over an older database is automatic and additive: it copies `flowkb.db` to a `pre-v5` backup beside the database, adds the new tables and columns (including the upstream systems list, seeded once with SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, Google BigQuery and Other, and any free-text upstream-system entries that name one of them are linked automatically), and keeps every existing process, node and run. A database that is already schema 5 from before upstream systems existed gets a `pre-systems` backup first. Re-running is harmless. Existing client repos keep working unchanged: old tool names (`get_project`, `project_id`) are still served, `flow.project.json` files with `project_id` / `project_name` are still read, and an older `.mcp.json` allowlist lacks only the new tools (add them to use mappings). Scripts without the `process_` / `check_` / `report_` / `verify_` prefixes still work; Flow only shows a non-blocking warning on their code links.

## Upgrading Flow to schema 6 (input maturity)
Starting a Flow build with schema 6 over a schema 4 or 5 database is automatic and additive: a `pre-v6` backup of `flowkb.db` is written first, the red / amber / green stage columns and a stage-history table are added, and every existing input is backfilled once (red, unless it is already a DB connection: green, or its file location names SharePoint: amber). Nothing else changes and re-running is harmless. The start-up log prints the counts. Existing client repos keep working; to let their agent record stages, add `get_input_maturity`, `set_input_maturity` and `list_input_maturity` to the `tools` list in `.mcp.json` (setup never overwrites an existing one).

## Making sure agents point at the right Flow
- `flow.project.json` is the only place the URL, Flow process id and name are set. `.mcp.json` and `.vscode/mcp.json` carry the same URL; the agent checks they match.
- `setup-client` reads the process from Flow and writes its real name into `flow.project.json` (keys `process_id` / `process_name`; older `project_id` / `project_name` keys are still read); `--process-name` is an optional cross-check that fails on mismatch. Flow is deployed for one client, so there is no client label to match. Default setup also requires `--data-root` or `FLOWKB_DATA_ROOT` and writes only that pointer file in the process repo (period folders go under the data root). Pass `--scaffold` / `-Scaffold` to also copy the agent, skills and tools into the repo.
- On every start the agent calls `get_process(process_id)` and stops unless id and name match. Renaming the process in Flow therefore requires updating `flow.project.json` on purpose.
- Plain `http://` is accepted only for 127.0.0.1 and localhost; any other host must be `https://`.
- Do not keep a user-level `flowKb` MCP server (`~/.copilot/mcp-config.json`) pointing elsewhere in the same profile; the workspace file and the user file would both be active. Use a distinct server name if you must.
- Changing site or instance: re-run `setup-client` with `--force` and the new URL and process id, then restart VS Code.
- A cloud agent on GitHub cannot reach `127.0.0.1`; local mode and the cloud agent do not mix.

## Row-result limits, masking and key hashing
Three layers, each independent. Flow never relies on the client side alone.
1. **Kit (client machine)**: `row_results` in `flow.project.json` caps what the verification script sends (`max_rows_to_flow` 500 failures plus a `matches_sample`), masks text values and `mask_columns`, and can hash row keys. Full unmasked results stay in the gitignored `validation/` folder.
2. **Flow server cap**: `FLOWKB_MAX_RUN_ROWS` (default 5000, range 1 to 200000, set in the environment before starting Flow). `record_run` (REST and MCP) stores at most that many row results per run, failures first. The counts (`rows_compared`, `rows_mismatched`...) still cover every row sent, and the run shows a *Truncated* notice. A single request is limited to 200,000 rows.
3. **Flow per-process masking**: Process panel > **Row-result privacy** (or `get_process_settings` / `update_process_settings` over MCP). Choose which value fields to mask (left, right, difference, reason) and whether to replace row keys with `row-<n>`. Masking is applied on the server **before** rows are written (record_run, import, duplicate), so an unmasked value is never stored for a masked project. Missing sides stay empty, since that reveals nothing. When the difference is masked, the automatic reason drops the number. Turning masking on can re-mask rows already stored; turning it off does not bring values back. An agent can add masking over MCP but cannot remove it (HTTP 403): only a person in the browser can.

### Optional row-key hashing (off by default)
In `flow.project.json` for the client:
```json
"row_results": { "hash_row_keys": false, "key_hash_salt_env_var": "ROW_HASH_SALT", "key_hash_length": 12 }
```
Set `hash_row_keys` to `true` for clients whose keys identify customers or policies. Then `verify_template.py` replaces each key (per key column) with `h:` plus the first 12 hex characters of `HMAC-SHA256(salt, key)` **before** writing the payload, and marks the run `keys_hashed` (`key_hash_alg` `hmac-sha256/12`), which Flow shows on the run. The salt (16+ characters) comes from the env var named in `key_hash_salt_env_var`, never from a file, and must stay the same for the client or hashes will not line up between runs. Keep it in your OS or secret store; if it is lost, old hashes can no longer be looked up. Hashing makes keys unreadable in Flow; it is not encryption of low-entropy keys, so someone with the salt can test guesses.

Looking a key up locally (needs the salt; nothing is sent anywhere):
```bash
python tests/verification/<slug>/verify_<target>.py --period 202611 --lookup-key "CLM-100017"      # prints the hash to search for in Flow
python tests/verification/<slug>/verify_<target>.py --period 202611 --lookup-hash "h:3fa9c0d1e2b4"  # finds the real key in the local validation CSVs
```
Do not paste the resulting real keys into chat, Flow or tickets.

## How the server picks its address
`main.py` binds `FLOWKB_HOST` if it is a loopback address, otherwise `127.0.0.1`, and exits with a message for any other value. There is no hosted or container mode in this build.
