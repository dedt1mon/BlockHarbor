# Developer launcher: Vanilla 1.21.1 LAN через Steam

`tools/steam_game_dev.py` соединяет существующий developer-транспорт с игрой,
запущенной этим же экземпляром BlockHarbor. Первый игровой сценарий ограничен
**Vanilla 1.21.1 на Windows x64**. Сохраняются обычные запуск Minecraft,
аутентификация и настройки мира; новый инструмент управляет только комнатой
и принадлежащим ему helper.

Ручная проверка двух Steam-клиентов отложена владельцем. Разработка следующего
этапа продолжается с рабочим допущением о транспорте. Фактические Steam
initialization / two-client acceptance / Minecraft join остаются **NOT_RUN**,
пока не появится результат такого запуска. Автоматические проверки этой
ступени используют настоящие локальные сокеты и дочерние Python-процессы,
которые явно обозначены как stand-ins.

## Подготовка

Нужны исходники с этим инструментом, 64-разрядный Python 3.13, зависимости
проекта и уже подготовленная Windows dev-сборка SDK helper. Helper и
`steam_api64.dll` остаются в отдельном каталоге вне репозитория; повторная
сборка SDK для этой Python-ступени не требуется.

Из корня исходников в PowerShell:

```powershell
py -3.13 -m venv .steam-game-dev
.steam-game-dev\Scripts\python.exe -m pip install -r requirements.txt
```

Steam запускается владельцем под своим аккаунтом. Для будущего двухклиентного
сценария нужны два аккаунта-друга. Инструмент не отправляет приглашения
автоматически и не запрашивает пароль, Steam Guard или Steam Web API key.

Папка `--build` должна содержать `blockharbor-steam-dev.exe`,
`steam_api64.dll`, `steam_appid.txt` и `steam-bridge-build.json`.
Проверяются существующий receipt, размеры, SHA-256 и точные байты dev App ID.
Receipt подтверждает целостность выбранных файлов; статус подписи издателя
он не заменяет.

## Запуск хозяина

Родительская папка `C:\BlockHarborDev` должна существовать. Папка `--data`
обязана быть **новой**: инструмент отвергает существующий каталог, normal data
лаунчера и перенаправленные пути.

```powershell
.steam-game-dev\Scripts\python.exe tools\steam_game_dev.py `
  --development-480 `
  --build C:\BlockHarborDev\steam-bridge-165 `
  --data C:\BlockHarborDev\vanilla-host-01 `
  --nickname LanHost
```

Открывается source-окно BlockHarbor и остаётся интерактивная консоль. В новом
каталоге создаётся одна сборка **Vanilla 1.21.1**, локальный nickname из команды
и отключённые автоматические обновления/запуск Steam. Подготовка metadata
не скачивает игру: обычная установка начинается после «Играть».

1. В этом окне нажать «Играть» у Vanilla 1.21.1.
2. В Minecraft открыть одиночный мир и выбрать «Открыть для сети».
3. Взять LAN-порт, который показал Minecraft.
4. В консоли выполнить `games`; выбрать `runId` именно этого запуска.
5. Выполнить `host-game RUN_ID PORT`, подставив выбранный ID и LAN-порт.
6. Проверить `status`: создание комнаты должно завершиться состоянием `hosting`.
7. Выполнить `friends`, затем `status`/`events` и явный `invite STEAM_ID`
   для выбранного друга.

`games` показывает только живые Vanilla 1.21.1 этого source-окна. Две копии
одной сборки имеют разные `runId` и `slot`; выбирается конкретный запуск.
Игра из другого окна или старого завершённого dev-сеанса сюда не подключается.

## Подключение гостя

На втором компьютере команда аналогична, с новой папкой и **другим**
локальным nickname:

```powershell
.steam-game-dev\Scripts\python.exe tools\steam_game_dev.py `
  --development-480 `
  --build C:\BlockHarborDev\steam-bridge-165 `
  --data C:\BlockHarborDev\vanilla-guest-01 `
  --nickname LanGuest
```

Гость запускает Vanilla 1.21.1 в своём source-окне, принимает приглашение
в Steam, читает `events` и выполняет `join LOBBY_ID` для полученного
приглашения. После состояния `joined` поле `address` команды `status`
содержит `127.0.0.1:PORT`. Этот адрес вводится в Minecraft через
«Сетевая игра → Прямое подключение».

Вход в мир подтверждается внутри Minecraft. Статусы helper/комнаты отдельно
отражают готовность транспорта и не заменяют игровой результат. `probe`
из прежнего echo CLI предназначен для `host-test`; здесь он не используется.

## Закрытие и повторное подключение

- `revoke STEAM_ID` отзывает доступ выбранного участника.
- `close` закрывает комнату и её TCP-соединения, оставляя helper для следующей
  команды. Перед повторным hosting/join оба участника ждут `idle`.
- Закрытие выбранного LAN listener или завершение выбранной игры отзывает
  host-комнату. Новый запуск той же сборки автоматически не подхватывается.
- `quit`, EOF, Ctrl+C и X source-окна останавливают helper и консоль.
  Живой Minecraft сохраняет обычный lifecycle лаунчера и не завершается
  командами developer-транспорта.

Очередной сеанс инструмента создаётся с новой папкой `--data`. Предыдущая
тестовая папка и её миры сохраняются; автоматического удаления/переноса нет.
При публикации диагностического отчёта личные Steam ID и lobby ID удаляются.

## Владение и границы API

Единственная интеграция обычного launcher entry point —
`main.run(argv=None, *, service_factory=None)`. Это Python-hook для доверенного
вызывающего кода: factory получает настоящий `App` текущего окна, а возвращённый
service закрывается в `finally`. Обычный запуск использует `None`; новых
публичных HTTP routes, CLI service-флагов и разрешающих переменных окружения нет.

`host-game` принимает только `runId` и порт-кандидат. До создания комнаты
проверяются живой `Popen` из `App.games`, соответствующий `launch_runs`,
in-memory claim со стадией `game`, профиль/slot, известный PID birth и
OS-владелец listening socket. Используется настоящий
`GameEndpoint(app.coordinator, runId, port)`.

На всём lifetime комнаты validator повторно сверяет тот же объект `Popen`,
тот же coordinator/claim и `app.closing`, а также OS-проверку GameEndpoint.
`active_runs()` и JSON session records служат другим задачам лаунчера и
не используются как разрешение на публикацию. Произвольные PID, host, command,
callback или claim из консольного ввода не принимаются.

Потеря binding закрывает транспорт даже при ещё живом listener. Неблокирующий
callback cancellation scope сигнализирует отдельному cleanup worker;
он завершает helper. Консоль опрашивает Windows input с интервалом 50 ms,
поэтому ожидание Enter не задерживает X. Service close имеет deadline
10 секунд; превышение или ошибка cleanup сообщаются как ошибка.

Этот инструмент не меняет capability обычного выпуска: она остаётся
`available=false`, `productionReady=false`, App ID — только dev `480`.
Модовые сборки и другие версии Vanilla не публикуются этой ступенью, чтобы
не смешивать новый транспорт с подготовкой e4steam.

## Автоматическая проверка

```powershell
.steam-game-dev\Scripts\python.exe -m unittest `
  tests.test_developer_lifecycle tests.test_steam_game_dev -v
```

Проверки охватывают настоящий App launch path с процессом-stand-in, чужой
listener/другие окна, stale birth, точный run/slot/Popen, потерю listener,
неизменность живой игры при shutdown, зависший helper, частичную ошибку запуска
threads и KeyboardInterrupt в главном потоке. Они не запускают SDK, Minecraft
или сеть Valve.

Связанные документы:
[проверка SDK/echo транспорта](steam-windows-development-test.md),
[контракт общего bridge](steam-universal-bridge.md),
[активный Windows/Steam план](roadmap-windows-steam.md).
