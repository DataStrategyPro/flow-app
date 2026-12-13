<#
.SYNOPSIS
  Point a process repo at a Flow process and an external data folder (Windows PowerShell 5.1+ or PowerShell 7).
.DESCRIPTION
  Default: writes only flow.project.json in the repo (the pointer). Period folders are created under the data root, never in the repo.
  The Copilot agent, skills, tools and src/sql/tests folders are NOT copied unless you pass -Scaffold.
  Verifies the Flow MCP connection and the Flow process. The token is never printed.
  The token must be in env var FLOWKB_MCP_TOKEN (never a parameter).
  -DataRoot: folder, outside the repo, where client data is read and written (a OneDrive-mapped SharePoint root, etc.),
  e.g. -DataRoot "%OneDrive%\Site\Automated Processes" (~, $VAR, ${VAR} and %VAR% are expanded; the text you give is
  saved in flow.project.json, so prefer a variable, or set FLOWKB_DATA_ROOT per machine). If -DataRoot is omitted,
  FLOWKB_DATA_ROOT (or DATA_ROOT) is used; otherwise setup asks in a terminal, or exits when -NonInteractive is set
  and no path is available. A missing data root is not created silently: add -CreateDataRoot, or answer yes at the prompt.
  Layout under it: <DataRoot>\<process>\<YYYYMM>\{reference,input,output,output\archive,validation}.
  -Scaffold: also copy the kit into the repo (agent, skills, tools, .gitignore, src/sql/tests) and allow an in-repo
  data root (default "Automated Processes", gitignored). FLOWKB_DATA_ROOT (or DATA_ROOT) overrides paths.data_root at run time.
.EXAMPLE
  .\setup-client.ps1 -Repo C:\work\client-automation -FlowUrl http://127.0.0.1:5001 -ProcessId 3 -Process "Month End Claims" -DataRoot "%OneDrive%\Site\Automated Processes"
.EXAMPLE
  .\setup-client.ps1 -Repo C:\work\client-automation -FlowUrl http://127.0.0.1:5001 -ProcessId 3 -Process "Month End Claims" -Scaffold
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
  [string]$DataRoot = '',
  [switch]$CreateDataRoot,
  [Alias('Yes')][switch]$NonInteractive,
  [switch]$Scaffold,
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

# ---- data root: inside the repo (default, "Automated Processes") or an external folder (e.g. OneDrive-mapped SharePoint) ----
$DefaultRoot = 'Automated Processes'
$OnWindows = ($PSVersionTable.PSEdition -ne 'Core') -or ($IsWindows -eq $true)
$StrCmp = if ($OnWindows) { [System.StringComparison]::OrdinalIgnoreCase } else { [System.StringComparison]::Ordinal }
function Expand-Root([string]$s) {   # ~, ${VAR}, $VAR and %VAR% -> value. An unset variable is an error, never a literal folder name.
  if ($s -eq '~' -or $s.StartsWith('~/') -or $s.StartsWith('~\')) { $s = [Environment]::GetFolderPath('UserProfile') + $s.Substring(1) }
  for ($i = 0; $i -lt 10; $i++) {
    $m = [regex]::Match($s, '\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|%([A-Za-z_][A-Za-z0-9_]*)%')
    if (-not $m.Success) { break }
    $name = $m.Groups[1].Value + $m.Groups[2].Value + $m.Groups[3].Value
    $val = [Environment]::GetEnvironmentVariable($name)
    if (-not $val) { Fail "-DataRoot uses environment variable '$name', which is not set in this session" }
    $s = $s.Substring(0, $m.Index) + $val + $s.Substring($m.Index + $m.Length)
  }
  return $s
}
function Test-Under([string]$path, [string]$dir) {
  $d = $dir.TrimEnd('\', '/'); $pp = $path.TrimEnd('\', '/')
  return ($pp.Equals($d, $StrCmp) -or $pp.StartsWith($d + [System.IO.Path]::DirectorySeparatorChar, $StrCmp) -or $pp.StartsWith($d + '/', $StrCmp))
}
$fp = Join-Path $Repo 'flow.project.json'
$existingRoot = ''
if ((Test-Path -LiteralPath $fp) -and -not $Force) {
  try { $existingRoot = [string]((ReadText $fp | ConvertFrom-Json).paths.data_root) } catch { $existingRoot = '' }
}
$envRootRaw = if ($env:FLOWKB_DATA_ROOT) { [string]$env:FLOWKB_DATA_ROOT } elseif ($env:DATA_ROOT) { [string]$env:DATA_ROOT } else { '' }
if ($existingRoot) {
  $DataRootRaw = $existingRoot
  if ($DataRoot -and $DataRoot -ne $existingRoot) { Warn 'flow.project.json already sets paths.data_root, so -DataRoot was NOT applied. Re-run with -Force to change it.' }
} elseif ($DataRoot) { $DataRootRaw = $DataRoot }
elseif ($envRootRaw) {
  $DataRootRaw = $envRootRaw
  Info 'using data root from FLOWKB_DATA_ROOT / DATA_ROOT'
} elseif ($Scaffold) {
  if (-not $NonInteractive -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
    Write-Host "Where should client data live (reference, input, output, validation folders)?"
    Write-Host "  Enter = '$DefaultRoot' inside this repo (gitignored), or a folder such as your OneDrive-mapped SharePoint root."
    $ans = Read-Host "Data root [$DefaultRoot]"
    $DataRootRaw = if ($ans) { $ans } else { $DefaultRoot }
  } else { $DataRootRaw = $DefaultRoot }
} elseif (-not $NonInteractive -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
  Write-Host "Where should client data live? This must be a folder OUTSIDE the repo."
  Write-Host "  Example: a OneDrive-mapped SharePoint root. Or set FLOWKB_DATA_ROOT."
  Write-Host "  Pass -Scaffold if you want the old in-repo '$DefaultRoot' layout and kit files."
  $ans = Read-Host "Data root"
  if (-not $ans) { Fail 'A data root is required. Pass -DataRoot PATH, set FLOWKB_DATA_ROOT, or use -Scaffold.' }
  $DataRootRaw = $ans
} else {
  Fail 'A data root is required. Pass -DataRoot PATH or set FLOWKB_DATA_ROOT. In-repo folders are no longer created by default (use -Scaffold to restore the old layout).'
}
$DataRootRaw = $DataRootRaw.Trim()
if (-not $DataRootRaw) { $DataRootRaw = $DefaultRoot }
if ($DataRootRaw -match '^__.*__$') { Fail "-DataRoot '$DataRootRaw' is an unfilled placeholder" }
$drExp = Expand-Root $DataRootRaw
if (-not $OnWindows -and $drExp -match '^([A-Za-z]:[\\/]|\\\\)') { Fail "Data root '$drExp' is a Windows path but this machine is not Windows. Use a path valid here." }
if (-not $OnWindows) { $drExp = $drExp.Replace('\', '/') }
$drFull = if ([System.IO.Path]::IsPathRooted($drExp)) { [System.IO.Path]::GetFullPath($drExp) } else { [System.IO.Path]::GetFullPath((Join-Path $Repo $drExp)) }
$drFull = $drFull.TrimEnd('\', '/')
if ($drFull.Equals($Repo.TrimEnd('\', '/'), $StrCmp)) { Fail 'The data root must not be the repo root itself.' }
$DrInside = Test-Under $drFull $Repo
if ($DrInside -and -not $Scaffold -and -not $existingRoot) {
  Fail "The data root must be outside the repo (got '$drFull'). Point -DataRoot or FLOWKB_DATA_ROOT at an external folder, or pass -Scaffold to allow an in-repo data root."
}
if (-not (Test-Path -LiteralPath $drFull)) {
  if ($DrInside) { New-Item -ItemType Directory -Path $drFull -Force | Out-Null }
  elseif (Test-Path -LiteralPath (Split-Path -Parent $drFull)) {
    Warn "The external data root '$drFull' does not exist yet (its parent does). If it should already be there (a OneDrive / SharePoint library), it is probably not synced: creating it would leave a stray local folder that never syncs."
    $createOk = $false
    if ($CreateDataRoot) { $createOk = $true }
    elseif (-not $NonInteractive -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) { $createOk = ((Read-Host 'Create this new folder? Type yes to create it') -eq 'yes') }
    if (-not $createOk) { Fail "Data root '$drFull' was not created. Check that the OneDrive / SharePoint folder is synced, or re-run with -CreateDataRoot if this really is a new folder." }
    New-Item -ItemType Directory -Path $drFull | Out-Null; Info "created data root folder: $drFull"
  }
  else { Fail "Data root '$drFull' does not exist and neither does its parent. Is the OneDrive / SharePoint folder synced? Create it first, or fix -DataRoot." }
}
$DrPhys = (Resolve-Path -LiteralPath $drFull).Path.TrimEnd('\', '/')
if ($DrInside) {
  $DrRel = $DrPhys.Substring($Repo.TrimEnd('\', '/').Length).TrimStart('\', '/').Replace('\', '/')
  if ([System.IO.Path]::IsPathRooted($DataRootRaw) -or $DataRootRaw.StartsWith('~')) { Warn "The data root '$DataRootRaw' is an absolute path INSIDE the repo. Prefer a relative path ('$DrRel') so the repo stays portable." }
  $DrShow = $DrRel
  if (-not $Scaffold) {
    if ($existingRoot) { Warn "paths.data_root is inside the repo ('$DrShow'). Kit files were not copied. Re-run with -Scaffold if you want the old in-repo kit layout." }
    else { Fail "The data root must be outside the repo (got '$DrShow'). Point -DataRoot or FLOWKB_DATA_ROOT at an external folder, or pass -Scaffold to allow an in-repo data root." }
  }
} else { $DrRel = ''; $DrShow = $DrPhys }
if ($env:FLOWKB_DATA_ROOT -or $env:DATA_ROOT) { Warn 'FLOWKB_DATA_ROOT / DATA_ROOT is set in this session: scripts will use it instead of paths.data_root (precedence: env > config > default).' }
function Get-GitignoreBlock {   # the managed block, with the data-root rules for where the data really is
  $out = New-Object System.Collections.Generic.List[string]
  foreach ($l in ((ReadText (Join-Path $Tpl 'gitignore.block')).TrimEnd() -split "`r?`n")) {
    if ($l -match '^(!?)Automated Processes/(.*)$') { if ($DrInside) { $out.Add($Matches[1] + $DrRel + '/' + $Matches[2]) } }
    elseif ($l -like '# Everything under the data root*') { if ($DrInside) { $out.Add($l) } else { $out.Add('# The client data root is OUTSIDE this repo (flow.project.json paths.data_root), so nothing under it can be committed from here.') } }
    else { $out.Add($l) }
  }
  return (($out -join "`n") + "`n")
}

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
if ($Scaffold) {
$static = @(
  '.github/agents/excel-decomposer.agent.md', '.github/instructions/sql.instructions.md', '.github/instructions/python.instructions.md',
  '.github/skills/decompose-workbook/SKILL.md', '.github/skills/replicate-input/SKILL.md', '.github/skills/run-verification/SKILL.md',
  '.github/skills/scaffold-period/SKILL.md', '.github/skills/flow-status/SKILL.md', '.github/skills/build-checks/SKILL.md',
  'tools/profile_workbook.py', 'tools/scaffold_period.py', 'tools/audit_data_root.py', 'tools/extract_mappings.py', 'tools/audit_reference_use.py', 'tools/map_workbook.py',
  'tools/requirements.txt', 'tests/verification/verify_template.py',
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
}
$exSrc = Join-Path $Tpl 'Automated Processes/_EXAMPLE Process'
if (-not (Test-Path -LiteralPath (Join-Path $DrPhys 'README.md'))) { Copy-Item (Join-Path $Tpl 'Automated Processes/README.md') (Join-Path $DrPhys 'README.md') }
if ($DrInside) {   # the example period is only copied for an in-repo data root (it is documentation, not data)
  $exDst = Join-Path $DrPhys '_EXAMPLE Process'
  if (-not (Test-Path -LiteralPath $exDst)) { Copy-Item -LiteralPath $exSrc -Destination $exDst -Recurse }
}

# scaffold: <data root>/<process>/<period>/ + five folders with README stubs
$ex = Join-Path $exSrc '202601'
$pdirRel = "$DrShow/$Process/$Period"
$pdir = Join-Path (Join-Path $DrPhys $Process) $Period
foreach ($d in @('reference', 'validation', 'input', 'output', 'output/archive')) {
  $dd = Join-Path $pdir $d; New-Item -ItemType Directory -Path $dd -Force | Out-Null
  $rd = Join-Path $dd 'README.md'
  if (-not (Test-Path -LiteralPath $rd)) { Copy-Item (Join-Path $ex "$d/README.md") $rd }
}
if (-not (Test-Path -LiteralPath (Join-Path $pdir 'README.md'))) { Copy-Item (Join-Path $ex 'README.md') (Join-Path $pdir 'README.md') }
if ($Scaffold) {
foreach ($d in @("src/$Slug", "sql/$Slug/mappings", "tests/verification/$Slug")) {
  $dd = Join-Path $Repo $d; New-Item -ItemType Directory -Path $dd -Force | Out-Null
  $k = Join-Path $dd '.gitkeep'; if (-not (Test-Path -LiteralPath $k)) { WriteText $k '' }
}

# .gitignore managed block
$begin = '# >>> flow-agent-kit'; $end = '# <<< flow-agent-kit'
$gi = Join-Path $Repo '.gitignore'
$block = Get-GitignoreBlock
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
}

# flow.project.json
if ((Test-Path -LiteralPath $fp) -and -not $Force) {
  Warn "exists, kept: flow.project.json (use -Force to regenerate). Check it matches: Flow process $ProcessId, process `"$Process`"."
} else {
  $t = ReadText (Join-Path $Tpl 'flow.project.json')
  function J($s) { $j = ConvertTo-Json -InputObject ([string]$s) -Compress; $j.Substring(1, $j.Length - 2) }   # JSON-escape a string value (keeps a trailing escaped quote)
  $t = $t.Replace('"__PROCESS_ID__"', [string]$ProcessId).Replace('__FLOW_MCP_URL__', $FlowUrl).Replace('__FLOW_PROCESS_NAME__', (J $ProcessName)).Replace('__PROCESS_NAME__', (J $Process)).Replace('__PROCESS_SLUG__', $Slug).Replace('__PERIOD__', $Period).Replace('__DATA_ROOT__', (J $DataRootRaw))
  WriteText $fp $t; $script:copied++
}

# ---- 3. checks ----
$jsonFiles = @('flow.project.json')
if ($Scaffold) { $jsonFiles += @('.mcp.json', '.vscode/mcp.json') }
foreach ($f in $jsonFiles) {
  try { $null = (ReadText (Join-Path $Repo $f)) | ConvertFrom-Json } catch { Fail "$f is not valid JSON" }
}
if (-not $DrInside) { Info 'data root is outside the repo: client data, unmasked validation results and profiles never land in a tracked folder' }
elseif ((Test-Path -LiteralPath (Join-Path $Repo '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
  Push-Location $Repo
  git check-ignore -q "$pdirRel/reference/test.xlsx"; $a = $LASTEXITCODE
  git check-ignore -q "$pdirRel/input/test.csv"; $b = $LASTEXITCODE
  Pop-Location
  if ($a -eq 0 -and $b -eq 0) { Info "gitignore check OK: client data files under '$pdirRel' are ignored" }
  else { Warn "gitignore check FAILED: data files under '$pdirRel' would not be ignored. Fix .gitignore before adding data." }
}
$pyCmd = if (Get-Command python -ErrorAction SilentlyContinue) { 'python' } elseif (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { $null }
if ($pyCmd) {   # the runtime resolver must agree with what was just scaffolded (unless an env var overrides it on purpose)
  Push-Location $Repo
  try {
    $env:FLOWKB_KIT_CHECKS = (Join-Path $Tpl 'tools/checks')
    $res = (& $pyCmd -B -c 'import os,sys; sys.path.insert(0,os.environ["FLOWKB_KIT_CHECKS"]); import check_common as cc; c,r=cc.load_cfg("flow.project.json"); i=cc.data_root_info(c,r); print(os.path.realpath(str(i["path"])))' 2>$null | Out-String).Trim()
  } catch { $res = '' }
  Pop-Location
  if (-not $res) { Warn 'could not run the data-root resolver (agent-kit/template/tools/checks/check_common.py); check paths.data_root in flow.project.json.' }
  elseif (($res -ne $DrPhys) -and -not ($env:FLOWKB_DATA_ROOT -or $env:DATA_ROOT)) { Warn "the runtime resolver reads the data root as '$res', not '$DrPhys'. Check paths.data_root." }
  else { Info "data root OK: $DrPhys" }
}
if (-not (Get-Command python -ErrorAction SilentlyContinue) -and -not (Get-Command py -ErrorAction SilentlyContinue)) { Warn 'Python not found: install Python 3.10+ for the profiler and verification scripts.' }
if (-not $env:FLOWKB_MCP_TOKEN) { Warn 'FLOWKB_MCP_TOKEN is not set in this session. VS Code must be started from an environment that has it (user env var, then restart VS Code).' }

Write-Host ""
if ($Scaffold) {
  Write-Host "Done: $($script:copied) file(s) written, $($script:skipped) kept. Nothing was committed. Kit files were copied (-Scaffold)."
  Write-Host "  Flow:     $FlowUrl  | Flow process $ProcessId `"$ProcessName`""
  Write-Host "  Process:  `"$Process`" (slug $Slug), period $Period"
  Write-Host "  Data:     $DrShow  (paths.data_root = `"$DataRootRaw`"; env FLOWKB_DATA_ROOT or DATA_ROOT overrides it per machine)"
  Write-Host "Next:"
  Write-Host "  1. Put the original workbook and any notes in:  $pdirRel/reference/   (input files in input/; the folder a file sits in sets its role)"
  Write-Host "  2. (once) pip install -r tools/requirements.txt"
  Write-Host "  3. Open the repo in VS Code (restarted after setting FLOWKB_MCP_TOKEN), start the flowKb MCP server"
  Write-Host "     (Chat > Customizations > MCP Servers), choose agent 'excel-decomposer' and run /decompose-workbook (an agent skill; type / in chat)."
  Write-Host "  4. Review .gitignore and 'git status' before the first commit."
} else {
  Write-Host "Done: $($script:copied) file(s) written, $($script:skipped) kept. Nothing was committed."
  Write-Host "  The process repo has only the pointer file flow.project.json (no kit folders)."
  Write-Host "  Flow:     $FlowUrl  | Flow process $ProcessId `"$ProcessName`""
  Write-Host "  Process:  `"$Process`" (slug $Slug), period $Period"
  Write-Host "  Data:     $DrShow  (paths.data_root = `"$DataRootRaw`"; env FLOWKB_DATA_ROOT or DATA_ROOT overrides it per machine)"
  Write-Host "Next:"
  Write-Host "  1. Put the original workbook and any notes in:  $pdirRel/reference/   (input files in input/; the folder a file sits in sets its role)"
  Write-Host "  2. Tools stay in the Flow agent-kit. From the process repo run, for example:"
  Write-Host "     python $(Join-Path $Tpl 'tools/scaffold_period.py') --period $Period"
  Write-Host "  3. To also copy the Copilot agent, skills and tools into this repo, re-run with -Scaffold."
  Write-Host "  4. Review 'git status' before the first commit (expect only flow.project.json, unless you already had other files)."
}
