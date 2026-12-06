"""Translate a bounded catalog of launcher-owned system messages.

Call only at explicit presentation boundaries (errors, status and advice).
Exact lookup deliberately leaves filenames, third-party diagnostics, user text
and unknown strings untouched. Structured mod advice has a separate bounded
template path with explicit source keys and opaque parameters.
Internal histories and job state retain their original source messages;
changing the preference affects the next response.
"""

from __future__ import annotations

from .presentation_messages import FIXED, reason_text

_CATALOG = {
    "Выбери язык из списка.": {
        "en": "Choose a language from the list.",
        "de": "Wähle eine Sprache aus der Liste.",
        "es": "Elige un idioma de la lista.",
        "fr": "Choisis une langue dans la liste.",
        "pt-BR": "Escolha um idioma da lista.",
        "pl": "Wybierz język z listy.",
        "zh-CN": "请从列表中选择语言。"
    },
    "Дождись завершения текущей операции.": {
        "en": "Wait for the current operation to finish.",
        "de": "Warte, bis der aktuelle Vorgang abgeschlossen ist.",
        "es": "Espera a que termine la operación actual.",
        "fr": "Attends la fin de l’opération en cours.",
        "pt-BR": "Aguarde a operação atual terminar.",
        "pl": "Poczekaj na zakończenie bieżącej operacji.",
        "zh-CN": "请等待当前操作完成。"
    },
    "Действие не найдено.": {
        "en": "Action not found.",
        "de": "Aktion nicht gefunden.",
        "es": "Acción no encontrada.",
        "fr": "Action introuvable.",
        "pt-BR": "Ação não encontrada.",
        "pl": "Nie znaleziono działania.",
        "zh-CN": "未找到此操作。"
    },
    "Некорректный запрос.": {
        "en": "Invalid request.",
        "de": "Ungültige Anfrage.",
        "es": "Solicitud no válida.",
        "fr": "Requête invalide.",
        "pt-BR": "Solicitação inválida.",
        "pl": "Nieprawidłowe żądanie.",
        "zh-CN": "请求无效。"
    },
    "Неизвестная операция.": {
        "en": "Unknown operation.",
        "de": "Unbekannter Vorgang.",
        "es": "Operación desconocida.",
        "fr": "Opération inconnue.",
        "pt-BR": "Operação desconhecida.",
        "pl": "Nieznana operacja.",
        "zh-CN": "未知操作。"
    },
    "Доступ только из локального окна.": {
        "en": "Access is allowed only from the local window.",
        "de": "Zugriff nur über das lokale Fenster.",
        "es": "Solo se permite acceso desde la ventana local.",
        "fr": "Accès autorisé uniquement depuis la fenêtre locale.",
        "pt-BR": "Acesso permitido apenas pela janela local.",
        "pl": "Dostęp jest dozwolony tylko z lokalnego okna.",
        "zh-CN": "仅允许从本地窗口访问。"
    },
    "Открой BlockHarbor.exe, чтобы восстановить сессию.": {
        "en": "Open BlockHarbor.exe to restore the session.",
        "de": "Öffne BlockHarbor.exe, um die Sitzung wiederherzustellen.",
        "es": "Abre BlockHarbor.exe para restaurar la sesión.",
        "fr": "Ouvre BlockHarbor.exe pour rétablir la session.",
        "pt-BR": "Abra BlockHarbor.exe para restaurar a sessão.",
        "pl": "Otwórz BlockHarbor.exe, aby przywrócić sesję.",
        "zh-CN": "请打开 BlockHarbor.exe 以恢复会话。"
    },
    "Страница не найдена.": {
        "en": "Page not found.",
        "de": "Seite nicht gefunden.",
        "es": "Página no encontrada.",
        "fr": "Page introuvable.",
        "pt-BR": "Página não encontrada.",
        "pl": "Nie znaleziono strony.",
        "zh-CN": "未找到页面。"
    },
    "Некорректная длина запроса.": {
        "en": "Invalid request length.",
        "de": "Ungültige Anfragelänge.",
        "es": "Longitud de solicitud no válida.",
        "fr": "Longueur de requête invalide.",
        "pt-BR": "Tamanho da solicitação inválido.",
        "pl": "Nieprawidłowa długość żądania.",
        "zh-CN": "请求长度无效。"
    },
    "Передача запроса прервана.": {
        "en": "Request transfer interrupted.",
        "de": "Übertragung der Anfrage unterbrochen.",
        "es": "Transmisión de la solicitud interrumpida.",
        "fr": "Transfert de la requête interrompu.",
        "pt-BR": "Transferência da solicitação interrompida.",
        "pl": "Przesyłanie żądania przerwane.",
        "zh-CN": "请求传输已中断。"
    },
    "В запросе повторяется имя поля.": {
        "en": "The request contains a duplicate field name.",
        "de": "Die Anfrage enthält einen doppelten Feldnamen.",
        "es": "La solicitud contiene un nombre de campo duplicado.",
        "fr": "La requête contient un nom de champ en double.",
        "pt-BR": "A solicitação contém um nome de campo duplicado.",
        "pl": "Żądanie zawiera zduplikowaną nazwę pola.",
        "zh-CN": "请求包含重复字段名。"
    },
    "Некорректное число в запросе.": {
        "en": "Invalid number in request.",
        "de": "Ungültige Zahl in der Anfrage.",
        "es": "Número no válido en la solicitud.",
        "fr": "Nombre invalide dans la requête.",
        "pt-BR": "Número inválido na solicitação.",
        "pl": "Nieprawidłowa liczba w żądaniu.",
        "zh-CN": "请求中的数字无效。"
    },
    "Ожидается объект запроса.": {
        "en": "A request object is required.",
        "de": "Ein Anfrageobjekt ist erforderlich.",
        "es": "Se requiere un objeto de solicitud.",
        "fr": "Un objet de requête est requis.",
        "pt-BR": "É necessário um objeto de solicitação.",
        "pl": "Wymagany jest obiekt żądania.",
        "zh-CN": "需要请求对象。"
    },
    "Некорректное событие окна.": {
        "en": "Invalid window event.",
        "de": "Ungültiges Fensterereignis.",
        "es": "Evento de ventana no válido.",
        "fr": "Événement de fenêtre invalide.",
        "pt-BR": "Evento de janela inválido.",
        "pl": "Nieprawidłowe zdarzenie okna.",
        "zh-CN": "窗口事件无效。"
    },
    "Недопустимый размер файла.": {
        "en": "Invalid file size.",
        "de": "Ungültige Dateigröße.",
        "es": "Tamaño de archivo no válido.",
        "fr": "Taille de fichier invalide.",
        "pt-BR": "Tamanho de arquivo inválido.",
        "pl": "Nieprawidłowy rozmiar pliku.",
        "zh-CN": "文件大小无效。"
    },
    "Передача файла прервана.": {
        "en": "File transfer interrupted.",
        "de": "Dateiübertragung unterbrochen.",
        "es": "Transferencia de archivo interrumpida.",
        "fr": "Transfert du fichier interrompu.",
        "pt-BR": "Transferência do arquivo interrompida.",
        "pl": "Przesyłanie pliku przerwane.",
        "zh-CN": "文件传输已中断。"
    },
    "Недостаточно места на диске для ZIP сборки.": {
        "en": "Not enough disk space for the instance ZIP.",
        "de": "Nicht genügend Speicherplatz für die Instanz-ZIP.",
        "es": "No hay suficiente espacio en disco para el ZIP de la instancia.",
        "fr": "Espace disque insuffisant pour le ZIP de l’instance.",
        "pt-BR": "Espaço em disco insuficiente para o ZIP da instância.",
        "pl": "Za mało miejsca na dysku na ZIP instancji.",
        "zh-CN": "磁盘空间不足，无法保存实例 ZIP。"
    },
    "Неизвестная модель.": {
        "en": "Unknown model.",
        "de": "Unbekanntes Modell.",
        "es": "Modelo desconocido.",
        "fr": "Modèle inconnu.",
        "pt-BR": "Modelo desconhecido.",
        "pl": "Nieznany model.",
        "zh-CN": "未知模型。"
    },
    "Client ID должен быть в формате UUID.": {
        "en": "Client ID must be a UUID.",
        "de": "Client ID muss im UUID-Format vorliegen.",
        "es": "Client ID debe tener formato UUID.",
        "fr": "Le Client ID doit être au format UUID.",
        "pt-BR": "O Client ID deve estar no formato UUID.",
        "pl": "Client ID musi mieć format UUID.",
        "zh-CN": "Client ID 必须采用 UUID 格式。"
    },
    "Неизвестный режим запуска.": {
        "en": "Unknown launch mode.",
        "de": "Unbekannter Startmodus.",
        "es": "Modo de inicio desconocido.",
        "fr": "Mode de lancement inconnu.",
        "pt-BR": "Modo de inicialização desconhecido.",
        "pl": "Nieznany tryb uruchamiania.",
        "zh-CN": "未知启动模式。"
    },
    "Можно выделить от 1024 до 32768 МБ памяти.": {
        "en": "You can allocate between 1024 and 32768 MB of memory.",
        "de": "Du kannst zwischen 1024 und 32768 MB Speicher zuweisen.",
        "es": "Puedes asignar entre 1024 y 32768 MB de memoria.",
        "fr": "Tu peux allouer entre 1024 et 32768 Mo de mémoire.",
        "pt-BR": "Você pode alocar entre 1024 e 32768 MB de memória.",
        "pl": "Możesz przydzielić od 1024 do 32768 MB pamięci.",
        "zh-CN": "可分配 1024 至 32768 MB 内存。"
    },
    "Подтверди выбор автоматического запуска Steam.": {
        "en": "Confirm your Steam auto-start preference.",
        "de": "Bestätige die Einstellung zum automatischen Steam-Start.",
        "es": "Confirma tu preferencia de inicio automático de Steam.",
        "fr": "Confirme ton choix de démarrage automatique de Steam.",
        "pt-BR": "Confirme sua preferência de inicialização automática do Steam.",
        "pl": "Potwierdź wybór automatycznego uruchamiania Steam.",
        "zh-CN": "请确认 Steam 自动启动选项。"
    },
    "Выбери, публиковать ли ник и скин для друзей.": {
        "en": "Choose whether to share your nickname and skin with friends.",
        "de": "Wähle, ob Spitzname und Skin für Freunde veröffentlicht werden sollen.",
        "es": "Elige si quieres compartir tu nombre y skin con amigos.",
        "fr": "Choisis de partager ou non ton pseudo et ton skin avec tes amis.",
        "pt-BR": "Escolha se deseja compartilhar seu apelido e skin com amigos.",
        "pl": "Wybierz, czy udostępniać znajomym nick i skórkę.",
        "zh-CN": "请选择是否向好友公开昵称和皮肤。"
    },
    "Сначала создай или выбери сборку.": {
        "en": "Create or select an instance first.",
        "de": "Erstelle oder wähle zuerst eine Instanz.",
        "es": "Primero crea o selecciona una instancia.",
        "fr": "Crée ou sélectionne d’abord une instance.",
        "pt-BR": "Crie ou selecione uma instância primeiro.",
        "pl": "Najpierw utwórz lub wybierz instancję.",
        "zh-CN": "请先创建或选择实例。"
    },
    "Для Steam нужен загрузчик модов.": {
        "en": "Steam support requires a mod loader.",
        "de": "Für Steam-Unterstützung ist ein Mod-Loader erforderlich.",
        "es": "La compatibilidad con Steam requiere un cargador de mods.",
        "fr": "La prise en charge Steam nécessite un chargeur de mods.",
        "pt-BR": "O suporte ao Steam requer um carregador de mods.",
        "pl": "Obsługa Steam wymaga programu ładującego mody.",
        "zh-CN": "Steam 支持需要模组加载器。"
    },
    "Для этой версии и загрузчика нет совместимого комплекта e4steam и Public Servers.": {
        "en": "No compatible e4steam and Public Servers bundle exists for this version and loader.",
        "de": "Für diese Version und diesen Loader gibt es kein kompatibles Paket aus e4steam und Public Servers.",
        "es": "No existe un conjunto compatible de e4steam y Public Servers para esta versión y cargador.",
        "fr": "Aucun ensemble e4steam et Public Servers compatible avec cette version et ce chargeur.",
        "pt-BR": "Não há um conjunto compatível de e4steam e Public Servers para esta versão e carregador.",
        "pl": "Dla tej wersji i programu ładującego nie ma zgodnego zestawu e4steam i Public Servers.",
        "zh-CN": "此版本和加载器没有兼容的 e4steam 与 Public Servers 组件组合。"
    },
    "Для этой версии доступна встроенная игра с друзьями через Steam.": {
        "en": "Built-in play with friends through Steam is available for this version.",
        "de": "Für diese Version ist integriertes Spielen mit Freunden über Steam verfügbar.",
        "es": "Esta versión permite jugar con amigos mediante la conexión integrada con Steam.",
        "fr": "Cette version permet de jouer avec des amis grâce à la connexion Steam intégrée.",
        "pt-BR": "Esta versão permite jogar com amigos pela conexão integrada com o Steam.",
        "pl": "Ta wersja obsługuje wbudowaną grę ze znajomymi przez Steam.",
        "zh-CN": "此版本支持通过内置 Steam 连接与好友游玩。"
    },
    "В Vanilla нет встроенной игры через Steam. Можно продолжить без Steam, сохранив выбранную версию и загрузчик.": {
        "en": "Vanilla has no built-in play through Steam. You can continue without Steam, keeping the selected version and loader.",
        "de": "Vanilla bietet kein integriertes Spielen über Steam. Du kannst ohne Steam fortfahren und die gewählte Version und den Loader beibehalten.",
        "es": "Vanilla no tiene juego integrado mediante Steam. Puedes continuar sin Steam manteniendo la versión y el cargador elegidos.",
        "fr": "Vanilla ne propose pas de jeu via Steam intégré. Tu peux continuer sans Steam en conservant la version et le chargeur choisis.",
        "pt-BR": "O Vanilla não tem jogo integrado pelo Steam. Você pode continuar sem Steam, mantendo a versão e o carregador escolhidos.",
        "pl": "Vanilla nie ma wbudowanej gry przez Steam. Możesz kontynuować bez Steam, zachowując wybraną wersję i program ładujący.",
        "zh-CN": "原版不支持内置 Steam 联机。你可以保留所选版本和加载器，不使用 Steam 并继续。"
    },
    "Для этой версии и загрузчика нет проверенного совместимого комплекта Steam/e4steam. Можно продолжить без Steam.": {
        "en": "No verified compatible Steam/e4steam bundle exists for this version and loader. You can continue without Steam.",
        "de": "Für diese Version und diesen Loader gibt es kein geprüftes kompatibles Steam/e4steam-Paket. Du kannst ohne Steam fortfahren.",
        "es": "No hay un conjunto Steam/e4steam compatible y verificado para esta versión y cargador. Puedes continuar sin Steam.",
        "fr": "Aucun ensemble Steam/e4steam compatible et vérifié pour cette version et ce chargeur. Tu peux continuer sans Steam.",
        "pt-BR": "Não há um conjunto Steam/e4steam compatível e verificado para esta versão e carregador. Você pode continuar sem Steam.",
        "pl": "Dla tej wersji i programu ładującego nie ma sprawdzonego zgodnego zestawu Steam/e4steam. Możesz kontynuować bez Steam.",
        "zh-CN": "此版本和加载器没有经过验证的兼容 Steam/e4steam 组件组合。可以不使用 Steam 并继续。"
    },
    "Выбери совместимую сетевую сборку.": {
        "en": "Choose a compatible multiplayer instance.",
        "de": "Wähle eine kompatible Mehrspieler-Instanz.",
        "es": "Elige una instancia multijugador compatible.",
        "fr": "Choisis une instance multijoueur compatible.",
        "pt-BR": "Escolha uma instância multijogador compatível.",
        "pl": "Wybierz zgodną instancję do gry sieciowej.",
        "zh-CN": "请选择兼容的联机实例。"
    },
    "Закрой игру и повтори подготовку Steam.": {
        "en": "Close the game and retry Steam preparation.",
        "de": "Beende das Spiel und wiederhole die Steam-Vorbereitung.",
        "es": "Cierra el juego y repite la preparación de Steam.",
        "fr": "Ferme le jeu et réessaie la préparation de Steam.",
        "pt-BR": "Feche o jogo e repita a preparação do Steam.",
        "pl": "Zamknij grę i ponów przygotowanie Steam.",
        "zh-CN": "请关闭游戏后重新准备 Steam。"
    },
    "Переход на Fabric для этой сборки недоступен.": {
        "en": "Switching this instance to Fabric is unavailable.",
        "de": "Diese Instanz kann nicht auf Fabric umgestellt werden.",
        "es": "No se puede cambiar esta instancia a Fabric.",
        "fr": "Le passage de cette instance à Fabric est indisponible.",
        "pt-BR": "Não é possível mudar esta instância para Fabric.",
        "pl": "Przełączenie tej instancji na Fabric jest niedostępne.",
        "zh-CN": "无法将此实例切换到 Fabric。"
    },
    "Закрой Minecraft перед изменением загрузчика.": {
        "en": "Close Minecraft before changing the loader.",
        "de": "Beende Minecraft vor dem Wechsel des Loaders.",
        "es": "Cierra Minecraft antes de cambiar el cargador.",
        "fr": "Ferme Minecraft avant de changer le chargeur.",
        "pt-BR": "Feche o Minecraft antes de alterar o carregador.",
        "pl": "Zamknij Minecraft przed zmianą programu ładującego.",
        "zh-CN": "更改加载器前请关闭 Minecraft。"
    },
    "Войди в Microsoft в настройках выбранного режима.": {
        "en": "Sign in to Microsoft in the selected mode’s settings.",
        "de": "Melde dich in den Einstellungen des gewählten Modus bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en los ajustes del modo elegido.",
        "fr": "Connecte-toi à Microsoft dans les paramètres du mode choisi.",
        "pt-BR": "Entre na Microsoft nas configurações do modo escolhido.",
        "pl": "Zaloguj się do Microsoft w ustawieniach wybranego trybu.",
        "zh-CN": "请在所选模式的设置中登录 Microsoft。"
    },
    "Укажи одобренный Client ID в настройках.": {
        "en": "Enter an approved Client ID in settings.",
        "de": "Trage eine genehmigte Client ID in den Einstellungen ein.",
        "es": "Introduce un Client ID aprobado en ajustes.",
        "fr": "Saisis un Client ID approuvé dans les paramètres.",
        "pt-BR": "Informe um Client ID aprovado nas configurações.",
        "pl": "Podaj zatwierdzony Client ID w ustawieniach.",
        "zh-CN": "请在设置中填写获批的 Client ID。"
    },
    "Нужен вход Microsoft во вкладке настроек.": {
        "en": "Sign in to Microsoft in the settings tab.",
        "de": "Melde dich im Einstellungen-Tab bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en la pestaña de ajustes.",
        "fr": "Connecte-toi à Microsoft dans l’onglet des paramètres.",
        "pt-BR": "Entre na Microsoft na aba de configurações.",
        "pl": "Zaloguj się do Microsoft na karcie ustawień.",
        "zh-CN": "请在设置选项卡中登录 Microsoft。"
    },
    "Подготовка…": {
        "en": "Preparing…",
        "de": "Vorbereitung…",
        "es": "Preparando…",
        "fr": "Préparation…",
        "pt-BR": "Preparando…",
        "pl": "Przygotowywanie…",
        "zh-CN": "正在准备…"
    },
    "Готово.": {
        "en": "Done.",
        "de": "Fertig.",
        "es": "Listo.",
        "fr": "Terminé.",
        "pt-BR": "Concluído.",
        "pl": "Gotowe.",
        "zh-CN": "完成。"
    },
    "Операция не удалась.": {
        "en": "Operation failed.",
        "de": "Vorgang fehlgeschlagen.",
        "es": "La operación falló.",
        "fr": "L’opération a échoué.",
        "pt-BR": "A operação falhou.",
        "pl": "Operacja nie powiodła się.",
        "zh-CN": "操作失败。"
    },
    "Лаунчер закрыт. Операция остановлена.": {
        "en": "Launcher closed. Operation stopped.",
        "de": "Launcher geschlossen. Vorgang gestoppt.",
        "es": "Lanzador cerrado. Operación detenida.",
        "fr": "Lanceur fermé. Opération arrêtée.",
        "pt-BR": "Launcher fechado. Operação interrompida.",
        "pl": "Launcher zamknięty. Operacja zatrzymana.",
        "zh-CN": "启动器已关闭。操作已停止。"
    },
    "Установка отменена. Уже установленные группы сохранены.": {
        "en": "Installation cancelled. Groups already installed are preserved.",
        "de": "Installation abgebrochen. Bereits installierte Gruppen bleiben erhalten.",
        "es": "Instalación cancelada. Se conservan los grupos ya instalados.",
        "fr": "Installation annulée. Les groupes déjà installés sont conservés.",
        "pt-BR": "Instalação cancelada. Os grupos já instalados são preservados.",
        "pl": "Instalacja anulowana. Już zainstalowane grupy zostały zachowane.",
        "zh-CN": "安装已取消。已安装的分组会保留。"
    },
    "Операция с датапаком отменена.": {
        "en": "Data pack operation cancelled.",
        "de": "Datenpaket-Vorgang abgebrochen.",
        "es": "Operación de paquete de datos cancelada.",
        "fr": "Opération sur le pack de données annulée.",
        "pt-BR": "Operação com pacote de dados cancelada.",
        "pl": "Anulowano operację na pakiecie danych.",
        "zh-CN": "数据包操作已取消。"
    },
    "Компоненты BlockHarbor подготовлены. Лаунчер готов к работе.": {
        "en": "BlockHarbor components are prepared. The launcher is ready.",
        "de": "BlockHarbor-Komponenten sind vorbereitet. Der Launcher ist bereit.",
        "es": "Los componentes de BlockHarbor están preparados. El lanzador está listo.",
        "fr": "Les composants de BlockHarbor sont prêts. Le lanceur est opérationnel.",
        "pt-BR": "Os componentes do BlockHarbor estão preparados. O launcher está pronto.",
        "pl": "Składniki BlockHarbor są przygotowane. Launcher jest gotowy.",
        "zh-CN": "BlockHarbor 组件已准备完成。启动器已就绪。"
    },
    "Ожидаем завершения другой операции в этом окне BlockHarbor…": {
        "en": "Waiting for another operation in this BlockHarbor window to finish…",
        "de": "Warten auf Abschluss eines anderen Vorgangs in diesem BlockHarbor-Fenster…",
        "es": "Esperando a que termine otra operación en esta ventana de BlockHarbor…",
        "fr": "Attente de la fin d’une autre opération dans cette fenêtre BlockHarbor…",
        "pt-BR": "Aguardando outra operação nesta janela do BlockHarbor terminar…",
        "pl": "Oczekiwanie na zakończenie innej operacji w tym oknie BlockHarbor…",
        "zh-CN": "正在等待此 BlockHarbor 窗口中的其他操作完成…"
    },
    "Ожидаем завершения подготовки в другом окне BlockHarbor…": {
        "en": "Waiting for preparation in another BlockHarbor window to finish…",
        "de": "Warten auf Abschluss der Vorbereitung in einem anderen BlockHarbor-Fenster…",
        "es": "Esperando a que termine la preparación en otra ventana de BlockHarbor…",
        "fr": "Attente de la fin de la préparation dans une autre fenêtre BlockHarbor…",
        "pt-BR": "Aguardando a preparação em outra janela do BlockHarbor terminar…",
        "pl": "Oczekiwanie na zakończenie przygotowania w innym oknie BlockHarbor…",
        "zh-CN": "正在等待另一个 BlockHarbor 窗口中的准备完成…"
    },
    "Проверяем локальные файлы игры…": {
        "en": "Checking local game files…",
        "de": "Lokale Spieldateien werden geprüft…",
        "es": "Comprobando archivos locales del juego…",
        "fr": "Vérification des fichiers locaux du jeu…",
        "pt-BR": "Verificando arquivos locais do jogo…",
        "pl": "Sprawdzanie lokalnych plików gry…",
        "zh-CN": "正在检查本地游戏文件…"
    },
    "Устанавливаем Java 8 для этой версии Minecraft…": {
        "en": "Installing Java 8 for this Minecraft version…",
        "de": "Java 8 wird für diese Minecraft-Version installiert…",
        "es": "Instalando Java 8 para esta versión de Minecraft…",
        "fr": "Installation de Java 8 pour cette version de Minecraft…",
        "pt-BR": "Instalando Java 8 para esta versão do Minecraft…",
        "pl": "Instalowanie Java 8 dla tej wersji Minecraft…",
        "zh-CN": "正在为此 Minecraft 版本安装 Java 8…"
    },
    "Проверка профиля Minecraft Java Edition…": {
        "en": "Checking Minecraft Java Edition profile…",
        "de": "Minecraft-Java-Edition-Profil wird geprüft…",
        "es": "Comprobando perfil de Minecraft Java Edition…",
        "fr": "Vérification du profil Minecraft Java Edition…",
        "pt-BR": "Verificando perfil do Minecraft Java Edition…",
        "pl": "Sprawdzanie profilu Minecraft Java Edition…",
        "zh-CN": "正在检查 Minecraft Java Edition 资料…"
    },
    "Запускается Minecraft…": {
        "en": "Starting Minecraft…",
        "de": "Minecraft wird gestartet…",
        "es": "Iniciando Minecraft…",
        "fr": "Démarrage de Minecraft…",
        "pt-BR": "Iniciando Minecraft…",
        "pl": "Uruchamianie Minecraft…",
        "zh-CN": "正在启动 Minecraft…"
    },
    "Войди в Microsoft в открывшемся браузере.": {
        "en": "Sign in to Microsoft in the browser that opened.",
        "de": "Melde dich im geöffneten Browser bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en el navegador que se abrió.",
        "fr": "Connecte-toi à Microsoft dans le navigateur qui s’est ouvert.",
        "pt-BR": "Entre na Microsoft no navegador que abriu.",
        "pl": "Zaloguj się do Microsoft w otwartej przeglądarce.",
        "zh-CN": "请在已打开的浏览器中登录 Microsoft。"
    },
    "Загружаем список релизов Minecraft…": {
        "en": "Loading Minecraft releases…",
        "de": "Minecraft-Veröffentlichungen werden geladen…",
        "es": "Cargando versiones de Minecraft…",
        "fr": "Chargement des versions de Minecraft…",
        "pt-BR": "Carregando versões do Minecraft…",
        "pl": "Wczytywanie wydań Minecraft…",
        "zh-CN": "正在加载 Minecraft 版本列表…"
    },
    "Готовим компоненты для игры с друзьями…": {
        "en": "Preparing components for playing with friends…",
        "de": "Komponenten für das Spielen mit Freunden werden vorbereitet…",
        "es": "Preparando componentes para jugar con amigos…",
        "fr": "Préparation des composants pour jouer entre amis…",
        "pt-BR": "Preparando componentes para jogar com amigos…",
        "pl": "Przygotowywanie składników do gry ze znajomymi…",
        "zh-CN": "正在准备与好友游玩所需的组件…"
    },
    "Проверяем настройки открытия мира…": {
        "en": "Checking world hosting settings…",
        "de": "Einstellungen zum Öffnen der Welt werden geprüft…",
        "es": "Comprobando ajustes para compartir el mundo…",
        "fr": "Vérification des paramètres de partage du monde…",
        "pt-BR": "Verificando configurações de compartilhamento do mundo…",
        "pl": "Sprawdzanie ustawień udostępniania świata…",
        "zh-CN": "正在检查开放世界设置…"
    },
    "Для выбранной версии встроенный Steam недоступен. Продолжаем без Steam.": {
        "en": "Built-in Steam is unavailable for this version. Continuing without Steam.",
        "de": "Integriertes Steam ist für diese Version nicht verfügbar. Fortfahren ohne Steam.",
        "es": "Steam integrado no está disponible para esta versión. Se continúa sin Steam.",
        "fr": "Steam intégré est indisponible pour cette version. Poursuite sans Steam.",
        "pt-BR": "O Steam integrado está indisponível para esta versão. Continuando sem Steam.",
        "pl": "Wbudowany Steam jest niedostępny dla tej wersji. Kontynuowanie bez Steam.",
        "zh-CN": "此版本不支持内置 Steam。正在不使用 Steam 的情况下继续。"
    },
    "Подготовка файлов NeoForge · проверяем контрольную сумму…": {
        "en": "Preparing NeoForge files · checking checksum…",
        "de": "NeoForge-Dateien vorbereiten · Prüfsumme wird geprüft…",
        "es": "Preparando archivos de NeoForge · comprobando suma de verificación…",
        "fr": "Préparation des fichiers NeoForge · vérification de la somme de contrôle…",
        "pt-BR": "Preparando arquivos do NeoForge · verificando soma de verificação…",
        "pl": "Przygotowywanie plików NeoForge · sprawdzanie sumy kontrolnej…",
        "zh-CN": "正在准备 NeoForge 文件 · 检查校验和…"
    },
    "Подготовка файлов NeoForge · проверяем сохранённый установщик…": {
        "en": "Preparing NeoForge files · checking saved installer…",
        "de": "NeoForge-Dateien vorbereiten · gespeicherter Installer wird geprüft…",
        "es": "Preparando archivos de NeoForge · comprobando instalador guardado…",
        "fr": "Préparation des fichiers NeoForge · vérification de l’installeur enregistré…",
        "pt-BR": "Preparando arquivos do NeoForge · verificando instalador salvo…",
        "pl": "Przygotowywanie plików NeoForge · sprawdzanie zapisanego instalatora…",
        "zh-CN": "正在准备 NeoForge 文件 · 检查已保存的安装程序…"
    },
    "Подготовка файлов Forge · проверяем контрольную сумму…": {
        "en": "Preparing Forge files · checking checksum…",
        "de": "Forge-Dateien vorbereiten · Prüfsumme wird geprüft…",
        "es": "Preparando archivos de Forge · comprobando suma de verificación…",
        "fr": "Préparation des fichiers Forge · vérification de la somme de contrôle…",
        "pt-BR": "Preparando arquivos do Forge · verificando soma de verificação…",
        "pl": "Przygotowywanie plików Forge · sprawdzanie sumy kontrolnej…",
        "zh-CN": "正在准备 Forge 文件 · 检查校验和…"
    },
    "Подготовка файлов Forge · проверяем сохранённый установщик…": {
        "en": "Preparing Forge files · checking saved installer…",
        "de": "Forge-Dateien vorbereiten · gespeicherter Installer wird geprüft…",
        "es": "Preparando archivos de Forge · comprobando instalador guardado…",
        "fr": "Préparation des fichiers Forge · vérification de l’installeur enregistré…",
        "pt-BR": "Preparando arquivos do Forge · verificando instalador salvo…",
        "pl": "Przygotowywanie plików Forge · sprawdzanie zapisanego instalatora…",
        "zh-CN": "正在准备 Forge 文件 · 检查已保存的安装程序…"
    },
    "Обнови предпросмотр перед импортом.": {
        "en": "Refresh the preview before importing.",
        "de": "Aktualisiere die Vorschau vor dem Import.",
        "es": "Actualiza la vista previa antes de importar.",
        "fr": "Actualise l’aperçu avant l’importation.",
        "pt-BR": "Atualize a prévia antes de importar.",
        "pl": "Odśwież podgląd przed importem.",
        "zh-CN": "导入前请刷新预览。"
    },
    "Нет изображения.": {
        "en": "No image.",
        "de": "Kein Bild.",
        "es": "No hay imagen.",
        "fr": "Aucune image.",
        "pt-BR": "Nenhuma imagem.",
        "pl": "Brak obrazu.",
        "zh-CN": "没有图片。"
    },
    "Изображение не найдено.": {
        "en": "Image not found.",
        "de": "Bild nicht gefunden.",
        "es": "Imagen no encontrada.",
        "fr": "Image introuvable.",
        "pt-BR": "Imagem não encontrada.",
        "pl": "Nie znaleziono obrazu.",
        "zh-CN": "未找到图片。"
    },
    "Некорректный режим проверки модов.": {
        "en": "Invalid mod check mode.",
        "de": "Ungültiger Mod-Prüfmodus.",
        "es": "Modo de comprobación de mods no válido.",
        "fr": "Mode de vérification des mods invalide.",
        "pt-BR": "Modo de verificação de mods inválido.",
        "pl": "Nieprawidłowy tryb sprawdzania modów.",
        "zh-CN": "模组检查模式无效。"
    }
}
_CATALOG.update(FIXED)


def translate(message, locale="ru"):
    """Return a known fixed translation, or the exact original object unchanged.

    Locale values never select files, URLs, templates, or executable content.
    No normalization or substring replacement can accidentally rewrite an
    unknown diagnostic that embeds a path or player-controlled value.
    """
    if not isinstance(message, str) or not isinstance(locale, str):
        return message
    return _CATALOG.get(message, {}).get(locale, message)


def translate_field(value, field, locale="ru"):
    """Copy one explicit presentation field; never traverse arbitrary data."""
    if not isinstance(value, dict) or field not in value:
        return value
    return {**value, field: translate(value[field], locale)}


def mod_conflicts(report, locale="ru"):
    """Translate dialog explanations without modifying the cached advisory.

    Original warnings/conflicts, identities, constraints and unknown messages
    stay untouched. Only the engine's explicit reason descriptors are formatted.
    Descriptors are internal presentation metadata, not additions to the API.
    """
    result = translate_field(report, "notice", locale)
    if not isinstance(result, dict) or not isinstance(result.get("findings"), list):
        return result
    findings = []
    for source in result["findings"]:
        if not isinstance(source, dict):
            findings.append(source)
            continue
        finding = {key: value for key, value in source.items() if key != "reasonMessage"}
        reason = reason_text(source.get("reasonMessage"), locale)
        if reason is not None:
            finding["reason"] = reason[:1800]
        else:
            finding = translate_field(finding, "reason", locale)
        finding = translate_field(finding, "recommendation", locale)
        if isinstance(finding.get("search"), dict):
            finding["search"] = translate_field(finding["search"], "label", locale)
        findings.append(finding)
    return {**result, "findings": findings}
