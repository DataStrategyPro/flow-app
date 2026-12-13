#!/usr/bin/env bash
# Point a process repo at a Flow process and an external data folder (Linux, macOS, Git Bash, WSL).
# Default: writes only flow.project.json in the repo (the pointer). Period folders are created under the
# data root, never in the repo. The Copilot agent, skills, tools and src/sql/tests folders are NOT copied
# unless you pass --scaffold. Verifies the Flow MCP connection and the Flow process. The token is never printed.
#
# List process ids: ./setup-client.sh --flow-url URL --list-processes   (--list-projects still works)
# Usage: ./setup-client.sh --repo PATH --flow-url URL --process-id N --process "Process Name" \
#          --data-root PATH [--period YYYYMM] [--process-name NAME] [--slug slug] [--force] [--skip-verify]
#          (--project-id and --project-name are accepted as aliases of --process-id and --process-name)
#          [--create-data-root] [--yes|--non-interactive] [--scaffold]
#          [--remove-old-prompts]   (with --scaffold: delete the kit's old .github/prompts/*.prompt.md)
#          --data-root: folder, outside the repo, where client data is read and written (a OneDrive-mapped
#          SharePoint root, etc.). '~', $VAR, ${VAR} and %VAR% are expanded; the text you give is saved as
#          paths.data_root in flow.project.json, so prefer e.g. '%OneDrive%/Site/Automated Processes' or set
#          FLOWKB_DATA_ROOT per machine. If --data-root is omitted, FLOWKB_DATA_ROOT (or DATA_ROOT) is used;
#          otherwise setup asks in a terminal, or exits when --yes is set and no path is available.
#          A missing data root is not created silently (an unsynced OneDrive folder would become a stray local copy):
#          add --create-data-root, or answer yes at the prompt.
#          Layout under it: <data-root>/<process>/<YYYYMM>/{reference,input,output,output/archive,validation}.
#          --scaffold: also copy the kit into the repo (agent, skills, tools, .gitignore, src/sql/tests) and
#          allow an in-repo data root (default "Automated Processes", gitignored).
# Env:   FLOWKB_MCP_TOKEN must be set (not passed as an argument). FLOWKB_DATA_ROOT (or DATA_ROOT) overrides
#        paths.data_root at run time, and is used as the data root when --data-root is omitted.
set -euo pipefail

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TPL="$KIT/template"
REPO=""; FLOW_URL=""; PROJECT_ID=""; PROCESS=""; PERIOD="$(date +%Y%m)"; PNAME=""; CLIENT=""; SLUG=""; FORCE=0; SKIP=0; LIST=0; RMPROMPTS=0; DATA_ROOT_ARG=""; DATA_ROOT_SET=0; NONINT=0; CREATE_ROOT=0; SCAFFOLD=0

die()  { echo "ERROR: $*" >&2; exit 1; }
warn() { echo "WARN:  $*" >&2; }
info() { echo "       $*"; }
usage(){ sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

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
    --data-root) [ $# -ge 2 ] || die "--data-root needs a path"; DATA_ROOT_ARG="$2"; DATA_ROOT_SET=1; shift 2;;
    --data-root=*) DATA_ROOT_ARG="${1#--data-root=}"; DATA_ROOT_SET=1; shift;;
    --create-data-root) CREATE_ROOT=1; shift;;
    --scaffold) SCAFFOLD=1; shift;;
    --yes|-y|--non-interactive) NONINT=1; shift;;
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

# ---- data root: inside the repo (default, "Automated Processes") or an external folder (e.g. OneDrive-mapped SharePoint) ----
DEFAULT_ROOT="Automated Processes"
re_win='^[A-Za-z]:[\\/]'
is_win_abs() { [[ "$1" =~ $re_win ]] || [[ "$1" == '\\'* ]]; }
expand_root() {   # ~, ${VAR}, $VAR and %VAR% -> value. An unset variable is an error, never a literal folder name.
  local s="$1" n=0 m name val up r1 r2 r3
  r1='\$\{([A-Za-z_][A-Za-z0-9_]*)\}'; r2='\$([A-Za-z_][A-Za-z0-9_]*)'; r3='%([A-Za-z_][A-Za-z0-9_]*)%'
  case "$s" in "~") s="$HOME";; "~/"*|"~\\"*) s="$HOME${s:1}";; esac
  while [ "$n" -lt 10 ]; do
    n=$((n+1))
    if [[ "$s" =~ $r1 ]]; then :; elif [[ "$s" =~ $r2 ]]; then :; elif [[ "$s" =~ $r3 ]]; then :; else break; fi
    m="${BASH_REMATCH[0]}"; name="${BASH_REMATCH[1]}"
    val="${!name-}"
    if [ -z "$val" ]; then up="$(printf '%s' "$name" | tr 'a-z' 'A-Z')"; val="${!up-}"; fi
    [ -n "$val" ] || die "--data-root uses environment variable '$name', which is not set in this shell"
    s="${s%%"$m"*}${val}${s#*"$m"}"
  done
  printf '%s' "$s"
}
norm_abs() {      # lexical normalisation of an absolute path (resolves . and ..)
  local IFS=/ part; local -a out=(); set -f
  for part in $1; do
    case "$part" in ""|.) ;; ..) [ "${#out[@]}" -gt 0 ] && out=("${out[@]:0:${#out[@]}-1}");; *) out+=("$part");; esac
  done
  set +f
  printf '/%s' "${out[@]}" | sed 's#^//*$#/#'
}
under() { [ "$1" = "$2" ] || [[ "$1" == "$2"/* ]]; }   # under <path> <dir>
awk_subst() {     # awk_subst <from> <to>: literal replace on stdin (no regex, no & or backslash surprises)
  F="$1" T="$2" awk 'BEGIN{f=ENVIRON["F"];t=ENVIRON["T"]} {s=$0;o="";while((i=index(s,f))>0){o=o substr(s,1,i-1) t;s=substr(s,i+length(f))} print o s}'
}
json_data_root() { # json_data_root <file>: the paths.data_root string from an existing flow.project.json
  local PYX; PYX="$(command -v python3 || command -v python || true)"
  if [ -n "$PYX" ]; then "$PYX" -c 'import json,sys; print((json.load(open(sys.argv[1])).get("paths") or {}).get("data_root",""))' "$1" 2>/dev/null || true
  else sed -nE 's/^[[:space:]]*"data_root"[[:space:]]*:[[:space:]]*"(.*)"[[:space:]]*,?[[:space:]]*$/\1/p' "$1" | sed 's/\\\\/\\/g' | head -1; fi
}
REAL_REPO="$(cd "$REPO" && pwd -P)"
FP="$REPO/flow.project.json"
EXISTING_ROOT=""
[ -e "$FP" ] && [ "$FORCE" -eq 0 ] && EXISTING_ROOT="$(json_data_root "$FP")"
ENV_ROOT_RAW="${FLOWKB_DATA_ROOT:-${DATA_ROOT:-}}"
if [ -n "$EXISTING_ROOT" ]; then
  DR_RAW="$EXISTING_ROOT"
  if [ "$DATA_ROOT_SET" -eq 1 ] && [ -n "$DATA_ROOT_ARG" ] && [ "$DATA_ROOT_ARG" != "$EXISTING_ROOT" ]; then
    warn "flow.project.json already sets paths.data_root, so --data-root was NOT applied. Re-run with --force to change it."
  fi
elif [ "$DATA_ROOT_SET" -eq 1 ] && [ -n "$DATA_ROOT_ARG" ]; then DR_RAW="$DATA_ROOT_ARG"
elif [ -n "$ENV_ROOT_RAW" ]; then
  DR_RAW="$ENV_ROOT_RAW"
  info "using data root from FLOWKB_DATA_ROOT / DATA_ROOT"
elif [ "$SCAFFOLD" -eq 1 ]; then
  if [ "$NONINT" -eq 0 ] && [ -t 0 ]; then
    echo "Where should client data live (reference, input, output, validation folders)?"
    echo "  Enter = '$DEFAULT_ROOT' inside this repo (gitignored), or a folder such as your OneDrive-mapped SharePoint root."
    printf 'Data root [%s]: ' "$DEFAULT_ROOT"; read -r DR_RAW || DR_RAW=""
    DR_RAW="${DR_RAW:-$DEFAULT_ROOT}"
  else DR_RAW="$DEFAULT_ROOT"; fi
elif [ "$NONINT" -eq 0 ] && [ -t 0 ]; then
  echo "Where should client data live? This must be a folder OUTSIDE the repo."
  echo "  Example: a OneDrive-mapped SharePoint root. Or set FLOWKB_DATA_ROOT."
  echo "  Pass --scaffold if you want the old in-repo '$DEFAULT_ROOT' layout and kit files."
  printf 'Data root: '; read -r DR_RAW || DR_RAW=""
  [ -n "$DR_RAW" ] || die "A data root is required. Pass --data-root PATH, set FLOWKB_DATA_ROOT, or use --scaffold."
else
  die "A data root is required. Pass --data-root PATH or set FLOWKB_DATA_ROOT. In-repo folders are no longer created by default (use --scaffold to restore the old layout)."
fi
DR_RAW="${DR_RAW%"${DR_RAW##*[![:space:]]}"}"; DR_RAW="${DR_RAW#"${DR_RAW%%[![:space:]]*}"}"
[ -n "$DR_RAW" ] || DR_RAW="$DEFAULT_ROOT"
case "$DR_RAW" in __*__) die "--data-root '$DR_RAW' is an unfilled placeholder";; esac
DR_EXP="$(expand_root "$DR_RAW")"
if is_win_abs "$DR_EXP"; then
  if command -v cygpath >/dev/null 2>&1; then DR_EXP="$(cygpath -u "$DR_EXP")"
  else die "Data root '$DR_EXP' is a Windows path but this shell is not on Windows. Use setup-client.ps1 on Windows, or a path valid here."; fi
else DR_EXP="${DR_EXP//\\//}"; fi
case "$DR_EXP" in /*) DR_ABS="$(norm_abs "$DR_EXP")";; *) DR_ABS="$(norm_abs "$REAL_REPO/$DR_EXP")";; esac
if under "$DR_ABS" "$REAL_REPO"; then DR_INSIDE=1; else DR_INSIDE=0; fi
if [ "$DR_ABS" = "$REAL_REPO" ]; then die "The data root must not be the repo root itself."; fi
if [ "$DR_INSIDE" -eq 1 ] && [ "$SCAFFOLD" -eq 0 ] && [ -z "$EXISTING_ROOT" ]; then
  die "The data root must be outside the repo (got '${DR_ABS#"$REAL_REPO"/}'). Point --data-root or FLOWKB_DATA_ROOT at an external folder, or pass --scaffold to allow an in-repo data root."
fi
if [ ! -d "$DR_ABS" ]; then
  if [ "$DR_INSIDE" -eq 1 ]; then mkdir -p "$DR_ABS"
  elif [ -d "$(dirname "$DR_ABS")" ]; then
    warn "The external data root '$DR_ABS' does not exist yet (its parent does). If it should already be there (a OneDrive / SharePoint library), it is probably not synced: creating it would leave a stray local folder that never syncs."
    if [ "$CREATE_ROOT" -eq 1 ]; then CREATE_OK=yes
    elif [ "$NONINT" -eq 0 ] && [ -t 0 ]; then printf 'Create this new folder? Type yes to create it: '; read -r CREATE_OK || CREATE_OK=""
    else CREATE_OK=no; fi
    [ "$CREATE_OK" = "yes" ] || die "Data root '$DR_ABS' was not created. Check that the OneDrive / SharePoint folder is synced, or re-run with --create-data-root if this really is a new folder."
    mkdir "$DR_ABS" && info "created data root folder: $DR_ABS"
  else die "Data root '$DR_ABS' does not exist and neither does its parent. Is the OneDrive / SharePoint folder synced? Create it first, or fix --data-root."; fi
fi
DR_PHYS="$(cd "$DR_ABS" && pwd -P)"                  # authoritative (symlinks resolved)
if under "$DR_PHYS" "$REAL_REPO"; then DR_INSIDE=1; else DR_INSIDE=0; fi
if [ "$DR_INSIDE" -eq 1 ]; then
  DR_REL="${DR_PHYS#"$REAL_REPO"/}"
  case "$DR_RAW" in /*|[A-Za-z]:[\\/]*|'~'*) warn "The data root '$DR_RAW' is an absolute path INSIDE the repo. Prefer a relative path ('$DR_REL') so the repo stays portable.";; esac
  DR_SHOW="$DR_REL"
  if [ "$SCAFFOLD" -eq 0 ]; then
    if [ -n "$EXISTING_ROOT" ]; then
      warn "paths.data_root is inside the repo ('$DR_SHOW'). Kit files were not copied. Re-run with --scaffold if you want the old in-repo kit layout."
    else
      die "The data root must be outside the repo (got '$DR_SHOW'). Point --data-root or FLOWKB_DATA_ROOT at an external folder, or pass --scaffold to allow an in-repo data root."
    fi
  fi
else DR_REL=""; DR_SHOW="$DR_PHYS"; fi
if [ -n "${FLOWKB_DATA_ROOT:-}${DATA_ROOT:-}" ]; then
  warn "FLOWKB_DATA_ROOT / DATA_ROOT is set in this shell: scripts will use it instead of paths.data_root (precedence: env > config > default)."
fi
gitignore_block() {   # the managed block, with the data-root rules for where the data really is
  if [ "$DR_INSIDE" -eq 1 ]; then
    awk -v R="$DR_REL" '{ if (match($0, /^!?Automated Processes\//)) { pre = (substr($0,1,1)=="!") ? "!" : ""; print pre R "/" substr($0, RLENGTH+1) } else print }' "$TPL/gitignore.block"
  else
    awk '/^!?Automated Processes\//{next} /^# Everything under the data root/{print "# The client data root is OUTSIDE this repo (flow.project.json paths.data_root), so nothing under it can be committed from here."; next} {print}' "$TPL/gitignore.block"
  fi
}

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

# kit files stay out of the process repo unless --scaffold
if [ "$SCAFFOLD" -eq 1 ]; then
for f in .github/agents/excel-decomposer.agent.md .github/instructions/sql.instructions.md .github/instructions/python.instructions.md \
         .github/skills/decompose-workbook/SKILL.md .github/skills/replicate-input/SKILL.md .github/skills/run-verification/SKILL.md \
         .github/skills/scaffold-period/SKILL.md .github/skills/flow-status/SKILL.md .github/skills/build-checks/SKILL.md \
         tools/profile_workbook.py tools/scaffold_period.py tools/audit_data_root.py tools/extract_mappings.py tools/audit_reference_use.py tools/map_workbook.py \
         tools/requirements.txt tests/verification/verify_template.py \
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
# docs/WORKING_LOG.md: never overwritten (it holds history)
[ -e "$REPO/docs/WORKING_LOG.md" ] || { mkdir -p "$REPO/docs"; cp "$TPL/docs/WORKING_LOG.md" "$REPO/docs/WORKING_LOG.md"; }
fi
# README stubs under the data root (never in the repo unless the data root itself is in-repo with --scaffold)
[ -e "$DR_PHYS/README.md" ] || cp "$TPL/Automated Processes/README.md" "$DR_PHYS/README.md"
if [ "$DR_INSIDE" -eq 1 ]; then   # the example period is only copied for an in-repo data root (it is documentation, not data)
  mkdir -p "$DR_PHYS/_EXAMPLE Process"; cp -n "$TPL/Automated Processes/_EXAMPLE Process/README.md" "$DR_PHYS/_EXAMPLE Process/README.md" 2>/dev/null || true
  cp -rn "$TPL/Automated Processes/_EXAMPLE Process/202601" "$DR_PHYS/_EXAMPLE Process/" 2>/dev/null || true
fi

# scaffold: <data root>/<process>/<period>/ + five folders with README stubs
PDIR="$DR_SHOW/$PROCESS/$PERIOD"
PDIR_ABS="$DR_PHYS/$PROCESS/$PERIOD"
EX="$TPL/Automated Processes/_EXAMPLE Process/202601"
for d in reference validation input output output/archive; do
  mkdir -p "$PDIR_ABS/$d"; [ -e "$PDIR_ABS/$d/README.md" ] || cp "$EX/$d/README.md" "$PDIR_ABS/$d/README.md"
done
[ -e "$PDIR_ABS/README.md" ] || cp "$EX/README.md" "$PDIR_ABS/README.md"
if [ "$SCAFFOLD" -eq 1 ]; then
mkdir -p "$REPO/src/$SLUG" "$REPO/sql/$SLUG/mappings" "$REPO/tests/verification/$SLUG"
for d in "src/$SLUG" "sql/$SLUG/mappings" "tests/verification/$SLUG"; do [ -e "$REPO/$d/.gitkeep" ] || : > "$REPO/$d/.gitkeep"; done

# .gitignore: managed block (replace on --force, append otherwise)
BEGIN='# >>> flow-agent-kit'; END='# <<< flow-agent-kit'
GI="$REPO/.gitignore"; touch "$GI"
if grep -qF "$BEGIN" "$GI"; then
  if [ "$FORCE" -eq 1 ]; then
    awk -v b="$BEGIN" -v e="$END" 'index($0,b){skip=1} !skip{print} index($0,e){skip=0}' "$GI" > "$GI.tmp" && mv "$GI.tmp" "$GI"
    { [ -s "$GI" ] && echo; gitignore_block; } >> "$GI"; info ".gitignore: managed block refreshed"
  else info ".gitignore: managed block already present"; fi
else
  { [ -s "$GI" ] && echo; gitignore_block; } >> "$GI"; info ".gitignore: managed block added"
fi
fi

# flow.project.json (always regenerated from the verified values, unless it exists and --force is not set)
if [ -e "$FP" ] && [ "$FORCE" -eq 0 ]; then
  warn "exists, kept: flow.project.json (use --force to regenerate). Check it matches: Flow process $PROJECT_ID, process \"$PROCESS\"."
else
  esc() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
  sed -e "s#\"__PROCESS_ID__\"#$PROJECT_ID#" -e "s#__FLOW_MCP_URL__#$FLOW_URL#" \
      -e "s#__FLOW_PROCESS_NAME__#$(esc "$PNAME" | sed 's/[#&]/\\&/g')#" \
      -e "s#__PROCESS_NAME__#$(esc "$PROCESS" | sed 's/[#&]/\\&/g')#" -e "s#__PROCESS_SLUG__#$SLUG#" -e "s#__PERIOD__#$PERIOD#g" \
      "$TPL/flow.project.json" | awk_subst "__DATA_ROOT__" "$(esc "$DR_RAW")" > "$FP.tmp" && mv "$FP.tmp" "$FP"
  copied=$((copied+1))
fi

# ---- 3. checks -------------------------------------------------------------------------------------------------------
PY="$(command -v python3 || command -v python || true)"
if [ -n "$PY" ]; then
  "$PY" -c "import json,sys; json.load(open(sys.argv[1]))" "$FP" || die "flow.project.json is not valid JSON"
  if [ "$SCAFFOLD" -eq 1 ]; then
    for f in .mcp.json .vscode/mcp.json; do "$PY" -c "import json,sys; json.load(open(sys.argv[1]))" "$REPO/$f" || die "$f is not valid JSON"; done
  fi
fi
if [ "$DR_INSIDE" -eq 0 ]; then
  info "data root is outside the repo: client data, unmasked validation results and profiles never land in a tracked folder"
elif [ -d "$REPO/.git" ]; then
  if (cd "$REPO" && git check-ignore -q "$PDIR/reference/test.xlsx" && git check-ignore -q "$PDIR/input/test.csv"); then
    info "gitignore check OK: client data files under '$PDIR' are ignored"
  else warn "gitignore check FAILED: data files under '$PDIR' would not be ignored. Fix .gitignore before adding data."; fi
fi
if [ -n "$PY" ]; then   # the runtime resolver must agree with what was just scaffolded (unless an env var overrides it on purpose)
  RES="$(cd "$REPO" && FLOWKB_KIT_CHECKS="$TPL/tools/checks" "$PY" -B -c 'import os,sys; sys.path.insert(0,os.environ["FLOWKB_KIT_CHECKS"]); import check_common as cc; c,r=cc.load_cfg("flow.project.json"); i=cc.data_root_info(c,r); print(os.path.realpath(str(i["path"])))' 2>/dev/null || true)"
  if [ -z "$RES" ]; then warn "could not run the data-root resolver (agent-kit/template/tools/checks/check_common.py); check paths.data_root in flow.project.json."
  elif [ "$RES" != "$DR_PHYS" ] && [ -z "${FLOWKB_DATA_ROOT:-}${DATA_ROOT:-}" ]; then warn "the runtime resolver reads the data root as '$RES', not '$DR_PHYS'. Check paths.data_root."
  else info "data root OK: $DR_PHYS"; fi
fi
if [ -z "$PY" ]; then
  warn "Python not found: install Python 3.10+ for the profiler and verification scripts."
elif [ "$SCAFFOLD" -eq 1 ]; then
  info "Python found. In the process repo: pip install -r tools/requirements.txt"
fi
[ -n "${FLOWKB_MCP_TOKEN:-}" ] || warn "FLOWKB_MCP_TOKEN is not set in this shell. VS Code must be started from an environment that has it."
grep -rIl --exclude-dir=.git -E "Bearer [A-Za-z0-9._-]{16,}" "$REPO" 2>/dev/null | head -1 | grep -q . && warn "A literal bearer token appears in the repo. Remove it." || true

if [ "$SCAFFOLD" -eq 1 ]; then
cat <<EOF_DONE

Done: $copied file(s) written, $skipped kept. Nothing was committed. Kit files were copied (--scaffold).
  Flow:     $FLOW_URL  | Flow process $PROJECT_ID "${PNAME}"
  Process:  "$PROCESS" (slug $SLUG), period $PERIOD
  Data:     $DR_SHOW  (paths.data_root = "$DR_RAW"; env FLOWKB_DATA_ROOT or DATA_ROOT overrides it per machine)
Next:
  1. Put the original workbook and any notes in:  $PDIR/reference/   (input files in input/; the folder a file sits in sets its role)
  2. (once) pip install -r tools/requirements.txt
  3. Open the repo in VS Code (started from a shell where FLOWKB_MCP_TOKEN is set), start the flowKb MCP server
     (Chat > Customizations > MCP Servers), choose agent 'excel-decomposer' and run /decompose-workbook (an agent skill; type / in chat).
  4. Review .gitignore and 'git status' before the first commit.
EOF_DONE
else
cat <<EOF_DONE

Done: $copied file(s) written, $skipped kept. Nothing was committed.
  The process repo has only the pointer file flow.project.json (no kit folders).
  Flow:     $FLOW_URL  | Flow process $PROJECT_ID "${PNAME}"
  Process:  "$PROCESS" (slug $SLUG), period $PERIOD
  Data:     $DR_SHOW  (paths.data_root = "$DR_RAW"; env FLOWKB_DATA_ROOT or DATA_ROOT overrides it per machine)
Next:
  1. Put the original workbook and any notes in:  $PDIR/reference/   (input files in input/; the folder a file sits in sets its role)
  2. Tools stay in the Flow agent-kit. From the process repo run, for example:
     python "$TPL/tools/scaffold_period.py" --period $PERIOD
  3. To also copy the Copilot agent, skills and tools into this repo, re-run with --scaffold.
  4. Review 'git status' before the first commit (expect only flow.project.json, unless you already had other files).
EOF_DONE
fi
