#requires -Version 5.1
<#
Recover reports from an existing owned benchmark suite. No benchmark, game,
launcher, installer, dependency download, or cleanup is run by this script.
It reuses the already downloaded, SHA-256-pinned Python archive offline.
#>
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$SuiteRoot)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$recoveryUtf8 = New-Object System.Text.UTF8Encoding($false)
$recoveryProcess = $null
$recoveryExit = 1

function Assert-RecoveryPlainPath([string]$Path) {
    $currentPath = [IO.Path]::GetFullPath($Path)
    while (-not [string]::IsNullOrEmpty($currentPath)) {
        $entry = $null
        try { $entry = Get-Item -LiteralPath $currentPath -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Redirected recovery paths are not accepted.'
        }
        $parentPath = [IO.Path]::GetDirectoryName($currentPath)
        if ($parentPath -eq $currentPath) { break }
        $currentPath = $parentPath
    }
}

function Read-RecoveryJson([string]$Path) {
    Assert-RecoveryPlainPath $Path
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Required benchmark metadata is missing.' }
    if ((Get-Item -LiteralPath $Path).Length -gt 2MB) { throw 'Benchmark metadata exceeds the size limit.' }
    return ([IO.File]::ReadAllText($Path, $recoveryUtf8) | ConvertFrom-Json)
}

function Quote-RecoveryArgument([string]$Value) {
    $builder = New-Object Text.StringBuilder
    $null = $builder.Append('"')
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq '\') { $slashes++; continue }
        if ($character -eq '"') {
            $null = $builder.Append(('\' * (2 * $slashes + 1)))
            $null = $builder.Append('"')
        } else {
            $null = $builder.Append(('\' * $slashes))
            $null = $builder.Append($character)
        }
        $slashes = 0
    }
    $null = $builder.Append(('\' * (2 * $slashes)))
    $null = $builder.Append('"')
    return $builder.ToString()
}

try {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitProcess) {
        throw 'Use 64-bit Windows PowerShell 5.1.'
    }
    if (-not [IO.Path]::IsPathRooted($SuiteRoot)) { throw 'Provide the absolute path of the existing benchmark suite.' }
    $ownedSuite = [IO.Path]::GetFullPath($SuiteRoot).TrimEnd([char[]]@('\','/'))
    if ($ownedSuite -cnotmatch '^[A-Za-z]:\\' -or $ownedSuite.Substring(2).Contains(':')) {
        throw 'An ordinary local Windows directory is required.'
    }
    Assert-RecoveryPlainPath $ownedSuite
    $ownership = Read-RecoveryJson (Join-Path $ownedSuite '.blockharbor-benchmark-root.json')
    if ($ownership.format -ne 1 -or $ownership.purpose -cne 'blockharbor-windows-performance' -or
        $ownership.kind -cne 'suite' -or $ownership.nonce -cnotmatch '^[0-9a-f]{32}$' -or
        -not ([IO.Path]::GetFullPath($ownership.root)).TrimEnd([char[]]@('\','/')).Equals($ownedSuite, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The benchmark ownership marker does not match this directory.'
    }
    $recoveryScript = Join-Path $PSScriptRoot 'recover.py'
    foreach ($leaf in @('recover.py','report.py','runner_support.py','baseline-2.7.0.json')) {
        $required = Join-Path $PSScriptRoot $leaf
        Assert-RecoveryPlainPath $required
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) { throw 'The complete recovery toolkit is required.' }
    }
    $pinned = Read-RecoveryJson (Join-Path $PSScriptRoot 'baseline-2.7.0.json')
    $oldLock = Read-RecoveryJson (Join-Path $ownedSuite 'baseline-lock.json')
    if ($oldLock.executable.sha256 -cne $pinned.executable.sha256) {
        throw 'This recovery toolkit expects the published BlockHarbor 2.7.0 baseline.'
    }
    $savedPythonZip = Join-Path $ownedSuite 'downloads\python-embed.zip'
    Assert-RecoveryPlainPath $savedPythonZip
    if (-not (Test-Path -LiteralPath $savedPythonZip -PathType Leaf)) {
        throw 'The retained private Python ZIP is missing. No replacement was downloaded.'
    }
    if ((Get-FileHash -LiteralPath $savedPythonZip -Algorithm SHA256).Hash.ToLowerInvariant() -cne $pinned.bootstrap_python.sha256) {
        throw 'The retained Python ZIP failed its pinned SHA-256 check.'
    }

    $recoveryRoot = Join-Path $ownedSuite ('recovery-' + [Guid]::NewGuid().ToString('N'))
    Assert-RecoveryPlainPath $recoveryRoot
    if (Test-Path -LiteralPath $recoveryRoot) { throw 'A fresh recovery directory is required.' }
    $null = [IO.Directory]::CreateDirectory($recoveryRoot)
    $privatePython = Join-Path $recoveryRoot 'private-python'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    # The entire archive was checked against the original vendor SHA-256 above.
    # A fresh extraction avoids trusting any DLLs left in the former runtime.
    [IO.Compression.ZipFile]::ExtractToDirectory($savedPythonZip, $privatePython)
    $resultRoot = Join-Path $recoveryRoot 'result'
    $startInfo = New-Object Diagnostics.ProcessStartInfo
    $startInfo.FileName = Join-Path $privatePython 'python.exe'
    $recoveryArguments = @('-B','-X','utf8',$recoveryScript,'--suite-root',$ownedSuite,
        '--nonce',$ownership.nonce,'--output',$resultRoot)
    $startInfo.Arguments = (($recoveryArguments | ForEach-Object { Quote-RecoveryArgument $_ }) -join ' ')
    $startInfo.WorkingDirectory = $recoveryRoot
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = $recoveryUtf8
    $startInfo.StandardErrorEncoding = $recoveryUtf8
    foreach ($entry in @{LOCALAPPDATA='local'; APPDATA='roaming'; TEMP='temp'; TMP='temp'; TMPDIR='temp'}.GetEnumerator()) {
        $isolatedPath = Join-Path $recoveryRoot $entry.Value
        $null = [IO.Directory]::CreateDirectory($isolatedPath)
        $startInfo.EnvironmentVariables[$entry.Key] = $isolatedPath
    }
    foreach ($name in @('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','VIRTUAL_ENV','CONDA_PREFIX')) {
        $startInfo.EnvironmentVariables.Remove($name)
    }
    $startInfo.EnvironmentVariables['PYTHONDONTWRITEBYTECODE'] = '1'
    Write-Host 'Recovering existing measurements only. No benchmark or dependency download is being repeated.'
    $recoveryProcess = [Diagnostics.Process]::Start($startInfo)
    # Both pipes are drained concurrently. CreateNoWindow otherwise hides Python
    # errors on Windows, which concealed the original report-schema failure.
    $standardOutput = $recoveryProcess.StandardOutput.ReadToEndAsync()
    $standardError = $recoveryProcess.StandardError.ReadToEndAsync()
    $recoveryTimer = [Diagnostics.Stopwatch]::StartNew()
    while (-not $recoveryProcess.WaitForExit(1000)) {
        if ($recoveryTimer.Elapsed.TotalSeconds -gt 120) { throw 'Report recovery exceeded its two-minute limit.' }
    }
    $recoveryExit = $recoveryProcess.ExitCode
    $outputText = $standardOutput.GetAwaiter().GetResult()
    $errorText = $standardError.GetAwaiter().GetResult()
    if (-not [string]::IsNullOrWhiteSpace($outputText)) { Write-Host $outputText.TrimEnd() }
    if (-not [string]::IsNullOrWhiteSpace($errorText)) {
        if ($errorText.Length -gt 4000) { $errorText = $errorText.Substring($errorText.Length - 4000) }
        Write-Warning $errorText.TrimEnd()
    }
    $reportBundle = Join-Path $resultRoot 'reports-to-share.zip'
    if (Test-Path -LiteralPath $reportBundle -PathType Leaf) { Write-Host ('Attach this ZIP: ' + $reportBundle) }
    if ($recoveryExit -ne 0) { Write-Warning 'Recovery was partial. The original measurement files were retained unchanged.' }
} catch {
    Write-Warning ('Report recovery failed: ' + $_.Exception.Message)
    $recoveryExit = 1
} finally {
    if ($null -ne $recoveryProcess) {
        if (-not $recoveryProcess.HasExited) {
            # This exact process is a new report-only Python helper. No launcher,
            # Java, browser or pre-existing process is started or stopped here.
            $recoveryProcess.Kill()
            $null = $recoveryProcess.WaitForExit(5000)
        }
        $recoveryProcess.Dispose()
    }
}
exit $recoveryExit
