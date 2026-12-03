#requires -Version 5.1
<#
Manual, isolated Windows acceptance. No automatic import, Play, timing marks,
machine environment changes, cleanup, process termination or release actions.
Use the standalone BlockHarbor EXE, not its installer.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateNotNullOrEmpty()][string]$LauncherPath,
    [ValidateCount(0, 20)][string[]]$ArchivePath = @(),
    [string]$ExpectedSha256 = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$bhUtf8 = New-Object Text.UTF8Encoding($false)
$bhRoot = $null
$bhReceipt = $null
$bhChild = $null
$bhExecutableStream = $null
$bhStartInfo = $null
$bhQuit = $false

function Assert-PlainPath([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    if ($cursor -cnotmatch '^[A-Za-z]:\\' -or $cursor.Substring(2).Contains(':')) {
        throw 'Нужен обычный локальный путь Windows; сетевые и специальные пути не поддерживаются.'
    }
    while (-not [string]::IsNullOrEmpty($cursor)) {
        $item = $null
        try { $item = Get-Item -LiteralPath $cursor -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Путь содержит ссылку или junction. Выбери обычный локальный файл или папку.'
        }
        $parent = [IO.Path]::GetDirectoryName($cursor)
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}

function Resolve-InputFile([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSProvider.Name -ne 'FileSystem' -or $item.PSIsContainer) {
        throw 'Нужен существующий локальный файл.'
    }
    Assert-PlainPath $item.FullName
    return $item.FullName
}

function In-TestRoot([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($bhRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Запись за пределы новой тестовой папки запрещена.'
    }
    Assert-PlainPath $full
    return $full
}

function Quote-Argument([string]$Value) {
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

function Get-CaseAvailability($Case, [bool]$CurseForgeKey, [string[]]$Formats) {
    # Preview without credentials is observable independently of a completed
    # CurseForge import. Never turn that observation into import/menu PASS.
    $availability = [ordered]@{ask=$true; applicable=$true; status='NOT_RUN'; reason='not-yet-observed'; message=''}
    if ($Case.id -eq 'curseforge_preview_without_key') {
        if ($CurseForgeKey) {
            $availability.ask=$false; $availability.applicable=$false; $availability.reason='curseforge-key-configured'
            $availability.message='Ключ CurseForge настроен; режим без ключа этим запуском не проверяется.'
        } elseif ($Formats -notcontains 'curseforge') {
            $availability.ask=$false; $availability.reason='format-fixture-not-supplied'
            $availability.message='Архив CurseForge не передан.'
        }
    } elseif ($Case.format -eq 'curseforge' -and -not $CurseForgeKey) {
        $availability.ask=$false; $availability.status='BLOCKED'
        $availability.reason='official-curseforge-api-key-unavailable'
        $availability.message='Ключ официального API CurseForge не настроен; это не PASS.'
    } elseif ($Case.format -and $Formats -notcontains $Case.format) {
        $availability.ask=$false; $availability.reason='format-fixture-not-supplied'
        $availability.message='Архив этого формата не передан.'
    }
    return $availability
}

function Save-Receipt {
    if ($null -eq $bhReceipt -or $null -eq $bhRoot) { return }
    $bhReceipt['updated_utc'] = [DateTime]::UtcNow.ToString('o')
    $pending = @($bhReceipt['checks'] | Where-Object { $_.applicable -and $_.status -ne 'PASS' } | ForEach-Object { $_.id })
    $bhReceipt['unconfirmed'] = $pending
    $bhReceipt['not_applicable'] = @($bhReceipt['checks'] | Where-Object { -not $_.applicable } | ForEach-Object { $_.id })
    $statuses = @($bhReceipt['checks'] | Where-Object { $_.applicable } | ForEach-Object { $_.status })
    $bhReceipt['overall'] = if ($statuses -contains 'FAIL') { 'FAIL' }
        elseif ($statuses -contains 'BLOCKED') { 'BLOCKED' }
        elseif ($statuses -contains 'NOT_RUN') { 'INCOMPLETE' }
        else { 'MANUAL_PASS' }
    $destination = In-TestRoot (Join-Path $bhRoot 'receipt.json')
    $temporary = In-TestRoot (Join-Path $bhRoot ('receipt-' + [Guid]::NewGuid().ToString('N') + '.tmp'))
    [IO.File]::WriteAllText($temporary, (($bhReceipt | ConvertTo-Json -Depth 10) + [Environment]::NewLine), $bhUtf8)
    if (Test-Path -LiteralPath $destination) {
        [IO.File]::Replace($temporary, $destination, [NullString]::Value)
    } else {
        [IO.File]::Move($temporary, $destination)
    }
}

function Seed-SafetySettings([string]$DataRoot) {
    # Fresh SQLite database, generated with sqlite3. Only settings are seeded.
    # Never import/copy a real profile, Windows credential or launcher database.
    # SEED_DATA is fixed and checked before the EXE is allowed to start.
    $seedBase64 = 'H4sIAAAAAAACA+3ZPWvbUBQG4Ht1HTsNUU8JGJFBcDMUaiiti0uhW5wgaKjzUUeBZijm1r6NjfWRSDelHvMDMoVumbN36JolQ8gvCORXlE4dK1mItKXQpV3K+8BBOlfooPW82n7VGRkt38VJqIxssXuMc7YsJWPMykqwWzyryi/9n1js0ccrm74xi4aMhnTJAAAAAAAAAP5jb3jNcV1+ZBv1NtCpNmYU7aXl1Vrtem3fk357pePJ8vTBWE+k77325VZ3bb3d3ZUvvd2H8r0KDnVxvrGZ1U6n03hsVZ1Vl7NRNNAf0oMg2+l76tDE075XDuw9Ke/yvX42/y47qxpNGH2ha7qgz3RKx1kLAAAAAAAAAH/DQk00KDUqMTrZ0tEg28qbdlUs1kMdxsnkafP5M2dGuPejUX8cqVCvvFgL9+PE+Do18xVRd8J4oIO4r4IFMZ2kVdjONv7tfGTTsUSL+kPdH+/sD5TR6WZUPLjLxRLlyUBx3pyb7v8njL7SDZ3ROX2iE/ylBwAAAAAAAPj3yYBo8J+DgdqcWORFLlCdFy4vM4GZWVHneQ5QKd75MQIQjmjx3yQAli2W7twGAN8BGTT+mAAwAAA='
    $compressed = [Convert]::FromBase64String($seedBase64)
    $compressedStream = [IO.MemoryStream]::new($compressed, $false)
    $gzip = [IO.Compression.GZipStream]::new($compressedStream, [IO.Compression.CompressionMode]::Decompress)
    $seed = New-Object byte[] 12288
    try {
        $count = 0
        while ($count -lt $seed.Length) {
            $read = $gzip.Read($seed, $count, $seed.Length - $count)
            if ($read -le 0) { throw 'Шаблон тестовых настроек повреждён.' }
            $count += $read
        }
        if ($gzip.ReadByte() -ne -1) { throw 'Шаблон тестовых настроек превышает лимит.' }
    } finally { $gzip.Dispose(); $compressedStream.Dispose() }
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($hasher.ComputeHash($seed)).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
    if ($digest -cne '49655ea0deac7bc9cb275cad57369d394eb17fc2c9887824270ca375dfdbaa45') {
        throw 'SHA-256 шаблона тестовых настроек не совпал.'
    }
    $database = In-TestRoot (Join-Path $DataRoot 'settings.sqlite3')
    $file = [IO.File]::Open($database, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $file.Write($seed, 0, $seed.Length) }
    finally { $file.Dispose() }
}

function Archive-Format([string]$Path) {
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($Path)
        if ($archive.Entries.Count -gt 40000) { return 'unknown' }
        $names = @($archive.Entries | ForEach-Object { $_.FullName })
        $formats = @()
        if ($names -ccontains 'blockharbor.json') { $formats += 'blockharbor' }
        if ($names -ccontains 'modrinth.index.json') { $formats += 'modrinth' }
        if ($names -ccontains 'manifest.json') { $formats += 'curseforge' }
        if ($formats.Count -eq 1) { return $formats[0] }
        if ($formats.Count -gt 1) { return 'ambiguous' }
        return 'unknown'
    } catch [IO.InvalidDataException] { return 'unknown' }
    finally { if ($null -ne $archive) { $archive.Dispose() } }
}

function Start-TestLauncher {
    if ($null -ne $script:bhChild -and -not $script:bhChild.HasExited) {
        Write-Host 'Корневой процесс тестового EXE ещё работает. Сначала закрой его тестовое окно.'
        return
    }
    if ($null -ne $script:bhChild) { $script:bhChild.Dispose() }
    $script:bhChild = [Diagnostics.Process]::Start($script:bhStartInfo)
    $script:bhReceipt['launches'] = [int]$script:bhReceipt['launches'] + 1
    Save-Receipt
    Write-Host ('Запущен тестовый EXE, PID ' + $script:bhChild.Id + '.')
}

try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Этот сценарий запускается только в Windows.' }
    if ($ExpectedSha256 -and $ExpectedSha256 -cnotmatch '^[0-9a-fA-F]{64}$') { throw 'ExpectedSha256 должен содержать 64 шестнадцатеричных символа.' }
    $bhExe = Resolve-InputFile $LauncherPath
    if ([IO.Path]::GetExtension($bhExe) -ine '.exe') { throw 'Нужен standalone BlockHarbor.exe, а не установщик.' }
    $bhExecutableStream = [IO.File]::Open($bhExe, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $bhExeHash = [BitConverter]::ToString($hasher.ComputeHash($bhExecutableStream)).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
    if ($ExpectedSha256 -and $bhExeHash -cne $ExpectedSha256.ToLowerInvariant()) { throw 'SHA-256 EXE не совпал. Запуск отменён.' }
    if ($bhExecutableStream.Length -lt 64) { throw 'Файл не является standalone BlockHarbor.' }
    $null = $bhExecutableStream.Seek(-56, [IO.SeekOrigin]::End)
    $footer = New-Object byte[] 56
    if ($bhExecutableStream.Read($footer, 0, 56) -ne 56 -or [Text.Encoding]::ASCII.GetString($footer, 40, 16) -cne 'BlockHarborPKG18') {
        throw 'Нужен неподписанный standalone EXE текущего формата BlockHarbor, не Setup.exe. Этот helper не запускает установщики.'
    }
    $payloadSize = [BitConverter]::ToUInt64($footer, 0)
    if ($payloadSize -eq 0 -or $payloadSize -ge [uint64]($bhExecutableStream.Length - 56)) { throw 'Некорректный пакет BlockHarbor.' }

    $bhTempParent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd([char[]]@('\', '/'))
    Assert-PlainPath $bhTempParent
    $bhRoot = Join-Path $bhTempParent ('BHImport-' + [Guid]::NewGuid().ToString('N').Substring(0, 12))
    $null = New-Item -ItemType Directory -Path $bhRoot
    $bhData = Join-Path $bhRoot 'data'
    $bhArchives = Join-Path $bhRoot 'archives'
    foreach ($leaf in @('data', 'archives', 'local', 'roaming', 'tmp', 'work')) {
        $null = New-Item -ItemType Directory -Path (In-TestRoot (Join-Path $bhRoot $leaf))
    }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    Seed-SafetySettings $bhData
    $bhInputs = @()
    $index = 0
    foreach ($sourcePath in $ArchivePath) {
        $source = Resolve-InputFile $sourcePath
        $sourceFile = Get-Item -LiteralPath $source
        if ($sourceFile.Length -le 0 -or $sourceFile.Length -gt 8GB) { throw 'Размер указанного архива должен быть от 1 байта до 8 ГБ.' }
        $index++
        $target = In-TestRoot (Join-Path $bhArchives ('archive-' + $index.ToString('00') + '.zip'))
        $reader = [IO.File]::Open($source, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        try {
            if ($reader.Length -le 0 -or $reader.Length -gt 8GB) { throw 'Размер архива изменился; копирование не выполнено.' }
            $writer = [IO.File]::Open($target, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
            try { $reader.CopyTo($writer) } finally { $writer.Dispose() }
        } finally { $reader.Dispose() }
        $format = Archive-Format $target
        if ($format -eq 'modrinth') {
            $renamed = [IO.Path]::ChangeExtension($target, '.mrpack')
            [IO.File]::Move($target, $renamed)
            $target = $renamed
        }
        $bhInputs += [ordered]@{index=$index; format=$format; bytes=(Get-Item -LiteralPath $target).Length; sha256=(Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant()}
    }

    $bhCases = @(
        @{id='blockharbor_import'; format='blockharbor'; title='BlockHarbor ZIP: предпросмотр соответствует архиву, импорт завершён, новая сборка появилась только после проверки.'},
        @{id='blockharbor_menu'; format='blockharbor'; title='Импортированный BlockHarbor ZIP: вручную нажми Играть, дождись действительно готового меню Minecraft и проверь его реакцию.'},
        @{id='modrinth_import'; format='modrinth'; title='Modrinth: точные версии из манифеста, выбранные optional-компоненты и overrides установлены в новую сборку.'},
        @{id='modrinth_menu'; format='modrinth'; title='Импортированный Modrinth: вручную нажми Играть и проверь рабочее главное меню Minecraft.'},
        @{id='curseforge_preview_without_key'; format='curseforge'; title='CurseForge без ключа: открой архив с обязательными внешними файлами. Предпросмотр распознал manifest, версию Minecraft и загрузчик; ясно указано, что обязательные файлы не подтверждены без API и завершение импорта недоступно. Это не подтверждение установки или запуска. Без такого архива выбери 0.'},
        @{id='curseforge_import'; format='curseforge'; title='CurseForge с официальным API: точные file IDs подтверждены; обязательные ручные файлы проверены, затем создана сборка.'},
        @{id='curseforge_menu'; format='curseforge'; title='Импортированный CurseForge: вручную нажми Играть и проверь рабочее главное меню Minecraft.'},
        @{id='manual_file'; format=''; title='Ручной файл: пока обязательного файла нет, установка заблокирована; точный файл принят после проверки.'},
        @{id='wrong_hash'; format=''; title='Подготовленный файл с неверной контрольной суммой отклонён; неполная сборка не появилась. Без такого файла выбери 0.'},
        @{id='unsupported_loader'; format=''; title='Архив с неподдерживаемым загрузчиком показывает ограничение и не обещает запуск. Без такого архива выбери 0.'},
        @{id='cancel_retry'; format=''; title='Отмени активный импорт, затем повтори. Полупрофиля нет; уже полностью скачанные проверенные файлы не скачиваются заново.'},
        @{id='interruption_retry'; format=''; title='После реального обрыва или подготовленного сбоя источника повтор завершился с сохранёнными проверенными файлами. Если обрыва не было, выбери 0.'},
        @{id='local_scan_status'; format=''; title='Показан фактический результат локальной проверки: Угроз не обнаружено — только после сканирования; если проверка не выполнена, это явно написано.'},
        @{id='local_scan_completed'; format=''; title='Локальный антивирус действительно проверил импортируемые моды до появления новой сборки. Если сканирование не выполнялось, выбери 3 (BLOCKED); этот пункт не подтверждается одним хешем.'},
        @{id='existing_test_world'; format=''; title='Ранее созданная только в этой тестовой папке сборка и её тестовый мир сохранились после импорта и отмены. Реальные миры не используй; если контрольной сборки не было, выбери 0.'},
        @{id='responsiveness'; format=''; title='Во время импорта список прокручивается и кнопка отмены отвечает; после закрытия диалога главная реагирует.'},
        @{id='classic_shell'; format=''; title='Главная, навигация, изменение размера окна и привычный сценарий Играть работают как раньше.'}
    )
    $keyValue = [Environment]::GetEnvironmentVariable('BLOCKHARBOR_CURSEFORGE_API_KEY', 'Process')
    if ($null -eq $keyValue) { $keyValue = '' }
    $keyValue = $keyValue.Trim()
    $bhCfKey = $keyValue.Length -ge 1 -and $keyValue.Length -le 1024 -and [regex]::IsMatch($keyValue, '^[!-~]+$')
    $keyValue = $null
    $formats = @($bhInputs | ForEach-Object { $_.format })
    $bhReceipt = [ordered]@{
        schema=1; purpose='blockharbor-pack-import-manual-acceptance'; created_utc=[DateTime]::UtcNow.ToString('o');
        executable_sha256=$bhExeHash; expected_sha256_checked=[bool]$ExpectedSha256;
        archive_inputs=$bhInputs; powershell_version=$PSVersionTable.PSVersion.ToString(); launches=0;
        isolation=@{new_temp_root=$true; child_environment_only=$true; explicit_data_root=$true; safety_settings_seeded=$true; steam_auto_start=$false; automatic_updates=$false};
        curseforge_key_configured=$bhCfKey; timing_measurement=$false; evidence='manual-operator-answers';
        checks=@($bhCases | ForEach-Object {
            $availability = Get-CaseAvailability $_ $bhCfKey $formats
            [ordered]@{id=$_.id; applicable=$availability.applicable; status=$availability.status; reason=$availability.reason}
        });
        unconfirmed=@(); not_applicable=@(); overall='INCOMPLETE'; script_error=$null
    }
    $bhStartInfo = New-Object Diagnostics.ProcessStartInfo
    $bhStartInfo.FileName = $bhExe
    $bhStartInfo.Arguments = '--data ' + (Quote-Argument $bhData)
    $bhStartInfo.WorkingDirectory = Join-Path $bhRoot 'work'
    $bhStartInfo.UseShellExecute = $false
    foreach ($entry in @{LOCALAPPDATA='local'; APPDATA='roaming'; TEMP='tmp'; TMP='tmp'; TMPDIR='tmp'}.GetEnumerator()) {
        $bhStartInfo.EnvironmentVariables[$entry.Key] = Join-Path $bhRoot $entry.Value
    }
    foreach ($name in @('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','VIRTUAL_ENV','CONDA_PREFIX','JAVA_HOME','JDK_HOME',
                         'BLOCKHARBOR_LAUNCHER_EXE','BLOCKHARBOR_BOOTSTRAP_PID','BLOCKHARBOR_BOOTSTRAP_PREPARED','BLOCKHARBOR_NATIVE_DIAGNOSTICS')) {
        $bhStartInfo.EnvironmentVariables.Remove($name)
    }
    $bhStartInfo.EnvironmentVariables['PYTHONDONTWRITEBYTECODE'] = '1'
    Save-Receipt
    Write-Host ('Тестовая папка: ' + $bhRoot)
    Write-Host ('Выбирай копии архивов из: ' + $bhArchives)
    Write-Host 'Steam и автообновления отключены до первого запуска. Игра сама не запустится.'
    Write-Host 'Для проверки сохранности заранее создай контрольную сборку и, при необходимости, тестовый мир только в этой отдельной папке.'
    Write-Host 'Оценки: 1 = PASS (лично проверено), 2 = FAIL, 3 = BLOCKED, Enter/0 = NOT_RUN.'
    Write-Host 'R повторно открывает этот же тестовый профиль после закрытия; Q завершает опрос и сохраняет непроверенные пункты.'
    Write-Host 'F8 и секундомер не используются. Появление окна игры ещё не означает готовность меню.'
    Start-TestLauncher
    for ($number=0; $number -lt $bhCases.Count; $number++) {
        $case = $bhCases[$number]
        $record = $bhReceipt['checks'][$number]
        $availability = Get-CaseAvailability $case $bhCfKey $formats
        if (-not $availability.ask) {
            $record['status']=$availability.status; $record['reason']=$availability.reason
            Write-Host ($availability.status + ': ' + $case.id + ' — ' + $availability.message)
            Save-Receipt
            continue
        }
        Write-Host ''
        Write-Host $case.title
        while ($true) {
            $answer = (Read-Host 'Результат [1/2/3/0, R, Q]').Trim().ToUpperInvariant()
            if ($answer -eq 'R') { Start-TestLauncher; continue }
            if ($answer -eq 'Q') { $bhQuit=$true; break }
            if ($answer -in @('', '0', '1', '2', '3')) {
                $record['status'] = switch ($answer) { '1' { 'PASS' } '2' { 'FAIL' } '3' { 'BLOCKED' } default { 'NOT_RUN' } }
                $record['reason'] = if ($answer -in @('1','2','3')) { 'operator-observation' } else { 'operator-did-not-test' }
                Save-Receipt
                break
            }
            Write-Host 'Допустимы только 1, 2, 3, 0, R или Q; ключи и личные данные вводить не нужно.'
        }
        if ($bhQuit) { break }
    }
} catch {
    if ($null -ne $bhReceipt) {
        $bhReceipt['script_error'] = @{exception_type=$_.Exception.GetType().FullName; status='BLOCKED'}
        $bhReceipt['checks'] += [ordered]@{id='acceptance_helper'; applicable=$true; status='BLOCKED'; reason='script-error'}
    }
    Write-Warning 'Приёмка не завершена. Записанные результаты сохранены, автоматический PASS не назначен.'
    throw
} finally {
    if ($null -ne $bhReceipt) {
        Save-Receipt
        Write-Host ('Отчёт для отправки: ' + (Join-Path $bhRoot 'receipt.json'))
        Write-Host ('Итог: ' + $bhReceipt['overall'])
        Write-Host 'Закрой только тестовые окна самостоятельно. Скрипт не завершает процессы и не удаляет тестовые данные.'
        Write-Host 'Для отправки достаточно receipt.json. Не отправляй всю тестовую папку: в ней могут быть данные ручного входа.'
    }
    if ($null -ne $bhChild) { $bhChild.Dispose() }
    if ($null -ne $bhExecutableStream) { $bhExecutableStream.Dispose() }
}
