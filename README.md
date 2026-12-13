# Flow KB (FastHTML edition), local-only build

**Data Strategy Limited.** Flow KB is an interactive flowchart knowledge base for a client's data-workflow **processes**. It is deployed on site for a single client, so there is no client selector (optionally set `FLOWKB_CLIENT_NAME` to show the site name). It replaces the Word/Markdown *Project Starter Template*. You type directly onto the nodes, and every change autosaves to SQLite. Earlier projects can seed new ones.

The app is built with **FastHTML**, which serves the pages and the JSON API. The canvas is plain JavaScript/SVG served from `static/`.

**This is the local-only build.** It runs only on your own computer:

* **No login.** There is no password, no login page, no rate limit and no stored session key.
* **Local only.** It listens on 127.0.0.1 and **refuses to start** if `FLOWKB_HOST` names any non-loopback address. Requests whose `Host` header is not `127.0.0.1` / `localhost` are refused too (a guard against DNS rebinding).
* **No hosting config.** Don't deploy this folder to a server or expose it through a tunnel. Hosted versions of Flow keep normal authentication.
* **MCP still needs a token** (see *MCP server* below), so other programs and web pages on this machine can't drive the agent tools.

## Features

* **Processes** (called projects in earlier versions; the old API and tool names still work) have a name. You can create (**New process**), rename, duplicate and delete them. A new process can start from:
  * a **blank canvas**,
  * the **DSL starter skeleton**, or
  * **an earlier process**:
    * *Structure only* keeps node types, titles, systems and roles but clears details and people's names.
    * *Everything* copies all fields.
* **Overview map** (toolbar **Overview**): every process collapsed into one node (counts of steps, outputs, checks, data inputs, a phase badge), with each shared data input drawn once and connected to every process it feeds. Click a process to open its full flow. *Shared inputs only* narrows it to the inputs used by several processes; *Include eliminated* shows retired inputs.
* **Data inputs: which are most useful** (toolbar **Inputs**): a ranked table of data inputs by usefulness, with the processes each feeds, downstream outputs and checks, form and migration status, hours per month, and links to the processes. Score = 50 x min(processes fed, 5) / 5 + 30 x min(downstream outputs, 10) / 10 + 20 x min(downstream checks, 5) / 5. The same input in several processes is matched automatically, strongest key first: the same database connection and table, then the same file name, then a similar name (period numbers such as 202610 are ignored). You can **confirm** a match (it gets a canonical id and is merged everywhere, including new processes copied later), unlink it, or mark a candidate as *not the same*.
* **Upstream systems** (toolbar **Systems**; schema 5): where the data really comes from. A system (SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, Google BigQuery or anything you add; kind ERP, planning, BI / reporting, data warehouse, legacy, other; owning team and contact) is one shared node per site, not one per process, and can feed another system (SAP → Google BigQuery), so lineage is any number of steps deep. An input sheet (or warehouse table) is *supplied from* one or more systems; the supplying team (`provided_by`) and the extract method (manual export, scheduled report, emailed file, shared drive, database query, API feed) belong to the input. An Excel extract stays manual even when SAP is behind it, whereas an input read from BigQuery is automated, and both trace back to SAP.
  * **By system rollup** (Inputs > *By system*, or **Systems**): for each system the input sheets that come from it directly or through a chain, split into manual, moving to a database, automated and eliminated, how many already go via a data warehouse, the processes they feed, and the same by supplying team and extract method, down to sheets and nodes. Headline example: *SAP feeds 3 manual sheets across 4 processes; 1 already goes via Google BigQuery*, plus "left to migrate" and an opportunity line. Inputs with no system recorded are listed so they can be assigned.
  * **Bulk link:** tick several inputs in the ranked list or the unassigned bucket, then *Link to a system…* (add, replace; optionally set the team and extract method for all of them).
  * **Overview map:** systems are the leftmost columns (one column per feed depth), then the inputs, then the processes; hover a system to highlight what it feeds; *Colour inputs by system*. An input's side panel has an *Upstream systems* section; the Replace dialog has *Fed from system* so replacing an Excel extract with a BigQuery input keeps the lineage back to SAP.
  * **Managed list:** *Manage systems…* adds, edits and deletes systems and feeds (loops are refused). Seeded once with SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, Google BigQuery and Other; no feeds are invented. Systems added by an agent are badged *added by <agent>*.
* **Input maturity: red, amber, green** (schema 6, v3.4.0): every data input shows how far it has come. **Red** = a sheet inside the reference Excel workbook the client provided (where every process starts), **amber** = a standalone file saved to SharePoint where the automations pick it up (the path or URL is stored), **green** = a table read straight from a database (`schema.table` and connection, optionally linked to a system such as Google BigQuery). The stage is on the input's data source, so every input node that points at it carries the colour: input nodes are tinted red / amber / green with a stage pill, the process overview map shows the stage on each input and a progress bar on each process, and the Sources (data-source migration) view, the ranked inputs list and the by-system rollup show the stage and a red / amber / green count with a "% of the way to a database" figure, overall and per process (filter the Sources view by stage). Change the stage from the input's side panel (*Maturity*: pick the stage, fill in where it lives, add a note) or by clicking the stage in the Sources view; every move is kept in a **stage history** (who, when, note) and logged as an event (agent changes go to the review queue as proposed). Moving forward is not automatic, except that marking a source as a DB connection (a signed-off verification) makes it green. A shared input is only as mature as its least mature copy. Eliminated inputs have no stage. Existing inputs were backfilled conservatively: red, unless the source was already a DB connection (green) or its file location names SharePoint (amber); each backfilled row carries a history entry saying so.
* **v3.4.1** (schema still 6): `get_schema` no longer returns the database file path to agents or the API; approving an agent-proposed system in the review queue clears the 'added by agent' flag. The bundled agent kit also ships the external-data-root fixes (data-root resolution, reason-text redaction when keys are hashed, a write guard under the data root, scaffold stubs, and table bounds on Excel specs).
* **v3.4.3** (schema still 6, no migration): a more compact graph. **Tidy** now lays the graph out left to right in a shape closer to the screen: a column with more than a few nodes wraps into 2 or more sub-columns (it tries a few row counts and keeps the one that shows everything largest), spacing is tighter, and long titles and summaries are cut to a few lines on the node (full text on hover, expanded, and in the side panel). **Human validation** nodes sit in a band above the graph, each over the node it validates (verifications in a band above those). Each input now has a **source-system node** (SAP, TM1, Cognos...) feeding it, one shared node per system, drawn from the systems already recorded on the input (Upstream systems section of the input, the Systems screen, or `systems` on `create_source` / `update_source`); inputs with no recorded system get no node, nothing is invented, and a system that feeds another (SAP then BigQuery) shows the chain. System nodes are derived, not stored: they sit left of their inputs and follow them; double-click one to edit the system; **Source systems** in the phase strip hides them. Edge labels in a bundle (a node with several edges) or wider than the gap show on hover; **All edge labels** shows every one. Positions you set by hand are still saved and Tidy is still what rearranges them. The layout code is `static/layout.js` (tests: `node tests/layout_test.js`, `python tests/test_graph_layout.py`); `tests/render_check.py --synthetic --metrics` adds a generic fixture process, presses Tidy, prints the graph's width and height before and after, and checks the phase filters, Show retired, hand-placed positions and that nothing overlaps.
* **v3.5.0 (schema 7): process chain, inputs fed by another process.** An input can now say it is **fed by another process**: it is that process's output (a sheet pasted in, or read by external-link formulas from another workbook). Set it in the input's side panel (*Fed by another process* › **＋ Fed by another process…**, pick the process, then its output or step, optionally how it arrives; ✕ on the chip removes it), with `fed_by` / `from_process_id` + `from_node_id` on the source API, or with the MCP tool `link_input_to_process`. A process-fed input counts as upstream lineage next to its systems: its origin is resolved, it no longer counts as "unassigned" in the by-system rollup (it has its own *From another process* bucket), and the Sources view shows where it comes from. **Chain** (toolbar, or *Process chain ▸* in Overview) shows every process **collapsed** to one card, laid out left to right in dependency order with an arrow for each process that feeds another, so the dependency chain reads at a glance; processes not linked to others sit in a row below, and their source systems (SAP, TM1...) on the left (*Source systems* checkbox). **Click a card to expand it in place**: it opens into its own mini flowchart, and the arrow from the upstream process now runs from the exact output node to the exact input node it feeds. Click the frame header (▾) to collapse it again; **Expand all** / **Collapse all**; −/＋ and the % button zoom (wheel too) and fit; *Open ▸* or double-clicking a node opens it in the editor; *Shared inputs* draws dashed links between processes that read the same input. Expanded cards are remembered in the browser. Loops between processes are allowed but shown in red with a warning. In the **single-process editor**, each process that feeds this one appears as a purple dashed **upstream-process node** left of the input it feeds (like system nodes: derived, never stored, placed by Tidy, hidden with *Upstream processes* in the phase strip); double-click it to open that process at its output. Outputs and steps show *Feeds other processes* in their side panel. Links survive export / import, duplicate and backup restore (matched by process and node id, then by name); deleting either process removes the link. Layout code: `FlowLayout.chain` in `static/layout.js` (test: `node tests/chain_test.js`); tests: `python tests/test_process_chain.py`; `tests/render_check.py` checks the chain view collapsed, one expanded and all expanded, and the upstream nodes in the editor.
* **v3.6.0 (schema 8): drill-down sub-nodes and the Excel workbook map.** A node can contain **sub-nodes** (`parent_node_id`): the graph shows one level at a time, a node with sub-nodes has a stacked look and a **⤵ N** button, and double-clicking it (or *Open ▸* in its side panel) opens the level inside, with a breadcrumb bar (**↑ Up** or Esc goes back) and the nodes outside it that connect in shown faded. Edges into a closed node's sub-nodes are drawn dashed to the node itself (click to open), source systems too, and Tidy lays out the current level only. Deleting a node moves its sub-nodes up a level rather than deleting them. Edges carry a structured `data` object (shown as a *Data flow* section in the edge panel). `POST /api/projects/{id}/workbook-map` and the MCP tool **`apply_workbook_map`** take the JSON from the agent kit's `tools/map_workbook.py` and build one **Excel workbook node** at the top level, fed by **placeholder** inputs for its external sources (source systems, external links, Power Query sources, ODBC / OLE DB connections, files VBA opens, typed sheets: `source_system`, `owner`, `how_obtained`, `refresh` and `format` to fill from documentation with `update_node`), and inside it one sub-node per sheet, Power Query and VBA module, with edges recording the mechanism (VLOOKUP, INDEX/MATCH, XLOOKUP, SUMIFS / COUNTIFS, pivot, Power Query merge, VBA read / write), formula count, a redacted example and the lookup / criteria keys and returned / aggregated columns (structure only: never a figure). It is idempotent (matched on `map_id` + key; never overwrites a filled field or a person's title, marks what disappeared `map_stale` / `stale`), has `dry_run`, and can `adopt` existing nodes for a sheet instead of duplicating them. Export (`?parent=<id>` or `?levels=all` for Mermaid), import, duplicate and backup keep sub-nodes and edge data. Migration adds two columns and keeps a `pre-v8` backup. Tests: `python tests/test_workbook_map.py`.
* **v3.4.2** (schema still 6): fixes a blank screen with the toast "Could not reach the Flow KB server: Cannot read properties of undefined (reading 'label')" that happens when a browser keeps an old copy of `app.js` (a phone was still running the first release's script, which doesn't know the renamed `human_validation` type). The page now links `/app.js?v=<version>` and `/style.css?v=<version>`, the page and static files are sent with `Cache-Control: no-cache` (re-checked on each load, a cheap 304 when unchanged), unknown node types draw as a plain grey box instead of stopping the screen, a script/server version mismatch shows a reload hint, and the start-up error message now says "could not draw this screen" when the problem is not the network. `tests/render_check.py` opens every process headlessly (desktop and phone size) against a copy of a database. If a browser still shows the old screen, clear that site's data once (Chrome: Settings > Site settings > the site > Clear & reset).
* **Reusable mappings** (toolbar **Mappings**): a lookup, field mapping or join rule can be given a name, a kind, a rule and **labels** (tags), and attached to nodes in any number of processes. The library lists every mapping with its labels, where it is used and its latest **stale-mapping check** result (pass rate, unmapped keys). **Suggestions across processes** compares steps and inputs in different processes (similar names and descriptions, linked code and SQL, the same feeding source, mapping-like wording) and offers to create a mapping or add the step to an existing one. Nothing is attached until you confirm. Agents get the same through MCP (`list_mappings`, `find_mapping_candidates`, `create_mapping`, `attach_mapping`...).
* **Stale-mapping and accounting checks:** check nodes record runs as before. Attach a check node to a mapping with role *coverage check* and the mapping shows that check's latest run (stale / ok, pass rate, the failing keys). The agent kit (`agent-kit/`) builds these checks and the accounting checks.
* **Script naming convention:** scripts are named `process_` (pipelines that replicate or transform data), `check_` (permanent checks), `report_` (outputs and reports) and `verify_` (parallel-run verification). A code link whose file name does not start with the prefix of its node type (process, check, output / delivery, verification) shows a non-blocking warning.
* **Canvas:** add nodes from the toolbar or by double-clicking the background, drag them to move, and drag the **●** handle onto another node to connect them. Connections can have labels. **Delete** removes the selected item. Drag the background to pan and use the mouse wheel to zoom; **Fit** and **Tidy** are on the toolbar.
* **Node types:**

  | Node type | Shape and colour | Fields |
  |---|---|---|
  | **Input data** | blue | source system, how obtained, owner, format, refresh, access, notes |
  | **Process** | green | description, performed by, tool, time, manual Y/N, business rules, risk, notes |
  | **Output** | amber; this is the month-end artifact | location, format, frequency, consumers, effort, pain points, downstream, notes |
  | **Check** | violet hexagon; a permanent control | what it compares (a node) against another node or a reference (e.g. a GL range), tolerance, performed by, frequency. Can record runs |
  | **Verification** | dashed violet; temporary | what it verifies (an input being replaced, or an output), periods that must match (default 3), tolerance, method. Records parallel runs, is signed off, then archived |
  | **Human validation** | purple pill; formerly *Validator* | name, role, organisation, responsibility, email, phone, availability, validation tests, tolerance |
  | **Delivery** | teal; hangs off an output | what is delivered, channel, trigger, schedule, plus a list of recipients (people, teams, systems) |

  Responsibility is one of: walkthrough, validator, sign-off owner, SME or controls reviewer. Outputs without a delivery are tagged **no delivery** and listed in the Sources view and the Markdown checklist.
* **Data sources (input nodes).** Every input has a source record: kind (**Excel / manual**, **Moving to DB**, **DB connection**, **Eliminated**), provided by, upstream system, file name and location, frequency, manual hours per month, DB target, and the *replaces / replaced by* link between the old Excel input and its DB replacement. Inputs still on Excel get an **orange ring** on the canvas.
* **Sources view** (toolbar **Sources**) for one process or **all processes**: a summary bar (sources off Excel, hours still manual and saved, verifications running), and a sortable, filterable table with downstream reach (nodes / outputs), a **priority score** and the input verification's progress. Click a row to highlight the source's downstream path on the canvas (Esc clears). Rows have **Replace…** and **Eliminate…** actions.
  * Priority = 100 × (0.4 × hours/10 + 0.3 × downstream nodes/7 + 0.2 × downstream outputs/2 + 0.1 × has a DB target), each term capped at 1; only for sources still on Excel or moving. `priority_override` on the source wins.
* **Replacing an Excel source:** *Replace with DB connection…* adds a new DB input (phase *Automation*) that copies the Excel input's outgoing connections, sets the source to *Moving to DB*, and by default adds a **verification** comparing old Excel and new DB per period (`YYYYMM`). A failing period must be rerun and pass. Sign-off needs the required number of matching periods and no failing ones; signing off an input verification promotes the source to *DB connection* and retires the old Excel input. **Archive** hides a signed-off verification from the graph (results kept); **Reopen** undoes sign-off/archive. Only verification nodes can be signed off or archived (also enforced by database triggers).
* **Phase strip** (Discovery → Automation → Production) on the canvas shows the process as it is in each phase; *Show retired* brings back superseded inputs and archived verifications, which are summarised on a card. Each process also has a current phase.
* **Review log:** sign-off, archive, source and run changes are always logged to `lifecycle_events`. Calls made by an agent (header `X-FlowKB-Actor: <name>`, or `"actor"` in the body) are also logged for node/edge edits and are marked *proposed* until approved in **Review** (badge on the toolbar).
* **Editing:** type on the node title. Click **▸** on a node to edit its fields in place, or use the side panel. Everything autosaves.
* **Exports:**
  * **Markdown report** following template sections 0–6, with the Mermaid diagram and an auto-ticked checklist.
  * **Mermaid flowchart**.
  * **Process JSON**.
  * **Backup of all processes**.
* **Import** reads a process JSON or a backup and always creates new processes.
* **Search KB** searches across processes. Presets cover validators and contacts, sign-off owners, inputs by source system, manual steps, steps by tool, and artifacts.
* **SQL** is a read-only console. Queries run on a `mode=ro` connection with `query_only`, one statement per run. It includes CSV download.
* **Links on nodes** (schema 3): any node can carry typed links, shown as clickable chips in the side panel and counted by a 🔗 badge on the node:
  * kinds: **code**, **input file**, **reference file**, **validation file**, **output file**, **doc**, **other**;
  * each has a label, a URL or path, an optional period (`YYYYMM`) and notes;
  * code links can give a GitHub `owner/repo`, path and commit, and the app builds the GitHub link;
  * file links follow the client folder layout `Automated Processes/<process>/<YYYYMM>/reference|validation|input|output/…`. A plain path (not a URL) is copied to the clipboard on click.
* **Connection details on inputs:** platform (GCP BigQuery, SQL Server, Snowflake, Excel / file…), server / project, database / dataset, table / view and the **SQL** (shown as a code block); Excel inputs carry a file path / URL and sheet. **Never store credentials**: the app rejects passwords, keys, tokens, SAS signatures and `user:pass@` URLs in these fields, in links and in run details. Use a secrets manager and record only *where* the data lives.
* **Pass rates on checks and verifications:** each check / verification node shows a pass-rate badge, the last result and a strip of recent periods (green / red), with a trend (*improving*, *worsening*, *stable, passing*, *stable, failing*). Checks stay permanent (no sign-off).
* **Run details in the side panel** (check and verification nodes):
  * **Run history:** click any run to see its details.
  * **What was compared:** a left and a right side. Each names a node (click it to jump to and select that node) and the exact file or query used in that run, with sheet, modified time and hash. DB inputs show their connection details and SQL. The links recorded on that node for the same period are listed too.
  * **Summary:** rows compared, matched, mismatched, missing left, missing right, tolerance used, plus the run's message / error.
  * **Row-by-row comparison:** key, left, right, difference, result and a reason for each failed row. Filter *All* / *Failures only* (and by failure type in the large view), search, pagination, and **CSV download**. **Open large view** shows the same in a wide dialog.
  * **Record a run** manually from the panel; scripts and agents record runs with row results through the API or MCP.
* **Row caps, masking and key hashing** (schema 4):
  * **Server cap:** `record_run` (REST and MCP) stores at most `FLOWKB_MAX_RUN_ROWS` row results per run (default **5000**, 1 to 200,000). Failures are kept first. The counts still cover every row sent, and the run shows a *Truncated* notice (`rows_dropped`, `truncated`).
  * **Per-project masking:** process panel > **Row-result privacy** (or `get_project_settings` / `update_project_settings`). Choose value fields to mask (left, right, difference, reason) and whether to replace row keys with `row-<n>`. Masking happens on the server **before** rows are written, in `record_run`, import and duplicate, so a masked process never stores unmasked values. Turning masking on re-masks stored rows (optional); turning it off does not restore anything. Agents over MCP can add masking but not remove it (403).
  * **Hashed keys:** the agent kit can hash row keys locally (HMAC-SHA256, truncated, salt in an env var) and send `keys_hashed` / `key_hash_alg`; Flow shows *Keys hashed* on the run. Flow itself never sees the salt.
* **MCP server** at `/mcp` so agents can read and change everything without code changes (see [MCP server](#mcp-server)).
* **Seed data:** the example process *"Example – Month-end claims reconciliation"* is created on first run, with a delivery to Finance. It also shows a GCP BigQuery input with connection details and SQL replacing an Excel extract, code and file links, a parallel-run verification with row results (a failing first run, then passing reruns) and a check with five monthly runs including one failing month with row-level failures. All names are generic.

### Upgrading to schema 4 (and 3)

On first start after deploying this version, the database is upgraded in place to **schema 3**. Before changing anything it writes a backup next to the database (`data/flowkb.pre-v3-<timestamp>.db`). The upgrade is additive and idempotent: it adds the new run-detail columns to `check_runs` (all empty for existing runs) and the new tables `node_links` and `check_run_rows`, and recreates the views. Schema 4 adds `check_runs.rows_dropped`, `keys_hashed`, `key_hash_alg` and `masked`, and `projects.settings` (JSON, default `{}` = no masking), with the same backup-first, additive, idempotent upgrade (`data/flowkb.pre-v4-<timestamp>.db`). Nothing existing is changed or reseeded; the example project in an existing database does not get the new demo content. Schema 1 databases upgrade straight to 3. Project JSON exports include `node_links` and `check_run_rows`; older exports still import.

### Upgrading to schema 5 (reusable mappings, cross-process data inputs)

On first start after deploying this version the database is upgraded in place to **schema 5**. A backup is written first, next to the database (`flowkb.pre-v5-<timestamp>.db`), and the upgrade is additive and idempotent (running it again changes nothing and writes no second backup): new tables `canonical_sources`, `mappings`, `mapping_uses` and `mapping_dismissed`, new columns `sources.canonical_id` and `sources.match_separate`, and `schema_info.migrated_to_v5`. Upstream systems are part of schema 5: tables `systems`, `system_edges` and `source_origins`, column `sources.extract_method`, seven systems seeded once (`schema_info.systems_seeded`), and a one-time link of existing free-text `upstream_system` values that name a seeded system or its alias (`schema_info.origins_backfilled`; later edits are never re-guessed). A database that is already schema 5 from before these tables gets its own backup first (`flowkb.pre-systems-<timestamp>.db`). Existing processes, nodes, runs and links are untouched; the old `client` column stays in the database but is no longer shown. Tested on copies of schema 1, 2, 3 and 4 databases (rows and content intact, integrity check clean, second run a no-op).

### Upgrading to schema 6 (input maturity)

On first start after deploying this version the database is upgraded in place to **schema 6**. A backup is written first (`data/flowkb.pre-v6-<timestamp>.db`); the upgrade is additive and idempotent (a second start changes nothing and writes no second backup). It adds the stage columns to `sources` (`maturity` red / amber / green, `maturity_workbook`, `maturity_sheet`, `maturity_url`, `maturity_connection`, `maturity_system_id`, `maturity_changed_at`, `maturity_changed_by`; the green table is the existing `db_target`) and the `source_maturity_history` table, and backfills every existing source once: **red** by default, **green** where the source is already a DB connection, **amber** only where its file location (or its input node's location) names SharePoint. Nothing is guessed from free text. Each source gets a history row saying how its stage was set, and the counts are printed in the start-up log and kept in `schema_info.maturity_backfill_report`. Exports and imports carry the stage and its history (the system by name); copying a process *structure only* resets the stage to red and drops the locations.

### Upgrading to schema 7 (process chain)

On first start after deploying 3.5.0 the database is upgraded in place to **schema 7**. A backup is written first (`flowkb.pre-v7-<timestamp>.db` next to the database); the upgrade is additive and idempotent (a second start changes nothing and writes no second backup). It adds one table, `source_feeds` (`source_id` → `sources`, `from_project_id` → `projects`, both cascade on delete; `from_node_id` → the upstream output or step node, set to null if that node is deleted; `note`, `created_by`, timestamps; one row per input and upstream process), its indexes, and the view `v_process_feeds` (input, its process, upstream process and node, for SQL). No existing row is changed and nothing is inferred: links only exist once someone sets them. Tested on a copy of the live database (all counts and content unchanged, integrity check ok).

### Upgrading from schema 1

A schema 1 database (from before the source-migration release) is upgraded in place, straight to the current schema (`schema_info.schema_version`), with one backup written first (`data/flowkb.pre-v3-<timestamp>.db`; the v2-only release wrote `flowkb.pre-v2-…`). The upgrade is additive and idempotent: new columns and tables are added, every `validator` node becomes `human_validation` with all its fields and connections kept, and a source record is created for every existing input (classified *DB connection* when its format looks like SQL/view/table/DB/API, otherwise *Excel / manual*). The API still accepts `validator` as an alias for `human_validation`, and `v_validators` still works. Project JSON exports are now `version: 2`; version 1 exports still import.

## Security

* **No login, loopback only.** The browser UI and the JSON API have no authentication. Their only protection is that the app binds a loopback address (and exits if asked to bind anything else) and answers only to loopback `Host` names. Anyone with a shell on this computer can use it.
* State-changing API calls must be JSON (`415` otherwise), which forces a CORS preflight for cross-site requests.
* **No credentials in the knowledge base.** Connection details, SQL, file paths, links and run details are checked on save, and anything that looks like a password, key, token, SAS signature or `user:pass@` URL is rejected with a 400.
* **MCP** (`/mcp`) always needs a bearer token: `FLOWKB_MCP_TOKEN` if you set it (24+ characters; obvious placeholders such as `changeme` are refused at startup), otherwise a random token generated into `data/mcp-token` on first run (owner-only permissions, never printed). It is compared in constant time. Requests with an `Origin` header are refused unless listed in `FLOWKB_MCP_ALLOWED_ORIGINS`.

## Run locally

Requires Python 3.10+.

On macOS or Linux:

```bash
./start-local.sh
```

Or on another port:

```bash
./start-local.sh --port 8080
```

(`-p 8080` and `--port=8080` also work. If you don't pass a port, it uses `FLOWKB_PORT` when that is set, otherwise 5001.)

On Windows, from this folder in PowerShell:

```powershell
.\start-local.ps1
.\start-local.ps1 -Port 8080
.\start-local.ps1 -Port 8080 -Background
```

(`-p 8080` also works. If you don't pass a port, it uses `FLOWKB_PORT` when that is set, otherwise 5001.) `-Background` starts the app in a separate process, writes logs to your temp folder, and prints the PID. Stop a background instance with `.\stop-local.ps1` (see below).

If PowerShell refuses to run the script, use:

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
```

or, if you downloaded the file, unblock it once with `Unblock-File .\start-local.ps1`.

Or by hand: `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `python main.py`.
Open **http://127.0.0.1:5001** (or the port you chose). Setting `FLOWKB_HOST=0.0.0.0` (or any non-loopback address) makes it refuse to start, by design.

**Stop the app.** In the terminal where it is running, press Ctrl+C. If that terminal is gone, stop whatever is listening on the port (5001 by default):

```bash
kill $(lsof -ti tcp:5001)
```

Use the same port you started with, for example `tcp:8080`. If `lsof` is not installed, `fuser -k 5001/tcp` also stops whatever is listening on that port.

On Windows, run `.\stop-local.ps1` from this folder. It looks for whatever is listening on port 5001 (or `FLOWKB_PORT` / `-Port`) and only stops a Python `main.py` process that belongs to this Flow app folder. It prints the PID, name and command line first, and refuses anything else. The default is a graceful request (the closest Windows has to SIGTERM; a windowless console process may ignore it). `-Force` is a hard kill, the SIGKILL equivalent.

```powershell
.\stop-local.ps1
.\stop-local.ps1 -Port 8080
.\stop-local.ps1 -Force
.\stop-local.ps1 -WhatIf
```

To try the cross-process views with made-up data, load the generic sample into a fresh database:

```bash
FLOWKB_DB=/tmp/flow-demo/flowkb.db python sample_data.py
FLOWKB_DB=/tmp/flow-demo/flowkb.db python main.py
```

To bring processes over from another Flow KB, use **Export > Backup of all processes** there and **Import** here.

## Where the data lives

`data/flowkb.db` is a single SQLite file. It's created, with the seeded example project, on first run. Override the location with `FLOWKB_DB=/path/file.db`.

| Table | Columns |
|---|---|
| `projects` | id, client, name, description, meta (JSON: snapshot/scope/risks/next steps), source_project_id (the project it was seeded from), created_at, updated_at |
| `projects` (schema 2) | adds phase (`discovery`/`automation`/`production`), phase_changed_at |
| `nodes` | id, project_id, type (`input`/`process`/`output`/`check`/`verification`/`human_validation`/`delivery`), title, x, y, **data** (JSON with all fields), status (`active`/`signed_off`/`archived`/`superseded`), phase_from, phase_to, source_id, replaces_node_id, verifies_node_id, verifies_target, compares_node_id, against_node_id, against_ref, tolerance, signed_off_by, signed_off_by_node_id, signed_off_at, archived_at, created_at, updated_at |
| `sources` | one per input data source: name, source_kind, provided_by, provider_contact, upstream_system, file_name, file_location, frequency, manual_hours_month, baseline_hours_month, db_target, replaced_by_node_id, eliminated_reason, priority_override, notes |
| `projects` (schema 4) | adds settings (JSON: `mask_fields`, `mask_keys`) |
| `check_runs` | node_id (check or verification), period (`YYYYMM`), run_no, old_value, new_value, matched, superseded (an earlier run of the same period), summary, run_at, run_by |
| `check_runs` (schema 3) | adds the two sides compared: `left_`/`right_` + node_id, label, ref (file path / URL or the query used), sheet, hash, modified; key_label, value_label; rows_compared, rows_matched, rows_mismatched, missing_left, missing_right, tolerance_used; message (error / failure details) |
| `check_runs` (schema 4) | adds rows_dropped (rows cut by the server cap), keys_hashed, key_hash_alg, masked (which fields were masked before storage) |
| `check_run_rows` | run_id, seq, row_key, left_value, right_value, diff, status (`match`/`mismatch`/`missing_left`/`missing_right`), reason. Indexed by (run_id, seq) and (run_id, status, seq), so paging and failure filters stay fast with hundreds of thousands of rows (up to 200,000 per run) |
| `node_links` | project_id, node_id, kind (`code`/`input_file`/`reference_file`/`validation_file`/`output_file`/`doc`/`other`), label, url (URL or path), repo, repo_path, commit_sha, period, notes |
| `delivery_recipients` | node_id (delivery), recipient, recipient_kind, channel, address |
| `lifecycle_events` | project_id, node_id, source_id, event, detail (JSON), actor, review_state (empty for your own changes, `proposed` for agent changes, then `approved`), reviewed_by, reviewed_at, at |
| `schema_info` | key/value, including schema_version |
| `edges` | id, project_id, source_id, target_id, label, created_at, updated_at |

`nodes` also has indexed key columns copied from `data`: source_system, owner, format, refresh, performed_by, tool, manual, frequency, location, role, organisation, email, phone, responsibility.

Views: `v_nodes`, `v_inputs`, `v_processes`, `v_outputs`, `v_human_validation` (and `v_validators`, kept for old queries), `v_checks`, `v_verifications`, `v_edges`, `v_sources`, `v_source_systems`, `v_source_reach`, `v_outputs_missing_delivery`, `v_live_nodes` (active nodes only), `v_check_runs`, `v_review_queue`, `v_node_links`, `v_run_rows`, `v_run_failures` (failed rows with node, period and reason). Most include `client` and `project`.

### Example SQL

Run these in the in-app **SQL** console, or locally with `sqlite3 data/flowkb.db`.

```sql
-- Every validator / sign-off contact across all clients
SELECT client, project, name, role, responsibility, email, phone
FROM v_validators ORDER BY client, responsibility;

-- Which source systems feed our projects, and for which clients?
SELECT source_system, COUNT(*) AS inputs, GROUP_CONCAT(DISTINCT client) AS clients
FROM v_inputs GROUP BY source_system ORDER BY inputs DESC;

-- Manual steps and the time they take
SELECT client, project, step, performed_by, tool, json_extract(data, '$.time_taken') AS time_taken
FROM v_processes WHERE manual = 'Y';

-- Full lineage of one project
SELECT source_type, source, label, target_type, target FROM v_edges WHERE project LIKE '%claims%';

-- Reusable validation tests from earlier engagements
SELECT client, name, json_extract(data, '$.validation_tests') AS tests, json_extract(data, '$.tolerance') AS tolerance
FROM v_validators WHERE json_extract(data, '$.validation_tests') IS NOT NULL;

-- What is still on Excel, biggest manual effort first
SELECT client, project, name, source_kind, provided_by, upstream_system, manual_hours_month, downstream_nodes, priority
FROM v_sources WHERE source_kind IN ('manual_excel', 'pending') ORDER BY priority DESC;

-- Verifications and how far their parallel runs have got
SELECT client, project, verification, status, verifies_target, verifies, periods_run, failing_runs FROM v_verifications;

-- Outputs nobody receives yet
SELECT client, project, title FROM v_outputs_missing_delivery;

-- Which projects were seeded from which
SELECT p.client, p.name, s.name AS seeded_from FROM projects p LEFT JOIN projects s ON s.id = p.source_project_id;
```

## API (JSON; no login in this local build)

| Endpoint | Purpose |
|---|---|
| `GET/POST /api/projects` | list projects / create one. Body: `client`, `name`, `start_from` = `blank`/`skeleton`/`project`, `source_project_id`, `copy_mode` = `full`/`structure` |
| `GET/PATCH/DELETE /api/projects/{id}` | read, update or delete a project. `POST /api/projects/{id}/duplicate` copies it. `PUT /api/projects/{id}/layout` saves node positions |
| `POST /api/projects/{id}/nodes` | add a node. Use `GET/PATCH/DELETE /api/nodes/{id}` to read, change or remove it |
| `POST /api/projects/{id}/edges` | add an edge. Use `PATCH/DELETE /api/edges/{id}` to change or remove it |
| `GET /api/projects/{id}/export?format=json\|mermaid\|markdown[&download=1]` | export a project |
| `GET /api/export-all` | back up every project |
| `POST /api/import` | import a project JSON or backup |
| `GET /api/search?type=&q=&client=&field=&value=` | search across projects |
| `POST /api/sql` | read-only SQL |
| `GET/POST /api/projects/{id}/sources` | list a project's sources (with reach, priority and verification) / add one, which also creates its input node unless `create_node` is false |
| `GET/PATCH/DELETE /api/sources/{id}` | read, change or remove a source |
| `POST /api/sources/{id}/replace` | add the DB input that replaces an Excel source. Body: `db_target`, `with_verification` (default true), `required_periods`, `tolerance` |
| `POST /api/sources/{id}/eliminate` | mark a source eliminated. Body: `reason` |
| `GET /api/overview` | overview map data: every process collapsed, with shared inputs and their links, and the upstream systems and feeds behind them |
| `GET/POST /api/systems`, `GET/PATCH/DELETE /api/systems/{id or name}` | upstream systems (`DELETE` refuses while inputs are linked unless `?force=1`); `POST /api/systems/feeds` and `/api/systems/feeds/delete` (`{from, to, method}`, loops refused) |
| `GET /api/sources/{id}/maturity`, `PATCH /api/sources/{id}/maturity` | an input's red / amber / green stage with its location, next step and stage history; set it with `{stage, workbook, sheet, url, table, connection, system, note}` (anything omitted is left alone) |
| `GET /api/maturity`, `GET /api/maturity/summary` | inputs by stage (`?process_id=&stage=&system=&incomplete=1&include_eliminated=1&q=`) with counts; the summary alone by process, system and supplying team |
| `GET /api/process-chain` | the Chain view data: every process with counts and an inputs breakdown (`total`, `from_process`, `with_system`, `unresolved`) and its outputs, `links` between processes (with each fed input, from-output and note, and `cycle` when part of a loop), source systems with which process inputs they feed, `shared_inputs`, `cycles`, `orphans` and a summary |
| `POST /api/process-feeds`, `POST /api/sources/{id}/fed-by` | link an input to the process (and output or step) that feeds it: `{source_id \| input_node_id, from_process_id, from_node_id \| output_node_id, note, mode: add\|remove\|replace}`; the process can be left out when the node is given. Refuses its own process and nodes that are not outputs or steps of that process. Sources also accept `fed_by` (list of `{process_id, node_id, note}`, replaces) or `from_process_id` / `from_node_id` (null clears) on create and update; `GET /api/projects/{id}` returns each source's `fed_by` and the process's `feeds_out` |
| `GET /api/systems/rollup` | rollup by system (`?roots_only=1&include_eliminated=0&all=1`) |
| `POST /api/systems/link-sources` | bulk: `{source_ids \| node_ids \| group_ids, systems, mode: add\|replace\|remove, provided_by, provider_contact, extract_method}`; sources also accept `systems` and `extract_method` on create / update, and `POST /api/sources/{id}/replace` accepts `via_system` |
| `GET /api/source-usage` | data inputs ranked by usefulness (`?shared_only=1&include_eliminated=1&q=`); `POST /api/source-usage/confirm`, `POST /api/source-usage/unlink` and `PATCH /api/source-groups/{id}` confirm, split and rename matches |
| `GET/POST /api/mappings`, `GET/PATCH/DELETE /api/mappings/{id}` | mapping library (`?q=&label=&kind=&shared=`) and one mapping with where it is used and its stale-mapping check |
| `POST /api/mappings/{id}/uses`, `POST /api/mappings/{id}/detach`, `DELETE /api/mapping-uses/{id}` | attach a mapping to a node (role `use` or `coverage_check`) or detach it |
| `GET /api/mappings/candidates`, `POST /api/mappings/candidates/dismiss`, `GET /api/nodes/{id}/mapping-suggestions` | suggestions across processes |
| `/api/processes/...` | every `/api/projects/...` route is also served as `/api/processes/...` |
| `GET /api/projects/{id}/migration`, `GET /api/migration` | Sources-view data (summary, ranked sources, outputs without delivery) for one project / all projects |
| `GET/POST /api/nodes/{id}/runs` | list / record a check or verification run. Body: `period` (`YYYYMM`) and any of: `old_value` + `new_value`, `matched`, `rows` (list of `{key, left, right, status?, reason?, diff?}`; status is worked out from the tolerance when omitted), `tolerance`, `message` (or `error`), `summary`, `key_label`, `value_label`, the sides as `left` / `right` objects (`node_id`, `label`, `ref` or `path`/`url`/`query`, `sheet`, `hash`, `modified`) or flat `left_ref`, `right_node_id`…, count overrides (`rows_compared`, `rows_mismatched`…) when you only upload the failing rows, and `keys_hashed` / `key_hash_alg` when the keys were hashed before sending. The server stores at most `FLOWKB_MAX_RUN_ROWS` rows (failures first) and applies the project's masking before storing. `matched` defaults to *totals within tolerance and no failed rows* |
| `GET/DELETE /api/runs/{id}` | one run with both sides (node, connection details, links for that period), counts and message / delete it (the previous run of that period is restored) |
| `GET /api/runs/{id}/rows?status=all\|failures\|match\|mismatch\|missing_left\|missing_right&q=&offset=&limit=` | row results, paged (limit ≤ 1000) |
| `GET /api/runs/{id}/rows/csv?status=&q=[&download=1]` | row results as CSV |
| `GET/PATCH /api/projects/{id}/settings` | row-result privacy: `mask_fields` (list of `left`, `right`, `diff`, `reason`), `mask_keys`, `apply_to_existing`; returns the server's `max_run_rows`. A non-`user` actor (header `X-FlowKB-Actor`) cannot remove masking (403) |
| `GET/POST /api/nodes/{id}/links`, `PATCH/DELETE /api/links/{id}` | node links. Body: `kind`, `label`, `url` (URL or path), `repo`, `repo_path`, `commit_sha`, `period`, `notes` |
| `POST /api/nodes/{id}/signoff`, `/archive`, `/reopen` | verification lifecycle. Sign-off body: `signed_off_by`, optional `signed_off_by_node_id`, `note`. `PATCH` cannot change `status` |
| `POST /api/nodes/{id}/delivery` | add a delivery to an output. Body: `title`, `payload`, `channel`, `trigger`, `schedule`, `recipients` (list) |
| `GET/POST /api/nodes/{id}/recipients`, `PATCH/DELETE /api/recipients/{id}` | delivery recipients |
| `GET /api/projects/{id}/events`, `GET /api/events?review=proposed` | review log / review queue |
| `POST /api/events/{id}/approve`, `POST /api/projects/{id}/events/approve-all` | approve proposed changes |
| `GET /api/health` | app version and schema version |

Errors are JSON `{"error": "..."}` with 400 (bad input), 404, 409 (rule not met, e.g. sign-off without enough matching periods) or 415 (not JSON).

Scripted use (no login in this build; send JSON):

```bash
curl http://127.0.0.1:5001/api/projects
# agents: identify yourself so your changes land in the Review queue
curl -H 'Content-Type: application/json' -H 'X-FlowKB-Actor: my-agent' \
     -d '{"period":"202611","old_value":100,"new_value":100}' http://127.0.0.1:5001/api/nodes/<id>/runs
```

## MCP server

The app includes a remote **MCP server** (Streamable HTTP, JSON responses, stateless) at **`/mcp`**, built on the official [`mcp` Python SDK](https://github.com/modelcontextprotocol/python-sdk) (low-level `Server` + `StreamableHTTPSessionManager`, mounted in the same FastHTML app). Its tools call the same handlers as the REST API, so the rules, validation and credential checks are identical.

* **Endpoint:** `http://127.0.0.1:5001/mcp` (POST; GET returns 405 because server-sent event streams are not offered).
* **Auth:** header `Authorization: Bearer <token>`, where the token is `FLOWKB_MCP_TOKEN` or the contents of `data/mcp-token`. Without it, or with a wrong token: 401. A non-loopback `Host` header: 421.
* **Browser origins:** requests that send an `Origin` header are refused (403) unless the origin is listed in `FLOWKB_MCP_ALLOWED_ORIGINS` (comma-separated). Server-side agents don't send one.
* **Review queue:** every change made through MCP is logged as **proposed** in the review log (actor `mcp-agent`, or the `actor` argument, or the `X-FlowKB-Actor` header). Approve in the app (**Review**) or with `approve_event` / `approve_all_events`.
* **If the `mcp` package is missing** the app still starts, with MCP disabled.

**Connect an agent** (e.g. Grok Bot, Claude, Cursor): running on this machine, add an MCP server with URL `http://127.0.0.1:5001/mcp`, transport *Streamable HTTP*, and the header `Authorization: Bearer <token from data/mcp-token>`. Optionally add `X-FlowKB-Actor: <agent name>` so its changes are attributed in the review log. Test it with:

```bash
export FLOWKB_MCP_TOKEN="$(cat data/mcp-token)"
curl -s http://127.0.0.1:5001/mcp -H "Authorization: Bearer $FLOWKB_MCP_TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Recording a run with row results:

```json
{"name": "record_run", "arguments": {"node_id": "<check id>", "period": "202611", "tolerance": 1,
  "left":  {"node_id": "<GCP input id>", "ref": "SELECT … FROM finance_mart.vw_claims_paid WHERE paid_period = '202611'"},
  "right": {"node_id": "<Excel input id>", "ref": "Automated Processes/Claims reconciliation/202611/input/Claims extract.xlsx", "sheet": "Claims"},
  "rows": [{"key": "CLM-1", "left": 100, "right": 100}, {"key": "CLM-2", "left": 50, "right": 75, "reason": "late payment"}],
  "message": "1 of 2 claims differ"}}
```

Tools (86; the `*_process*` names are aliases of the `*_project*` ones and take `process_id`):

| Tool | Kind | What it does |
|---|---|---|
| `get_schema` | read | Node types and their fields, link kinds, row statuses, phases, source kinds and other allowed values. |
| `health` | read | App version and schema version. |
| `list_projects` | read | List all processes with node counts. |
| `get_project` | read | Full process: nodes, edges, sources, links, delivery recipients and check / verification run progress (pass rate, last result, trend). |
| `create_project` | write | Create a process, blank, from the starter skeleton, or from an earlier project. |
| `update_project` | write | Update a process's client, name, description, meta fields or phase. |
| `delete_project` | **destructive** | Delete a process and everything in it. |
| `duplicate_project` | write | Copy a process. |
| `get_project_settings` | read | Row-result privacy for a process: which value fields are masked before storage (left, right, diff, reason), whether row keys are masked, and the server's max stored rows per run (FLOWKB_MAX_RUN_ROWS). |
| `update_project_settings` | write | Change a process's row-result masking. |
| `create_node` | write | Add a node. |
| `get_node` | read | Read one node. |
| `update_node` | write | Change a node. |
| `delete_node` | **destructive** | Delete a node (its edges, links and runs go with it). |
| `create_edge` | write | Connect two nodes. |
| `update_edge` | write | Change an edge label. |
| `delete_edge` | **destructive** | Remove an edge. |
| `list_links` | read | Links on a node (code, input / reference / validation / output files, docs). |
| `add_link` | write | Add a typed link to a node. |
| `update_link` | write | Change a link. |
| `delete_link` | **destructive** | Remove a link. |
| `list_sources` | read | Data sources of a process with reach, priority and verification. |
| `get_source` | read | Read one data source. |
| `create_source` | write | Add a data source (and its input node unless create_node is false). |
| `update_source` | write | Change a data source. |
| `delete_source` | **destructive** | Delete a data source. |
| `replace_source` | write | Replace an Excel source with a DB connection: adds the DB input (copying its connections) and, by default, a verification comparing old and new per period. |
| `eliminate_source` | write | Mark a source as no longer needed. |
| `migration_status` | read | Data-source migration view: summary, ranked sources still on Excel, outputs without delivery. |
| `list_runs` | read | Runs of a check or verification with summaries and the pass-rate progress. |
| `record_run` | write | Record a check / verification run for a period. |
| `get_run` | read | One run: result, summary counts (compared, matched, mismatched, missing left / right, tolerance), message, and both sides with their node, connection details, exact file / query and links. |
| `get_run_rows` | read | Row-level results of a run, filtered and paged. |
| `delete_run` | **destructive** | Delete a run (the previous run of that period becomes current again). |
| `signoff_verification` | write | Sign off a verification (needs the required matching periods and no failing period). |
| `archive_verification` | write | Archive a signed-off verification (hidden from the graph, results kept). |
| `reopen_verification` | write | Reopen a signed-off or archived verification. |
| `add_delivery` | write | Add a delivery to an output node, with recipients. |
| `list_recipients` | read | Recipients of a delivery node. |
| `add_recipient` | write | Add a recipient to a delivery node. |
| `update_recipient` | write | Change a recipient. |
| `delete_recipient` | **destructive** | Remove a recipient. |
| `list_events` | read | Review log: lifecycle events of one process or all processes. |
| `approve_event` | write | Approve one proposed change. |
| `approve_all_events` | write | Approve every proposed change in a process. |
| `export_project` | read | Export a process as JSON, Mermaid or the Markdown report. |
| `export_all` | read | Backup of every process (JSON). |
| `import_project` | write | Import a process JSON export or a backup (always creates new processes). |
| `search` | read | Search nodes across processes. |
| `sql_query` | read | Read-only SQL (SELECT / WITH) against the knowledge base, e.g. |
| `list_source_usage` | read | Data inputs ranked by how useful they are: how many processes each feeds, downstream outputs and checks, current form (Excel / database / moving) and migration status. |
| `confirm_source_match` | write | Confirm that sources in different processes are the same data source (merging their groups). |
| `unlink_source_match` | write | Say a source is NOT the same as the group it was matched with (separate=true, default), or return it to automatic matching (separate=false). |
| `update_source_group` | write | Rename a confirmed data-source group or change its notes. |
| `get_process_overview` | read | Every process as one collapsed node with the data inputs that feed it (shared inputs appear once, linked to each process they feed), plus counts per process. |
| `list_systems` | read | Upstream systems (SAP, TM1, Cognos, Oracle EBS, Hyperion/HFM, Google BigQuery ...): kind, owning team, contact, what feeds them, what they feed, and how many input sheets (manual / automated) come from each. |
| `get_system` | read | One system with its by-team breakdown of the input sheets that come from it (directly or through a chain such as SAP -> BigQuery). |
| `create_system` | write | Add an upstream system. |
| `update_system` | write | Change a system's name, kind, owner, contact or aliases. |
| `delete_system` | **destructive** | Delete a system. |
| `connect_systems` | write | Record that one system feeds another (SAP feeds Google BigQuery). |
| `disconnect_systems` | **destructive** | Remove a feed between two systems. |
| `get_input_maturity` | read | An input's maturity (red = sheet in the reference Excel workbook, amber = standalone file on SharePoint, green = database table), where it lives, the next step and the stage history. `source_id` or the input `node_id`. |
| `set_input_maturity` | write | Move an input between stages and record where it lives (`workbook`, `sheet`, `url`, `table`, `connection`, `system`, `note`). Logged as proposed. |
| `list_input_maturity` | read | Inputs with stage and location plus counts overall and per process; filter by `process_id`, `stage`, `system`, `incomplete`. |
| `maturity_summary` | read | Counts and a progress percentage overall, per process, per upstream system and per supplying team. |
| `link_sources_to_systems` | write | Bulk: say which system(s) several inputs come from, and optionally their supplying team and extract method in the same call. |
| `get_process_chain` | read | The dependency chain between processes: which process's output feeds which process's input (with the exact nodes), counts and an inputs breakdown per process, upstream systems, shared inputs, loops and unlinked processes. Same data as the Chain view. |
| `link_input_to_process` | write | Say that an input is fed by another process's output (or remove / replace that). Args: `source_id` or `input_node_id`, `from_process_id` (optional when `from_node_id` is given), `from_node_id` (an output or step of that process), `note`, `mode` add / remove / replace. Proposed in the review queue. `create_source` / `update_source` also take `fed_by` or `from_process_id` + `from_node_id`. |
| `system_rollup` | read | Rollup by upstream system: for each system the number of input sheets that come from it (directly or via a chain), how many are manual Excel, moving, automated or eliminated, how many already go via a data warehouse, which processes they feed, and the breakdown by supplying team and extract method. |
| `list_mappings` | read | Library of reusable mappings (code / category lookups, field mappings, join rules). |
| `get_mapping` | read | One reusable mapping with its uses and stale-mapping check status. |
| `create_mapping` | write | Create a labelled reusable mapping and optionally attach it to nodes (any process) and to the check node that tests it for stale / unmapped keys. |
| `update_mapping` | write | Change a mapping: name, kind, text, labels (replace) or add_labels / remove_labels. |
| `delete_mapping` | **destructive** | Delete a mapping from the library (its attachments go with it). |
| `attach_mapping` | write | Attach an existing mapping to a node (reuse). |
| `detach_mapping` | **destructive** | Remove a mapping from a node. |
| `find_mapping_candidates` | read | Find reusable-mapping candidates. |
| `list_processes` | read | List all processes with node counts. |
| `get_process` | read | Full process: nodes, edges, sources, links, delivery recipients and check / verification run progress (pass rate, last result, trend). |
| `create_process` | write | Create a process, blank, from the starter skeleton, or from an earlier project. |
| `update_process` | write | Update a process's client, name, description, meta fields or phase. |
| `delete_process` | **destructive** | Delete a process and everything in it. |
| `duplicate_process` | write | Copy a process. |
| `get_process_settings` | read | Row-result privacy for a process: which value fields are masked before storage (left, right, diff, reason), whether row keys are masked, and the server's max stored rows per run (FLOWKB_MAX_RUN_ROWS). |
| `update_process_settings` | write | Change a process's row-result masking. |

## Files

| File | Purpose |
|---|---|
| `main.py` | FastHTML app (no login, loopback only): pages, API routes, `/mcp`, `serve()` on 127.0.0.1:5001 |
| `agent-kit/` | the GitHub Copilot Excel-decomposer kit for client repos (agent, skills, setup scripts, verification template). |
| `flowkb_core.py` | schema, seed data, handlers, Markdown/Mermaid/JSON exports. Uses stdlib `sqlite3` |
| `flowkb_maturity.py` | input maturity (red/amber/green): set/get handlers, stage history, per-process and overall summaries |
| `flowkb_chain.py` | the process chain (schema 7): which process feeds which, loops, unlinked processes; `GET /api/process-chain` and the MCP `get_process_chain` |
| `mcp_server.py` | the MCP server at `/mcp`: tool definitions, bearer-token check, mapping onto the core handlers |
| `static/app.js`, `static/style.css` | the canvas UI (vanilla JS/SVG) |
| `static/layout.js` | pure layout functions (`FlowLayout.compute` for a process, `FlowLayout.chain` for the Chain view), tested with node |
| `tests/test_maturity.py` | schema-6 migration, backfill, API, MCP and kit-allowlist tests (`python tests/test_maturity.py`) |
| `tests/test_process_chain.py`, `tests/chain_test.js` | schema-7 migration, process-fed inputs (API, MCP, review queue, rollup, export / import), chain data and layout |
| `requirements.txt` | `python-fasthtml`, `mcp` |
| `sample_data.py` | generic, made-up multi-process sample data for a fresh database |
| `start-local.sh` | macOS/Linux: creates the venv, installs requirements and starts the app (`--port` / `-p` to choose the port, default 5001 or `FLOWKB_PORT`) |
| `start-local.ps1` | Windows: same as `start-local.sh`, with `-Port` / `-p` and an optional `-Background` mode that writes logs to your temp folder |
| `stop-local.ps1` | Windows: stops the Flow KB `python main.py` process listening on port 5001 (or `FLOWKB_PORT` / `-Port`), with an optional `-Force` hard kill |
| `.gitignore` | excludes `data/`, env files, databases and the venv |
| `data/` | created at runtime: `flowkb.db`, pre-upgrade backups and `mcp-token` (never commit it) |
