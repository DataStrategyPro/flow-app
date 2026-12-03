<#
.SYNOPSIS
    Stop the local Flow KB app on Windows.

.DESCRIPTION
    Finds whatever is listening on the Flow KB port (default 5001, or
    FLOWKB_PORT) and stops it only if it is a Python process whose command
    line includes main.py and whose working directory or command line
    points at this script's folder (the Flow KB checkout).

    Safety: processes that do not match are refused, with a reason, and
    are not killed. The matching processes are printed (PID, name,
    command line) before anything is stopped.

    Windows signal semantics (please read):
    Windows has no SIGTERM. The default "graceful" stop uses
    taskkill without /F, which sends WM_CLOSE to processes that have a
    window. Console apps started without a window often ignore this, so
    a graceful stop may do nothing. After a short wait the script
    reports whether the port is free and, if not, tells you to rerun
    with -Force.

    -Force is a hard kill (taskkill /F /T and Stop-Process -Force).
    That is the SIGKILL equivalent, not SIGTERM.

    If this build is started with uvicorn reload=True, the process
    listening on the port may be the worker, not the parent reloader.
    The script walks ParentProcessId to find the parent python main.py
    for this folder, and also includes multiprocessing spawn children
    whose parent is that Flow process.

.PARAMETER Port
    TCP port to look for. Defaults to the FLOWKB_PORT environment
    variable, or 5001 if that is not set.

.PARAMETER Force
    Hard-kill the Flow KB process tree. This is the SIGKILL equivalent.

.PARAMETER Yes
    Do not ask for confirmation after printing the target processes
    (the default already proceeds after printing; this flag is for
    scripts).

.EXAMPLE
    .\stop-local.ps1

.EXAMPLE
    .\stop-local.ps1 -Port 8080 -Force

.EXAMPLE
    .\stop-local.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [int]$Port = 0,
    [switch]$Force,
    [switch]$Yes
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Port -le 0) {
    if ($env:FLOWKB_PORT -and $env:FLOWKB_PORT -match '^\d+$') {
        $Port = [int]$env:FLOWKB_PORT
    }
    else {
        $Port = 5001
    }
}

if (-not $PSScriptRoot) {
    Write-Error "Run this script as a file (for example .\\stop-local.ps1) so it can see the Flow KB folder."
    exit 2
}

function Get-NormalizedPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $trimmed = $Path.Trim().Trim('"').Replace('/', '\')
    try {
        return [System.IO.Path]::GetFullPath($trimmed).TrimEnd('\').ToLowerInvariant()
    }
    catch {
        return $trimmed.TrimEnd('\').ToLowerInvariant()
    }
}

$FlowRoot = Get-NormalizedPath $PSScriptRoot

function Test-IsPythonProcess {
    param($Process)
    if (-not $Process -or -not $Process.Name) { return $false }
    return $Process.Name -match '^(python(\d+)?(w)?|py)\.exe$'
}

function Test-CommandLineHasMainPy {
    param([string]$CommandLine)
    if ([string]::IsNullOrWhiteSpace($CommandLine)) { return $false }
    return $CommandLine -match '(^|[\\/""\s])main\.py([""\s]|$)'
}

# Best-effort working directory for a process (64-bit Windows).
# Returns $null if it cannot be read (permissions, bitness, or API failure).
function Get-ProcessWorkingDirectory {
    param([int]$ProcessId)
    try {
        if (-not ('FlowKb.ProcessCwd' -as [type])) {
            Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;

namespace FlowKb {
    public static class ProcessCwd {
        private const uint PROCESS_QUERY_INFORMATION = 0x0400;
        private const uint PROCESS_VM_READ = 0x0010;
        private const int ProcessBasicInformation = 0;

        [StructLayout(LayoutKind.Sequential)]
        private struct PROCESS_BASIC_INFORMATION {
            public IntPtr Reserved1;
            public IntPtr PebBaseAddress;
            public IntPtr Reserved2_0;
            public IntPtr Reserved2_1;
            public IntPtr UniqueProcessId;
            public IntPtr InheritedFromUniqueProcessId;
        }

        [DllImport("ntdll.dll")]
        private static extern int NtQueryInformationProcess(
            IntPtr processHandle, int processInformationClass,
            ref PROCESS_BASIC_INFORMATION processInformation,
            int processInformationLength, out int returnLength);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint access, bool inherit, int processId);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool ReadProcessMemory(
            IntPtr process, IntPtr baseAddress, byte[] buffer,
            IntPtr size, out IntPtr bytesRead);

        public static string GetWorkingDirectory(int processId) {
            if (IntPtr.Size != 8) return null;
            IntPtr handle = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, false, processId);
            if (handle == IntPtr.Zero) return null;
            try {
                PROCESS_BASIC_INFORMATION pbi = new PROCESS_BASIC_INFORMATION();
                int retLen;
                if (NtQueryInformationProcess(handle, ProcessBasicInformation, ref pbi,
                    Marshal.SizeOf(pbi), out retLen) != 0) return null;
                // PEB + 0x20 is ProcessParameters on 64-bit Windows
                byte[] ptrBuf = new byte[8];
                IntPtr read;
                IntPtr procParamsAddr = IntPtr.Add(pbi.PebBaseAddress, 0x20);
                if (!ReadProcessMemory(handle, procParamsAddr, ptrBuf, (IntPtr)8, out read)) return null;
                IntPtr processParameters = (IntPtr)BitConverter.ToInt64(ptrBuf, 0);
                // RTL_USER_PROCESS_PARAMETERS.CurrentDirectory.DosPath is a UNICODE_STRING at offset 0x38
                byte[] usBuf = new byte[16];
                if (!ReadProcessMemory(handle, IntPtr.Add(processParameters, 0x38), usBuf, (IntPtr)16, out read)) return null;
                ushort length = BitConverter.ToUInt16(usBuf, 0);
                IntPtr buffer = (IntPtr)BitConverter.ToInt64(usBuf, 8);
                if (length == 0 || buffer == IntPtr.Zero) return null;
                byte[] pathBuf = new byte[length];
                if (!ReadProcessMemory(handle, buffer, pathBuf, (IntPtr)length, out read)) return null;
                return Encoding.Unicode.GetString(pathBuf).TrimEnd('\\', '\0', ' ');
            }
            finally {
                CloseHandle(handle);
            }
        }
    }
}
"@
        }
        return [FlowKb.ProcessCwd]::GetWorkingDirectory($ProcessId)
    }
    catch {
        return $null
    }
}

function Test-PointsAtFlowFolder {
    param($Process, [string]$Root)
    if (-not $Process) { return $false }

    if ($Process.ExecutablePath) {
        $exe = Get-NormalizedPath $Process.ExecutablePath
        if ($exe -and ($exe -eq $Root -or $exe.StartsWith($Root + '\'))) { return $true }
    }

    if ($Process.CommandLine) {
        $cl = $Process.CommandLine.Replace('/', '\').ToLowerInvariant()
        if ($cl.Contains($Root)) { return $true }
    }

    $cwd = Get-ProcessWorkingDirectory -ProcessId ([int]$Process.ProcessId)
    if ($cwd) {
        $cwdN = Get-NormalizedPath $cwd
        if ($cwdN -and ($cwdN -eq $Root -or $cwdN.StartsWith($Root + '\'))) { return $true }
    }

    return $false
}

function Test-IsFlowMain {
    param($Process, [string]$Root)
    if (-not (Test-IsPythonProcess $Process)) { return $false }
    if (-not (Test-CommandLineHasMainPy $Process.CommandLine)) { return $false }
    return Test-PointsAtFlowFolder -Process $Process -Root $Root
}

function Get-ListenerPids {
    param([int]$ListenPort)

    $found = New-Object System.Collections.Generic.List[int]
    $usedNetstat = $false

    $cmd = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
    if ($cmd) {
        try {
            $conns = Get-NetTCPConnection -State Listen -LocalPort $ListenPort -ErrorAction Stop
            foreach ($c in @($conns)) {
                if ($c.OwningProcess) { [void]$found.Add([int]$c.OwningProcess) }
            }
        }
        catch {
            $usedNetstat = $true
        }
    }
    else {
        $usedNetstat = $true
    }

    if ($usedNetstat -or $found.Count -eq 0) {
        # Fall back to netstat if the cmdlet is missing, threw, or found
        # nothing (some locked-down Windows builds have a broken cmdlet).
        # If the cmdlet already found listeners, keep them and only use
        # netstat when we had to.
        if ($usedNetstat) {
            $found.Clear()
            $lines = & netstat -ano 2>$null
            foreach ($line in $lines) {
                if ($line -match '^\s*TCP\s+(\S+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                    $local = $Matches[1]
                    $procId = [int]$Matches[2]
                    $localPort = $null
                    if ($local -match '\]:(\d+)$') { $localPort = [int]$Matches[1] }
                    elseif ($local -match ':(\d+)$') { $localPort = [int]$Matches[1] }
                    if ($localPort -eq $ListenPort -and $procId -gt 0) {
                        [void]$found.Add($procId)
                    }
                }
            }
        }
    }

    return @($found | Select-Object -Unique)
}

function Get-ProcessMap {
    $map = @{}
    $all = Get-CimInstance -ClassName Win32_Process
    foreach ($p in $all) {
        $map[[int]$p.ProcessId] = $p
    }
    return $map
}

function Get-ChildrenOf {
    param($ProcessMap, [int]$ParentId)
    $children = @()
    foreach ($key in $ProcessMap.Keys) {
        $p = $ProcessMap[$key]
        if ([int]$p.ParentProcessId -eq $ParentId) { $children += $p }
    }
    return $children
}

function Get-RootsAndTree {
    param($ProcessMap, [int[]]$Seeds)

    $targets = @{}
    $queue = New-Object System.Collections.Generic.Queue[int]
    foreach ($s in $Seeds) {
        if ($s -and $ProcessMap.ContainsKey($s) -and -not $targets.ContainsKey($s)) {
            $targets[$s] = $ProcessMap[$s]
            $queue.Enqueue($s)
        }
    }
    while ($queue.Count -gt 0) {
        $current = $queue.Dequeue()
        foreach ($child in (Get-ChildrenOf -ProcessMap $ProcessMap -ParentId $current)) {
            $cid = [int]$child.ProcessId
            if ($targets.ContainsKey($cid)) { continue }
            # Include python children (reload workers, multiprocessing
            # spawn children) of a confirmed Flow main.py process.
            if (Test-IsPythonProcess $child) {
                $targets[$cid] = $child
                $queue.Enqueue($cid)
            }
        }
    }
    return $targets
}

function Write-ProcessTable {
    param($Processes)
    foreach ($p in ($Processes | Sort-Object ProcessId)) {
        $cl = $p.CommandLine
        if ([string]::IsNullOrWhiteSpace($cl)) { $cl = '(command line not available)' }
        Write-Host ("  PID {0,-8} {1,-16} {2}" -f $p.ProcessId, $p.Name, $cl)
    }
}

$listenerPids = @(Get-ListenerPids -ListenPort $Port)
if ($listenerPids.Count -eq 0) {
    Write-Host "No process is listening on port $Port. Nothing to stop."
    exit 0
}

$processMap = Get-ProcessMap
$seeds = New-Object System.Collections.Generic.List[int]
$refusals = New-Object System.Collections.Generic.List[string]

foreach ($lid in $listenerPids) {
    if (-not $processMap.ContainsKey($lid)) {
        [void]$refusals.Add("PID $lid is listening on port $Port, but its process details could not be read.")
        continue
    }
    $listener = $processMap[$lid]

    $match = $null
    $walk = $listener
    $guard = 0
    while ($walk -and $guard -lt 32) {
        $guard++
        if (Test-IsFlowMain -Process $walk -Root $FlowRoot) {
            $match = $walk
            break
        }
        $ppid = [int]$walk.ParentProcessId
        if ($ppid -le 0 -or -not $processMap.ContainsKey($ppid)) { break }
        $walk = $processMap[$ppid]
    }

    if ($match) {
        [void]$seeds.Add([int]$match.ProcessId)
        if ([int]$match.ProcessId -ne $lid -and (Test-IsPythonProcess $listener)) {
            # Worker listening on the port; include it too (also pulled
            # in via the tree walk from the parent).
            [void]$seeds.Add($lid)
        }
        continue
    }

    # Listener is not in a Flow main.py parent chain. It still might
    # itself be a spawn child whose command line lacks main.py but
    # whose parent is Flow; the walk above already covered parents.
    # Refuse anything else.
    $whyName = $listener.Name
    $whyCl = $listener.CommandLine
    if ([string]::IsNullOrWhiteSpace($whyCl)) { $whyCl = '(command line not available)' }
    $reason = "PID $lid ($whyName) is listening on port $Port, but it is not a python main.py process for this Flow KB folder ($($PSScriptRoot)). Command line: $whyCl"
    if (-not (Test-IsPythonProcess $listener)) {
        $reason = "PID $lid ($whyName) is listening on port $Port, but it is not a Python process. Refusing to kill it. Command line: $whyCl"
    }
    elseif (-not (Test-CommandLineHasMainPy $listener.CommandLine) -and -not (Test-IsFlowMain -Process $listener -Root $FlowRoot)) {
        $reason = "PID $lid ($whyName) is listening on port $Port, and it is Python, but its command line does not include main.py for this Flow KB folder. Refusing to kill it. Command line: $whyCl"
    }
    elseif (-not (Test-PointsAtFlowFolder -Process $listener -Root $FlowRoot)) {
        $reason = "PID $lid ($whyName) is listening on port $Port and looks like python main.py, but it does not point at this Flow KB folder ($($PSScriptRoot)). Refusing to kill it. Command line: $whyCl"
    }
    [void]$refusals.Add($reason)
}

# Also pick up any other python main.py in this folder whose parent is
# already a seed (reload / multiprocessing siblings started the same way).
foreach ($key in @($processMap.Keys)) {
    $p = $processMap[$key]
    if (Test-IsFlowMain -Process $p -Root $FlowRoot) {
        $ppid = [int]$p.ParentProcessId
        if (@($seeds) -contains [int]$p.ProcessId) { continue }
        if (@($seeds) -contains $ppid) { [void]$seeds.Add([int]$p.ProcessId) }
    }
}

if ($seeds.Count -eq 0) {
    Write-Host "Refusing to kill anything. Nothing listening on port $Port is the Flow KB app from this folder."
    foreach ($r in $refusals) { Write-Host "  $r" }
    exit 1
}

$targets = Get-RootsAndTree -ProcessMap $processMap -Seeds @($seeds)

Write-Host "About to stop these Flow KB process(es) for port $Port, folder $PSScriptRoot :"
Write-ProcessTable -Processes $targets.Values

if ($refusals.Count -gt 0) {
    Write-Host "Other listeners on this port were left alone:"
    foreach ($r in $refusals) { Write-Host "  $r" }
}

$targetPids = @($targets.Keys | Sort-Object)

# Prefer stopping the root(s) of the tree (parents before their
# children when graceful; /T on roots when forcing).
$rootPids = @()
foreach ($tid in $targetPids) {
    $parentId = [int]$targets[$tid].ParentProcessId
    if (-not $targets.ContainsKey($parentId)) { $rootPids += $tid }
}
if ($rootPids.Count -eq 0) { $rootPids = $targetPids }

if ($WhatIfPreference) {
    Write-Host "WhatIf: no process was stopped."
    exit 0
}

if (-not $PSCmdlet.ShouldProcess(("PID(s) " + ($targetPids -join ', ')), $(if ($Force) { 'hard kill' } else { 'graceful stop' }))) {
    Write-Host "Cancelled."
    exit 0
}

function Test-PortInUse {
    param([int]$ListenPort)
    $pids = @(Get-ListenerPids -ListenPort $ListenPort)
    return ($pids.Count -gt 0)
}

function Test-AnyAlive {
    param([int[]]$Pids)
    foreach ($id in $Pids) {
        if (Get-Process -Id $id -ErrorAction SilentlyContinue) { return $true }
    }
    return $false
}

$stopFailed = $false

if ($Force) {
    Write-Host "Hard-killing the process tree (-Force is the SIGKILL equivalent on Windows)."
    foreach ($rid in $rootPids) {
        & taskkill /F /T /PID $rid 2>&1 | Out-Host
    }
    Start-Sleep -Milliseconds 400
    foreach ($id in $targetPids) {
        if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
            try { Stop-Process -Id $id -Force -ErrorAction Stop }
            catch { Write-Host "Stop-Process -Force failed for PID $id : $_"; $stopFailed = $true }
        }
    }
}
else {
    Write-Host "Requesting a graceful stop (taskkill without /F; closest to SIGTERM on Windows, and it may be ignored by a windowless console process)."
    foreach ($id in $targetPids) {
        & taskkill /PID $id 2>&1 | Out-Host
    }
    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-AnyAlive -Pids $targetPids) -and -not (Test-PortInUse -ListenPort $Port)) { break }
        Start-Sleep -Milliseconds 400
    }
}

Start-Sleep -Milliseconds 300
$stillAlive = Test-AnyAlive -Pids $targetPids
$portBusy = Test-PortInUse -ListenPort $Port

if ($portBusy -or $stillAlive -or $stopFailed) {
    if ($stillAlive) {
        Write-Host "These process(es) are still running:"
        $left = @()
        foreach ($id in $targetPids) {
            if ($processMap.ContainsKey($id) -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
                $left += $processMap[$id]
            }
        }
        if ($left.Count -gt 0) { Write-ProcessTable -Processes $left }
        else { Write-Host "  (PIDs still alive: $($targetPids -join ', '))" }
    }
    if ($portBusy) {
        Write-Host "Port $Port is still in use."
    }
    if (-not $Force) {
        Write-Host "Graceful stop did not finish. Re-run with -Force for a hard kill (the SIGKILL equivalent)."
    }
    exit 1
}

Write-Host "Flow KB is stopped. Port $Port is free."
exit 0
