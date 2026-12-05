# Подпись издателя Windows

Практическая инструкция для Windows 11 и PowerShell 5.1.
Условия SignPath и его интеграция проверены **04.12.2026**; сведения об остальных
провайдерах ниже имеют собственную дату проверки.

Для выбранного пути SignPath Foundation есть отдельная
[инструкция по заявке и настройке](signpath-foundation.md),
[Code signing policy](../CODE_SIGNING.md) и две готовые конфигурации артефактов.
Режим `signpath` подготовлен в GitHub Actions; он остаётся выключенным до
одобрения Foundation и настройки действующего сертификата.

Начиная с 2.6.24 сборка BlockHarbor подготовлена к Authenticode. **По умолчанию
подпись выключена.** Изменение исходников само по себе не выдаёт сертификат,
не подтверждает личность издателя и не создаёт репутацию SmartScreen.

Для каждого нового выпуска CI публикует `BlockHarbor-signatures.json`: режим
сборки, SHA-256 окончательных EXE, результат проверки Windows, издателя,
отпечаток сертификата и наличие временной метки. `mode: none` и `NotSigned`
означают неподписанный выпуск. Если подпись явно включена, её ошибка останавливает
сборку: автоматического выпуска неподписанного файла вместо подписанного нет.

## С чего начать владельцу BlockHarbor

Для текущего установщика EXE нужен публично доверенный **Code Signing /
Authenticode** сертификат или сервис подписи. В Windows будет показано
подтверждённое имя издателя — ФИО либо юридическое название/проверенное
торговое имя. Название продукта `BlockHarbor` и ник `DedTimon` сами по себе
не подтверждают личность.

| Путь | Применимость к нынешнему проекту |
| --- | --- |
| Публичная CA + токен/HSM/cloud-провайдер Windows | Готовый технический путь через режим `store`. Сначала получить письменное подтверждение, что CA обслужит настоящего издателя из РФ. |
| Azure Artifact Signing | Режим `artifact` уже поддержан в CI, но Public Trust недоступен издателям с местонахождением в РФ по текущему списку Microsoft; подробности ниже. |
| Microsoft Store | Для MSIX Store подписывает пакет после сертификации. Для нынешнего EXE собственная Authenticode-подпись всё равно обязательна; смена упаковки и проверка доступности Partner Center — отдельная работа. |
| SignPath Foundation | Подготовлены режим `signpath`, проверяемые GitHub artifacts, OSI-лицензия собственного кода и документы заявки. Нужны одобрение Foundation и конфигурация аккаунта; [инструкция](signpath-foundation.md). |

Порядок действий:

1. Определи, кто издатель: физическое лицо либо реальная организация. До оплаты
   попроси выбранную CA письменно подтвердить выпуск для твоего типа заявителя,
   страны и адреса; перечень документов; возможность оплаты; доставку токена
   либо доступ к cloud HSM; продление и отзыв. У DigiCert, Sectigo или GlobalSign
   наличие страницы заказа не подтверждает доступность услуги для заявителя
   из РФ. Указывай действительные сведения.
2. Уточни поддержку Windows SignTool через CSP/KSP и Windows certificate store,
   RFC 3161 timestamp URL, доступность цепочки и проверки отзыва с твоего
   Windows-хоста. Поддерживаемые варианты хранения ключей включают токен,
   HSM и облачный HSM; пример — [документация DigiCert о provisioning](https://docs.digicert.com/en/certcentral/order-and-manage-certificates/manage-certificate-orders/identify-the-provisioning-method-on-a-code-signing-order.html).
3. Пройди проверку издателя, получи сертификат и установи провайдер ключа по
   инструкции CA. Закрытый ключ остаётся у провайдера/в токене; в GitHub и
   сообщения его не передают.
4. На подготовленном Windows-хосте выполни приведённую ниже сборку `store`.
   Она подписывает вложенные компоненты до упаковки, а затем конечные EXE.
5. Проверь отчёт и установку на отдельной чистой Windows-машине/VM с обычными
   доверенными корнями. Публикуй прошедший проверку комплект вместе с
   `BlockHarbor-signatures.json`, `BlockHarbor-update.json` и `SHA256SUMS.txt`.

Различие Store/MSIX и Store/EXE описано в
[вариантах подписи Microsoft](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options)
и [требованиях Store к MSI/EXE](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msi/app-package-requirements).
Публикация нынешнего EXE в Store не выдаёт ему бесплатную подпись Microsoft.

**Заявка BlockHarbor в SignPath отклонена на текущем этапе.** В предоставленном
владельцем ответе от 5 декабря указана недостаточная публичная известность и
независимое признание проекта; повторное рассмотрение возможно после их роста.
Конкретный числовой порог не задан. Режим `signpath` подписывает
два собственных выпускных EXE отдельными запросами через официальный GitHub
action и не переподписывает upstream runtime. Свой MIT-код и сторонние
компоненты описаны отдельно. Сертификат предоставляет Foundation после своей
проверки; для WebView2Loader.dll требуется раскрыть условия SDK и подтвердить
исключение System Libraries. Каждый запрос требует решения человека.
Точные настройки, границы охвата и проверка результата описаны в
[инструкции Foundation](signpath-foundation.md).

## Что необходимо предоставить издателю

Ниже описаны два локальных способа `artifact` и `store`; удалённый `signpath`
настраивается по [отдельной инструкции](signpath-foundation.md).
Для локальных способов нужны сертификат для подписи кода от публично
доверенного центра, подтверждённая личность издателя, доступ к закрытому ключу
через соответствующий сервис/провайдер и доступный RFC 3161 timestamp-сервис.
Имя в сертификате должно быть настоящим именем, прошедшим проверку.

### Azure Artifact Signing — для существующего GitHub Actions

Владелец проекта самостоятельно оформляет Azure-подписку, проходит identity
validation, создаёт Artifact Signing account и **Public Trust certificate
profile**. Public Trust Test и Private Trust не предназначены для публичного
выпуска этого приложения.

По [актуальному quickstart Microsoft](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart)
на 02.12.2026 Public Trust доступен организациям в США, Канаде, ЕС,
Великобритании, Австралии, Новой Зеландии, Японии, Южной Корее, Сингапуре,
Швейцарии, Норвегии и Израиле; физическим лицам — в США и Канаде.
**Россия не входит ни в один список.** Выбор другого Azure-региона не меняет
местонахождение и документы издателя. Private Trust не заменяет публичное
доверие Windows. Если реальный издатель отвечает требованиям поддерживаемой
юрисдикции, продолжить можно после проверки его собственной доступности.

Microsoft описывает необходимые account, identity validation, certificate
profile и роль **Artifact Signing Certificate Profile Signer** в
[руководстве интеграции](https://learn.microsoft.com/en-us/azure/artifact-signing/how-to-signing-integrations).
Типы профилей описаны в
[моделях доверия](https://learn.microsoft.com/en-us/azure/artifact-signing/concept-trust-models),
проверка личности — в
[identity validation](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart).

Для CI требуется Microsoft Entra application/service principal с федеративными
учётными данными GitHub OIDC. Владелец выдаёт ему указанную роль на нужный
certificate profile. Федеративная запись должна разрешать именно выпускающий
репозиторий и ветку, например `repo:dedt1mon/BlockHarbor:ref:refs/heads/main`.
Ветки `preview/**` потребуют отдельных подходящих разрешений, если их также
нужно подписывать. Не разрешайте произвольные pull request и чужие репозитории.
Настройка OIDC описана в
[Azure Login](https://github.com/Azure/login#login-with-openid-connect-oidc-recommended).

После оформления сервиса задаются **GitHub repository variables** и три
**repository secrets** для Azure Login:

| Параметр | Где задать | Значение владельца |
| --- | --- | --- |
| `BLOCKHARBOR_SIGN_MODE` | Variables | `artifact` |
| `BLOCKHARBOR_AZURE_CLIENT_ID` | Secrets | Application/client ID сервисного приложения для CI |
| `BLOCKHARBOR_AZURE_TENANT_ID` | Secrets | Tenant ID |
| `BLOCKHARBOR_AZURE_SUBSCRIPTION_ID` | Secrets | Azure subscription ID |
| `BLOCKHARBOR_SIGN_ENDPOINT` | Variables | Региональный HTTPS endpoint своего Artifact Signing account |
| `BLOCKHARBOR_SIGN_ACCOUNT` | Variables | Имя Artifact Signing account |
| `BLOCKHARBOR_SIGN_PROFILE` | Variables | Имя Public Trust certificate profile |
| `BLOCKHARBOR_SIGN_SUBJECT` | Variables | Точная строка Subject подтверждённого сертификата издателя |

Client/tenant/subscription ID — идентификаторы конфигурации; согласно
контракту Azure Login они берутся из repository secrets. Закрытый ключ и
client secret приложения в репозиторий не передаются. `azure/login` получает временные
учётные данные через OIDC. Dlib использует только этот Azure CLI login: другие
источники DefaultAzureCredential исключены в метаданных CI.

`BLOCKHARBOR_SIGN_SUBJECT` сравнивается с `Subject` сертификата именно встроенной
подписи, включая порядок полей. Его нужно взять из своего действующего
сертификата; после пробной подписи по инструкции Microsoft можно прочитать
его из корня проекта:

```powershell
$bhSignedSample = Read-Host 'Полный путь к своему подписанному пробному EXE'
if (-not (Test-Path -LiteralPath $bhSignedSample -PathType Leaf)) { throw 'Подписанный EXE не найден' }
python -c "import sys; from tools.windows_signing import signature_info; print(signature_info(sys.argv[1])['subject'])" $bhSignedSample
if ($LASTEXITCODE -ne 0) { throw 'Не удалось прочитать встроенную подпись пробного EXE' }
```

Не подставляйте вымышленный Subject и не отключайте проверку при несовпадении.
Имена publisher account/profile и metadata JSON сами по себе не дают права
подписи. Доступ подтверждается сервисом Azure.

Workflow устанавливает .NET 8 и зафиксированный пакет
`Microsoft.ArtifactSigning.Client` 1.0.151 из официального NuGet; x64 SignTool
выбирается из установленного Windows SDK. Microsoft требует совместимые
SignTool, x64 Dlib, .NET runtime и Visual C++ runtime. Версию клиента следует
обновлять отдельным проверенным изменением. Метаданные создаются в `RUNNER_TEMP`
и в архив приложения не попадают.

### Сертификат публичной CA в Windows certificate store

Это вариант для управляемого издателем Windows-компьютера или своего signing
runner. Публичная CA должна проверить личность и выдать сертификат для подписи
кода. Современные CA используют аппаратные токены или HSM/cloud-провайдеры;
закрытый ключ может быть неэкспортируемым. **PFX не является обязательным
контрактом сборки.**

Владелец устанавливает драйвер/провайдер своей CA, делает выданный сертификат
доступным в Windows certificate store и обеспечивает доступ процесса сборки к
его закрытому ключу. Авторизация токена/HSM выполняется предусмотренным CA
способом. Подготовь Python и Go версий из `.github/workflows/release.yml`,
Windows SDK с x64 SignTool и MSYS2 CLANG64 с пакетами
`mingw-w64-clang-x86_64-nsis` и `mingw-w64-clang-x86_64-clang`.
Нужен NSIS с AMD64 stubs/plugins; обычной 32-битной установки NSIS недостаточно.

В PowerShell 5.1, открытом в корне репозитория, сначала посмотри доступные
сертификаты. Публичные Subject и Thumbprint не являются закрытым ключом:

```powershell
Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
    Select-Object Subject, Thumbprint, NotAfter, HasPrivateKey
```

Затем выполни сборку. Введи thumbprint именно выданного CA сертификата и
timestamp URL из инструкции этой CA; поправь `C:\msys64`, если MSYS2 установлен
в другой каталог. Выходной каталог создаётся рядом с репозиторием и должен
быть новым. `$ErrorActionPreference` сам по себе не проверяет коды native EXE
в PowerShell 5.1, поэтому каждая внешняя команда проходит через явную проверку.

```powershell
$ErrorActionPreference = 'Stop'
function Invoke-BhCommand {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Command завершился с кодом $LASTEXITCODE"
    }
}

$bhThumbprint = (Read-Host 'Thumbprint сертификата Code Signing').Replace(' ', '').ToUpperInvariant()
if ($bhThumbprint -notmatch '^[0-9A-F]{40}$') { throw 'Нужен полный SHA-1 thumbprint из 40 символов' }
$bhCertificate = Get-Item -LiteralPath ('Cert:\CurrentUser\My\' + $bhThumbprint)
if (-not $bhCertificate.HasPrivateKey) { throw 'Сертификат не связан с доступным провайдером закрытого ключа' }

$env:BLOCKHARBOR_SIGN_MODE = 'store'
$env:BLOCKHARBOR_SIGN_SUBJECT = $bhCertificate.Subject
$env:BLOCKHARBOR_SIGN_THUMBPRINT = $bhThumbprint
$env:BLOCKHARBOR_SIGN_TIMESTAMP = Read-Host 'RFC 3161 timestamp URL от CA'
$env:BLOCKHARBOR_SIGN_STORE = 'My'
$env:BLOCKHARBOR_SIGN_STORE_LOCATION = 'CurrentUser'
# SignTool выбирается из Windows SDK. При необходимости задай полный путь:
# $env:BLOCKHARBOR_SIGNTOOL = 'C:\...\x64\signtool.exe'

$bhMsysRoot = 'C:\msys64'
$bhNsis = Join-Path $bhMsysRoot 'clang64\bin\makensis.exe'
$bhNsisRoot = Join-Path $bhMsysRoot 'clang64\share\nsis'
$bhCompiler = Join-Path $bhMsysRoot 'clang64\bin\clang.exe'
foreach ($bhPath in @($bhNsis, $bhCompiler,
    (Join-Path $bhNsisRoot 'Stubs\zlib-amd64-unicode'),
    (Join-Path $bhNsisRoot 'Plugins\amd64-unicode\nsDialogs.dll'))) {
    if (-not (Test-Path -LiteralPath $bhPath)) { throw "Не найден компонент сборки: $bhPath" }
}

Invoke-BhCommand 'python' @('-m', 'pip', 'install', '-r', 'requirements.txt')
Invoke-BhCommand 'python' @('tools/windows_signing.py', 'check')
$bhVersion = (Invoke-BhCommand 'python' @('-c', 'from launcher.version import VERSION; print(VERSION)') | Out-String).Trim()
if ($bhVersion -notmatch '^\d+\.\d+\.\d+$') { throw 'Не удалось определить VERSION из исходников' }
$bhOutput = Join-Path (Split-Path (Get-Location).Path -Parent) ('BlockHarbor-signed-{0}-{1}' -f $bhVersion, (Get-Date -Format 'yyyyMMdd-HHmmss'))
if (Test-Path -LiteralPath $bhOutput) { throw 'Выбери новый каталог результата' }
$bhPortable = Join-Path $bhOutput 'portable'
$bhRelease = Join-Path $bhOutput 'release'
New-Item -ItemType Directory -Path $bhRelease -Force | Out-Null
$bhPortableExe = Join-Path $bhPortable 'BlockHarbor.exe'
$bhSetup = Join-Path $bhRelease ('BlockHarbor-Setup-{0}.exe' -f $bhVersion)

Invoke-BhCommand 'python' @('tools/build_windows.py', '--output', $bhPortable)
Invoke-BhCommand 'python' @('tools/build_installer.py', '--launcher', $bhPortableExe,
    '--output', $bhSetup, '--version', $bhVersion, '--makensis', $bhNsis,
    '--nsisdir', $bhNsisRoot, '--go', 'go', '--cc', $bhCompiler,
    '--project-url', 'https://github.com/dedt1mon/BlockHarbor')
Copy-Item -LiteralPath $bhPortableExe -Destination (Join-Path $bhRelease 'BlockHarbor.exe')
Invoke-BhCommand 'python' @('tools/windows_signing.py', 'verify', $bhSetup, $bhPortableExe)
Invoke-BhCommand 'python' @('tools/windows_signing.py', 'report', '--output',
    (Join-Path $bhRelease 'BlockHarbor-signatures.json'), $bhSetup, $bhPortableExe)
Invoke-BhCommand 'python' @('tools/release_update_manifest.py', '--version', $bhVersion,
    '--installer', $bhSetup, '--output', (Join-Path $bhRelease 'BlockHarbor-update.json'))

$bhFiles = @(('BlockHarbor-Setup-{0}.exe' -f $bhVersion), 'BlockHarbor.exe',
    'BlockHarbor-update.json', 'BlockHarbor-signatures.json')
$bhSums = foreach ($bhName in $bhFiles) {
    $bhHash = (Get-FileHash -LiteralPath (Join-Path $bhRelease $bhName) -Algorithm SHA256).Hash.ToLowerInvariant()
    '{0}  {1}' -f $bhHash, $bhName
}
[IO.File]::WriteAllLines((Join-Path $bhRelease 'SHA256SUMS.txt'), [string[]]$bhSums, [Text.UTF8Encoding]::new($false))
Get-Content -LiteralPath (Join-Path $bhRelease 'BlockHarbor-signatures.json') -Raw -Encoding UTF8
Write-Host "Проверенный комплект: $bhRelease"
```

`BLOCKHARBOR_SIGN_STORE_LOCATION` также допускает `LocalMachine`; в этом случае
замени и путь выбора сертификата на `Cert:\LocalMachine\My`. Для обоих
вариантов нужны корректные разрешения на ключ. `/sha1` здесь выбирает сертификат
по thumbprint; алгоритм подписи файла и timestamp остаётся SHA-256. Скрипт не
экспортирует ключ, не устанавливает доверенные корни и не генерирует сертификат.
Hosted workflow этого репозитория поддерживает `none`, `artifact` и `signpath`; вариант
`store` предназначен для внешне подготовленного владельцем Windows-хоста.
Подключённый к твоему ПК USB-токен сам по себе не становится доступным
GitHub-hosted runner.

В отчёте ожидаются `mode: "store"` и для обоих EXE — `status: "Valid"`,
`type: "Authenticode"`, `timestamp: true`, выбранные Subject и thumbprint.
Команда `check` проверяет конфигурацию; реальная доступность ключа и доверие
подтверждаются последующими `sign`/`verify` в сборке. При любой ошибке остановись
на её причине: не переключай результат на `none` ради успешного завершения.

На отдельной чистой Windows-машине/VM проверь свойства обоих EXE:
**Цифровые подписи → Сведения**, издателя и результат проверки. Установи пакет,
проверь запуск, обновление/сохранение данных и установленный `Uninstall.exe`.
Для автоматизированного сценария в чистой тестовой среде предназначен
`tools/smoke_windows_release.py`; он действительно устанавливает и удаляет
приложение. После подписи и расчёта manifest/hash публикуемые EXE не редактируют.

## Порядок локальной подписи `artifact` / `store`

У `signpath` отдельный процесс из двух GitHub artifact requests: подписанный
portable проверяется до упаковки, а Setup — до публикации. Upstream runtime,
внутренние helpers и uninstaller этим режимом не переподписываются; подробности
и реальные границы охвата приведены в [инструкции](signpath-foundation.md).

1. Загружаются исходные проверенные зависимости. Существующие действительные
   embedded-подписи поставщиков в runtime сохраняются и проверяются, даже если
   этот же файл найден в каталоге Windows сборочного хоста. Отсутствие встроенной
   подписи определяется по таблице сертификатов PE. Доверие только из каталога
   не переносится на чужой компьютер, поэтому файлу без встроенной подписи
   добавляется embedded-подпись издателя. Неподписанные
   `.exe`, `.dll` и `.pyd` runtime подписываются; повреждённая подпись
   поставщика останавливает сборку.
   Этот этап включает собственный `BlockHarborWindow.exe` и сохранение подписи
   Microsoft у закреплённого `WebView2Loader.dll`.
2. Runtime и исходники упаковываются в ZIP внутри Go bootstrap. Подписывается
   окончательный portable `BlockHarbor.exe`, затем снова проверяется его
   встроенный пакет.
3. Builder проверяет portable, подписывает собственные cleanup helper
   (`BlockHarborDataCleanup.exe`) и DLL оформления (`BlockHarborTheme.dll`),
   затем передаёт в NSIS hook `!uninstfinalize`, который подписывает созданный
   uninstaller.
4. Подписывается готовый Setup. Только после этого CI создаёт signature report,
   update manifest и SHA-256 для публикуемых байтов. После подписи EXE не меняются.
5. Windows smoke устанавливает приложение в путь с кириллицей, проверяет копию
   portable и подпись фактически установленного uninstaller, выполняет обычные
   проверки запуска/обновления/удаления. При выключенной подписи остальные
   проверки остаются обязательными.

Подписывание использует `signtool sign /fd SHA256 /tr … /td SHA256`, проверка —
`signtool verify /pa /all /tw` и Windows `WinVerifyTrust` с `WTD_CHOICE_FILE`.
Цепочка проверяется с отзывом сертификатов; состояние WinTrust освобождается
после успешной и неуспешной проверки. Subject, issuer и thumbprint берутся из
сертификата signer той же проверенной встроенной подписи, наличие timestamp —
из её countersigner. SignTool дополнительно проверяет все подписи и timestamp.
`Get-AuthenticodeSignature` здесь не используется: при наличии обеих подписей
он предпочитает каталог хоста, который не должен скрывать встроенную подпись.
Повреждённая таблица сертификатов или недействительная встроенная подпись
останавливает сборку, даже если каталог хоста доверенный.

Для собственных файлов требуются успешная проверка Windows, timestamp, точное
совпадение Subject и embedded Authenticode; в режиме `store` проверяется также
thumbprint. Код возврата SignTool 2 с предупреждением считается ошибкой.
Вывод провайдера и командные строки с авторизацией не печатаются. PowerShell
получает только публичный DER-сертификат для преобразования его полей в JSON.

Справочник параметров:
[Microsoft SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool).
Явная проверка встроенной подписи:
[WinVerifyTrust для PE](https://learn.microsoft.com/en-us/windows/win32/seccrypto/example-c-program--verifying-the-signature-of-a-pe-file).
Поведение каталогов:
[Get-AuthenticodeSignature](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.security/get-authenticodesignature).
Hook uninstaller:
[NSIS !uninstfinalize](https://nsis.sourceforge.io/Docs/Chapter5.html#uninstfinalize).

## Встроенный архив и Authenticode

Старый bootstrap искал footer в последних 56 байтах EXE. Authenticode добавляет
после payload таблицу WIN_CERTIFICATE и до 7 байт выравнивания. Reader теперь
учитывает объявленный file offset этой таблицы, границы PE sections, размеры
сертификатов и нулевое выравнивание. Он проверяет только 8 допустимых позиций
перед таблицей, не ищет magic по всему файлу и не принимает неизвестный хвост.
Ограничение таблицы — 16 МиБ и 1024 записи. Неподписанный формат без таблицы
по-прежнему требует footer точно в конце файла.

Такой разбор **не проверяет криптографическую подлинность сертификата**.
SHA-256 встроенного архива сохраняет проверку целостности; Authenticode доверие
проверяется Windows и release gate. Тестовые структуры WIN_CERTIFICATE в unit
tests — только синтетические данные парсера, ими нельзя подписать выпуск.
Формат описан в
[Microsoft PE Format](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format).

## Что подпись не обещает

Подпись подтверждает издателя и целостность файла. SmartScreen учитывает
репутацию издателя и конкретного файла; новый подписанный выпуск всё ещё может
показывать предупреждение. EV-сертификат больше не даёт автоматического обхода
SmartScreen. Самоподписанный сертификат не решает доверие публичной загрузки.
Поэтому в интерфейсе и описании выпуска нельзя обещать «Windows всегда считает
приложение безопасным».

Загружаемые впоследствии Minecraft, Java, Prism и сторонние моды имеют собственные
подписи, происхождение и исполняемые компоненты. Подпись BlockHarbor не делает
все будущие сторонние файлы доверенными и не гарантирует прохождение Smart App
Control для произвольной сборки модов.

Официальные разъяснения, проверенные 02.12.2026:

- [SmartScreen reputation](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation)
- [Варианты подписи, включая различие Store/MSIX и Store/EXE](https://learn.microsoft.com/windows/apps/package-and-deploy/code-signing-options)
- [Текущий список стран для Artifact Signing Public Trust](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart)
- [Smart App Control](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/smart-app-control)

В среде разработки проверены чтение payload, порядок signing-операций и отказ
при ошибках. Полная публично доверенная подпись проверяется только после
предоставления владельцем действующего сервиса/сертификата; без этого выпуск
остаётся явно неподписанным.
