#requires -Version 5.1
<#
Opt-in Windows measurements. No release, installation, real profile copying,
cache deletion, machine network changes, or GitHub Actions dispatch.
The default is five baseline repetitions; a candidate is optional and explicit.
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 10)][int]$Runs = 5,
    [ValidateSet('All', 'Startup', 'UI')][string]$Phase = 'All',
    [string]$OutputRoot = '',
    [string]$BaselineExe = '',
    [string]$ReuseFromSuite = '',
    [string]$CandidateExe = '',
    [switch]$BuildCandidate,
    [string]$CandidateSource = '',
    [string]$GoExecutable = 'go',
    [ValidateRange(30, 3600)][int]$StartupTimeoutSeconds = 180,
    [ValidateRange(120, 3600)][int]$GameTimeoutSeconds = 1800
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Utf8 = New-Object System.Text.UTF8Encoding($false)
$SourceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$SupportScript = Join-Path $PSScriptRoot 'runner_support.py'
$PreparationScript = Join-Path $PSScriptRoot 'preparation_probe.py'
$UiScript = Join-Path $PSScriptRoot 'Measure-LauncherUI.ps1'
$ReportScript = Join-Path $PSScriptRoot 'report.py'
$LockFile = Join-Path $PSScriptRoot 'baseline-2.7.0.json'
$Nonce = [Guid]::NewGuid().ToString('N')
$SuiteRoot = $null
$BootstrapPython = $null
$Variants = @()
$Acceptance = @()
$SuiteFailed = $false
$ReuseRoot = ''

function Assert-PlainPath([string]$Path) {
    $itemPath = [IO.Path]::GetFullPath($Path)
    while (-not [string]::IsNullOrEmpty($itemPath)) {
        $item = $null
        try { $item = Get-Item -LiteralPath $itemPath -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $item) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Symlinks and junctions are not accepted by the benchmark.'
            }
        }
        $parentPath = [IO.Path]::GetDirectoryName($itemPath)
        if ($parentPath -eq $itemPath) { break }
        $itemPath = $parentPath
    }
}

function Assert-InSuite([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    Assert-PlainPath $full
    if (-not $full.StartsWith($SuiteRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'A write would leave the newly created benchmark directory.'
    }
    return $full
}

function Save-Json([string]$Path, $Value) {
    $path = Assert-InSuite $Path
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    if (Test-Path -LiteralPath $path) { throw 'Refusing to overwrite an existing benchmark output.' }
    [IO.File]::WriteAllText($path, (($Value | ConvertTo-Json -Depth 30) + [Environment]::NewLine), $Utf8)
}

function Quote-Argument([string]$Value) {
    # CommandLineToArgvW-compatible quoting for .NET Framework ProcessStartInfo.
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

function Invoke-Child([string]$Executable, [string[]]$Arguments, [string]$WorkingRoot, [switch]$AllowFailure) {
    $working = Assert-InSuite $WorkingRoot
    $null = [IO.Directory]::CreateDirectory($working)
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $Executable
    $start.Arguments = (($Arguments | ForEach-Object { Quote-Argument $_ }) -join ' ')
    $start.WorkingDirectory = $working
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardError = $true
    # Show bounded helper failures locally. Raw stderr is not persisted or put
    # into the shareable report bundle; subprocess arguments are not inspected.
    foreach ($entry in @{LOCALAPPDATA='local'; APPDATA='roaming'; TEMP='tmp'; TMP='tmp'; TMPDIR='tmp'}.GetEnumerator()) {
        $folder = Assert-InSuite (Join-Path $working $entry.Value)
        $null = [IO.Directory]::CreateDirectory($folder)
        $start.EnvironmentVariables[$entry.Key] = $folder
    }
    foreach ($name in @('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','VIRTUAL_ENV','CONDA_PREFIX','JAVA_HOME','JDK_HOME',
                        'BLOCKHARBOR_LAUNCHER_EXE','BLOCKHARBOR_BOOTSTRAP_PID','BLOCKHARBOR_BOOTSTRAP_PREPARED')) {
        $start.EnvironmentVariables.Remove($name)
    }
    $start.EnvironmentVariables['PYTHONDONTWRITEBYTECODE'] = '1'
    $start.EnvironmentVariables['BLOCKHARBOR_SIGN_MODE'] = 'none'
    $start.EnvironmentVariables['GOTOOLCHAIN'] = 'local'
    foreach ($key in @('GOCACHE','GOMODCACHE','GOTMPDIR')) {
        $folder = Assert-InSuite (Join-Path $SuiteRoot ('build-tools\' + $key))
        $null = [IO.Directory]::CreateDirectory($folder)
        $start.EnvironmentVariables[$key] = $folder
    }
    $process = [Diagnostics.Process]::Start($start)
    $errorRead = $process.StandardError.ReadToEndAsync()
    try {
        # Probes own their cancellation and subprocess deadlines. The outer
        # runner never uses taskkill or kills an unrelated java/browser process.
        while (-not $process.WaitForExit(1000)) { }
        $code = $process.ExitCode
        $errorText = ''
        try {
            # A remaining descendant can retain a redirected pipe after its
            # helper exits. Never wait indefinitely before reading cleanup JSON.
            if ($errorRead.Wait(1000)) { $errorText = $errorRead.GetAwaiter().GetResult() }
            else { Write-Warning 'Helper exited before its error stream closed; inspect the saved cleanup result.' }
        } catch { Write-Warning 'Helper error text was unavailable; inspect the saved JSON result.' }
        if ($code -ne 0 -and -not [string]::IsNullOrWhiteSpace($errorText)) {
            if ($errorText.Length -gt 4000) { $errorText = $errorText.Substring($errorText.Length - 4000) }
            Write-Warning ('Benchmark helper error: ' + $errorText.TrimEnd())
        }
    } finally {
        if (-not $process.HasExited) {
            # Ctrl+C requests the probe's own CancellationScope/WM_CLOSE cleanup.
            # Only a nonce-matching case may receive this message.
            $markerPath = Join-Path $working '.blockharbor-benchmark-root.json'
            if (Test-Path -LiteralPath $markerPath -PathType Leaf) {
                Assert-PlainPath $markerPath
                $marker = [IO.File]::ReadAllText($markerPath, $Utf8) | ConvertFrom-Json
                if ($marker.nonce -ceq $Nonce -and $marker.kind -ceq 'case') {
                    $stopPath = Assert-InSuite (Join-Path $working 'stop.request')
                    if (-not (Test-Path -LiteralPath $stopPath)) { Save-Json $stopPath @{nonce=$Nonce} }
                    if (-not $process.WaitForExit(30000)) {
                        Write-Warning 'The test helper is still completing cleanup. Close only its test windows; do not run another suite yet.'
                    }
                }
            }
        }
        $process.Dispose()
    }
    if ($code -ne 0 -and -not $AllowFailure) { throw ('Benchmark helper failed with exit code ' + $code) }
    return $code
}

function Download-Verified([string]$Url, [string]$Target, [string]$Hash, [long]$Size = 0) {
    $target = Assert-InSuite $Target
    if (Test-Path -LiteralPath $target) { throw 'Download destination already exists.' }
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $target -TimeoutSec 180
    Assert-PlainPath $target
    if ($Size -gt 0 -and (Get-Item -LiteralPath $target).Length -ne $Size) { throw 'Pinned download size mismatch.' }
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Hash) {
        throw 'Pinned download SHA-256 mismatch.'
    }
}

function Copy-Verified([string]$Source, [string]$Target, [string]$Hash, [long]$Size = 0) {
    Assert-PlainPath $Source
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { throw 'A retained benchmark input is missing.' }
    $sourceSize = (Get-Item -LiteralPath $Source -Force).Length
    if ($sourceSize -le 0 -or $sourceSize -gt 512MB -or ($Size -gt 0 -and $sourceSize -ne $Size)) {
        throw 'Retained input size differs from the expected benchmark input.'
    }
    $target = Assert-InSuite $Target
    if (Test-Path -LiteralPath $target) { throw 'Reused input destination already exists.' }
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
    [IO.File]::Copy([IO.Path]::GetFullPath($Source), $target, $false)
    Assert-PlainPath $target
    if ($Size -gt 0 -and (Get-Item -LiteralPath $target -Force).Length -ne $Size) { throw 'Retained input size mismatch.' }
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Hash) {
        throw 'Retained benchmark input failed its pinned SHA-256 check.'
    }
}

function Read-ReuseMetadata([string]$Path) {
    Assert-PlainPath $Path
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf) -or (Get-Item -LiteralPath $Path -Force).Length -gt 4MB) {
        throw 'Required prior benchmark metadata is missing or too large.'
    }
    return ([IO.File]::ReadAllText($Path, $Utf8) | ConvertFrom-Json)
}

function Get-ReuseSuite([string]$Path, $Pinned) {
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'ReuseFromSuite must be an absolute path.' }
    $previousRoot = [IO.Path]::GetFullPath($Path).TrimEnd([char[]]@('\','/'))
    if ($previousRoot.StartsWith('\\')) { throw 'ReuseFromSuite must be a local benchmark directory.' }
    Assert-PlainPath $previousRoot
    if ($previousRoot.Equals($SuiteRoot,[StringComparison]::OrdinalIgnoreCase) -or
        $previousRoot.StartsWith($SuiteRoot + '\',[StringComparison]::OrdinalIgnoreCase) -or
        $SuiteRoot.StartsWith($previousRoot + '\',[StringComparison]::OrdinalIgnoreCase)) {
        throw 'The old and new benchmark suites must be separate directories.'
    }
    $owner = Read-ReuseMetadata (Join-Path $previousRoot '.blockharbor-benchmark-root.json')
    if ($owner.format -ne 1 -or $owner.purpose -cne 'blockharbor-windows-performance' -or
        $owner.kind -cne 'suite' -or ([string]$owner.nonce) -cnotmatch '^[0-9a-f]{32}$' -or
        -not ([IO.Path]::GetFullPath($owner.root)).Equals($previousRoot,[StringComparison]::OrdinalIgnoreCase)) {
        throw 'ReuseFromSuite ownership marker is invalid.'
    }
    $oldLock = Read-ReuseMetadata (Join-Path $previousRoot 'baseline-lock.json')
    $sample = Read-ReuseMetadata (Join-Path $previousRoot 'samples\baseline-cold-1.json')
    if ($oldLock.executable.sha256 -cne $Pinned.executable.sha256 -or
        $sample.executable_sha256 -cne $Pinned.executable.sha256 -or
        $sample.status -cne 'passed' -or $sample.scenario -cne 'cold' -or
        $sample.variant -cne 'baseline' -or $sample.repetition -ne 1) {
        throw 'ReuseFromSuite needs a successful baseline-cold-1 from the published 2.7.0 EXE.'
    }
    return $previousRoot
}

function New-Case([string]$Name) {
    if ($Name -cnotmatch '^[a-z0-9-]{1,70}$') { throw 'Invalid benchmark case name.' }
    $root = Assert-InSuite (Join-Path $SuiteRoot ('cases\' + $Name))
    if (Test-Path -LiteralPath $root) { throw 'Case directory already exists.' }
    $null = [IO.Directory]::CreateDirectory($root)
    foreach ($leaf in @('local','roaming','tmp','temporary','reports')) {
        $null = [IO.Directory]::CreateDirectory((Join-Path $root $leaf))
    }
    Save-Json (Join-Path $root '.blockharbor-benchmark-root.json') @{
        format=1; purpose='blockharbor-windows-performance'; kind='case'; nonce=$Nonce
        suiteRoot=$SuiteRoot; caseId=[Guid]::NewGuid().ToString('N'); root=$root
    }
    return $root
}

function Check-Disk {
    $drive = New-Object IO.DriveInfo([IO.Path]::GetPathRoot($SuiteRoot))
    if ($drive.AvailableFreeSpace -lt 4GB) { throw 'Less than 4 GiB free: stopping without deleting any files.' }
}

function Register-Sample($Variant, [string]$Case, [string]$Raw, [string]$Name, [int]$Repetition) {
    $destination = Join-Path $SuiteRoot ('samples\' + $Variant.name + '-' + $Name + '-' + $Repetition + '.json')
    $arguments = @($SupportScript,'register','--sample',$Raw,'--output',$destination,
        '--suite-root',$SuiteRoot,'--nonce',$Nonce,'--variant',$Variant.name,'--repetition',([string]$Repetition),
        '--conditions',(Join-Path $SuiteRoot 'conditions.json'),'--exe-hash',$Variant.hash)
    if ($Name -in @('startup-warm','play-installed') -and $Variant.ContainsKey('playFingerprint')) {
        $arguments += @('--content-fingerprint',$Variant.playFingerprint)
    }
    $null = Invoke-Child $BootstrapPython $arguments $Case
}

function Invoke-UI($Variant, [string]$Case, [string]$Scenario, [int]$Repetition, [switch]$Warmup, [switch]$LoadProbe) {
    $suffix = if ($Warmup) { 'warmup-' + [Guid]::NewGuid().ToString('N') } else { [string]$Repetition }
    $raw = Join-Path $Case ('reports\ui-' + $Scenario + '-' + $suffix + '.json')
    $timeout = if ($Scenario -like 'play-*') { $GameTimeoutSeconds } else { $StartupTimeoutSeconds }
    $arguments = @('-NoLogo','-NoProfile','-Mta','-ExecutionPolicy','Bypass','-File',$UiScript,
        '-Exe',$Variant.exe,'-CaseRoot',$Case,'-DataRoot',(Join-Path $Case 'data'),
        '-LocalRoot',(Join-Path $Case 'local'),'-ReportPath',$raw,'-Nonce',$Nonce,
        '-Scenario',$Scenario,'-TimeoutSeconds',([string]$timeout))
    if ($LoadProbe) { $arguments += '-ProbePreparationResponsiveness' }
    Write-Host ('UI: ' + $Variant.name + ' / ' + $Scenario + ' / ' + $suffix)
    if ($Scenario -like 'play-*') {
        Write-Host 'Wait for the actual Minecraft MAIN MENU to respond, then press F8 IN THAT GAME WINDOW. Do not open a world.'
    }
    $probeExit = Invoke-Child $PowerShellExe $arguments $Case -AllowFailure
    if (-not (Test-Path -LiteralPath $raw)) { throw 'UI probe returned no owned report; stop and inspect the test window.' }
    $result = [IO.File]::ReadAllText($raw, $Utf8) | ConvertFrom-Json
    if ($LoadProbe) {
        # Keep this observer-heavy acceptance sample out of the five speed runs,
        # but include its real responsiveness evidence in the shareable bundle.
        $script:Acceptance += @{
            variant=$Variant.name; scenario=$Scenario; status=$result.status
            method=$result.method; confirmation=$result.confirmation; metrics=$result.metrics
            preparation_responsiveness=$result.preparation_responsiveness
            measurement_notes=$result.measurement_notes; reasons=$result.reasons; cleanup=$result.cleanup
            initial_cache=$(if ($Variant.ContainsKey('uiCacheReuse')) { $Variant.uiCacheReuse } else { @{mode='empty'; empty_cache_preparation=$true} })
        }
    }
    if (-not $result.cleanup.graceful) { throw 'Close the remaining TEST windows manually before another run. No processes were force-killed.' }
    if (-not $Warmup) { Register-Sample $Variant $Case $raw $Scenario $Repetition }
    if ($result.status -ne 'passed' -or $probeExit -ne 0) {
        $script:SuiteFailed = $true
        $Variant.uiAvailable = $false
        Write-Warning ('UI measurement ' + $result.status + ': ' + ($result.reasons -join ', '))
    }
    if ($result.status -eq 'passed' -and $probeExit -ne 0) { throw 'UI helper exit code disagrees with its report.' }
    return $result.status -eq 'passed'
}

function Invoke-Preparation($Variant, [string]$Case, [string]$Scenario, [int]$Repetition, [string]$Seed = '', [switch]$FixtureOnly) {
    Check-Disk
    $raw = Join-Path $Case ('reports\preparation-' + $Scenario + '.json')
    $arguments = @('-B','-X','utf8',$PreparationScript,'--app-dir',$Variant.app,'--root',$Case,
        '--nonce',$Nonce,'--scenario',$Scenario,'--output',$raw,'--timeout-seconds',([string]$GameTimeoutSeconds))
    if ($Seed) { $arguments += @('--seed-root',$Seed) }
    if ($FixtureOnly) { $arguments += '--fixture-only' }
    Write-Host ('Preparation: ' + $Variant.name + ' / ' + $Scenario + ' / ' + $Repetition)
    $probeExit = Invoke-Child $Variant.python $arguments $Case -AllowFailure
    if (-not (Test-Path -LiteralPath $raw)) { throw 'Preparation probe returned no report; stopping this suite.' }
    $result = [IO.File]::ReadAllText($raw, $Utf8) | ConvertFrom-Json
    if (-not $FixtureOnly) { Register-Sample $Variant $Case $raw $Scenario $Repetition }
    if ($result.status -ne 'passed' -or $probeExit -ne 0) {
        $script:SuiteFailed = $true
        Write-Warning ('Preparation measurement ' + $result.status + ': ' + $Scenario)
    }
    if ($result.status -eq 'passed' -and $probeExit -ne 0) { throw 'Preparation helper exit code disagrees with its report.' }
    return $result.status -eq 'passed'
}

function Ordered-Variants([int]$Repetition) {
    if ($Variants.Count -eq 2 -and $Repetition % 2 -eq 0) { return @($Variants[1], $Variants[0]) }
    return $Variants
}

try {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitProcess) { throw 'Use 64-bit Windows PowerShell 5.1 on an interactive Windows desktop.' }
    if ($CandidateExe -and $BuildCandidate) { throw 'Choose CandidateExe or BuildCandidate, not both.' }
    if ($BuildCandidate -and -not $CandidateSource) { throw 'BuildCandidate requires an explicit CandidateSource checkout.' }
    if ($ReuseFromSuite -and $Phase -ne 'UI') { throw 'ReuseFromSuite is available only with Phase UI.' }
    if ($ReuseFromSuite -and $BaselineExe) { throw 'Choose ReuseFromSuite or BaselineExe, not both.' }
    foreach ($file in @($SupportScript,$PreparationScript,$UiScript,$ReportScript,$LockFile)) {
        Assert-PlainPath $file
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'The complete pinned benchmark toolkit is required.' }
    }
    if (-not $OutputRoot) { $OutputRoot = Join-Path ([IO.Path]::GetTempPath()) ('BHPerf-' + $Nonce.Substring(0,12)) }
    $SuiteRoot = [IO.Path]::GetFullPath($OutputRoot).TrimEnd([char[]]@('\','/'))
    Assert-PlainPath $SuiteRoot
    if (Test-Path -LiteralPath $SuiteRoot) { throw 'OutputRoot must be a NEW directory. Existing data is never cleaned.' }
    if ($SuiteRoot.Length -gt 110) { throw 'Choose a shorter writable OutputRoot to avoid legacy Java path-length problems.' }
    $null = [IO.Directory]::CreateDirectory($SuiteRoot)
    Save-Json (Join-Path $SuiteRoot '.blockharbor-benchmark-root.json') @{
        format=1; purpose='blockharbor-windows-performance'; kind='suite'; nonce=$Nonce; root=$SuiteRoot
    }
    $null = [IO.Directory]::CreateDirectory((Join-Path $SuiteRoot 'samples'))
    Check-Disk
    $lock = [IO.File]::ReadAllText($LockFile, $Utf8) | ConvertFrom-Json
    if ($ReuseFromSuite) { $ReuseRoot = Get-ReuseSuite $ReuseFromSuite $lock }
    Save-Json (Join-Path $SuiteRoot 'baseline-lock.json') $lock
    $PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

    # A machine-installed classic host remains visible after LOCALAPPDATA is
    # isolated. Do not silently switch to WebView2 or share a user browser profile.
    $browser = $null
    foreach ($relative in @('Google\Chrome\Application\chrome.exe','BraveSoftware\Brave-Browser\Application\brave.exe',
                            'Chromium\Application\chrome.exe','Vivaldi\Application\vivaldi.exe','Microsoft\Edge\Application\msedge.exe')) {
        foreach ($base in @($env:ProgramW6432,$env:ProgramFiles,${env:ProgramFiles(x86)})) {
            if ($base) {
                $candidateBrowser = Join-Path $base $relative
                if (Test-Path -LiteralPath $candidateBrowser -PathType Leaf) { $browser = $candidateBrowser; break }
            }
        }
        if ($browser) { break }
    }
    if (-not $browser) { throw 'A machine-installed classic browser is unavailable. No WebView2 substitution or user-profile reuse was attempted.' }
    Assert-PlainPath $browser
    $cpu = @(Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors)
    $osInfo = Get-CimInstance Win32_OperatingSystem
    $video = @(Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion)
    $hardware = @{
        cpu=$cpu; osVersion=$osInfo.Version; osBuild=$osInfo.BuildNumber; architecture=$osInfo.OSArchitecture
        physicalMemoryKiB=[long]$osInfo.TotalVisibleMemorySize; video=$video
        browserProduct=[Diagnostics.FileVersionInfo]::GetVersionInfo($browser).ProductName
        browserVersion=[Diagnostics.FileVersionInfo]::GetVersionInfo($browser).FileVersion
        browserSha256=(Get-FileHash -LiteralPath $browser -Algorithm SHA256).Hash.ToLowerInvariant()
        referenceMemoryMB=4096; shell='classic'; steamAutoStart=$false; automaticUpdates=$false
        osPageCache='not-flushed'; machineNonce=$Nonce
        uiPreparationCache=$(if ($ReuseRoot) { 'copied-prior-baseline-cache-without-receipts' } else { 'empty' })
    }
    Save-Json (Join-Path $SuiteRoot 'conditions.json') @{
        schema=1; comparison_conditions=$hardware; createdUtc=[DateTime]::UtcNow.ToString('o'); requestedRuns=$Runs; requestedPhase=$Phase
        notes=@('Same PC required. Close unrelated heavy work yourself; this tool does not stop it.',
                'First means a new application profile/cache; Windows file caches and Defender are unchanged.',
                'Public Internet timings are observational; a faster network is not a code speedup.',
                'Minecraft main-menu confirmation is manual F8 and includes human reaction time.')
    }
    Write-Host ('Benchmark directory: ' + $SuiteRoot)
    Write-Host 'Keep this desktop unlocked. Do not open worlds in the test game. Press F8 when a test Minecraft MAIN MENU is actually usable.'
    if ($Phase -eq 'All') { Write-Host 'Five dependency runs may use several gigabytes and take considerable time. All test data is retained.' }
    if ($Phase -eq 'UI') {
        Write-Host 'UI-only series: cold EXE, one normal Play, then warm EXE and installed Play. No 25-scenario dependency series.'
        if ($ReuseRoot) { Write-Host 'The first normal Play revalidates copied test-cache files; it is not an empty-cache preparation measurement.' }
    }

    # Bootstrap only a hash-pinned private Python, without installing Python or
    # changing PATH/registry. This setup is outside every measured interval.
    $pythonZip = Join-Path $SuiteRoot 'downloads\python-embed.zip'
    if ($ReuseRoot) { Copy-Verified (Join-Path $ReuseRoot 'downloads\python-embed.zip') $pythonZip $lock.bootstrap_python.sha256 }
    else { Download-Verified $lock.bootstrap_python.url $pythonZip $lock.bootstrap_python.sha256 }
    $pythonRoot = Assert-InSuite (Join-Path $SuiteRoot 'bootstrap-python')
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($pythonZip)
    try {
        $names = @{}
        foreach ($entry in $archive.Entries) {
            $parts = $entry.FullName.Replace('\','/').Split('/')
            if ($entry.FullName.StartsWith('/') -or $entry.FullName.Contains(':') -or $parts -contains '..' -or $parts -contains '.') { throw 'Unsafe pinned Python archive path.' }
            $key = $entry.FullName.ToLowerInvariant()
            if ($names.ContainsKey($key)) { throw 'Duplicate pinned Python archive path.' }
            $names[$key] = $true
        }
    } finally { $archive.Dispose() }
    [IO.Compression.ZipFile]::ExtractToDirectory($pythonZip, $pythonRoot)
    $BootstrapPython = Join-Path $pythonRoot 'python.exe'

    $baselinePath = Join-Path $SuiteRoot 'variants\baseline\BlockHarbor.exe'
    if ($ReuseRoot) {
        Copy-Verified (Join-Path $ReuseRoot 'variants\baseline\BlockHarbor.exe') $baselinePath $lock.executable.sha256 $lock.executable.size
    } elseif ($BaselineExe) {
        Assert-PlainPath $BaselineExe
        if ((Get-FileHash -LiteralPath $BaselineExe -Algorithm SHA256).Hash.ToLowerInvariant() -cne $lock.executable.sha256) { throw 'BaselineExe is not the published 2.7.0 executable.' }
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($baselinePath))
        [IO.File]::Copy([IO.Path]::GetFullPath($BaselineExe), $baselinePath, $false)
    } else { Download-Verified $lock.executable.url $baselinePath $lock.executable.sha256 $lock.executable.size }
    $Variants += @{name='baseline'; exe=$baselinePath; hash=$lock.executable.sha256; uiAvailable=$true}

    if ($BuildCandidate) {
        $candidateTree = [IO.Path]::GetFullPath($CandidateSource)
        Assert-PlainPath $candidateTree
        $builder = Join-Path $candidateTree 'tools\build_windows.py'
        if (-not (Test-Path -LiteralPath $builder -PathType Leaf)) { throw 'CandidateSource has no existing build_windows.py.' }
        $go = (Get-Command $GoExecutable -CommandType Application -ErrorAction Stop).Source
        $goVersion = (& $go version) -join ' '
        if ($LASTEXITCODE -ne 0 -or $goVersion -notmatch '\bgo1\.27\.4\b') { throw 'Use the same Go 1.27.4 toolchain as baseline; no toolchain is auto-installed.' }
        $candidateOutput = Join-Path $SuiteRoot 'candidate-build'
        $null = Invoke-Child $BootstrapPython @('-B','-X','utf8',$SupportScript,'build-candidate','--source',$candidateTree,
            '--go',$go,'--cache',(Join-Path $SuiteRoot 'build-cache'),'--output',$candidateOutput,
            '--suite-root',$SuiteRoot,'--nonce',$Nonce) (Join-Path $SuiteRoot 'build-work')
        $CandidateExe = Join-Path $candidateOutput 'BlockHarbor.exe'
    }
    if ($CandidateExe) {
        Assert-PlainPath $CandidateExe
        $candidatePath = Assert-InSuite (Join-Path $SuiteRoot 'variants\candidate\BlockHarbor.exe')
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($candidatePath))
        [IO.File]::Copy([IO.Path]::GetFullPath($CandidateExe), $candidatePath, $false)
        $Variants += @{name='candidate'; exe=$candidatePath; hash=(Get-FileHash -LiteralPath $candidatePath -Algorithm SHA256).Hash.ToLowerInvariant(); uiAvailable=$true}
    }
    foreach ($variant in $Variants) {
        $app = Join-Path ([IO.Path]::GetDirectoryName($variant.exe)) 'diagnostic-app'
        $null = Invoke-Child $BootstrapPython @('-B','-X','utf8',$SupportScript,'extract','--exe',$variant.exe,
            '--output',$app,'--suite-root',$SuiteRoot,'--nonce',$Nonce,'--expected-sha256',$variant.hash) (Join-Path $SuiteRoot 'setup-work')
        $variant.app = $app
        $variant.python = Join-Path $app 'runtime\python.exe'
    }
    Save-Json (Join-Path $SuiteRoot 'variants.json') @($Variants | ForEach-Object { @{variant=$_.name; executable_sha256=$_.hash} })

    # First-run EXE: fresh isolated data and bootstrap/browser caches every time.
    for ($i=1; $i -le $Runs; $i++) {
        foreach ($variant in @(Ordered-Variants $i)) {
            if (-not $variant.uiAvailable) { continue }
            $caseRoot = New-Case ($variant.name + '-startup-cold-' + $i)
            $null = Invoke-Child $variant.python @('-B','-X','utf8',$SupportScript,'seed-empty','--app-dir',$variant.app,'--root',$caseRoot,'--nonce',$Nonce) $caseRoot
            $null = Invoke-UI $variant $caseRoot 'startup-cold' $i
        }
    }

    if ($Phase -in @('All','UI')) {
        # Observe the REAL first Play path and navigation during preparation.
        # One acceptance sample is explicitly excluded from the five-run table.
        foreach ($variant in $Variants) {
            if (-not $variant.uiAvailable) { continue }
            $caseRoot = New-Case ($variant.name + '-ui-first-prepare')
            if (Invoke-Preparation $variant $caseRoot 'cold' 1 -FixtureOnly) {
                if ($ReuseRoot) {
                    $null = Invoke-Child $BootstrapPython @('-B','-X','utf8',$SupportScript,'seed-ui-cache',
                        '--source-suite',$ReuseRoot,'--root',$caseRoot,'--suite-root',$SuiteRoot,'--nonce',$Nonce) $caseRoot
                    $variant.uiCacheReuse = Read-ReuseMetadata (Join-Path $caseRoot 'reports\cache-reuse.json')
                }
                if (Invoke-UI $variant $caseRoot 'play-first-prepare' 1 -Warmup -LoadProbe) {
                    $fingerprintReport = Join-Path $caseRoot 'reports\dependency-identity.json'
                    $null = Invoke-Child $variant.python @('-B','-X','utf8',$PreparationScript,'--app-dir',$variant.app,
                        '--root',$caseRoot,'--nonce',$Nonce,'--scenario','cold','--fingerprint-only','--output',$fingerprintReport) $caseRoot
                    $identity = [IO.File]::ReadAllText($fingerprintReport,$Utf8) | ConvertFrom-Json
                    if ($identity.status -ne 'passed' -or $identity.content_fingerprint -cnotmatch '^[0-9a-f]{64}$') {
                        throw 'Prepared dependency identity could not be confirmed.'
                    }
                    $variant.playCase = $caseRoot
                    $variant.playFingerprint = $identity.content_fingerprint
                }
            }
        }
    }
    if ($Phase -eq 'All') {
        $seeds = @{}
        for ($i=1; $i -le $Runs; $i++) {
            foreach ($variant in @(Ordered-Variants $i)) {
                $caseRoot = New-Case ($variant.name + '-cold-' + $i)
                if (Invoke-Preparation $variant $caseRoot 'cold' $i) { $seeds[$variant.name + '-' + $i] = $caseRoot }
            }
        }
        foreach ($scenario in @('verified-inputs','replay','cancel-resume','interruption-resume')) {
            for ($i=1; $i -le $Runs; $i++) {
                foreach ($variant in @(Ordered-Variants $i)) {
                    $seed = ''
                    if ($scenario -in @('verified-inputs','replay')) {
                        $key = $variant.name + '-' + $i
                        if (-not $seeds.ContainsKey($key)) { continue }
                        $seed = $seeds[$key]
                    }
                    $caseRoot = New-Case ($variant.name + '-' + $scenario + '-' + $i)
                    $null = Invoke-Preparation $variant $caseRoot $scenario $i $seed
                }
            }
        }
    }
    if ($Phase -in @('All','UI')) {
        # Existing installed build, same application/browser caches. Preparation
        # and the first real Play are already outside the measured warm samples.
        for ($i=1; $i -le $Runs; $i++) {
            foreach ($variant in @(Ordered-Variants $i)) {
                if (-not $variant.uiAvailable -or -not $variant.ContainsKey('playCase')) { continue }
                $null = Invoke-UI $variant $variant.playCase 'startup-warm' $i
                if ($variant.uiAvailable) { $null = Invoke-UI $variant $variant.playCase 'play-installed' $i }
            }
        }
    }
} catch {
    $SuiteFailed = $true
    Write-Warning $_.Exception.Message
} finally {
    if ($SuiteRoot -and $BootstrapPython -and (Test-Path -LiteralPath $BootstrapPython)) {
        try {
            $null = Invoke-Child $BootstrapPython @('-B','-X','utf8',$ReportScript,'--input',(Join-Path $SuiteRoot 'samples'),
                '--output',(Join-Path $SuiteRoot 'report'),'--expected-runs',([string]$Runs),
                '--baseline-manifest',(Join-Path $SuiteRoot 'baseline-lock.json')) (Join-Path $SuiteRoot 'report-work')
            Write-Host ('Summary: ' + (Join-Path $SuiteRoot 'report\summary.md'))
            Save-Json (Join-Path $SuiteRoot 'acceptance.json') @{
                schema=1; purpose='blockharbor-performance-acceptance'; measured=$Acceptance
                additional_checks=@{
                    microsoft_live_login='not-run; requires a separate interactive account check'
                    real_steam_client='not-run; deliberately disabled during timing'
                    update_installation='not-run; installers and real registration are excluded'
                    simultaneous_launcher_windows='not-run; warm scenarios cover sequential reopen only'
                }
            }
            $share = Assert-InSuite (Join-Path $SuiteRoot 'reports-to-share.zip')
            $shareArchive = [IO.Compression.ZipFile]::Open($share, [IO.Compression.ZipArchiveMode]::Create)
            try {
                $shareFiles = @('report\summary.md','report\comparison.json','acceptance.json','conditions.json','baseline-lock.json')
                if (Test-Path -LiteralPath (Join-Path $SuiteRoot 'variants.json') -PathType Leaf) { $shareFiles += 'variants.json' }
                foreach ($relative in $shareFiles) {
                    $path = Assert-InSuite (Join-Path $SuiteRoot $relative)
                    $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($shareArchive, $path, $relative.Replace('\','/'))
                }
            } finally { $shareArchive.Dispose() }
            Write-Host ('Share this report bundle: ' + $share)
            Write-Host 'It contains summaries and hardware/conditions only; no test worlds, account files or raw process command lines.'
        } catch {
            Write-Warning ('The summary could not be completed; existing case reports were retained. ' + $_.Exception.Message)
            Write-Warning ('Recover them without rerunning benchmarks: Recover-BlockHarborBenchmark.ps1 -SuiteRoot "' + $SuiteRoot + '"')
            $SuiteFailed = $true
        }
    }
}
if ($SuiteFailed) { exit 1 }
Write-Host 'Benchmark collection finished. This command has not published a release or changed your installed BlockHarbor.'
exit 0
