# M1l — сохранённые ZIP в проверенном supplier Paxi

## Основание и результат

**11 декабря 2026 года, Москва — USER_REPORTED для M1k.** Владелец подтвердил общую работу предыдущего Development и поручил продолжить план. Принятый пакет: `2.7.14 · Development 8134ca4d74a6`, source `eb2b74e7791f4c5a7adba37feda56e4bf345f36b`, PR merge/build `8134ca4d74a68cde64d3249030172c4bcd47c82f`. Его [Validation #104](https://github.com/dedt1mon/BlockHarbor/actions/runs/48681998129), [Security #115](https://github.com/dedt1mon/BlockHarbor/actions/runs/48681998148) и [Focused #64](https://github.com/dedt1mon/BlockHarbor/actions/runs/48681998140) прошли. Общий отзыв не заменяет отдельные ручные проверки датапаков и мира.

M1k сохраняет явно выбранный ZIP в снимке и независимой копии. M1l добавляет следующий путь: **конкретный Paxi supplier получает независимый ZIP из ревизии запущенного процесса**. Изменение исходного файла после создания supplier не должно менять байты, которые этот supplier прочитает позже.

Это узкая политика `selected-paxi-zip-supplier-v1`. Она не фиксирует каталог обнаружения Paxi, список включённых пакетов, порядок наложения ресурсов или весь мир. Создание supplier, чтение его metadata, чтение member и применение пакета миром остаются разными событиями.

Ветка — `develop/3.0.0`, [PR #24](https://github.com/dedt1mon/BlockHarbor/pull/24) остаётся Draft. Новый пакет выпускается как Development artifact. Точные source/build IDs, завершённые gates и хэши выдаваемого установщика фиксируются в отчёте выдачи; они не выводятся из наличия тестового кода.

## Поддержанная конфигурация

Первый маршрут действует при существующей отдельной ревизии модов: **Windows x64, Minecraft 1.21.1, NeoForge 21.1.267, выбранная managed Java**. Авторитет выбора даёт успешный capture фактического run/slot. Старый снимок, случайная строка пути или переданный frontend snapshot ID не дают новых полномочий.

В сохранённом составе должны уже находиться единственные точные JAR:

| Компонент | Версия | SHA-256 |
| --- | --- | --- |
| Paxi | 1.21.1-NeoForge-5.1.3 | `4b60f8eb3b8b8880eff7c3ac825cde84394848eac3915ed61ade607cdd331ce7` |
| YUNG’s API | 1.21.1-NeoForge-5.1.9 | `375e0b2f988ab4f5bde182166c0f0b102377adc8f823660c24ade08b0b3cde56` |

Проверяются также размер и SHA-512 из существующего каталога. Имя JAR само по себе версию не подтверждает. Выбор ZIP не устанавливает эти моды, не обновляет их и не меняет настройки Paxi.

Первый adapter охватывает только непосредственные явно выбранные `config/paxi/datapacks/<имя>.zip` с новой M1k-политикой. Корневые `datapacks/*.zip` сохраняются прежним M1k-путём, но не получают этот supplier route: их обнаружение зависит от отдельной настройки Paxi. Неотмеченные соседние ZIP, loose directories, resource packs и пути из ordering JSON не добавляются к allowlist.

Старый выбор `/1`, где Paxi ZIP был raw config, автоматически не расширяется. Исторический `kind=config` для Paxi-пути сохраняется; выделение выбранных архивов выполняется через `manifest_datapack_paths()`, а не по одному полю kind.

## Подготовка ревизии и хранение байтов

`execution_datapack_route.plan()` получает настоящий `SelectedMods`. Эта существующая capability уже связывает run ID, профиль, слот, snapshot ID, runtime, instance identity и весь выбранный M1k-состав. Её полные и короткие проверки охватывают ZIP вместе с модами и другими выбранными файлами.

Для подходящего состава создаются:

- `inputs/p/0000.zip`, `0001.zip` и далее в сортировке исходных относительных путей;
- `inputs/a/datapack-route.jar` — собственный startup agent;
- `inputs/a/datapack-route.conf` — ограниченный ASCII descriptor, привязанный к этому run/profile/slot/snapshot;
- private `datapackInputs` в `revision.json`, со статусом `runtimeConsumption=unconfirmed`.

Копирование идёт из уже проверенного CAS в новый обычный файл через один проверяемый reader. Hardlinks и усыновление существующего destination отсутствуют. Все ZIP, agent и descriptor входят в общий file/byte/disk budget ревизии. Дополнительные начальные настройки NeoForge проверяют тот же суммарный бюджет после добавления ZIP.

Лимиты M1k сохраняются: до 32 выбранных архивов, 64 МиБ на ZIP, 256 МиБ суммарно. Descriptor ограничен 64 КиБ, чтобы сохранять допустимые Unicode-имена после base64. ZIP уже прошёл проверки M1k, в том числе bounded metadata/CRC/распаковку; этот adapter не извлекает его содержимое на диск.

Пути SecureJarHandler и ModLauncher берутся из **фактических retained rows**. Штатный NeoForge-рецепт размещает эти classpath/module JAR в `inputs/j/<индекс>/<basename>`, поэтому предположение о фиксированном Maven-пути здесь не используется. Их точные hashes и происхождение загрузчика проверяются отдельно.

`PreparedRevision.verify()` повторно проверяет inventory и все hashes. Повреждение выбранного CAS, agent или уже созданной ревизии — ошибка подготовки. До включения adapter неподдержанная версия/provider layout сохраняет прежний неподтверждённый маршрут; после включения нельзя молча вернуться к изменяемому исходнику.

## Где меняется путь чтения

Проверяется exact Paxi `PaxiRepositorySource.class` и его private instance factory:

```java
createPackResourcesSupplier(Path path) -> Pack.ResourcesSupplier
```

В genuine Paxi 5.1.3 метод создаёт `FilePackResources.FileResourcesSupplier(path)` для ZIP. Paxi вычисляет имя/ID пакета до вызова factory; подмена только supplier path сохраняет эту исходную идентичность. Первичный исходник: [закреплённый PaxiRepositorySource.java](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/Common/src/main/java/com/yungnickyoung/minecraft/paxi/PaxiRepositorySource.java). Бинарный gate проверяет выпущенный JAR, а не только соответствие читаемого исходника.

Java bridge принимает выбранный путь только из проверенного factory, фактического класса/модуля/загрузчика и retained Paxi origin. Прямой вызов собственного bridge, совпадающее имя чужого класса или тот же JAR по чужому пути не являются подтверждённым consumer. Повторная/поздняя активация не создаёт второй независимый authority.

Windows guard открывает private ZIP с запретом записи и удаления и удерживает handle до завершения JVM. Hash проверяется при уже открытом guard. Это необходимо для позднего чтения, повторного открытия и reload; проверка лишь перед constructor была бы недостаточна. Linux contract tests не объявляются проверкой Windows sharing semantics.

Исходник после старта используется как точный lexical ключ маршрута. Повторное `exists()`, `toRealPath()` или чтение исходного ZIP не требуется для уже созданного supplier. При удалении исходника **до обнаружения Paxi** factory может не вызываться вовсе. Это сохраняется как неподтверждённое обнаружение, а не успешное включение пакета.

Read-only payload использует прежнюю process lease с PID и birth identity. Закрытие лаунчера не удаляет файлы живой JVM; отдельный reconciliation/handoff tag не нужен. Защита scoped to launcher-owned lifecycle и проверенные file handles, без обещания sandbox от произвольного кода с правами текущего пользователя.

## Доказательства и пределы проверки

### Исправление происхождения библиотеки у наблюдателя мира

Во время интеграции выявлено расхождение в M1j: `OriginGuard.secure()` ожидал SecureJarHandler в Maven-пути `inputs/l/cpw/...`, тогда как настоящий `execution_neoforge.plan()` размещает его в `inputs/j/<индекс>/securejarhandler-3.0.8.jar`. Проверка происхождения могла отключать наблюдатель и оставлять состояние мира неподтверждённым. Старый origin fixture воспроизводил ошибочный путь, поэтому его положительный результат не обнаруживал это расхождение.

M1l исправляет только квалификацию этого расположения. Допускается обычный canonical файл внутри того же private inputs, с точной структурой `j/[0-9]{4}/securejarhandler-3.0.8.jar`; полный закреплённый SHA, named module, принятые классы и union-проверки сохраняются. Повторный origin должен совпадать с первым по пути и модулю. Старое расположение, посторонняя папка, другой basename/index и изменённые bytes не принимаются.

Owned harness и genuine SecureJarHandler fixture теперь проверяют фактический production layout и отрицательные случаи. Это исправляет обнаруженную причину отказа, но не заменяет живую приёмку мира и не объявляет прежние Minecraft fixtures настоящим запуском игры.

### Раздельные проверки agent, supplier и мира

Обязательные CI шаги на Linux и Windows собирают собственный JAR закреплённым JDK, сравнивают его побайтно с поставляемым artifact, проверяют metadata/source inventory и выполняют отдельный genuine consumer smoke.

Consumer smoke использует exact Paxi и настоящие ресурсные классы Minecraft из штатно обработанных закреплённых client inputs. Маркер читается через genuine factory → genuine `FileResourcesSupplier` → genuine `PackResources` IO. Пустые Minecraft definitions не заменяют эти классы. Штатные installer processors подготавливают classpath без старта игры и без нового принятия EULA.

Два JVM в этом smoke получают отдельные owned fixture descriptors. Дочерние helper-процессы действительно завершаются перед поздним чтением. Этот факт не объявляется полным запуском лаунчера или испытанием production lease: настоящий capture, sealed revision, общий бюджет и сохранение lease проверяются отдельными Python-интеграциями.

Owned fixtures отдельно проверяют protocol, classfile patcher, происхождение, отказ поддельных вызовов и платформенные handles. Их результаты не называются игровой приёмкой. Конкретный список завершённых consumer cases и число assertions берутся из CI report.

Runtime receipt о применении пакета миром не добавляется. Public execution scope остаётся прежним. `coverage.world=not-captured` в снимке, `world=outside-revision` в execution coverage, `complete=false`, `shareable=false`, `compatibility=unconfirmed` сохраняются. Содержимое `saves`, seed, NBT, имена миров, IP и аккаунты не читаются этим adapter.

## Пользовательская проверка и дальнейший план

Для отдельной игровой приёмки этого пакета остаются **NOT_RUN**, пока владелец не передаст конкретные результаты:

1. В существующей поддержанной тестовой сборке с указанными версиями Paxi/YUNG выбрать безопасный ZIP в `config/paxi/datapacks`, сохранить и запустить игру.
2. Открыть тестовый мир и проверить известный эффект этого датапака. Простого открытия лаунчера для такого результата недостаточно.
3. Проверить возврат в меню, повторное открытие и обычный выход. Сохранения пользователя не нужны автоматическим fixtures.

Изменение/удаление исходника и Windows guard проверяются на одноразовых owned fixtures. Для обычной пользовательской приёмки удалять файлы рабочей сборки не требуется.

Небольшое исправление UI: пустой выбор общих файлов показывает `0 КБ`; численные лимиты и остальной интерфейс сохраняются.

После M1l остаются **7 крупных этапов M1–M7**. M1/M2 частично готовы; узкий supplier route не закрывает все effective inputs конкретного мира. Следующие задачи — реальные discovery/order и оставшиеся consumer-входы, serverconfig/datapacks мира, затем обмен/подключение и остальные пункты [общего плана](3.0.0.md). Число внутренних инкрементов пока не фиксируется.
