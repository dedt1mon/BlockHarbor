# M1g — закреплённый штатный путь модов NeoForge

Этот этап связывает выбранные байты модов с путём, который фактически читает штатный FML. Он продолжает M1f в **Development Windows x64** для **Minecraft 1.21.1 / NeoForge 21.1.267 / FML 4.0.45** и отдельного managed Java **21.0.13.1-1**. Это часть незавершённого M1; комнаты друзей, передача сборки и полная совместимость мира ещё не готовы.

## Основание и состояние приёмки

**8 декабря 2026 года, Москва — USER_REPORTED для M1f.** После пакета `2.7.14 · Development d985efa6a994` владелец подтвердил, что всё работает, и поручил перейти к следующему пункту. Исходный commit M1f: `f541b1a53b0b72658bc35b4adb2d38fa33710948`; проверенный PR merge/build: `d985efa6a994b800e633b21702bce719863792dc`. Его [Validation #79](https://github.com/dedt1mon/BlockHarbor/actions/runs/48087072563), Security и Focused gates прошли. Отзыв не заменяет отдельный результат каждой ручной проверки и не является приёмкой нового M1g.

**9 декабря 2026 года — USER_REPORTED + SCREENSHOT_CONFIRMED для M1g.** Владелец сообщил: «В целом всё верно работает». Отзыв относится к выданному пакету **`2.7.14 · Development ef21ce94299c`**: исходный commit `1cd31cc79f6b95a2e3d912f9cebbd1bc3cadce71`, проверенный PR merge/build `ef21ce94299c72b2e9b9656d87c21ce545f4e1f0`. Его [Validation #84](https://github.com/dedt1mon/BlockHarbor/actions/runs/48184345261), Security и Focused gates прошли; контрольные суммы и проверка содержимого установщика зафиксированы в [Draft PR #24](https://github.com/dedt1mon/BlockHarbor/pull/24).

На присланном скриншоте видны этот build ID, **Minecraft 1.21.1 / NeoForge 21.1.267**, одна карточка «Окно 1», **«Зафиксировано перед запуском»**, **«Выбранных файлов: 5»** и **«Отдельные Java, библиотеки и моды»**. Кнопка сравнения двух запусков недоступна. Это подтверждает отображение режима M1g для одного запуска, а не независимую проверку байтов private files или содержимого мира. Число 5 относится к выбранным файлам снимка и не описывает весь Java/runtime состав. Скриншот: 1333 × 813, SHA-256 `fa89d233b8c223f91308b20b511d3e939cbac41a934bcba219dbd13a1b2314c7`.

Общая работоспособность пакета отмечена как **USER_REPORTED**, видимые сведения карточки — как **SCREENSHOT_CONFIRMED**. Отдельных результатов открытия и сохранения конкретного мира, закрытия и повторного открытия лаунчера, двух одновременных окон, последовательного завершения процессов и подключения друга через Steam не получено. Эти ручные сценарии остаются **NOT_RUN** в журнале приёмки до отдельного результата и не получают PASS из общего отзыва или CI. Оставшиеся configs/scripts этим сообщением ещё не проверены. Ветка остаётся `develop/3.0.0`; main, стабильное обновление и опубликованная 2.7.14 этим этапом не меняются.

## Граница включения

| Условие | Поведение |
| --- | --- |
| Точный рецепт и отдельный управляемый Java image M1f | Можно выбрать новый mod route |
| Только обычные top-level `.jar`, включая сохранение исходного регистра и имени | Независимые копии в `inputs/m` |
| Пустой набор, включая отсутствовавшую исходную папку mods | Собственная пустая `inputs/m`; поздние добавления в оригинал не попадают в этот путь |
| Обычные Jar-in-Jar ресурсы внутри JAR | Байты входят в хэши и копию родительского JAR |
| `.zip`, вложенные каталоги, неизвестные файлы или неполная capture policy | Прежняя ревизия Java/библиотек без утверждения о закреплении модов |
| Явный `module-info.class`, включая multi-release variant | Пока unsupported: named-module `provides` не подменяется проверкой текстового service descriptor |
| Собственные candidate locator, mod file reader, dependency locator или transformer discovery service | Пока unsupported |
| Обычный `ITransformationService` | Допустим как штатный ранний service input; его произвольный исполняемый код не становится sandboxed |
| Другая Java, версия игры/loader или неподдержанная команда | Сохраняется прежний поддержанный режим |
| Канонический физический путь отдельного Java image не представим в системной Windows ACP | До выбора образа сохраняются исходный Java executable и прежняя ревизия библиотек; M1g не выбирается |
| Не-ASCII корень private inputs на Windows без проверяемого ASCII short alias либо не-ASCII имя classpath JAR | M1g не выбирается до обязательного capture; сохраняется прежний режим Java/библиотек |
| Повреждение выбранных CAS/private bytes, адаптера или проверенного FML | Ошибка; скрытого запуска из original mods нет |

Запрещённые discovery service descriptors: `net.neoforged.neoforgespi.locating.IModFileCandidateLocator`, `IModFileReader`, `IDependencyLocator` и `cpw.mods.modlauncher.serviceapi.ITransformerDiscoveryService`. Проверяются ограниченная структура ZIP и целостность того же открытого файла. Именованные Java-модули исключены, потому что тот же provider может быть объявлен через `module-info`, без service-файла.

Сохраняются проверки исходной NeoForge-команды: сторонние Java agents, модульные обходы, MOD_CLASSES, JVM injection environment и неизвестные `--fml.*` не добавляются в разрешённый рецепт. M1g дополнительно требует ровно один `--gameDir`, совпадающий с фактическим instance текущего capture, и исключает SecurityManager. Символ `=` в абсолютном пути собственного agent JAR пока исключает M1g: синтаксис JVM не предоставляет переносимого экранирования разделителя `-javaagent:path=options`.

Та же граница проверяется для всех выбранных classpath library JAR: Bootstrap помещает их в service-searchable layer. У дополнительных библиотек также исключены собственные bootstrap Consumer, launch handler и launch plugin. Штатные named modules/providers допускаются только по точному source path, размеру и SHA-256 из закреплённого NeoForge lock либо дополнительного `execution_mod_libraries.json`. Этот каталог содержит 41 проверенное исключение из опубликованных Minecraft/installer artifacts и связан с кодом собственным SHA-256. Одного обычного имени библиотеки недостаточно.

Дополнительно закрыт подтверждённый на pinned jopt-simple вариант с одним дефисом и сокращениями: `-fml.mavenRoots`, `-fml.ma`, `-fml.modL` и inline forms действительно могут задавать внешние roots/lists. Теперь разрешены только полные ожидаемые `--fml.*` flags; остальные формы `-fml`/`--fml` не получают ревизию закрытого NeoForge-рецепта.

## Выбор и копирование байтов

Ранее `RunSnapshots._Attempt.recheck` специально позволял потерять необязательный снимок и продолжить обычный запуск. Для выбранного mod route этого недостаточно. Новый `require_mod_inputs` выдаёт внутреннюю capability только после строгой проверки текущего снимка, фактического instance, runtime identity, run/profile/slot, корня данных и snapshot ID. Это не произвольный snapshot ID из интерфейса.

Порядок сохраняет уже проверенное поведение M1f:

1. Подготовить независимые библиотеки и полный выбранный Java image. Их прежняя граница фиксации предшествует capture.
2. Выполнить launcher-owned privacy hook и compatibility guard, захватить моды текущего slot, повторить privacy hook и строго проверить снимок.
3. Проверить допустимость архива и получить план копирования из CAS. До записи модов проверить суммарные лимиты всех входов: 4 096 файлов, 512 MiB на один мод, 8 GiB на ревизию, свободное место и Windows paths/command length.
4. Скопировать каждый объект через `copy_verified_object`: размер, SHA-256/SHA-512 и идентичность открытого файла проверяются вместе с копированием. Private files не являются hardlink на оригинал или CAS. Существующий source hardlink допустим, поскольку результат имеет независимые bytes/inode.
5. Добавить owned agent и descriptor. Один `revision.json` описывает все файлы; полная private inventory проверяется перед стартом. Пустая `m` — единственный дополнительно разрешённый пустой каталог.
6. Полностью перепроверить исходный выбранный набор вне короткого spawn guard. Внутри guard после последнего privacy hook проверить состав и сохранённые identities/stamps; на Windows доступный USN token проверяется без повторного хэширования гигабайтов.

Последняя проверка закрывает окна собственных mutations лаунчера, но не объявляется защитой от любого параллельного писателя с теми же правами. После старта изменения original/CAS не меняют отдельные private copies. Новый запуск захватывает новое поколение и получает другой lease. Исходные имена сохраняются, в том числе различие поведения раннего FML scan для `.jar` и `.JAR`.

CSL privacy config, миры, options и остальные файлы instance остаются на прежних путях. Последний privacy hook по-прежнему применяется перед spawn; старая копия этого config не подменяет актуальный выбор пользователя.

## Почему adapter охватывает две штатные фазы

Точный [FMLPaths](https://github.com/neoforged/FancyModLoader/blob/44982c69cddbb01b27318dfcac0b3c707b3e94a9/loader/src/main/java/net/neoforged/fml/loading/FMLPaths.java) создаёт `MODSDIR` из одной строки `mods`. Ранний [ModDirTransformerDiscoverer](https://github.com/neoforged/FancyModLoader/blob/44982c69cddbb01b27318dfcac0b3c707b3e94a9/loader/src/main/java/net/neoforged/fml/loading/ModDirTransformerDiscoverer.java) использует `gameDirectory.resolve(FMLPaths.MODSDIR.relative())`, обычный [ModsFolderLocator](https://github.com/neoforged/FancyModLoader/blob/44982c69cddbb01b27318dfcac0b3c707b3e94a9/loader/src/main/java/net/neoforged/fml/loading/moddiscovery/locators/ModsFolderLocator.java) — `FMLPaths.MODSDIR.get()`.

| Pin | SHA-256 |
| --- | --- |
| Официальный `loader-4.0.45.jar` | `8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4` |
| Исходный `FMLPaths.class` | `a1256c2f348cccb538eb340425edbfb4d1773019567186f3916d3d17f1f985b8` |

Собственный `premain` регистрирует `ClassFileTransformer` до application main. Перед заменой проверяется весь incoming class hash и источник класса. У точного класса Java 21 единственная UTF8-константа `mods`; она заменяется абсолютным `inputs/m` с корректным classfile modified UTF-8. Индексы constant pool и инструкции не перестраиваются; ASM или другие compile/runtime dependencies не добавляются. Абсолютный Path делает обе операции resolve направленными на private directory. GAMEDIR, CONFIGDIR, FMLCONFIG, аргументы игры и cwd не меняются.

Реальный [SecureJarHandler 3.0.8](https://github.com/McModLauncher/securejarhandler/tree/8382e570befdfae01d76548a16596b03b925a3f2) предоставляет `union:` CodeSource. Adapter проверяет конкретные module/provider/classes, вызывает public `UnionFileSystem.getPrimaryPath` и сравнивает фактический private loader path. URI не разбирается угадыванием имени файла. Полный loader JAR повторно проверяется внутри JVM.

[Исключение из transformer может быть проигнорировано JVM](https://docs.oracle.com/en/java/javase/21/docs/api/java.instrument/java/lang/instrument/ClassFileTransformer.html). Поэтому отказ target/class/source не возвращает исходный класс: adapter завершает процесс с кодом **86**, печатает короткий безопасный код причины; если halt неожиданно запрещён, возвращает заведомо недопустимые class bytes. Необработанное исключение не используется как единственное доказательство fail-closed.

## Подтверждение и lifetime

Adapter и descriptor находятся в `inputs/a`, моды — в `inputs/m`; loader остаётся в уже закреплённых библиотеках. Приватный descriptor содержит base64-encoded абсолютные локальные пути, но не credentials. Base64 не является шифрованием. Эти пути не выдаются в manifest/UI/logs. Собственный JAR и descriptor включены в общие file/byte counts и проверку SHA-256/SHA-512.

Параметр `premain` имеет точный ASCII-формат `config64/1:<canonical padded Base64 UTF-8 absolute route.conf>`. Перед чтением файла агент ограничивает длину, проверяет prefix, канонический Base64, корректный UTF-8 и прежний абсолютный путь. Raw path и неизвестные версии не принимаются. Это необходимо для Windows: [native Java launcher](https://github.com/openjdk/jdk21u/blob/master/src/java.base/share/native/launcher/main.c) использует системную кодировку командной строки, а [instrumentation](https://github.com/openjdk/jdk21u/blob/master/src/java.instrument/share/native/libinstrument/JPLISAgent.c) превращает options в Java string через `NewStringUTF`. Одного `-Dfile.encoding=UTF-8` недостаточно для восстановления уже искажённых параметров.

Для не-ASCII корня private inputs Windows использует только существующий ASCII short alias, полученный через [`GetShortPathNameW`](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getshortpathnamew) и проверенный на идентичность исходному обычному каталогу. Команда переосновывает известные private path slots: executable, classpath/module path, legacy classpath, library directory, logging и agent JAR. Сокращается корень; исходные относительные пути и имена JAR сохраняются, чтобы не менять Bootstrap ignoreList и module identity. Файлы, manifest, descriptor и receipt остаются по каноническим Unicode-путям. Дополнительные копии, junction и изменение системной кодировки для этого не создаются. Если подходящего alias нет или исходное имя classpath JAR оставляет не-ASCII символы в private native argv, M1g не выбирается до capture; JAR не переименовывается. Это ограничение не относится к именам модов, найденным FML внутри выбранной папки через Java Path API. Подмена alias чужим каталогом считается ошибкой.

Это транспорт private paths для данного adapter. Он не исправляет загрузку DLL из непредставимого физического пути Java: [`NativeLibraries`](https://github.com/openjdk/jdk21u/blob/master/src/java.base/share/classes/jdk/internal/loader/NativeLibraries.java) вызывает `getCanonicalPath`, [Windows canonicalizer](https://github.com/openjdk/jdk21u/blob/master/src/java.base/windows/native/libjava/canonicalize_md.c) раскрывает short name, а [native loader](https://github.com/openjdk/jdk21u/blob/master/src/java.base/share/native/libjava/NativeLibraries.c) передаёт результат в платформенной кодировке. Такой же предел действует до `premain`: [`AddToSystemClassLoaderSearch`](https://github.com/openjdk/jdk21u/blob/master/src/hotspot/share/prims/jvmtiEnv.cpp) повторно проверяет JAR через [native class loader](https://github.com/openjdk/jdk21u/blob/master/src/hotspot/share/classfile/classLoader.cpp), который раскрывает короткий путь и открывает ZIP по каноническому имени в ACP. Поэтому выбор полного private Java image дополнительно требует точного преобразования его канонического пути в фактическую Windows ACP и обратно. Эта проверка общего `inputs` охватывает и фиксированный путь agent JAR. Неподдержанный путь исключает private image до выбора pin, не перемещает пользовательские файлы и не добавляет подмену JVM properties. Повреждение уже выбранного образа по-прежнему является ошибкой.

Общая обработка внешних `gameDir`, assets и natives остаётся на границе M1f; этап не объявляет исправленной любую Unicode-команду Minecraft. В отдельном Windows JVM fixture все 402 проверенных файла runtime находятся в физическом ASCII-каталоге рядом с Unicode-корнем модов. Имя этого корня выбирается по фактической ACP: кириллица при совместимой кодировке либо латинская буква с диакритикой, например при ACP1252. Полный физический путь обязан точно проходить encode/decode; ASCII fallback и смена системной кодировки запрещены. Длинный ASCII-префикс имени позволяет получить ASCII short alias, который всё равно проверяется по фактическому каталогу. Linux сохраняет `Моды test`.

Моды, agent/descriptor, FML libraries, gameDir/config/world и cwd остаются под этим настоящим Unicode-корнем с прежним layout и проверками владения. Известные native argv slots используют проверенный alias. Java и отчёт подтверждают канонические пути этих входов, фактический executable и `java.home`. `nativeTransport` отдельно записывает Windows ACP и точное представление полного пути; `javaImage.placement` фиксирует физическое размещение runtime. Не представимые в ACP пути исключены отдельной проверкой production eligibility; поддержка таких private roots или Unicode runtime image этим fixture не заявляется.

После проверки и подготовки целевой трансформации JVM создаёт `mod-route.receipt` через CREATE_NEW. Receipt находится вне `inputs`, чтобы поздняя запись не меняла замкнутую inventory. Он связывает private mods и loader с конкретным lease. Receipt доказывает подготовку проверенной трансформации, а не загрузку Minecraft, мира или всех модов.

Новый точный handoff tag **`win32-suspended-runtime-mods/1`** сохраняет те же осторожные правила private executable, что M1f. Неизвестный pending сохраняется независимо от завершения spawner; bound/running требуют завершения точного child PID/birth. Receipt никогда не служит доказательством завершения и не разрешает cleanup. Старые readers отвергают неизвестный tag и удерживают данные. Общий Python/Go corpus содержит 156 сценариев, включая 46 новых вариантов этого tag.

Для живого подтверждённого процесса tag без receipt показывает `classpath-java`. Только корректный run-bound receipt позволяет `classpath-java-mods` и строку **«Отдельные Java, библиотеки и моды»**. Неподтверждённый process, чужой/повреждённый receipt и `/1` fallback не расширяют scope. Отмена до spawn чистит только собственную подготовку; неопределённое создание или живой процесс сохраняет все входы.

## Проверки и предел утверждения

`verify_execution_mod_agent_source.py` пересобирает собственный JAR на pinned JDK 21, сравнивает весь архив byte-for-byte, состав, class major, manifest и hashes исходников. ZIP timestamps/order/mode фиксированы; зависимости кроме JDK отсутствуют. Источники и build script включаются в development source archive.

Python-проверки покрывают привязку capture к run/slot/instance, изменения CAS и оригиналов, независимые копии, отмену/rollback, aggregate limits, пустую папку, layout/SPIs, точный gameDir, один manifest и receipt с process lifetime. UI проверяется с фактическими production scripts, переводами и screenshot evidence. Windows Go cleanup использует тот же corpus решений, что Python.

`verify_execution_mod_libraries.py` независимо восстанавливает фактически выбранные Windows x64 библиотеки по production inheritance/rules из закреплённых официальных base metadata и installer profile. Все 106 опубликованных JAR (74 079 759 байт) проверяются по provenance и проходят реальную library policy. Результаты генерации installer — client-srg/client-extra/neoforge-client — не скачиваются как готовые artifacts и не объявляются проверенными этим отчётом; обычные generated JAR покрыты отдельными unit fixtures. Этот gate не выдаётся за запуск полного Minecraft installer или игры.

Обязательный `smoke_execution_mods.py` использует настоящие закреплённые FML/SecureJarHandler, ранний discoverer, обычный locator/reader и JarJar с собственными управляемыми модами. Он должен доказывать оба private пути, позднее чтение после изменения оригинала, независимость двух JVM, пустой набор, сохранение config/world paths и отказы неправильного pin/source/config. На Windows compile JDK и выполняющий fixture managed runtime проверяются отдельно. Отчёт сохраняет точное происхождение upstream inputs и границы fixture. Ни fixture, ни зелёный CI не называются настоящим запуском Minecraft/Steam multiplayer.

Закрепляется **штатный loader-managed путь выбранных top-level JAR**. Код мода может самостоятельно читать `gameDir/mods`, создавать свой ClassLoader, скачивать файлы, загружать native code или возвращать внешние resources из transformation service. Этот этап не предотвращает такие действия. Configs/scripts, world, общие assets и прочие внешние входы не становятся полной ревизией. **shareable=false, compatibility=unconfirmed, complete=false** сохраняются.

## Сценарии ручной приёмки

После выдачи проверенного пакета достаточно обычной установки Development поверх Development. Не нужно вручную удалять моды, runtime или журналы.

Отзыв и скриншот от 9 декабря подтверждают сведения карточки из пунктов 1–2 в описанной выше границе. Открытие конкретного существующего мира, последовательность обновления карточки и пункты 3–4 отдельно не подтверждены.

1. Сверить новый build ID, запустить привычную 1.21.1 / NeoForge 21.1.267 и открыть существующий мир.
2. После загрузки обновить карточки состава и передать показанную строку. Прежняя строка Java/библиотек может означать неподдержанный набор, а не ошибку игры.
3. Закрыть только лаунчер, продолжить игру и повторно открыть Development; проверить сохранённую карточку.
4. Оставив первый мир работающим, открыть второе окно в главном меню. Завершить окна по очереди и проверить следующий обычный запуск.

После положительного отзыва M1g владелец разрешил следующий пункт: [M1h — начальные общие настройки одного точного NeoForge](m1-initial-configs.md). Он охватывает пять известных значений `neoforge-common.toml`, а не все configs/scripts. Остальная часть M1 требует отдельных правил приватности и доказанного чтения выбранных файлов фактическими consumers; затем идут M2 и следующие этапы [плана 3.0.0](3.0.0.md).
