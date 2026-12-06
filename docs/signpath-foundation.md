# SignPath Foundation: заявка и включение подписи

Проверено по официальным материалам **5 декабря 2026 года**.
Интеграция подготовлена для выпуска 2.7.3 и следующих версий. Владелец отправил
заявку **4 декабря 2026 года**. **5 декабря владелец сообщил об отказе на данном
этапе: проекту нужно больше внимания.** Предоставленный ответ называет
независимые сигналы доверия: использование сообществом, звёзды/forks/участники,
сторонние статьи и обсуждения, поддержку организаций и устойчивую активность.
Отказ не является оценкой качества кода; повторная заявка после роста известности
приветствуется. Минимальное число звёзд или скачиваний в письме не задано.
Сертификата и токена нет; текущий режим подписи остаётся `none`.
Следующий шаг — подготовить подтверждённые результаты по этим критериям
для повторного рассмотрения, а не подавать дубликат заявки.

## Текущий план

Владелец оформляется как физическое лицо. Сначала готовится качественный
многоязычный Windows-выпуск, понятная презентация на русском и английском,
демонстрация установки и запуска, инструкция тестировщику и реальные отзывы.
После новых проверенных результатов можно продолжить существующую переписку.
Этот план не является обещанием одобрения или официальным критерием Foundation.

Бесплатная альтернатива для отдельного канала — Microsoft Store/MSIX: Microsoft
подписывает принятый Store-пакет. Требуется сначала проверить классификацию
лаунчера, загрузку Minecraft/модов и правила обновления по Store Policies.
Текущий EXE/NSIS для GitHub от этого не получает Authenticode-подпись.
Certum Open Source и Azure Artifact Signing — платные варианты; бесплатный
безусловный Authenticode для текущего EXE не подтверждён.

Доступность зависит от реальных регистрационных данных. Для физлица из России
Azure Public Trust не подходит по опубликованному списку стран; Certum также
публикует ограничения выдачи для России. Microsoft Store/MSIX остаётся вариантом
для отдельной проверки допуска аккаунта и самого приложения; обещать принятие
заявки или подпись текущего GitHub EXE нельзя.

- [Бесплатная регистрация индивидуального разработчика Store](https://learn.microsoft.com/en-us/windows/apps/publish/whats-new-individual-developer).
- [Различия подписи MSIX и EXE/MSI](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options).
- [Политики Microsoft Store](https://learn.microsoft.com/en-us/windows/apps/publish/store-policies).
- [Certum Open Source](https://shop.certum.eu/open-source-code-signing-on-simplysign.html).
- [Активный план Windows и Steam](roadmap-windows-steam.md).

## Что уже подготовлено

- Публичный исходный код: <https://github.com/dedt1mon/BlockHarbor>.
- Лицензия собственного кода: [MIT](../LICENSE). Сторонние компоненты сохраняют
  [собственные лицензии и уведомления](../THIRD_PARTY.md).
- [Code signing policy](../CODE_SIGNING.md) с владельцем и процессом одобрения;
  [описание сетевых функций и конфиденциальности](../PRIVACY.md).
- [GitHub Actions](../.github/workflows/release.yml) компилирует Windows EXE,
  проверяет его и создаёт NSIS-установщик из той же ревизии.
- Собственный room-status JAR пересобирается на закреплённом JDK 21.0.13.1+2
  (точный SemVer API для CI: `21.0.13+100000002.0.LTS`):
  CI сравнивает каждый класс и ресурс с поставляемым JAR и запускает настоящий
  JVM-тест с API e4steam 1.1.0, проверенным по SHA-256. Проверка обязательна
  и в pull request, и перед релизом; отчёт — `room-bridge-source.json`.
- Режим `signpath` использует официальный action v3, закреплённый на коммите
  `a2c5b60d9c75f073142b653c354b632eedce097b`. Для каждой отправки сначала создаётся
  неизменяемый GitHub artifact, затем его ID передаётся action.
- Две готовые конфигурации:
  [blockharbor-portable-v1](../packaging/signpath/blockharbor-portable-v1.xml) и
  [blockharbor-installer-v1](../packaging/signpath/blockharbor-installer-v1.xml).

## До подачи заявки

Прочитай и самостоятельно прими [условия Foundation](https://signpath.org/terms).
Для участников нужны MFA, определённые роли и ручное одобрение каждой подписи.
Бесплатная программа предназначена для подходящих OSS-проектов; рассмотрение и
одобрение не гарантированы. Подтверждённого обещания «2–7 дней» на проверенных
официальных страницах нет.

В заявке нужно открыто указать две особенности:

1. Windows-пакет содержит официальный `WebView2Loader.dll` по условиям SDK
   Microsoft. Сам Evergreen Runtime устанавливается отдельно. Попроси
   Foundation подтвердить применимость исключения для System Libraries.
   Не называй этот DLL собственным OSS-кодом и не запрашивай его переподпись.
2. В приложении есть сетевые функции, включая общие скины. Установщик раскрывает
   эти функции и позволяет отключить передачу общих скинов и автопроверку
   обновлений; соответствующие настройки доступны и в лаунчере. Приложи
   [PRIVACY.md](../PRIVACY.md) и покажи проверяющему эти элементы управления.
   Foundation оценивает соответствие своей политике; наличие переключателей
   само по себе не является одобрением проекта.

Ядро Minecraft, клиент Steam и ядро e4steam не вложены в подписываемый пакет:
они подготавливаются отдельно. e4steam включает сторонние Steamworks-компоненты;
это также надо раскрыть при обсуждении функций лаунчера. Не заменяй эти сведения
универсальной фразой «программа ничего никуда не передаёт».

## Заполнение заявки

Открой <https://signpath.org/apply>. Страница содержит встроенную форму HubSpot;
наименования и порядок её полей могут изменяться. Ниже приведены точные сведения
BlockHarbor для соответствующих полей, а не выдуманная последовательность кнопок.
Ввод имени, почты, согласий и отправку выполняет владелец проекта.

| Что спрашивает форма | Что указать |
| --- | --- |
| Project name | `BlockHarbor` |
| Project website / home page | `https://github.com/dedt1mon/BlockHarbor` |
| Source repository | `https://github.com/dedt1mon/BlockHarbor` |
| License | `MIT` для собственного кода; ссылка `https://github.com/dedt1mon/BlockHarbor/blob/main/LICENSE` |
| Download / releases | `https://github.com/dedt1mon/BlockHarbor/releases` |
| Build system | `GitHub Actions, GitHub-hosted Windows runners` |
| Build workflow | `https://github.com/dedt1mon/BlockHarbor/blob/main/.github/workflows/release.yml` |
| Code signing policy | `https://github.com/dedt1mon/BlockHarbor/blob/main/CODE_SIGNING.md` |
| Privacy policy | `https://github.com/dedt1mon/BlockHarbor/blob/main/PRIVACY.md` |
| Maintainer / GitHub account | `DedTimon`, GitHub `dedt1mon`; настоящее имя и контактный адрес укажи самостоятельно, если форма их требует |

Описание проекта на английском:

> BlockHarbor is a free desktop launcher for Minecraft Java Edition. It manages
> separate game profiles, Java runtimes, mod loaders, modpack imports, world
> backups and add-ons. The Windows launcher and installer are built from the
> public repository on GitHub-hosted runners. We request signing for our own
> BlockHarbor.exe and BlockHarbor-Setup-VERSION.exe release artifacts. Upstream
> binaries retain their original bytes and licenses and are not re-signed.

Дополнение к заявке / ответ проверяющему:

> The Windows package includes Microsoft's official WebView2Loader.dll under
> the SDK redistribution terms and uses the separately installed Evergreen
> Runtime. Please confirm whether this loader qualifies under your System
> Libraries exception. Our privacy policy describes update checks, catalogs,
> Microsoft authentication, optional build publication and shared skins. The
> installer discloses these functions and provides controls to disable shared
> skin uploads and automatic update checks; the launcher retains these controls.
> We will address any additional requirements raised during your review.

Не обещай отсутствие коммерческого использования, принятие всех условий или
чужое право собственности, если это не соответствует действительности. Фонд
отдельно оценивает условия проекта. Не загружай собранный на своём ПК EXE как
замену проверяемой сборке GitHub.

## Настройка после одобрения

Аккаунт SignPath и привязка репозитория GitHub — разные настройки.
[Документация аккаунтов](https://docs.signpath.io/users/) описывает Google,
Microsoft и вход через email/пароль; наличие входа через GitHub не предполагается.
Следуй вариантам, которые показывает твоя учётная запись или приглашение.

1. Открой выданную организацию SignPath. Включи MFA. Запиши **Organization ID**
   из её настроек; это настоящий UUID, который будет нужен GitHub.
2. В **Projects** создай проект с **Name** `BlockHarbor`, **Slug** `blockharbor`,
   **Repository URL** `https://github.com/dedt1mon/BlockHarbor`. Если проект уже
   создал фонд, используй его значения и не создавай дубликат.
3. В **Trusted Build Systems** добавь предопределённый **GitHub.com**, затем
   свяжи его с проектом через **Trusted build systems → Link**. Установи
   [SignPath GitHub App](https://github.com/apps/signpath) только для нужного
   репозитория, если это требует предложенная настройка/аудит.
4. В **Artifact configurations** создай конфигурации со slug
   `blockharbor-portable-v1` и `blockharbor-installer-v1`. Вставь XML из файлов
   выше. Они принимают GitHub ZIP с одним точным EXE, требуют ProductName
   `BlockHarbor` и ProductVersion, равный параметру `version`.
5. В **Signing policies** используй production-политику фонда, обычно с
   предложенным slug `release-signing`. Выбери выданный production-сертификат,
   включи trusted build / origin verification, ограничь источник этим
   репозиторием и веткой `main`. Добавь себя как **Approver**. Ручное одобрение
   обязательно; тестовый сертификат не подходит для публичного релиза.
6. Создай отдельного **CI user**, выдай ему право Submitter только в этой
   политике и создай API token. Интерактивный пользователь не подменяет CI
   submitter для OSS trusted builds. Токен добавляется в GitHub Secret, а не
   в файлы проекта, чаты или screenshots.

Структура и названия разделов подтверждены официальными руководствами
[Projects](https://docs.signpath.io/projects),
[Users](https://docs.signpath.io/users/) и
[Trusted Build Systems](https://docs.signpath.io/trusted-build-systems/).
Если фонд выдал уже настроенную политику, сохраняй её обязательные ограничения.

## GitHub: точные имена параметров

Открой репозиторий → **Settings → Secrets and variables → Actions**.
Сначала заполни конфигурацию, режим подписи переключай последним.

| Раздел | Имя | Значение |
| --- | --- | --- |
| Secrets | `SIGNPATH_API_TOKEN` | Токен отдельного CI user |
| Variables | `SIGNPATH_ORGANIZATION_ID` | UUID выданной организации |
| Variables | `SIGNPATH_PROJECT_SLUG` | Фактический slug проекта, обычно `blockharbor` |
| Variables | `SIGNPATH_SIGNING_POLICY_SLUG` | Фактический slug production-политики, например `release-signing` |
| Variables | `BLOCKHARBOR_SIGN_SUBJECT` | Точный Subject выданного сертификата, включая порядок полей; не угадывать по названию Foundation |
| Variables | `BLOCKHARBOR_SIGN_MODE` | `signpath`, только после завершения предыдущих пунктов |

Оставь `BLOCKHARBOR_SIGN_MODE=none`, пока нет одобренной организации и действующего
сертификата. В режиме `signpath` отсутствие настроек, токена, лицензии или
разрешённого происхождения останавливает CI; неподписанная замена не публикуется.

## Первый подписанный выпуск

Создай новую версию обычным процессом проекта. Workflow запускается от изменения
версии в `main`; он публикует релиз после всех проверок. Не создавай пустой релиз
вручную поверх того же тега и не изменяй уже выпущенные файлы.

Сначала появится запрос для portable EXE. Проверь его ревизию, workflow и артефакт
в SignPath и одобри. После проверки и упаковки появится отдельный запрос для
установщика — его тоже нужно одобрить. На каждый запрос CI ожидает до 20 минут;
тайм-аут или отказ прерывает выпуск. Автоматизация компилирует и проверяет файлы,
а решение о подписи принимает человек.

Проверка принятого файла сверяет исходные исполняемые байты и встроенный payload:
допустимы только поля Authenticode, выравнивание и добавленная подпись. Затем
Windows проверяет цепочку, Subject и доверенную временную метку. Контрольные
суммы, отчёт и манифест обновления создаются по окончательным подписанным файлам.

В релизе открой `BlockHarbor-signatures.json`: ожидаются `mode: signpath`,
`status: Valid` и `timestamp: true` у обоих EXE. На чистой Windows проверь
установку, запуск, обновление и сохранность сборок. Подпись двух EXE не означает
подпись каждого вложенного DLL, `BlockHarborWindow.exe` или `Uninstall.exe`;
этот начальный набор намеренно указан в заявке и политике. Расширение охвата
потребует отдельных artifact configurations и проверки процесса упаковки.

После первого успешного production-выпуска обнови статус и благодарность в
[Code signing policy](../CODE_SIGNING.md), README и описании релиза. Не показывай
благодарность как уже действующую услугу до одобрения.

Authenticode подтверждает издателя EXE. Она не исправляет ошибки TLS-сертификатов
серверов GitHub/e4steam и не гарантирует репутацию SmartScreen — эти проверки
относятся к разным механизмам.

## Официальные источники

- [Условия Foundation](https://signpath.org/terms).
- [Заявка](https://signpath.org/apply),
  [исходник страницы с встроенной формой](https://github.com/SignPath/fdn-website/blob/main/docs/apply.md).
- [GitHub trusted build integration](https://docs.signpath.io/trusted-build-systems/github).
- [Action, закреплённый в CI](https://github.com/SignPath/github-action-submit-signing-request/tree/a2c5b60d9c75f073142b653c354b632eedce097b).
- [Metadata restrictions](https://docs.signpath.io/artifact-configuration/reference#file-metadata-restrictions),
  [параметризованные конфигурации](https://docs.signpath.io/artifact-configuration/examples#metadata-restrictions).
