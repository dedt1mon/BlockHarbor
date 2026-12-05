# macOS: Apple Silicon, затем публичный DMG

**Направление приостановлено по решению владельца от 5 декабря 2026 года.**
Автоматический packaging workflow отключён; инструменты и ручной запуск сохранены
для будущего возвращения. Новые Windows-релизы не ожидают macOS и не публикуют DMG.
Далее описана сохранённая техническая подготовка.

Первая рецептура предназначена для **Apple Silicon ARM64 и macOS 15+**. ID приложения —
`io.github.dedt1mon.BlockHarbor`, тот же постоянный ID, что у Flatpak. Данные сборок,
настроек и миров находятся вне `.app`, в пользовательской папке Application Support;
перенос новой версии в Applications не должен заменять эти данные.

Нативное окно использует Cocoa/WKWebView с прежним интерфейсом лаунчера. Системный
`NSOpenPanel` выбирает архив; `NSSavePanel` сохраняет скачиваемые файлы. Навигация окна
ограничена собственным loopback origin. Внешняя HTTPS-ссылка открывает системный браузер.
Авторизованный URL передаётся дочернему окну по stdin, не через список аргументов.
Окно имеет обычную системную рамку; главная, навигация и действие «Играть» не перестраиваются.

## Что именно готовит сборка

`tools/build_macos.py` собирает встроенный CPython и зависимости через PyInstaller,
проверяет архитектуру **каждого** Mach-O в `.app`, создаёт `.dmg` с приложением и ссылкой
на `/Applications`. Чужие Java, игровые библиотеки и моды в ARM64 автоматически не
превращаются. BTA и Cleanroom из текущей фиксированной x64-рецептуры для macOS не
заявлены; Intel Mac также не заявлен.

Режимы различаются явно:

| Режим | Результат | Можно публиковать как готовый установщик |
| --- | --- | --- |
| `internal` | `BlockHarbor-<version>-macOS-arm64-INTERNAL.dmg`, внутри `BlockHarbor-Internal.app`; только ad-hoc подпись | Нет |
| `notarized-candidate` | Developer ID Application, Hardened Runtime, timestamp; нотарификация и прикреплённые билеты для `.app` и `.dmg` | Только после отдельной приёмки точного DMG на чистом физическом Mac |
| `promote` | Побайтово тот же проверенный подписанный DMG с публичным именем и отчётом приёмки | Да, в пределах проверенного профиля и платформы |

Скрипт не выдаёт сертификат, не заменяет нотарификацию ad-hoc подписью и не предлагает
отключать Gatekeeper. Успешная сборка на GitHub runner сама по себе не подтверждает
Microsoft-вход, графику Minecraft или открытие скачанного приложения на чистом Mac.

## Воспроизводимые входные данные

- CPython **3.13.17 ARM64**.
- PyInstaller **6.22.3** и hooks **2026.10**.
- PyObjC Core, Cocoa и WebKit **13.1**.
- Общие зависимости из `requirements.txt`, включая Minecraft Launcher Lib и Pillow.
- Все 16 Python-пакетов фиксированы по версиям и SHA-256; исходные PyPI URL и размеры
  сохранены в `packaging/macos/dependencies.json`. Для CPython 3.13 выбраны только
  совместимые ARM64/universal2 или универсальные Python wheels.
- NeoForge recovery bundle проходит существующую проверку размеров и хешей, одинаковую
  с Windows. Копирование неподтверждённого пользовательского игрового кеша не используется.

В GitHub Actions выбран `macos-15`; перед сборкой отдельная проверка требует
`uname -m = arm64`. Метка runner не заменяет фактическую проверку архитектуры.
Публичный кандидат собирается только из чистого зафиксированного коммита.

## Внутренняя сборка на Mac

```bash
python3.13 -m venv ../blockharbor-macos-env
source ../blockharbor-macos-env/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r packaging/macos/requirements.lock.txt
python tools/build_macos.py build --mode internal \
  --output ../BlockHarbor-macOS-internal --cache ../BlockHarbor-build-cache
python tools/smoke_macos_bundle.py \
  --app ../BlockHarbor-macOS-internal/BlockHarbor-Internal.app \
  --output ../BlockHarbor-macOS-internal/cocoa-smoke.json
```

Выходная папка должна быть новой или пустой и находиться вне исходного репозитория.
Нативный smoke запускает **собранный** executable с `--desktop-host`, проверяет
готовность Cocoa-окна, исполнение JavaScript из loopback-страницы, команды управления
и штатный выход. Он не выбирает файл за игрока и не обозначает игровую приёмку как PASS.

## Developer ID и нотарификация

Для локальной подписанной сборки владелец добавляет Developer ID Application в свою
связку ключей и самостоятельно создаёт профиль `notarytool` с учётными данными Apple.
Секреты не передают в чат или исходный код. Затем:

```bash
python tools/build_macos.py build --mode notarized-candidate \
  --identity 'Developer ID Application: Publisher Name (TEAMID1234)' \
  --notary-profile BlockHarbor \
  --output ../BlockHarbor-macOS-notarized --cache ../BlockHarbor-build-cache
```

`TEAMID1234` здесь только пример 10-символьного Team ID. Сертификат типа Developer ID
Installer или Apple Distribution не подходит для этого пути. При необходимости
`--notary-keychain /absolute/path/to/publisher.keychain-db` выбирает конкретную связку.

Сборщик выполняет следующие обязательные действия: подписывает вложенные компоненты и
приложение; проверяет ARM64, Developer ID, Team ID, Hardened Runtime и timestamp;
отправляет архив приложения через `notarytool`; требует `Accepted`; прикрепляет и
проверяет билет `.app`; проверяет `spctl`; создаёт и подписывает DMG; отдельно
нотарифицирует DMG, прикрепляет билет и проверяет Gatekeeper-политику для образа.
Ошибка любого шага блокирует итоговый артефакт. `entitlements.plist` пуст: исключения,
ослабляющие проверку подписи или памяти, заранее не включены.

### GitHub Actions

`.github/workflows/macos.yml` создаёт внутренний артефакт при изменении кода
на `main`, `preview/**` и `feature/platform-installers-*`. Этот workflow
**никогда не публикует GitHub Release**. Сборщик релиза проверяет отчёты и хеш
DMG из этого же коммита, но не добавляет `INTERNAL.dmg` к публичным установщикам.

В 2.7.2 workflow входит в основную ветку. Для ручного запуска через
**Actions → Build internal Apple Silicon DMG → Run workflow** владелец выбирает
проверяемую ветку в **Branch** и режим `internal` либо `notarized-candidate`.
См. [условия ручного запуска GitHub](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).
Подписанный кандидат также можно собрать на своём Mac командой из предыдущего
раздела; публичное продвижение по-прежнему требует фактического отчёта приёмки.

Для режима `notarized-candidate` владелец задаёт переменную
`BLOCKHARBOR_MACOS_SIGN_IDENTITY` с полным именем Developer ID Application и секреты:

| Секрет | Содержимое |
| --- | --- |
| `BLOCKHARBOR_MACOS_CERTIFICATE_BASE64` | base64 экспортированного `.p12` с Developer ID Application |
| `BLOCKHARBOR_MACOS_CERTIFICATE_PASSWORD` | пароль этого `.p12` |
| `BLOCKHARBOR_MACOS_NOTARY_KEY_BASE64` | base64 ключа Apple `.p8`, разрешённого для нотарификации |
| `BLOCKHARBOR_MACOS_NOTARY_KEY_ID` | Key ID |
| `BLOCKHARBOR_MACOS_NOTARY_ISSUER_ID` | Issuer ID |

`ci_signing.py` использует временную связку ключей runner, удаляет исходные `.p12/.p8`
после импорта и удаляет связку в шаге `always()`. Ключи и пароли не входят в артефакты.
Отсутствие любого секрета завершает подписанную сборку ошибкой; перехода к незаметной
ad-hoc подписи нет. Несекретные SHA-256, исходный коммит и идентификаторы принятых
нотарификаций записываются в `macos-build-report.json`.

## Проверка первого выпуска на чистом Mac

Использовать новый пользовательский профиль на физическом Apple Silicon Mac с обычной
политикой Gatekeeper. Скачать DMG через браузер; перенос готового каталога с runner
не проверяет карантин загруженного приложения.

1. Открыть скачанный образ, перенести приложение в Applications и запустить без
   отключения защит macOS. Проверить открытие и без сети с прикреплённым билетом.
2. Войти в Microsoft через системный браузер и вернуться в то же окно лаунчера.
3. Через системный диалог выбрать тестовый архив и импортировать отдельную сборку.
4. Скачать зависимости, проверить фактическую архитектуру Java и графические natives,
   создать мир, сохранить и штатно закрыть игру и лаунчер.
5. Установить более новую проверяемую версию поверх приложения в Applications.
   **Первая версия обновляется заменой `.app` из нового DMG; автоматический macOS updater
   не заявлен.** Папку Application Support не переносить и не удалять.
6. Снова запустить лаунчер, убедиться, что сборки и настройки сохранились, открыть тот
   же мир и проверить ранее сохранённое изменение. Проверить изображение, управление,
   выход и повторный вход в игру.
7. Заполнить копию `packaging/macos/acceptance.example.json`: точный SHA-256 образа,
   коммит, Mac, macOS, проверенный Minecraft/загрузчик/Java, предыдущую версию, дату,
   имя тестировщика и результаты всех шагов. Не ставить PASS за непроверенный этап.

После прохождения приёмки:

```bash
python tools/build_macos.py promote \
  --report ../BlockHarbor-macOS-notarized/macos-build-report.json \
  --acceptance ../macos-acceptance.json \
  --output ../BlockHarbor-macOS-public
```

`promote` проверяет точный хеш, оба результата нотарификации, физический Mac, чистый
профиль и прохождение каждого этапа, включая обновление с более ранней версии.
Это проверка полноты явно заполненной человеком приёмки, а не автоматическое
доказательство действий на его устройстве. Подписанные байты DMG при переименовании
не меняются. Отчёт не даёт обещаний о других старых модах, Intel, BTA или Cleanroom.

## Первичные источники

- [Apple: Developer ID](https://developer.apple.com/developer-id/)
- [Apple: нотарификация до распространения](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution/)
- [Apple: отдельный процесс нотарификации](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow/)
- [Apple: ошибки сертификата и Hardened Runtime](https://developer.apple.com/documentation/security/resolving-common-notarization-issues)
- [GitHub: актуальные архитектуры hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
- [PyInstaller: архитектура и подпись macOS](https://pyinstaller.org/en/stable/feature-notes.html)
- [PyObjC WebKit 13.1](https://pypi.org/project/pyobjc-framework-WebKit/13.1/)
