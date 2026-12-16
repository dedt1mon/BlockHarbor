# Компоненты BlockHarbor

## Лицензия собственного кода

Собственный исходный код BlockHarbor распространяется под [MIT License](LICENSE).
Эта лицензия не заменяет лицензии библиотек, модов, runtime, графических и других
сторонних материалов. Их исходные уведомления и условия сохраняются в составе
поставки и перечислены ниже. Minecraft и Steam устанавливаются отдельно;
лицензия BlockHarbor не предоставляет прав на эти продукты.

BlockHarbor 3.0.1 для Windows x64. Имена файлов, адреса загрузки и контрольные суммы SHA-256 зафиксированы в `tools/windows-lock.json`. Исходники оболочки `BlockHarbor.exe` находятся в `tools/bootstrap_windows.go` и `tools/bootstrap_payload.go`, компонента удаления данных — в `tools/data_cleanup`. В установленном приложении файлы разработки, тесты и документация собраны в `source/BlockHarbor-development.zip`; перед сборкой из этой копии распакуй архив в корень распакованной версии приложения с сохранением каталогов. Полное дерево исходников также доступно в [теге v3.0.1](https://github.com/dedt1mon/BlockHarbor/tree/v3.0.1). Сборка приложения и установщика из исходников выполняется командами ниже.

```powershell
python tools/build_windows.py --output ..\BlockHarbor-Windows-x64
python tools/build_installer.py --launcher ..\BlockHarbor-Windows-x64\BlockHarbor.exe --output ..\BlockHarbor-Setup-3.0.1.exe --version 3.0.1
```

Для сборки приложения и компонента удаления нужны Python 3.10 или новее, компилятор Go 1.25 или новее и интернет для первой загрузки. Для установщика нужен NSIS 3.13 или новее. В CI для поставляемой оболочки и компонента удаления закреплён Go 1.27.5. Каталог назначения должен быть новым или пустым. Команда сохраняет проверенные архивы во временном каталоге пользователя и использует их при повторной сборке. Результат сборки — один `BlockHarbor.exe` со встроенным ZIP, Python и приложением. При первом запуске пакет проверяется по SHA-256 и распаковывается в пользовательский каталог. Файлы лицензий, исходники Python/интерфейса и архив разработки доступны внутри распакованной версии в `%LOCALAPPDATA%\BlockHarbor\app`. Лицензии и исходные комплекты сторонних компонентов в `runtime` и `bundled` сохраняют прежние пути; они не перенесены в архив разработки.

| Компонент | Версия | Назначение и лицензия |
| --- | --- | --- |
| CPython x64 | 3.13.17 | Интерпретатор и стандартная библиотека. Условия Python Software Foundation и включённых компонентов в `runtime/LICENSE.txt`. |
| Go | 1.27.5 | Стандартная библиотека внутри оболочки и компонента удаления данных. BSD-3-Clause, файлы в `runtime/go-notices/`. |
| NSIS | 3.13 | Установщик и встроенные плагины. Оригинальные уведомления и тексты лицензий находятся в `bundled/installer/NSIS-LICENSE.txt`. |
| minecraft-launcher-lib | 8.0 | Подготовка Minecraft Java, BSD-2-Clause. |
| Pillow | 13.0.0 | Обработка изображений скинов. MIT-CMU и лицензии включённых библиотек. |
| Requests | 2.34.2 | HTTP-клиент, Apache-2.0. |
| urllib3 | 2.8.0 | HTTP-соединения, MIT. |
| charset-normalizer | 3.5.2 | Определение кодировок, MIT. |
| idna | 3.20 | Имена доменов, BSD-3-Clause. |
| certifi | 2026.10.23 | Сертификаты центров доверия, MPL-2.0. |

Лицензии Python-пакетов сохранены в каждом каталоге `runtime/Lib/site-packages/*.dist-info/licenses/`. Исходники CPython доступны на [python.org](https://www.python.org/downloads/release/python-31317/), Go на [go.dev](https://go.dev/dl/), пакетов в соответствующих релизах на [PyPI](https://pypi.org/). Minecraft и клиент Steam устанавливаются отдельно.

При выборе «Microsoft через Prism» BlockHarbor получает официальный переносимый Prism Launcher 11.1.1 для Windows x64 MinGW и проверяет его SHA-256. Архив загружается отдельно. Условия лицензии и исходный код опубликованы в [репозитории Prism Launcher](https://github.com/PrismLauncher/PrismLauncher/releases/tag/11.1.1). Microsoft-вход в этом режиме обслуживает Prism. Для локальной игры используется собственный запуск BlockHarbor.

## Компоненты Development R12–R14

Установщик с локальным кэшем хранит исходные выпуски e4steam, CustomSkinLoader и Architectury API
в файле `bundled/e4steam/builtins-v1.bin`. Повторяющиеся данные хранятся один раз.
Перед установкой лаунчер восстанавливает неизменённый JAR с уведомлениями
авторов и проверяет его по контрольной сумме из каталога. При отсутствии
кэша используются официальные источники, перечисленные ниже.
Для релизов без e4steam клиент Windows может использовать входящий в Development
компонент Steam для сетевого мира Minecraft. Он использует тестовый App ID 480.
Адаптеры оформления и приглашений Vanilla используют ASM. Условия лицензии
сохранены в `java/vanilla_skin/ASM-LICENSE.txt` и `java/vanilla_lan/ASM-LICENSE.txt`
в архиве исходников внутри установщика.

## Steam: авторский e4steam

В **2.7.13** по решению владельца восстановлена автоматическая подготовка
авторского e4steam с его App ID **480**. Политика 2.7.12 была заменена этим
решением. Собственный нативный прототип `tools/steam_bridge` не включён
в runtime публичного установщика.

14 декабря 2026 года владелец подтвердил авторское разрешение адаптировать
e4steam под необходимые версии и использовать его App ID. Отдельный компонент
M3 `tools/steam_room` входит только в Windows x64 Development и использует тот
же App ID 480 для обмена до запуска игры. Это не выделенный App ID BlockHarbor.
`steam_api64.dll` взята из предоставленного владельцем Steamworks SDK 1.65;
её исходные условия Valve сохраняются. Полный SDK и его заголовки не публикуются.
Контрольные суммы DLL, исходников компонента и входов сборки сохранены в
`steam-room-build.json`. Исходники собственного компонента доступны в проекте.
Уведомления используемого LLVM/MinGW runtime находятся в
[docs/licenses/steam-room-runtime.txt](docs/licenses/steam-room-runtime.txt)
и в архиве исходников, вложенном в установщик.

Каталог `launcher/e4steam_catalog.json` фиксирует оригинальные файлы,
размеры и SHA-256/SHA-512. JAR загружаются из официальных публикаций авторов.
Современные поддержанные сочетания используют e4steam 0.3.8, Retro — 0.3.2.
Public Servers 0.1.0 и собственный индикатор комнаты добавляются только там,
где проверен требуемый Addon API; в Retro они не устанавливаются.

- [e4steam 0.3.8](https://github.com/Kamilhik/e4steam/releases/tag/v0.3.8) и [Retro 0.3.2](https://github.com/Kamilhik/e4steam/releases/tag/v0.3.2): собственный код автора под [Apache-2.0](https://github.com/Kamilhik/e4steam/blob/v0.3.8/LICENSE).
- [Оригинальные условия включённых в e4steam компонентов](https://github.com/Kamilhik/e4steam/blob/v0.3.8/THIRD_PARTY_NOTICES.md) сохраняются внутри авторских JAR. Встроенные библиотеки Valve не становятся Apache-2.0 или MIT из-за лицензии окружающего кода.
- [e4steam Public Servers 0.1.0](https://github.com/K2-Studio-Development/e4steam-Public-Servers/releases/tag/v0.1.0): отдельные условия авторского проекта.
- [Fabric API](https://github.com/FabricMC/fabric): Apache-2.0; нужный совместимый выпуск загружается отдельно.
- [UniMixins aggregate 0.1.20](https://github.com/LegacyModdingMC/UniMixins/releases/tag/0.1.20) для Forge 1.7.10: основной проект под [Unlicense](https://github.com/LegacyModdingMC/UniMixins/blob/0.1.20/LICENSE), включённые модули сохраняют собственные лицензии и уведомления, в том числе LGPL.

Официальный Steamworks SDK не включён целиком в публичные исходники или
установщик. Его использование отдельным прототипом регулируется
[Steamworks SDK Access Agreement](https://partner.steamgames.com/documentation/sdk_access_agreement/).
Лицензия BlockHarbor не заменяет эти условия. Автоматические проверки
не подтверждают живое соединение двух игроков: статус **NOT_RUN** ведётся
в [плане проверки](docs/steam-player-release-readiness.md).

## Скины персонажа

Лаунчер получает CustomSkinLoader по HTTPS из публикации проекта на Modrinth при первой установке в сборку. Поддерживаемые сочетания версий Minecraft и загрузчиков, точные имена файлов и SHA-512 записаны в `launcher/skin_releases.json`. Для сборок Fabric и Forge 1.20.1 используется соответствующая версия CustomSkinLoader 14.27. [CustomSkinLoader](https://modrinth.com/mod/customskinloader)

Для обмена скинами в общем мире BlockHarbor включает оригинальные JAR мода **Skinss+** автора MineMark. Хозяин мира или выделенный сервер и клиенты участников используют совместимый выпуск. В комплекте есть отдельные JAR для Fabric и Forge на Minecraft 1.18.2, 1.19.2, 1.19.4, 1.20.1, 1.20.2 и 1.21.8. Имена файлов, размер, ссылки на релизы и SHA-512 записаны в `launcher/skin_sync_catalog.json`. Уведомление об авторских правах и текст лицензии MIT находятся в `bundled/skin-sync/LICENSE.txt`. [Skinss+ на Modrinth](https://modrinth.com/mod/skinss-plus)

Quick Skin **5.0.2** подбирается для 39 сочетаний Minecraft/Fabric/Forge/NeoForge.
Оригинальные JAR Quick Skin скачиваются с официального CDN Modrinth.
Лаунчер проверяет размер и SHA-512. Каталог `launcher/skin_components_catalog.json`
содержит также SHA-256 и ограничения загрузчика. Файлы Quick Skin не включены
в установщик и не экспортируются в ZIP сборки. После импорта совместимый
компонент загружается заново. Это соответствует выбранному способу поставки
при [условиях автора](https://github.com/The-Plum-Team/Quick-Skin-Mod/blob/573e5f685a80099d48620b407d87ffe0d1c94d74/LICENSE).
[Quick Skin](https://modrinth.com/mod/quick-skin) использует
[Architectury API](https://github.com/architectury/architectury-api), LGPL-3.0,
и на Fabric — Fabric API. Оригинальные уведомления остаются в JAR.
В Development R12 для 39 сочетаний игры и загрузчика доступны 32 оригинальных
выпуска Architectury API. Совместимые пользовательские экземпляры сохраняются.
Исходники выпусков (`sources.tar.xz`), ссылки на архивы Maven, уведомления
и полные тексты лицензий включены в `bundled/e4steam/licenses/architectury/`.

Development M5 добавляет собственный адаптер внешности для точного оригинального
Quick Skin 5.0.2 NeoForge 1.21.1. Он подключается только к подготовленному окну
игры и меняет выбранные точки вызова в памяти процесса. Чужие исходники,
классы Quick Skin и изменённый JAR не включаются в собственный адаптер или
пакет установщика. Точные контрольные суммы, проверяемые точки вызова и границы
реальной игровой приёмки описаны в [договоре M5](docs/development/m5-room-appearance.md).

[Матрица игровых компонентов и ограничения](docs/testing/integrated-mods-2.7.13.md)
отдельно перечисляет настоящее меню и смену скина командами.

## Каталоги Minecraft и загрузчиков

`launcher/minecraft_versions.json` и `launcher/minecraft_releases.json` содержат снимок официального каталога версий Mojang. `launcher/loader_catalog.json` хранит сведения о поддерживаемых версиях и, для Forge и NeoForge, опубликованных выпусках загрузчика. Это метаданные для выбора компонентов; исполняемые файлы игры и загрузчиков скачиваются отдельно при подготовке сборки. Лаунчер обновляет каталоги по запросу формы создания сборки с учётом локального кэша.

| Каталог | Источник |
| --- | --- |
| Minecraft Java Edition | [Mojang version manifest v2](https://piston-meta.mojang.com/mc/game/version_manifest_v2.json) |
| Fabric | [Fabric Meta: версии игры](https://meta.fabricmc.net/v2/versions/game) |
| Quilt | [Quilt Meta: версии игры](https://meta.quiltmc.org/v3/versions/game) |
| Forge | [Официальные Maven metadata](https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml) |
| Исторические выпуски Forge | [Индекс версий Prism Launcher](https://meta.prismlauncher.org/v1/net.minecraftforge/index.json) |
| NeoForge | [Официальные Maven metadata](https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml) |

## Каталог дополнений

Основной поиск использует публичный API v2 и CDN сообщества. Лаунчер сверяет размер и SHA-512 каждого файла с метаданными выпуска. Условия распространения задаёт автор проекта. [Документация API](https://docs.modrinth.com/api/)

Дополнительный источник использует выпуски в официальных репозиториях авторов на GitHub. В `launcher/author_releases.json` перечислены репозитории, совместимые версии, прямые ссылки на опубликованные файлы, их размеры и SHA-512. Сами дополнения загружаются при установке. При обновлении списка сохраняются сведения о том, к какому проекту относится файл, включая проекты, опубликованные на обеих площадках.

Среди авторских проектов есть мод Lithium, шейдер Bliss и ресурс-пак Faithful 32x. [Lithium](https://github.com/CaffeineMC/lithium/releases) · [Bliss](https://github.com/X0nk/Bliss-Shader/releases) · [Faithful 32x](https://github.com/Faithful-Resource-Pack/Faithful-32x-Java/releases)

## Сборки с GitHub

В `launcher/author_packs.json` перечислены выбранные выпуски [Adrenaline](https://github.com/skywardmc/adrenaline/releases) и [Additive](https://github.com/skywardmc/additive/releases) от SkywardMC. Установщик содержит только сведения о выпусках. При установке лаунчер скачивает архив автора, проверяет размер и SHA-512 и обрабатывает его как Modrinth-сборку. У каждого входящего в сборку проекта свои условия использования. Проверка контрольной суммы подтверждает совпадение файла с выбранным выпуском и не гарантирует отсутствие вредоносного кода.
