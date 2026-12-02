<#
.SYNOPSIS
  Set up a client automation repo with the Flow agent kit (Windows PowerShell 5.1+ or PowerShell 7).
.DESCRIPTION
  Copies .github (agent, instructions, skills), .vscode/mcp.json, .mcp.json, the .gitignore block, the folder scaffold,
  tools and templates; writes flow.project.json; verifies the Flow MCP connection and the Flow process. The token is never printed.
  The token must be in env var FLOWKB_MCP_TOKEN (never a parameter).
.EXAMPLE
  .\setup-client.ps1 -Repo C:\work\client-automation -FlowUrl http://127.0.0.1:5001 -ProcessId 3 -Process "Month End Claims"
#>
[CmdletBinding()]
param(
  [string]$Repo = '',
  [Parameter(Mandatory = $true)][string]$FlowUrl,
  [Alias('ProjectId')][int]$ProcessId = 0,
  [string]$Process = '',
  [string]$Period = (Get-Date -Format 'yyyyMM'),
  [Alias('ProjectName')][string]$ProcessName = '',
  [string]$ClientLabel = '',   # no longer used; accepted and ignored
  [string]$Slug = '',
  [switch]$Force,
  [switch]$RemoveOldPrompts,
  [switch]$SkipVerify,
  [Alias('ListProjects')][switch]$ListProcesses
)
$ErrorActionPreference = 'Stop'
$Kit = Split-Path -Parent $MyInvocation.MyCommand.Path
$Tpl = Join-Path $Kit 'template'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Fail($m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }
function Warn($m) { Write-Host "WARN:  $m" -ForegroundColor Yellow }
function Info($m) { Write-Host "       $m" }
function ReadText($p) { [System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8) }
function WriteText($p, $t) { [System.IO.File]::WriteAllText($p, $t, $Utf8NoBom) }
function SameFile($a, $b) { (Test-Path -LiteralPath $a) -and (Test-Path -LiteralPath $b) -and ((Get-FileHash -LiteralPath $a).Hash -eq (Get-FileHash -LiteralPath $b).Hash) }

# ---- validate ----
if (-not $ListProcesses -and (-not $Repo -or -not $Process -or $ProcessId -lt 1)) { Fail '-Repo, -ProcessId and -Process are required (or use -ListProcesses)' }
if (-not $ListProcesses -and $ProcessId -lt 1) { Fail '-ProcessId must be a positive integer' }
if ($Period -notmatch '^\d{6}$') { Fail '-Period must be YYYYMM' }
if ($Process -match '[\\/:*?"<>|]') { Fail '-Process contains characters not allowed in folder names' }
if ($FlowUrl -notmatch '^https?://') { Fail '-FlowUrl must start with http:// or https://' }
if ($FlowUrl -match '^http://' -and $FlowUrl -notmatch '^http://(127\.0\.0\.1|localhost)(:|/|$)') { Fail 'Plain http is only allowed for 127.0.0.1 / localhost. Use https for any other host.' }
$FlowUrl = $FlowUrl.TrimEnd('/')
if (-not $FlowUrl.EndsWith('/mcp')) { $FlowUrl = "$FlowUrl/mcp" }
if (-not $Slug -and $Process) { $Slug = ($Process.ToLower() -replace '[^a-z0-9]+', '_').Trim('_') }
if (-not $ListProcesses -and -not $Slug) { Fail 'Could not derive a slug from the process name; pass -Slug' }
if (-not (Test-Path -LiteralPath $Tpl)) { Fail "Kit template folder not found: $Tpl" }

# ---- 1. verify Flow before touching the repo ----
function Invoke-Mcp([string]$Body) {
  $headers = @{ 'Authorization' = "Bearer $($env:FLOWKB_MCP_TOKEN)"; 'Accept' = 'application/json, text/event-stream'; 'X-FlowKB-Actor' = 'agent-kit-setup' }
  try {
    $r = Invoke-WebRequest -Uri $FlowUrl -Method Post -Headers $headers -ContentType 'application/json' -Body ([System.Text.Encoding]::UTF8.GetBytes($Body)) -UseBasicParsing -TimeoutSec 30
    if ($r.RawContentStream) { $r.RawContentStream.Position = 0; $bytes = $r.RawContentStream.ToArray(); $txt = [System.Text.Encoding]::UTF8.GetString($bytes) } else { $txt = [string]$r.Content }
    return @{ Code = [int]$r.StatusCode; Body = $txt }
  } catch {
    $resp = $_.Exception.Response
    if ($resp) { return @{ Code = [int]$resp.StatusCode; Body = '' } }
    Fail "Could not reach $FlowUrl ($($_.Exception.Message))"
  }
}
if ($ListProcesses) {
  if (-not $env:FLOWKB_MCP_TOKEN) { Fail 'Env var FLOWKB_MCP_TOKEN is not set.' }
  $r = Invoke-Mcp '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_projects","arguments":{}}}'
  if ($r.Code -ne 200) { Fail "listing processes failed: HTTP $($r.Code) (401 = wrong token, 404 = MCP not enabled)" }
  $list = ((($r.Body | ConvertFrom-Json).result.content[0].text) | ConvertFrom-Json)
  $list | ForEach-Object { [pscustomobject]@{ ID = $_.id; ProcessName = $_.name } } | Format-Table -AutoSize | Out-String | Write-Host
  exit 0
}
if (-not $SkipVerify) {
  if (-not $env:FLOWKB_MCP_TOKEN) { Fail 'Env var FLOWKB_MCP_TOKEN is not set. Set it (see SETUP.md), or use -SkipVerify with -ProcessName.' }
  Write-Host "Verifying Flow MCP at $FlowUrl ..."
  $r = Invoke-Mcp '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"agent-kit-setup","version":"1"}}}'
  switch ($r.Code) {
    200 { }
    401 { Fail '401: the token was rejected. Check FLOWKB_MCP_TOKEN matches the Flow instance token.' }
    404 { Fail "404: MCP is not enabled at $FlowUrl (is FLOWKB_MCP_TOKEN set on the Flow server, and the URL right?)" }
    default { Fail "initialize failed: HTTP $($r.Code)" }
  }
  $j = $r.Body | ConvertFrom-Json
  if (-not $j.result -or -not $j.result.serverInfo.name) { Fail 'Unexpected initialize response (is this a Flow KB MCP endpoint?)' }
  Info "initialize OK: server '$($j.result.serverInfo.name)'"
  $r = Invoke-Mcp ('{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_project","arguments":{"project_id":' + $ProcessId + '}}}')
  if ($r.Code -ne 200) { Fail "reading the process failed: HTTP $($r.Code)" }
  $j = $r.Body | ConvertFrom-Json
  $text = $j.result.content[0].text
  if ($j.result.isError) { Fail "Flow says: $($text.Substring(0, [Math]::Min(300, $text.Length))). Check -ProcessId." }
  $p = $text | ConvertFrom-Json
  if ([int]$p.id -ne $ProcessId) { Fail "Flow returned process id '$($p.id)', expected $ProcessId" }
  Info "Flow process OK: id $($p.id), name `"$($p.name)`""
  if ($ProcessName -and ($ProcessName.Trim().ToLower() -ne ([string]$p.name).Trim().ToLower())) { Fail "-ProcessName `"$ProcessName`" does not match Flow's name `"$($p.name)`" for process $ProcessId. Wrong process id?" }
  if (-not $ProcessName) { $ProcessName = [string]$p.name }
} else {
  if (-not $ProcessName) { Fail '-SkipVerify needs -ProcessName (the agent still verifies it at start-up)' }
  Warn 'Skipping Flow verification; the agent verifies the Flow process id and name at every start-up.'
}

# ---- 2. repo ----
if (-not (Test-Path -LiteralPath $Repo)) {
  Warn 'Repo folder does not exist; creating it and running git init.'
  New-Item -ItemType Directory -Path $Repo -Force | Out-Null
  if (Get-Command git -ErrorAction SilentlyContinue) { Push-Location $Repo; git init -q; Pop-Location } else { Warn 'git not found' }
}
$Repo = (Resolve-Path -LiteralPath $Repo).Path
if ($Repo -eq $Kit -or $Repo.StartsWith($Tpl)) { Fail 'Target repo must not be the kit itself' }
if (-not (Test-Path -LiteralPath (Join-Path $Repo '.git'))) { Warn "$Repo is not a git repo (the .gitignore protection only works inside one)." }
Write-Host "Setting up $Repo"

$script:copied = 0; $script:skipped = 0
function Put($rel, $dstRel) {
  $src = Join-Path $Tpl $rel; $dst = Join-Path $Repo $dstRel
  New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
  if ((Test-Path -LiteralPath $dst) -and -not $Force) {
    if (-not (SameFile $src $dst)) { Warn "exists, kept: $dstRel (use -Force to overwrite)"; $script:skipped++ }
    return
  }
  Copy-Item -LiteralPath $src -Destination $dst -Force; $script:copied++
}
$static = @(
  '.github/agents/excel-decomposer.agent.md', '.github/instructions/sql.instructions.md', '.github/instructions/python.instructions.md',
  '.github/skills/decompose-workbook/SKILL.md', '.github/skills/replicate-input/SKILL.md', '.github/skills/run-verification/SKILL.md',
  '.github/skills/scaffold-period/SKILL.md', '.github/skills/flow-status/SKILL.md', '.github/skills/build-checks/SKILL.md',
  'tools/profile_workbook.py', 'tools/requirements.txt', 'tests/verification/verify_template.py',
  'tools/checks/check_common.py', 'tools/checks/check_accounting.py', 'tools/checks/check_mapping_coverage.py', 'tools/checks/check_template.py',
  'src/README.md', 'sql/README.md', 'tests/verification/README.md')
foreach ($f in $static) { Put $f $f }

# Older kit versions shipped the same five workflows as prompt files. Skills replace them; prompt files are ignored by the
# Copilot harness and the Local harness that reads them is removed in February 2027.
foreach ($w in @('decompose-workbook', 'replicate-input', 'run-verification', 'scaffold-period', 'flow-status')) {
  $old = Join-Path $Repo ".github/prompts/$w.prompt.md"
  if (Test-Path -LiteralPath $old) {
    if ($RemoveOldPrompts) { Remove-Item -LiteralPath $old -Force; Info "removed old prompt file .github/prompts/$w.prompt.md (replaced by the $w skill)" }
    else { Warn "old prompt file .github/prompts/$w.prompt.md found: the $w skill replaces it. Delete it (or re-run with -RemoveOldPrompts)." }
  }
}
# copilot-instructions.md: never clobber a client's own file
$ci = Join-Path $Repo '.github/copilot-instructions.md'; $ciSrc = Join-Path $Tpl '.github/copilot-instructions.md'
if ((Test-Path -LiteralPath $ci) -and -not $Force -and -not (SameFile $ciSrc $ci)) {
  Copy-Item -LiteralPath $ciSrc -Destination (Join-Path $Repo '.github/copilot-instructions.flow-kit.md') -Force
  Warn 'Existing .github/copilot-instructions.md kept. Merge the kit rules from .github/copilot-instructions.flow-kit.md into it, then delete that file.'
} else { Put '.github/copilot-instructions.md' '.github/copilot-instructions.md' }

# MCP configs (URL substituted); keep existing files so other servers are not lost
foreach ($f in @('.mcp.json', '.vscode/mcp.json', 'docs/github-coding-agent-mcp.json')) {
  $new = (ReadText (Join-Path $Tpl $f)).Replace('__FLOW_MCP_URL__', $FlowUrl)
  $dst = Join-Path $Repo $f
  if (Test-Path -LiteralPath $dst) {
    $old = ReadText $dst
    if ($old -eq $new) { continue }
    if (-not $Force) { Warn "exists, kept: $f. Merge the 'flowKb' server from the kit template by hand (URL $FlowUrl)."; $script:skipped++; continue }
  }
  New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
  WriteText $dst $new; $script:copied++
}

# history files are never overwritten
$wl = Join-Path $Repo 'docs/WORKING_LOG.md'
if (-not (Test-Path -LiteralPath $wl)) { New-Item -ItemType Directory -Path (Split-Path -Parent $wl) -Force | Out-Null; Copy-Item (Join-Path $Tpl 'docs/WORKING_LOG.md') $wl }
$ap = Join-Path $Repo 'Automated Processes'
New-Item -ItemType Directory -Path $ap -Force | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $ap 'README.md'))) { Copy-Item (Join-Path $Tpl 'Automated Processes/README.md') (Join-Path $ap 'README.md') }
$exSrc = Join-Path $Tpl 'Automated Processes/_EXAMPLE Process'
$exDst = Join-Path $ap '_EXAMPLE Process'
if (-not (Test-Path -LiteralPath $exDst)) { Copy-Item -LiteralPath $exSrc -Destination $exDst -Recurse }

# scaffold: process / period / four folders (+ archive) with README stubs
$ex = Join-Path $exSrc '202601'
$pdirRel = "Automated Processes/$Process/$Period"
$pdir = Join-Path $Repo $pdirRel
foreach ($d in @('reference', 'validation', 'input', 'output', 'output/archive')) {
  $dd = Join-Path $pdir $d; New-Item -ItemType Directory -Path $dd -Force | Out-Null
  $rd = Join-Path $dd 'README.md'
  if (-not (Test-Path -LiteralPath $rd)) { Copy-Item (Join-Path $ex "$d/README.md") $rd }
}
if (-not (Test-Path -LiteralPath (Join-Path $pdir 'README.md'))) { Copy-Item (Join-Path $ex 'README.md') (Join-Path $pdir 'README.md') }
foreach ($d in @("src/$Slug", "sql/$Slug/mappings", "tests/verification/$Slug")) {
  $dd = Join-Path $Repo $d; New-Item -ItemType Directory -Path $dd -Force | Out-Null
  $k = Join-Path $dd '.gitkeep'; if (-not (Test-Path -LiteralPath $k)) { WriteText $k '' }
}

# .gitignore managed block
$begin = '# >>> flow-agent-kit'; $end = '# <<< flow-agent-kit'
$gi = Join-Path $Repo '.gitignore'
$block = (ReadText (Join-Path $Tpl 'gitignore.block')).TrimEnd() + "`n"
if (-not (Test-Path -LiteralPath $gi)) { WriteText $gi '' }
$cur = ReadText $gi
if ($cur.Contains($begin)) {
  if ($Force) {
    $rx = '(?s)' + [regex]::Escape($begin) + '.*?' + [regex]::Escape($end) + '\r?\n?'
    $cur = [regex]::Replace($cur, $rx, '')
    $cur = $cur.TrimEnd() + "`n`n" + $block
    WriteText $gi $cur; Info '.gitignore: managed block refreshed'
  } else { Info '.gitignore: managed block already present' }
} else {
  $cur = if ($cur.Trim().Length -gt 0) { $cur.TrimEnd() + "`n`n" + $block } else { $block }
  WriteText $gi $cur; Info '.gitignore: managed block added'
}

# flow.project.json
$fp = Join-Path $Repo 'flow.project.json'
if ((Test-Path -LiteralPath $fp) -and -not $Force) {
  Warn "exists, kept: flow.project.json (use -Force to regenerate). Check it matches: Flow process $ProcessId, process `"$Process`"."
} else {
  $t = ReadText (Join-Path $Tpl 'flow.project.json')
  function J($s) { ($s | ConvertTo-Json -Compress).Trim('"') }   # JSON-escape a string value
  $t = $t.Replace('"__PROCESS_ID__"', [string]$ProcessId).Replace('__FLOW_MCP_URL__', $FlowUrl).Replace('__FLOW_PROCESS_NAME__', (J $ProcessName)).Replace('__PROCESS_NAME__', (J $Process)).Replace('__PROCESS_SLUG__', $Slug).Replace('__PERIOD__', $Period)
  WriteText $fp $t; $script:copied++
}

# ---- 3. checks ----
foreach ($f in @('flow.project.json', '.mcp.json', '.vscode/mcp.json')) {
  try { $null = (ReadText (Join-Path $Repo $f)) | ConvertFrom-Json } catch { Fail "$f is not valid JSON" }
}
if ((Test-Path -LiteralPath (Join-Path $Repo '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
  Push-Location $Repo
  git check-ignore -q "$pdirRel/reference/test.xlsx"; $a = $LASTEXITCODE
  git check-ignore -q "$pdirRel/input/test.csv"; $b = $LASTEXITCODE
  Pop-Location
  if ($a -eq 0 -and $b -eq 0) { Info "gitignore check OK: client data files under '$pdirRel' are ignored" }
  else { Warn "gitignore check FAILED: data files under '$pdirRel' would not be ignored. Fix .gitignore before adding data." }
}
if (-not (Get-Command python -ErrorAction SilentlyContinue) -and -not (Get-Command py -ErrorAction SilentlyContinue)) { Warn 'Python not found: install Python 3.10+ for the profiler and verification scripts (pip install -r tools/requirements.txt).' }
if (-not $env:FLOWKB_MCP_TOKEN) { Warn 'FLOWKB_MCP_TOKEN is not set in this session. VS Code must be started from an environment that has it (user env var, then restart VS Code).' }

Write-Host ""
Write-Host "Done: $($script:copied) file(s) written, $($script:skipped) kept. Nothing was committed."
Write-Host "  Flow:     $FlowUrl  | Flow process $ProcessId `"$ProcessName`""
Write-Host "  Process:  `"$Process`" (slug $Slug), period $Period"
Write-Host "Next:"
Write-Host "  1. Put the original workbook and any notes in:  $pdirRel/reference/"
Write-Host "  2. (once) pip install -r tools/requirements.txt"
Write-Host "  3. Open the repo in VS Code (restarted after setting FLOWKB_MCP_TOKEN), start the flowKb MCP server"
Write-Host "     (Chat > Customizations > MCP Servers), choose agent 'excel-decomposer' and run /decompose-workbook (an agent skill; type / in chat)."
Write-Host "  4. Review .gitignore and 'git status' before the first commit."
