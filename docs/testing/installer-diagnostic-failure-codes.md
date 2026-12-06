# Диагностические коды отказа Windows installer

Только audit-сборка включает режим явно:

```text
python tools/build_installer.py ... --diagnostic-failure-codes
```

Флаг передаёт NSIS define `BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES=1`.
Обычная сборка без флага сохраняет код `2` для всех прежних защитных отказов.
Переменная окружения с таким именем режим не включает. Код `0` означает успех,
`1` — отмену пользователем; их поведение не меняется. Условия, сообщения,
`Abort`, закрытие ресурсов и существующие Retry-ветки остаются прежними.

Единственный источник соответствия кодов и имён —
`tools/installer_diagnostics.py`. Builder передаёт производные константы
`BH_FAILURE_*` в NSIS; native smoke использует ту же карту для поля
`diagnosticGuard` рядом со `stage` и `setupExitCode`.

| Код audit-сборки | diagnosticGuard | Существующая причина отказа |
|---|---|---|
| 40 | `setup-lock` | Mutex установщика недоступен либо уже занят |
| 41 | `launcher-busy` | Нельзя получить/закрыть эксклюзивный handle приложения или обнаружен занятый owner.lock сессии |
| 42 | `invalid-language` | Явный `/LANG` не входит в поддерживаемый набор |
| 43 | `language-registry` | Не удалось записать `InstallerLanguage` в registry |
| 44 | `language-handoff` | Не удалось записать/атомарно заменить `installer-language.json` |
| 45 | `autoupdate-target-missing` | При `/AUTOUPDATE` в выбранном `$INSTDIR` нет `BlockHarbor.exe` |
| 46 | `privacy-handoff` | Не удалось записать/атомарно заменить privacy handoff |
| 47 | `application-copy` | Ошибка подготовки каталога/копирования нового `BlockHarbor.pending.exe` |
| 48 | `application-replace` | `MoveFileExW` не заменил установленный executable |
| 49 | `uninstaller-write` | Не удалось записать `Uninstall.exe` |
| 50 | `install-registration` | Ошибка блока ярлыков/регистрации установки |
| 51 | `uninstall-owner-wait` | Не удалось завершить ожидание переданных владельцев приложения |
| 52 | `unregistered-data-removal` | Полное удаление не подтвердило принадлежность зарегистрированной установке |
| 53 | `cleanup-temp` | Не подготовлен временный каталог cleanup helper |
| 54 | `cleanup-extract` | Не удалось извлечь cleanup helper |
| 55 | `cleanup-start` | Не удалось запустить cleanup helper |
| 56 | `cleanup-failed` | Helper вернул отказ: результат отличается от `0` и предусмотренного `3` |
| 57 | `application-remove` | Не удалось удалить executable приложения |

Это коды веток существующего NSIS-скрипта, не значения Win32 `GetLastError`.
Если **диагностическая** сборка вернёт прежний общий `2`, конкретная ветка
не установлена: возможен встроенный/неразмеченный отказ NSIS. Такой результат
должен остаться ошибкой с исходным кодом и stage; ему нельзя приписывать
произвольный `diagnosticGuard` или запускать повторную установку для получения PASS.

Uninstaller по-прежнему запускается с завершающим `_?=<owned install dir>`
там, где вызывающая сторона ожидает его настоящий exit code. Этот контракт
следует [описанию кодов NSIS](https://nsis.sourceforge.io/Docs/AppendixD.html#D.1).

Публичный `release.yml` использует обычный builder. Диагностический флаг
предназначен для audit workflow и не добавляет функцию в пользовательский UI.
