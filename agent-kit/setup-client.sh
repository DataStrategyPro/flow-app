#!/usr/bin/env bash
# Set up a client automation repo with the Flow agent kit (Linux, macOS, Git Bash, WSL).
# Copies .github (agent, instructions, skills), .vscode/mcp.json, .mcp.json, .gitignore block, folder scaffold, tools and
# templates; writes flow.project.json; verifies the Flow MCP connection and the Flow process. The token is never printed.
#
# List process ids: ./setup-client.sh --flow-url URL --list-processes   (--list-projects still works)
# Usage: ./setup-client.sh --repo PATH --flow-url URL --process-id N --process "Process Name" \
#          [--period YYYYMM] [--process-name NAME] [--slug slug] [--force] [--skip-verify]
#          (--project-id and --project-name are accepted as aliases of --process-id and --process-name)
#          [--remove-old-prompts]   (delete the kit's old .github/prompts/*.prompt.md; the skills replace them)
# Env:   FLOWKB_MCP_TOKEN must be set (not passed as an argument).
set -euo pipefail

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TPL="$KIT/template"
REPO=""; FLOW_URL=""; PROJECT_ID=""; PROCESS=""; PERIOD="$(date +%Y%m)"; PNAME=""; CLIENT=""; SLUG=""; FORCE=0; SKIP=0; LIST=0; RMPROMPTS=0

die()  { echo "ERROR: $*" >&2; exit 1; }
warn() { echo "WARN:  $*" >&2; }
info() { echo "       $*"; }
usage(){ sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:-}"; shift 2;;
    --flow-url) FLOW_URL="${2:-}"; shift 2;;
    --process-id|--project-id) PROJECT_ID="${2:-}"; shift 2;;
    --process) PROCESS="${2:-}"; shift 2;;
    --period) PERIOD="${2:-}"; shift 2;;
    --process-name|--project-name) PNAME="${2:-}"; shift 2;;
    --client-label) warn "--client-label is no longer used (Flow is deployed for one client); ignored."; shift 2;;
    --slug) SLUG="${2:-}"; shift 2;;
    --force) FORCE=1; shift;;
    --remove-old-prompts) RMPROMPTS=1; shift;;
    --skip-verify) SKIP=1; shift;;
    --list-processes|--list-projects) LIST=1; shift;;
    --token|--token=*) die "Never pass the token as an argument. Set env var FLOWKB_MCP_TOKEN.";;
    -h|--help) usage 0;;
    *) die "Unknown argument: $1 (see --help)";;
  esac
done

if [ "$LIST" -eq 1 ]; then [ -n "$FLOW_URL" ] || usage 1
else [ -n "$REPO" ] && [ -n "$FLOW_URL" ] && [ -n "$PROJECT_ID" ] && [ -n "$PROCESS" ] || usage 1
  [[ "$PROJECT_ID" =~ ^[1-9][0-9]*$ ]] || die "--process-id must be a positive integer"
fi
[[ "$PERIOD" =~ ^[0-9]{6}$ ]] || die "--period must be YYYYMM"
[[ "$PROCESS" != *[/\\:*?\"\<\>\|]* ]] || die "--process contains characters not allowed in folder names"
[[ "$FLOW_URL" =~ ^https?:// ]] || die "--flow-url must start with http:// or https://"
if [[ "$FLOW_URL" == http://* ]] && [[ ! "$FLOW_URL" =~ ^http://(127\.0\.0\.1|localhost)(:|/|$) ]]; then
  die "Plain http is only allowed for 127.0.0.1 / localhost. Use https for any other host."
fi
FLOW_URL="${FLOW_URL%/}"; case "$FLOW_URL" in */mcp) ;; *) FLOW_URL="$FLOW_URL/mcp";; esac
if [ "$LIST" -eq 0 ]; then
  [ -n "$SLUG" ] || SLUG="$(printf '%s' "$PROCESS" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9]+/_/g; s/^_+|_+$//g')"
  [ -n "$SLUG" ] || die "Could not derive a slug from the process name; pass --slug"
fi
[ -d "$TPL" ] || die "Kit template folder not found: $TPL"

# ---- 1. verify Flow (before touching the repo) -----------------------------------------------------------------------
extract() {  # extract <mode>  (stdin: JSON text). modes: srv iserr text pid pname pclient. Uses jq, else python.
  local mode="$1"
  if command -v jq >/dev/null 2>&1; then
    case "$mode" in
      srv) jq -r '.result.serverInfo.name // ""';;
      iserr) jq -r '.result.isError // false';;
      text) jq -r '.result.content[0].text // ""';;
      pid) jq -r '.id // ""';;
      pname) jq -r '.name // ""';;
      pclient) jq -r '.client // ""';;
      plist) jq -r '.result.content[0].text | fromjson | .[] | "\(.id)\t\(.name)"';;
    esac
  else
    local py; py="$(command -v python3 || command -v python || true)"
    [ -n "$py" ] || die "Need jq or Python to read Flow's responses (or use --skip-verify)"
    "$py" -c '
import json, sys
m = sys.argv[1]; d = json.load(sys.stdin)
r = d.get("result", {}) if "result" in d or "error" in d else d
if m == "srv": print((r.get("serverInfo") or {}).get("name", ""))
elif m == "iserr": print(str(bool(r.get("isError", False))).lower())
elif m == "text": print((r.get("content") or [{}])[0].get("text", ""))
elif m == "plist":
    for p in json.loads((r.get("content") or [{}])[0].get("text", "[]")): print("%s\t%s" % (p.get("id"), p.get("name")))
else: print(d.get({"pid": "id", "pname": "name", "pclient": "client"}[m], "") or "")
' "$mode"
  fi
}
mcp_post() {  # mcp_post <json body>  -> prints response body; token goes via curl config on stdin, never argv
  printf 'header = "Authorization: Bearer %s"\n' "$FLOWKB_MCP_TOKEN" | \
    curl -sS --max-time 30 -K - -X POST "$FLOW_URL" \
      -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
      -H "X-FlowKB-Actor: agent-kit-setup" -w '\n%{http_code}' --data "$1"
}
FLOW_PNAME=""; FLOW_CLIENT=""
if [ "$LIST" -eq 1 ]; then
  [ -n "${FLOWKB_MCP_TOKEN:-}" ] || die "Env var FLOWKB_MCP_TOKEN is not set."
  OUT="$(mcp_post '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_projects","arguments":{}}}')" || die "Could not reach $FLOW_URL"
  CODE="${OUT##*$'\n'}"; BODY="${OUT%$'\n'*}"
  [ "$CODE" = "200" ] || die "list processes failed: HTTP $CODE (401 = wrong token, 404 = MCP not enabled)"
  printf 'ID\tPROCESS NAME\n'; printf '%s' "$BODY" | extract plist
  exit 0
fi
if [ "$SKIP" -eq 0 ]; then
  [ -n "${FLOWKB_MCP_TOKEN:-}" ] || die "Env var FLOWKB_MCP_TOKEN is not set. Set it (see SETUP.md), or pass --skip-verify with --process-name."
  command -v curl >/dev/null 2>&1 || die "curl is required to verify the connection (or use --skip-verify)"
  echo "Verifying Flow MCP at $FLOW_URL ..."
  OUT="$(mcp_post '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"agent-kit-setup","version":"1"}}}')" || die "Could not reach $FLOW_URL"
  CODE="${OUT##*$'\n'}"; BODY="${OUT%$'\n'*}"
  case "$CODE" in
    200) ;;
    401) die "401: the token was rejected. Check FLOWKB_MCP_TOKEN matches the Flow instance's token.";;
    404) die "404: MCP is not enabled at $FLOW_URL (is FLOWKB_MCP_TOKEN set on the Flow server, and the URL right?)";;
    *)   die "initialize failed: HTTP $CODE";;
  esac
  SRV="$(printf '%s' "$BODY" | extract srv || true)"
  [ -n "$SRV" ] && [ "$SRV" != "null" ] || die "Unexpected initialize response (is this a Flow KB MCP endpoint?)"
  info "initialize OK: server '$SRV'"
  OUT="$(mcp_post "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"get_project\",\"arguments\":{\"project_id\":$PROJECT_ID}}}")" || die "get_project call failed (reading the process)"
  CODE="${OUT##*$'\n'}"; BODY="${OUT%$'\n'*}"
  [ "$CODE" = "200" ] || die "reading the process failed: HTTP $CODE"
  ISERR="$(printf '%s' "$BODY" | extract iserr || echo "?")"
  [ "$ISERR" = "false" ] || die "Flow says: $(printf '%s' "$BODY" | extract text | head -c 300). Check --process-id."
  PJ="$(printf '%s' "$BODY" | extract text)"
  GOT_ID="$(printf '%s' "$PJ" | extract pid)"; FLOW_PNAME="$(printf '%s' "$PJ" | extract pname)"; FLOW_CLIENT="$(printf '%s' "$PJ" | extract pclient)"
  [ "$GOT_ID" = "$PROJECT_ID" ] || die "Flow returned process id '$GOT_ID', expected $PROJECT_ID"
  info "Flow process OK: id $GOT_ID, name \"$FLOW_PNAME\""
  if [ -n "$PNAME" ] && [ "$(printf '%s' "$PNAME" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "$FLOW_PNAME" | tr '[:upper:]' '[:lower:]')" ]; then
    die "--process-name \"$PNAME\" does not match Flow's name \"$FLOW_PNAME\" for process $PROJECT_ID. Wrong process id?"
  fi
  [ -n "$PNAME" ] || PNAME="$FLOW_PNAME"
else
  [ -n "$PNAME" ] || die "--skip-verify needs --process-name (the agent will still verify it at start-up)"
  warn "Skipping Flow verification; the agent verifies the Flow process id and name at every start-up."
fi

# ---- 2. repo ---------------------------------------------------------------------------------------------------------
if [ ! -d "$REPO" ]; then
  warn "Repo folder does not exist; creating it and running git init."
  mkdir -p "$REPO"; (cd "$REPO" && git init -q) || warn "git init failed"
fi
REPO="$(cd "$REPO" && pwd)"
[ -d "$REPO/.git" ] || warn "$REPO is not a git repo (the .gitignore protection only works inside one)."
[ "$REPO" != "$KIT" ] && [[ "$REPO" != "$TPL"* ]] || die "Target repo must not be the kit itself"
echo "Setting up $REPO"

copied=0; skipped=0
put() {  # put <src> <dst-rel> : copy a file unless it exists (unless --force)
  local src="$1" dst="$REPO/$2"
  mkdir -p "$(dirname "$dst")"
  if [ -e "$dst" ] && [ "$FORCE" -eq 0 ]; then
    if cmp -s "$src" "$dst"; then :; else warn "exists, kept: $2 (use --force to overwrite)"; skipped=$((skipped+1)); fi
    return
  fi
  cp "$src" "$dst"; copied=$((copied+1))
}
sub_url() { sed "s#__FLOW_MCP_URL__#$FLOW_URL#g" "$1" > "$2"; }

# static kit files
for f in .github/agents/excel-decomposer.agent.md .github/instructions/sql.instructions.md .github/instructions/python.instructions.md \
         .github/skills/decompose-workbook/SKILL.md .github/skills/replicate-input/SKILL.md .github/skills/run-verification/SKILL.md \
         .github/skills/scaffold-period/SKILL.md .github/skills/flow-status/SKILL.md .github/skills/build-checks/SKILL.md \
         tools/profile_workbook.py tools/requirements.txt tests/verification/verify_template.py \
         tools/checks/check_common.py tools/checks/check_accounting.py tools/checks/check_mapping_coverage.py tools/checks/check_template.py \
         src/README.md sql/README.md tests/verification/README.md; do
  put "$TPL/$f" "$f"
done
# Older kit versions shipped the same five workflows as prompt files. Skills replace them; prompt files are ignored by the
# Copilot harness and the Local harness that reads them is removed in February 2027.
for w in decompose-workbook replicate-input run-verification scaffold-period flow-status; do
  old="$REPO/.github/prompts/$w.prompt.md"
  if [ -e "$old" ]; then
    if [ "$RMPROMPTS" -eq 1 ]; then rm -f "$old"; info "removed old prompt file .github/prompts/$w.prompt.md (replaced by the $w skill)"
    else warn "old prompt file .github/prompts/$w.prompt.md found: the $w skill replaces it. Delete it (or re-run with --remove-old-prompts)."; fi
  fi
done
# copilot-instructions.md: never clobber a client's own file
if [ -e "$REPO/.github/copilot-instructions.md" ] && [ "$FORCE" -eq 0 ] && ! cmp -s "$TPL/.github/copilot-instructions.md" "$REPO/.github/copilot-instructions.md"; then
  mkdir -p "$REPO/.github"; cp "$TPL/.github/copilot-instructions.md" "$REPO/.github/copilot-instructions.flow-kit.md"
  warn "Existing .github/copilot-instructions.md kept. Merge the kit rules from .github/copilot-instructions.flow-kit.md into it, then delete that file."
else put "$TPL/.github/copilot-instructions.md" ".github/copilot-instructions.md"; fi
# MCP config (URL substituted); keep existing files so other servers are not lost
for f in .mcp.json .vscode/mcp.json docs/github-coding-agent-mcp.json; do
  tmp="$(mktemp)"; sub_url "$TPL/$f" "$tmp"
  if [ -e "$REPO/$f" ] && [ "$FORCE" -eq 0 ] && ! cmp -s "$tmp" "$REPO/$f"; then
    warn "exists, kept: $f. Merge the 'flowKb' server from $TPL/$f by hand (URL $FLOW_URL)."; skipped=$((skipped+1))
  elif [ -e "$REPO/$f" ] && cmp -s "$tmp" "$REPO/$f"; then :
  else mkdir -p "$(dirname "$REPO/$f")"; cp "$tmp" "$REPO/$f"; copied=$((copied+1)); fi
  rm -f "$tmp"
done
# docs/WORKING_LOG.md and README stubs: never overwritten (they hold history)
[ -e "$REPO/docs/WORKING_LOG.md" ] || { mkdir -p "$REPO/docs"; cp "$TPL/docs/WORKING_LOG.md" "$REPO/docs/WORKING_LOG.md"; }
[ -e "$REPO/Automated Processes/README.md" ] || { mkdir -p "$REPO/Automated Processes"; cp "$TPL/Automated Processes/README.md" "$REPO/Automated Processes/README.md"; }
mkdir -p "$REPO/Automated Processes/_EXAMPLE Process"; cp -n "$TPL/Automated Processes/_EXAMPLE Process/README.md" "$REPO/Automated Processes/_EXAMPLE Process/README.md" 2>/dev/null || true
cp -rn "$TPL/Automated Processes/_EXAMPLE Process/202601" "$REPO/Automated Processes/_EXAMPLE Process/" 2>/dev/null || true

# scaffold: process / period / four folders (+ archive) with README stubs
PDIR="Automated Processes/$PROCESS/$PERIOD"
EX="$TPL/Automated Processes/_EXAMPLE Process/202601"
for d in reference validation input output output/archive; do
  mkdir -p "$REPO/$PDIR/$d"; [ -e "$REPO/$PDIR/$d/README.md" ] || cp "$EX/$d/README.md" "$REPO/$PDIR/$d/README.md"
done
[ -e "$REPO/$PDIR/README.md" ] || cp "$EX/README.md" "$REPO/$PDIR/README.md"
mkdir -p "$REPO/src/$SLUG" "$REPO/sql/$SLUG/mappings" "$REPO/tests/verification/$SLUG"
for d in "src/$SLUG" "sql/$SLUG/mappings" "tests/verification/$SLUG"; do [ -e "$REPO/$d/.gitkeep" ] || : > "$REPO/$d/.gitkeep"; done

# .gitignore: managed block (replace on --force, append otherwise)
BEGIN='# >>> flow-agent-kit'; END='# <<< flow-agent-kit'
GI="$REPO/.gitignore"; touch "$GI"
if grep -qF "$BEGIN" "$GI"; then
  if [ "$FORCE" -eq 1 ]; then
    awk -v b="$BEGIN" -v e="$END" 'index($0,b){skip=1} !skip{print} index($0,e){skip=0}' "$GI" > "$GI.tmp" && mv "$GI.tmp" "$GI"
    { [ -s "$GI" ] && echo; cat "$TPL/gitignore.block"; } >> "$GI"; info ".gitignore: managed block refreshed"
  else info ".gitignore: managed block already present"; fi
else
  { [ -s "$GI" ] && echo; cat "$TPL/gitignore.block"; } >> "$GI"; info ".gitignore: managed block added"
fi

# flow.project.json (always regenerated from the verified values, unless it exists and --force is not set)
FP="$REPO/flow.project.json"
if [ -e "$FP" ] && [ "$FORCE" -eq 0 ]; then
  warn "exists, kept: flow.project.json (use --force to regenerate). Check it matches: Flow process $PROJECT_ID, process \"$PROCESS\"."
else
  esc() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
  sed -e "s#\"__PROCESS_ID__\"#$PROJECT_ID#" -e "s#__FLOW_MCP_URL__#$FLOW_URL#" \
      -e "s#__FLOW_PROCESS_NAME__#$(esc "$PNAME" | sed 's/[#&]/\\&/g')#" \
      -e "s#__PROCESS_NAME__#$(esc "$PROCESS" | sed 's/[#&]/\\&/g')#" -e "s#__PROCESS_SLUG__#$SLUG#" -e "s#__PERIOD__#$PERIOD#g" \
      "$TPL/flow.project.json" > "$FP"
  copied=$((copied+1))
fi

# ---- 3. checks -------------------------------------------------------------------------------------------------------
PY="$(command -v python3 || command -v python || true)"
if [ -n "$PY" ]; then
  "$PY" -c "import json,sys; json.load(open(sys.argv[1]))" "$FP" || die "flow.project.json is not valid JSON"
  for f in .mcp.json .vscode/mcp.json; do "$PY" -c "import json,sys; json.load(open(sys.argv[1]))" "$REPO/$f" || die "$f is not valid JSON"; done
fi
if [ -d "$REPO/.git" ]; then
  if (cd "$REPO" && git check-ignore -q "$PDIR/reference/test.xlsx" && git check-ignore -q "$PDIR/input/test.csv"); then
    info "gitignore check OK: client data files under '$PDIR' are ignored"
  else warn "gitignore check FAILED: data files under '$PDIR' would not be ignored. Fix .gitignore before adding data."; fi
fi
[ -n "$PY" ] || warn "Python not found: install Python 3.10+ for the profiler and verification scripts (pip install -r tools/requirements.txt)."
[ -n "${FLOWKB_MCP_TOKEN:-}" ] || warn "FLOWKB_MCP_TOKEN is not set in this shell. VS Code must be started from an environment that has it."
grep -rIl --exclude-dir=.git -E "Bearer [A-Za-z0-9._-]{16,}" "$REPO" 2>/dev/null | head -1 | grep -q . && warn "A literal bearer token appears in the repo. Remove it." || true

cat <<EOF_DONE

Done: $copied file(s) written, $skipped kept. Nothing was committed.
  Flow:     $FLOW_URL  | Flow process $PROJECT_ID "${PNAME}"
  Process:  "$PROCESS" (slug $SLUG), period $PERIOD
Next:
  1. Put the original workbook and any notes in:  $PDIR/reference/
  2. (once) pip install -r tools/requirements.txt
  3. Open the repo in VS Code (started from a shell where FLOWKB_MCP_TOKEN is set), start the flowKb MCP server
     (Chat > Customizations > MCP Servers), choose agent 'excel-decomposer' and run /decompose-workbook (an agent skill; type / in chat).
  4. Review .gitignore and 'git status' before the first commit.
EOF_DONE
