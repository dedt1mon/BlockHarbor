# Подпись издателя Windows

Начиная с 2.6.24 сборка BlockHarbor подготовлена к Authenticode. **По умолчанию
подпись выключена.** Изменение исходников само по себе не выдаёт сертификат,
не подтверждает личность издателя и не создаёт репутацию SmartScreen.

Для каждого нового выпуска CI публикует `BlockHarbor-signatures.json`: режим
сборки, SHA-256 окончательных EXE, результат проверки Windows, издателя,
отпечаток сертификата и наличие временной метки. `mode: none` и `NotSigned`
означают неподписанный выпуск. Если подпись явно включена, её ошибка останавливает
сборку: автоматического выпуска неподписанного файла вместо подписанного нет.

## Что необходимо предоставить издателю

Поддержаны два способа. В обоих нужны сертификат для подписи кода от публично
доверенного центра, подтверждённая личность издателя, доступ к закрытому ключу
через соответствующий сервис/провайдер и доступный RFC 3161 timestamp-сервис.
Имя в сертификате должно быть настоящим именем, прошедшим проверку.

### Azure Artifact Signing — для существующего GitHub Actions

Владелец проекта самостоятельно оформляет Azure-подписку, проходит identity
validation, создаёт Artifact Signing account и **Public Trust certificate
profile**. Public Trust Test и Private Trust не предназначены для публичного
выпуска этого приложения. Регион сервиса и возможность проверки физического
лица/организации зависят от доступности Microsoft; язык пользователя её не
определяет. Проверять доступность нужно до оформления сервиса.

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
python -c "from tools.windows_signing import signature_info; print(signature_info('publisher-sample.exe')['subject'])"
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
способом. Затем в окружении процесса задаются:

```powershell
$env:BLOCKHARBOR_SIGN_MODE = 'store'
$env:BLOCKHARBOR_SIGN_SUBJECT = '<точный Subject выданного сертификата>'
$env:BLOCKHARBOR_SIGN_THUMBPRINT = '<40 шестнадцатеричных символов thumbprint>'
$env:BLOCKHARBOR_SIGN_TIMESTAMP = '<RFC 3161 URL от вашей CA>'
$env:BLOCKHARBOR_SIGN_STORE = 'My'
$env:BLOCKHARBOR_SIGN_STORE_LOCATION = 'CurrentUser'
# При необходимости: полный путь к установленному x64 signtool.exe
$env:BLOCKHARBOR_SIGNTOOL = '<путь к signtool.exe>'
python tools/windows_signing.py check
python tools/build_windows.py --output ..\BlockHarbor-Windows-x64
python tools/build_installer.py --launcher ..\BlockHarbor-Windows-x64\BlockHarbor.exe --version 2.6.24
```

`BLOCKHARBOR_SIGN_STORE_LOCATION` также допускает `LocalMachine`; для обоих
вариантов нужны корректные разрешения на ключ. `/sha1` здесь выбирает сертификат
по thumbprint; алгоритм подписи файла и timestamp остаётся SHA-256. Скрипт не
экспортирует ключ, не устанавливает доверенные корни и не генерирует сертификат.
Hosted workflow этого репозитория поддерживает `none` и `artifact`; вариант
`store` предназначен для внешне подготовленного владельцем Windows-хоста.

## Порядок сборки и проверки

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
3. Builder проверяет portable, подписывает собственный cleanup helper и передаёт
   в NSIS hook `!uninstfinalize`, который подписывает созданный uninstaller.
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

Официальные разъяснения, проверенные 01.12.2026:

- [SmartScreen reputation](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation)
- [Варианты подписи и доступность Artifact Signing](https://learn.microsoft.com/windows/apps/package-and-deploy/code-signing-options)
- [Smart App Control](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/smart-app-control)

В среде разработки проверены чтение payload, порядок signing-операций и отказ
при ошибках. Полная публично доверенная подпись проверяется только после
предоставления владельцем действующего сервиса/сертификата; без этого выпуск
остаётся явно неподписанным.
