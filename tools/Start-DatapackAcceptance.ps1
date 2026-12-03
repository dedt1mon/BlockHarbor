#requires -Version 5.1
<# Start an isolated Windows datapack check; never use or change real profiles. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$LauncherPath,
    [Parameter(Mandatory=$true)][string]$FixtureDirectory,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [ValidatePattern('^[a-fA-F0-9]{40}$')][string]$SourceCommit
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-PlainPath([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    if ($cursor -cnotmatch '^[A-Za-z]:\\' -or $cursor.Substring(2).Contains(':')) {
        throw 'Выбери обычный локальный путь Windows.'
    }
    while (-not [string]::IsNullOrEmpty($cursor)) {
        $item = $null
        try { $item = Get-Item -LiteralPath $cursor -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Тестовый путь содержит ссылку или junction. Используй обычную локальную папку.'
        }
        $parent = [IO.Path]::GetDirectoryName($cursor)
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Этот помощник запуска предназначен для Windows.'
}
$bhExecutable = Get-Item -LiteralPath $LauncherPath -Force
if ($bhExecutable.PSIsContainer -or $bhExecutable.Extension -ine '.exe') {
    throw 'Укажи BlockHarbor.exe из этого архива.'
}
Assert-PlainPath $bhExecutable.FullName
$bhActualHash = (Get-FileHash -LiteralPath $bhExecutable.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
if ($bhActualHash -cne $ExpectedSha256.ToLowerInvariant()) {
    throw 'Контрольная сумма BlockHarbor.exe не совпала. Распакуй кандидат заново.'
}
$bhInputs = Get-Item -LiteralPath $FixtureDirectory -Force
if (-not $bhInputs.PSIsContainer) { throw 'Папка тестовых ZIP не найдена.' }
Assert-PlainPath $bhInputs.FullName
$bhLocalData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
if ([string]::IsNullOrEmpty($bhLocalData)) { throw 'Не найдена локальная папка данных пользователя.' }
$bhParent = Join-Path $bhLocalData 'BlockHarborDatapackTests'
Assert-PlainPath $bhParent
$null = [IO.Directory]::CreateDirectory($bhParent)
$bhSuffix = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 12)
$bhTestRoot = Join-Path $bhParent $bhSuffix
if (Test-Path -LiteralPath $bhTestRoot) { throw 'Тестовая папка уже существует; запусти помощник ещё раз.' }
$null = [IO.Directory]::CreateDirectory($bhTestRoot)
$bhData = Join-Path $bhTestRoot 'Data'
$bhCopy = Join-Path $bhTestRoot 'Inputs'
$null = [IO.Directory]::CreateDirectory($bhData)
$null = [IO.Directory]::CreateDirectory($bhCopy)
$bhFixtureHashes = @()
foreach ($bhFixture in @(Get-ChildItem -LiteralPath $bhInputs.FullName -File -Filter '*.zip')) {
    Assert-PlainPath $bhFixture.FullName
    $bhDestination = Join-Path $bhCopy $bhFixture.Name
    [IO.File]::Copy($bhFixture.FullName, $bhDestination, $false)
    $bhFixtureHashes += [ordered]@{name=$bhFixture.Name; sha256=(Get-FileHash -LiteralPath $bhDestination -Algorithm SHA256).Hash.ToLowerInvariant()}
}
if ($bhFixtureHashes.Count -eq 0) { throw 'Тестовые ZIP в архиве отсутствуют.' }
$bhChecks = @(
    'world_only_first_world', 'world_only_absent_second_world',
    'build_scope_existing_two_worlds', 'build_scope_new_world',
    'absent_second_build', 'paxi_consent_cancel', 'paxi_no_duplicate',
    'incompatible_rejected', 'name_conflict_rejected',
    'open_game_blocked', 'disable_risk_confirmation', 'world_backup_restore'
)
$bhReceipt = [ordered]@{
    format='BlockHarborDatapackAcceptance/1'; createdUtc=[DateTime]::UtcNow.ToString('o');
    sourceCommit=$SourceCommit; executableSha256=$bhActualHash; dataRoot=$bhData;
    fixtures=$bhFixtureHashes; status='NOT_RUN';
    checks=@($bhChecks | ForEach-Object { [ordered]@{id=$_; status='NOT_RUN'} })
}
$bhReceiptPath = Join-Path $bhTestRoot 'acceptance.json'
[IO.File]::WriteAllText($bhReceiptPath, ($bhReceipt | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))

Write-Host ''
Write-Host 'BlockHarbor: проверка датапаков в отдельной тестовой папке' -ForegroundColor Green
Write-Host ('Данные: ' + $bhData)
Write-Host ('Тестовые ZIP: ' + $bhCopy)
Write-Host 'Порядок проверки находится в README-DATAPACKS.txt рядом с лаунчером.'
Write-Host 'Запуск не отмечает проверки как пройденные. Результат зависит от наблюдения в игре.'
Write-Host ''
$bhArguments = '--data "' + $bhData + '"'
$bhChild = Start-Process -FilePath $bhExecutable.FullName -ArgumentList $bhArguments -PassThru
Write-Host ('Запущен кандидат, PID ' + $bhChild.Id + '. Обычные сборки находятся в другой папке данных.')
Write-Host ('Путь для отчёта: ' + $bhReceiptPath)
$null = Read-Host 'Нажми Enter, чтобы закрыть это окно; лаунчер продолжит работать'
