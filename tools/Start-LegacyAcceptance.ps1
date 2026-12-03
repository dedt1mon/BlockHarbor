#requires -Version 5.1
<# Native acceptance in an explicitly new data directory. Observations stay manual. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$LauncherPath,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [ValidatePattern('^[a-fA-F0-9]{40}$')][string]$SourceCommit,
    [ValidateCount(0, 8)][string[]]$ArchivePath = @(),
    [ValidateCount(0, 8)][string[]]$ProtectedBuildPath = @(),
    [switch]$PrepareCleanroom
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$bhUtf8 = New-Object Text.UTF8Encoding($false)

function Assert-PlainPath([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    if ($cursor -cnotmatch '^[A-Za-z]:\\' -or $cursor.Substring(2).Contains(':')) {
        throw 'Нужен обычный локальный путь Windows.'
    }
    while (-not [string]::IsNullOrEmpty($cursor)) {
        $item = $null
        try { $item = Get-Item -LiteralPath $cursor -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Путь содержит ссылку или junction.'
        }
        $parent = [IO.Path]::GetDirectoryName($cursor)
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}

function Build-Inventory([string]$Path) {
    Assert-PlainPath $Path
    $root = Get-Item -LiteralPath $Path -Force
    if (-not $root.PSIsContainer) { throw 'Для контроля оригинала нужна папка сборки.' }
    $pending = New-Object 'Collections.Generic.Queue[string]'
    $pending.Enqueue($root.FullName)
    $rows = New-Object 'Collections.Generic.List[string]'
    while ($pending.Count -gt 0) {
        foreach ($item in @(Get-ChildItem -LiteralPath $pending.Dequeue() -Force)) {
            Assert-PlainPath $item.FullName
            $relative = $item.FullName.Substring($root.FullName.TrimEnd('\').Length + 1)
            if ($item.PSIsContainer) {
                $rows.Add('D ' + $relative)
                $pending.Enqueue($item.FullName)
            } else {
                $rows.Add('F ' + $relative + ' ' + (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant())
            }
        }
    }
    return @($rows | Sort-Object -CaseSensitive)
}

function Save-Receipt {
    $bhReceipt['updatedUtc'] = [DateTime]::UtcNow.ToString('o')
    $temporary = Join-Path $bhRoot ('receipt-' + [Guid]::NewGuid().ToString('N') + '.tmp')
    [IO.File]::WriteAllText($temporary, (($bhReceipt | ConvertTo-Json -Depth 12) + [Environment]::NewLine), $bhUtf8)
    if (Test-Path -LiteralPath $bhReceiptPath) { [IO.File]::Replace($temporary, $bhReceiptPath, [NullString]::Value) }
    else { [IO.File]::Move($temporary, $bhReceiptPath) }
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Нужен Windows 11 / PowerShell 5.1 или новее.' }
$bhExecutable = Get-Item -LiteralPath $LauncherPath -Force
Assert-PlainPath $bhExecutable.FullName
if ($bhExecutable.PSIsContainer -or $bhExecutable.Extension -ine '.exe') { throw 'Укажи BlockHarbor.exe из кандидата.' }
$bhActualHash = (Get-FileHash -LiteralPath $bhExecutable.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
if ($bhActualHash -cne $ExpectedSha256.ToLowerInvariant()) { throw 'SHA-256 приложения отличается от проверенного кандидата.' }
$bhLocal = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
if ([string]::IsNullOrEmpty($bhLocal)) { throw 'Не найдена локальная папка данных.' }
$bhParent = Join-Path $bhLocal 'BlockHarborLegacyTests'
Assert-PlainPath $bhParent
$null = [IO.Directory]::CreateDirectory($bhParent)
$bhRoot = Join-Path $bhParent ([DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 12))
if (Test-Path -LiteralPath $bhRoot) { throw 'Тестовая папка уже существует.' }
$null = [IO.Directory]::CreateDirectory($bhRoot)
$bhData = Join-Path $bhRoot 'Data'
$bhInputs = Join-Path $bhRoot 'Inputs'
$null = [IO.Directory]::CreateDirectory($bhData)
$null = [IO.Directory]::CreateDirectory($bhInputs)
$bhArchives = @()
foreach ($bhArchive in $ArchivePath) {
    $item = Get-Item -LiteralPath $bhArchive -Force
    Assert-PlainPath $item.FullName
    if ($item.PSIsContainer -or $item.Extension -notin @('.zip', '.mrpack')) { throw 'Для проверки нужен ZIP или mrpack.' }
    $destination = Join-Path $bhInputs ($bhArchives.Count.ToString('00') + '-' + $item.Name)
    [IO.File]::Copy($item.FullName, $destination, $false)
    $bhArchives += [ordered]@{name=$item.Name; copy=$destination; sha256=(Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant()}
}
$bhOriginals = @()
foreach ($bhOriginal in $ProtectedBuildPath) {
    $item = Get-Item -LiteralPath $bhOriginal -Force
    $bhOriginals += [ordered]@{path=$item.FullName; before=@(Build-Inventory $item.FullName); unchanged='NOT_RUN'}
}
$bhCases = @(
    @('bta_import', 'BTA: официальный ZIP распознан, выпуск и компоненты показаны, отдельная сборка создана'),
    @('bta_first_launch', 'BTA: обычная кнопка Играть открыла меню, Prism не устанавливался'),
    @('bta_world_create', 'BTA: новый мир открыт, видны ландшафт и блоки'),
    @('bta_save_restart', 'BTA: выход, повторный запуск, тот же мир и оставленная постройка сохранены'),
    @('bta_reject_component', 'BTA: неподдерживаемый компонент отклонён, профиль не появился'),
    @('cleanroom_clean', 'Cleanroom: чистый профиль вошёл в мир, графика отображается'),
    @('cleanroom_clean_reload', 'Cleanroom: сохранённый чистый мир повторно открыт'),
    @('forge_reference', 'Forge: фиксированный набор модов работает; создан и сохранён тестовый мир'),
    @('cleanroom_copy', 'Cleanroom: создана отдельная копия Forge; исходные файлы совпадают'),
    @('cleanroom_mods', 'Cleanroom: JEI, AppleSkin и Quark работают в тестовой копии'),
    @('cleanroom_mods_reload', 'Cleanroom: после перезапуска сохранены блоки и содержимое ящика'),
    @('performance_comparison', 'Forge и Cleanroom: одинаковые ПК/мир/настройки, записаны FPS и времена кадров'),
    @('ordinary_builds', 'Обычные сборки запускаются; Главная, навигация и кнопка Играть сохранены')
)
$bhReceipt = [ordered]@{format='BlockHarborLegacyAcceptance/1'; sourceCommit=$SourceCommit;
    executableSha256=$bhActualHash; dataRoot=$bhData; inputs=$bhArchives; originals=$bhOriginals;
    createdUtc=[DateTime]::UtcNow.ToString('o'); overall='NOT_RUN'; gateUnlocked=$false;
    evidenceKind='manual-native-Windows'; checks=@($bhCases | ForEach-Object { [ordered]@{id=$_[0]; observation=$_[1]; status='NOT_RUN'; notes=''} })}
$bhReceiptPath = Join-Path $bhRoot 'receipt.json'
try {
    $bhReceipt['gpu'] = @(Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion)
    $bhReceipt['cpu'] = @(Get-CimInstance Win32_Processor | Select-Object Name)
    $bhReceipt['os'] = [Environment]::OSVersion.VersionString
} catch { $bhReceipt['hardwareReadError'] = $_.Exception.Message }
Save-Receipt

Write-Host ('Тестовые данные: ' + $bhData) -ForegroundColor Green
Write-Host ('Архивы: ' + $bhInputs)
Write-Host 'Порядок проверки: README-LEGACY.txt. Запуск EXE сам по себе не означает PASS.'
if ($PrepareCleanroom) {
    Write-Host 'Тестовая связка: Cleanroom 0.7.17-alpha, Java Temurin 25.0.5.1+2,'
    Write-Host 'Celeritas 2.6.0-dev, Fugue 0.25.5 и Scalar Legacy 2.11.1.'
    Write-Host 'Создаются новые тестовые профили; Forge получает JEI, AppleSkin, Quark и AutoRegLib.'
    $bhPrepare = Start-Process -FilePath $bhExecutable.FullName -ArgumentList ('--prepare-legacy-acceptance --data "' + $bhData + '"') -PassThru -Wait
    if ($bhPrepare.ExitCode -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $bhData 'legacy-preparation.json'))) {
        throw ('Подготовка не завершилась. Отчёт и тестовые данные оставлены в ' + $bhRoot)
    }
}
$bhChild = Start-Process -FilePath $bhExecutable.FullName -ArgumentList ('--data "' + $bhData + '"') -PassThru
Write-Host ('Запущен отдельный кандидат, PID ' + $bhChild.Id)
Write-Host 'Проходи пункты в игре и отвечай: p = наблюдал успех; f = ошибка; Enter = не проверено; q = закончить.'
foreach ($bhCheck in $bhReceipt['checks']) {
    Write-Host ''
    $answer = Read-Host $bhCheck['observation']
    if ($answer -ieq 'q') { break }
    if ($answer -ieq 'p' -or $answer -ieq 'f') {
        $bhCheck['status'] = if ($answer -ieq 'p') { 'MANUAL_PASS' } else { 'FAIL' }
        $bhCheck['notes'] = Read-Host 'Наблюдение или путь к снимку/логу/CSV'
    }
    Save-Receipt
}
foreach ($bhOriginal in $bhReceipt['originals']) {
    try {
        $after = @(Build-Inventory $bhOriginal['path'])
        $bhOriginal['unchanged'] = (($bhOriginal['before'] -join "`n") -ceq ($after -join "`n"))
    } catch { $bhOriginal['unchanged'] = $false; $bhOriginal['error'] = $_.Exception.Message }
}
$bhStatuses = @($bhReceipt['checks'] | ForEach-Object { $_['status'] })
$bhReceipt['overall'] = if ($bhStatuses -contains 'FAIL' -or @($bhReceipt['originals'] | Where-Object { $_['unchanged'] -eq $false }).Count -gt 0) { 'FAIL' }
    elseif ($bhStatuses -contains 'NOT_RUN') { 'INCOMPLETE' } else { 'MANUAL_REVIEW_REQUIRED' }
Save-Receipt
Write-Host ('Отчёт: ' + $bhReceiptPath)
Write-Host 'Отчёт не открывает Cleanroom в релизе автоматически. Тестовые окна и данные оставлены для проверки.'
