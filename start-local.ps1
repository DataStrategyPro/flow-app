<#
.SYNOPSIS
    Start the local Flow KB app on Windows.

.DESCRIPTION
    Creates a .venv if one is missing, installs requirements, and starts
    the local-only Flow KB app (no login, loopback only) in the foreground.

    The app is started with the venv's python.exe and the full path to
    main.py, so .\stop-local.ps1 can recognise it (command line contains
    main.py and this folder). The script never sets FLOWKB_HOST; the app
    binds 127.0.0.1 only and will refuse to start if that variable points
    at a non-loopback address.

    Execution policy: if PowerShell blocks this file, run:

        powershell -ExecutionPolicy Bypass -File .\start-local.ps1

    or, if you downloaded the file, unblock it once:

        Unblock-File .\start-local.ps1

.PARAMETER Port
    Listen port. Defaults to the FLOWKB_PORT environment variable, or
    5001 if that is not set. Must be an integer from 1 to 65535.

.PARAMETER Background
    Start the app in a separate process (no console window on Windows
    PowerShell 5.1 when stdout/stderr are redirected), write logs to
    your temp folder, print the PID, and return. Stop it from another
    window with .\stop-local.ps1 -Port <port>. A windowless process may
    ignore a graceful stop; use -Force if it is still listening.

.EXAMPLE
    .\start-local.ps1

.EXAMPLE
    .\start-local.ps1 -Port 8080

.EXAMPLE
    .\start-local.ps1 -p 8080

.EXAMPLE
    .\start-local.ps1 -Port 8080 -Background
#>
[CmdletBinding()]
param(
    [Parameter()]
    [Alias('p')]
    [int]$Port,

    [switch]$Background
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 has no $PSNativeCommandUseErrorActionPreference.
# PowerShell 7.4+ can treat a non-zero native exit as a terminating error;
# turn that off so we can check $LASTEXITCODE ourselves.
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -Scope Global -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

if (-not $PSScriptRoot) {
    Write-Host "error: run this script as a file (for example .\\start-local.ps1) so it can see the Flow KB folder." -ForegroundColor Red
    exit 2
}

function Write-UsageError {
    param([string]$Message)
    Write-Host "error: $Message" -ForegroundColor Red
    exit 2
}

function Test-IsWindowsOs {
    if ($null -ne (Get-Variable -Name IsWindows -ErrorAction SilentlyContinue)) {
        return [bool]$IsWindows
    }
    return $env:OS -eq 'Windows_NT'
}

function Get-VenvPythonPath {
    param([string]$Root)
    $venvDir = Join-Path $Root '.venv'
    if (Test-IsWindowsOs) {
        return Join-Path (Join-Path $venvDir 'Scripts') 'python.exe'
    }
    return Join-Path (Join-Path $venvDir 'bin') 'python'
}

function Get-PythonVersionInfo {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$PrefixArgs = @()
    )
    $invokeArgs = @()
    if ($PrefixArgs -and $PrefixArgs.Count -gt 0) { $invokeArgs += $PrefixArgs }
    $invokeArgs += @('-c', 'import sys; print("%d.%d.%d" % sys.version_info[:3])')
    $previousEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Exe @invokeArgs 2>&1
        $code = $LASTEXITCODE
    }
    catch {
        return $null
    }
    finally {
        $ErrorActionPreference = $previousEap
    }
    if ($null -ne $code -and $code -ne 0) { return $null }
    $text = ($output | ForEach-Object { "$_" }) -join "`n"
    if ($text -match '(\d+)\.(\d+)\.(\d+)') {
        return [pscustomobject]@{
            Major  = [int]$Matches[1]
            Minor  = [int]$Matches[2]
            Patch  = [int]$Matches[3]
            String = $Matches[0]
        }
    }
    return $null
}

function Test-VersionAtLeast310 {
    param($Version)
    if (-not $Version) { return $false }
    if ($Version.Major -gt 3) { return $true }
    if ($Version.Major -lt 3) { return $false }
    return ($Version.Minor -ge 10)
}

function Resolve-BootstrapPython {
    $candidates = New-Object System.Collections.Generic.List[object]
    if (Get-Command 'py' -ErrorAction SilentlyContinue) {
        [void]$candidates.Add([pscustomobject]@{ Exe = 'py'; PrefixArgs = @('-3'); Label = 'py -3' })
    }
    if (Get-Command 'python' -ErrorAction SilentlyContinue) {
        [void]$candidates.Add([pscustomobject]@{ Exe = 'python'; PrefixArgs = @(); Label = 'python' })
    }
    # python3 is unusual on Windows PATH, but is the usual name on Unix
    # (and this script is written to run under PowerShell 7 there too).
    if (Get-Command 'python3' -ErrorAction SilentlyContinue) {
        [void]$candidates.Add([pscustomobject]@{ Exe = 'python3'; PrefixArgs = @(); Label = 'python3' })
    }

    if ($candidates.Count -eq 0) {
        Write-UsageError "Python was not found. Install Python 3.10 or later from https://www.python.org/downloads/ and tick 'Add python.exe to PATH', or install the py launcher. Then re-run this script."
    }

    $foundButOld = New-Object System.Collections.Generic.List[string]
    foreach ($candidate in $candidates) {
        $ver = Get-PythonVersionInfo -Exe $candidate.Exe -PrefixArgs $candidate.PrefixArgs
        if (-not $ver) { continue }
        if (Test-VersionAtLeast310 $ver) {
            return [pscustomobject]@{
                Exe        = $candidate.Exe
                PrefixArgs = $candidate.PrefixArgs
                Label      = $candidate.Label
                Version    = $ver
            }
        }
        [void]$foundButOld.Add("$($candidate.Label) $($ver.String)")
    }

    if ($foundButOld.Count -gt 0) {
        Write-UsageError "Flow KB needs Python 3.10 or later. Found: $($foundButOld -join ', ')."
    }
    Write-UsageError "Python was not found or did not report a version. Install Python 3.10 or later from https://www.python.org/downloads/ and tick 'Add python.exe to PATH', or install the py launcher."
}

function Ensure-VenvPython {
    param([string]$Root)
    $venvPython = Get-VenvPythonPath -Root $Root
    if (-not (Test-Path -LiteralPath $venvPython)) {
        $bootstrap = Resolve-BootstrapPython
        $venvDir = Join-Path $Root '.venv'
        Write-Host "Creating virtual environment at $venvDir with $($bootstrap.Label) ($($bootstrap.Version.String))."
        $createArgs = @()
        if ($bootstrap.PrefixArgs -and $bootstrap.PrefixArgs.Count -gt 0) { $createArgs += $bootstrap.PrefixArgs }
        $createArgs += @('-m', 'venv', $venvDir)
        $previousEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $bootstrap.Exe @createArgs
            $createCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previousEap
        }
        if ($createCode -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
            Write-UsageError "Failed to create the virtual environment at $venvDir (exit $createCode). Check that Python 3.10 or later is installed."
        }
    }

    $venvVer = Get-PythonVersionInfo -Exe $venvPython
    if (-not (Test-VersionAtLeast310 $venvVer)) {
        $shown = if ($venvVer) { $venvVer.String } else { 'unknown' }
        Write-UsageError "The virtual environment at $venvPython is Python $shown. Flow KB needs Python 3.10 or later. Delete the .venv folder and re-run this script."
    }
    return $venvPython
}

# Resolve the listen port: -Port / -p, else FLOWKB_PORT, else 5001.
# Use PSBoundParameters so an explicit -Port 0 is rejected, not treated as "unset".
if (-not $PSBoundParameters.ContainsKey('Port')) {
    if ($null -ne $env:FLOWKB_PORT -and $env:FLOWKB_PORT -ne '') {
        if ($env:FLOWKB_PORT -notmatch '^\d+$') {
            Write-UsageError "FLOWKB_PORT must be an integer from 1 to 65535 (got: $($env:FLOWKB_PORT))"
        }
        $Port = [int]$env:FLOWKB_PORT
    }
    else {
        $Port = 5001
    }
}
if ($Port -lt 1 -or $Port -gt 65535) {
    Write-UsageError "Port must be an integer from 1 to 65535 (got: $Port)"
}

Set-Location -LiteralPath $PSScriptRoot
$env:FLOWKB_PORT = [string]$Port
# Never set FLOWKB_HOST. Warn if the environment would make the app refuse.
if ($env:FLOWKB_HOST) {
    $hostValue = $env:FLOWKB_HOST.Trim()
    $loopback = @('127.0.0.1', 'localhost', '::1', '0:0:0:0:0:0:0:1')
    if ($hostValue -ne '' -and $loopback -notcontains $hostValue) {
        Write-Host "warning: FLOWKB_HOST is set to '$hostValue'. This app only binds a loopback address and will refuse to start. Unset it, or set it to 127.0.0.1." -ForegroundColor Yellow
    }
}

$venvPython = Ensure-VenvPython -Root $PSScriptRoot
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
if (-not (Test-Path -LiteralPath $requirements)) {
    Write-UsageError "requirements.txt was not found in $PSScriptRoot"
}

$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & $venvPython -m pip install -q -r $requirements
    $pipCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousEap
}
if ($pipCode -ne 0) {
    Write-UsageError "pip install failed (exit $pipCode)."
}

$mainPy = Join-Path $PSScriptRoot 'main.py'
if (-not (Test-Path -LiteralPath $mainPy)) {
    Write-UsageError "main.py was not found in $PSScriptRoot"
}

$url = "http://127.0.0.1:$Port"
$health = "$url/api/health"

if ($Background) {
    $tempDir = $env:TEMP
    if (-not $tempDir) { $tempDir = [System.IO.Path]::GetTempPath() }
    $outLog = Join-Path $tempDir "flow-kb-$Port.out.log"
    $errLog = Join-Path $tempDir "flow-kb-$Port.err.log"
    # Start-Process -WindowStyle cannot be combined with -RedirectStandardOutput
    # in Windows PowerShell 5.1. Redirecting stdout/stderr to files outside
    # the repo is more useful for a background server; the file handles stay
    # open after this script exits. Use the full path to main.py so
    # stop-local.ps1's command-line match (main.py + this folder) succeeds
    # even if the working directory cannot be read.
    #
    # On Windows, Start-Process already detaches the child so it survives
    # this script exiting. On Unix, Start-Process leaves the child in the
    # same session, so it would get SIGHUP when we exit; start it under
    # setsid when that command exists. After exec, the process command
    # line is still the venv python plus the full path to main.py.
    $filePath = $venvPython
    $argList = @("`"$mainPy`"")
    if (-not (Test-IsWindowsOs)) {
        $setsid = Get-Command 'setsid' -ErrorAction SilentlyContinue
        if ($setsid) {
            $filePath = $setsid.Source
            $argList = @("`"$venvPython`"", "`"$mainPy`"")
        }
        else {
            Write-Host "warning: setsid was not found; the app may stop when this script exits. Install util-linux, or start without -Background." -ForegroundColor Yellow
        }
    }
    $startParams = @{
        FilePath               = $filePath
        ArgumentList           = $argList
        WorkingDirectory       = $PSScriptRoot
        RedirectStandardOutput = $outLog
        RedirectStandardError  = $errLog
        PassThru               = $true
    }
    try {
        $proc = Start-Process @startParams
    }
    catch {
        Write-UsageError "Failed to start Flow KB in the background: $_"
    }
    if (-not $proc) {
        Write-UsageError "Failed to start Flow KB in the background (no process object was returned)."
    }
    Start-Sleep -Milliseconds 800
    if ($proc.HasExited) {
        Write-Host "error: Flow KB exited immediately (exit $($proc.ExitCode)). Check the logs:" -ForegroundColor Red
        Write-Host "  $outLog"
        Write-Host "  $errLog"
        exit 1
    }
    Write-Host "Opening $url (background, PID $($proc.Id))"
    Write-Host "Logs: $outLog"
    Write-Host "      $errLog"
    Write-Host "Stop: from another window run:"
    Write-Host "  .\stop-local.ps1 -Port $Port"
    Write-Host "  (use -Force if a graceful stop is ignored.)"
    Write-Host "Health check: $health"
    exit 0
}

Write-Host "Opening $url"
Write-Host "Stop: press Ctrl+C in this window, or from another window run:"
Write-Host "  .\stop-local.ps1 -Port $Port"
Write-Host "Health check: $health"

$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & $venvPython $mainPy
    $appCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousEap
}
if ($null -eq $appCode) { $appCode = 0 }
exit $appCode
