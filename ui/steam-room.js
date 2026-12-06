/* Player controls for the authenticated, optional production Steam service.
 * Rendering/poll observations never initialize Steam, invite, join or retry.
 * Native identities and invitation tokens stay in this controller's memory.
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.SteamRoomUI = api;
})(globalThis, root => {
  "use strict";

  const TEXT = {
    title: "Комната Steam", disabled: "Совместная игра через Steam пока недоступна.",
    missing: "Открой Steam и войди в свою учётную запись.",
    context: "Открой BlockHarbor из библиотеки Steam и проверь подключение ещё раз.",
    idle: "Подключись к Steam, чтобы увидеть друзей и приглашения.",
    ready: "Можно открыть свой мир для друзей или принять приглашение.",
    starting: "Подключаемся к Steam…", lan: "Ищем открытый для сети мир…",
    hosting: "Комната открыта. Выбери друга и отправь приглашение.",
    joining: "Подключаемся к комнате друга…", launching: "Запускаем Minecraft для входа в комнату…",
    joined: "Minecraft подтвердил вход на сервер. Загрузка мира продолжается в окне игры.", peerClosed: "Соединение с другом закрыто. Закрой гостевое окно Minecraft и попроси новое приглашение для повторного входа.",
    closing: "Закрываем комнату…", error: "Не удалось завершить действие. Обнови состояние комнаты.",
    unavailable: "Состояние комнаты недоступно. Обнови его перед следующим действием.",
    uncertain: "Ответ не получен. Обнови состояние комнаты перед следующим действием.",
    connect: "Подключиться к Steam", refreshFriends: "Обновить друзей", refresh: "Обновить состояние",
    openSteam: "Открыть Steam", host: "Открыть комнату",
    hostHelp: "Запусти Vanilla 1.21.1, открой одиночный мир для сети и вернись сюда.",
    profileHelp: "Для этой комнаты выбери сборку Vanilla 1.21.1.",
    friends: "Друзья Steam", chooseFriend: "Выбери друга", invite: "Пригласить",
    emptyFriends: "Список друзей пока пуст.", invitations: "Приглашения", emptyInvites: "Новых приглашений нет.",
    accept: "Принять и запустить Minecraft", dismiss: "Отклонить", expired: "Приглашение истекло.",
    reconnect: "Подключиться снова", peers: "Участники", emptyPeers: "Пока никто не подключился.",
    invited: "Приглашение отправлено", connecting: "Соединяемся…", connected: "Соединение установлено",
    closed: "Соединение закрыто", revoked: "Доступ отозван", revoke: "Отозвать доступ",
    close: "Закрыть комнату", leave: "Выйти из комнаты", friend: "Друг Steam", peer: "Участник",
    relayUnknown: "Доступность ретрансляции Steam пока не проверена.", relayChecking: "Проверяем службу ретрансляции Steam…",
    relayAvailable: "Служба ретрансляции Steam доступна.", relayUnavailable: "Служба ретрансляции Steam сейчас недоступна.",
    changed: "Состояние комнаты изменилось. Обнови его перед следующим действием.", busy: "Дождись завершения текущего действия Steam.",
    inviteExpired: "Приглашение истекло или уже использовано. Попроси друга отправить новое.",
    friendUnavailable: "Друг недоступен для этого действия. Обнови список друзей.",
    gameMode: "Выбери встроенный локальный режим или вход Microsoft. Запуск через Prism для этой комнаты пока недоступен.",
    singleGame: "Для выбранной сборки запущено несколько окон Minecraft. Оставь одно окно для совместной игры.",
    restartHere: "Запусти выбранную сборку заново через это окно лаунчера и открой свой мир для сети.",
    gameUnavailable: "Не удалось проверить игровой сеанс. Запусти выбранную сборку заново через это окно лаунчера.",
    gameEnded: "Minecraft закрыт. Для повторного входа нужно новое приглашение.",
    closeGuest: "Закрой гостевое окно Minecraft перед новым входом. После принятия приглашения лаунчер запустит игру сам.",
    repairGame: "Автоматический вход недоступен. Восстанови Vanilla 1.21.1 и попроси новое приглашение.",
    launchFailed: "Minecraft не удалось запустить. Проверь сообщение запуска и попроси новое приглашение.",
    loginTimeout: "Minecraft не подтвердил вход на сервер. Проверь окно игры, закрой его и попроси новое приглашение.",
  };
  const TRANSLATIONS = {
    en: {
      title: "Steam room", disabled: "Playing together through Steam is not available yet.",
      missing: "Open Steam and sign in to your account.", context: "Open BlockHarbor from your Steam library, then check the connection again.",
      idle: "Connect to Steam to see friends and invitations.", ready: "You can open your world to friends or accept an invitation.",
      starting: "Connecting to Steam…", lan: "Looking for a world opened to LAN…", hosting: "The room is open. Choose a friend and send an invitation.",
      joining: "Connecting to your friend's room…", launching: "Starting Minecraft to enter the room…",
      joined: "Minecraft confirmed the server login. World loading continues in the game window.",
      peerClosed: "The connection to your friend has closed. Close the guest Minecraft window and ask for a new invitation to reconnect.", closing: "Closing the room…",
      error: "The action could not be completed. Refresh the room status.", unavailable: "Room status is unavailable. Refresh it before your next action.",
      uncertain: "No response was received. Refresh the room status before your next action.",
      connect: "Connect to Steam", refreshFriends: "Refresh friends", refresh: "Refresh status", openSteam: "Open Steam", host: "Open a room",
      hostHelp: "Start Vanilla 1.21.1, open a singleplayer world to LAN, then return here.", profileHelp: "Select a Vanilla 1.21.1 instance for this room.",
      friends: "Steam friends", chooseFriend: "Choose a friend", invite: "Invite", emptyFriends: "The friends list is empty.",
      invitations: "Invitations", emptyInvites: "No new invitations.", accept: "Accept and start Minecraft", dismiss: "Decline", expired: "This invitation has expired.",
      reconnect: "Reconnect", peers: "Players", emptyPeers: "Nobody has connected yet.", invited: "Invitation sent", connecting: "Connecting…",
      connected: "Connection established", closed: "Connection closed", revoked: "Access revoked", revoke: "Revoke access", close: "Close room", leave: "Leave room",
      friend: "Steam friend", peer: "Player", relayUnknown: "Steam relay availability has not been checked yet.", relayChecking: "Checking the Steam relay service…",
      relayAvailable: "The Steam relay service is available.", relayUnavailable: "The Steam relay service is currently unavailable.",
      changed: "The room status has changed. Refresh it before your next action.", busy: "Wait for the current Steam action to finish.",
      inviteExpired: "The invitation has expired or was already used. Ask your friend to send a new one.",
      friendUnavailable: "This action is unavailable for that friend. Refresh your friends list.",
      gameMode: "Choose the built-in local mode or Microsoft sign-in. Launching through Prism is not available for this room yet.",
      singleGame: "Several Minecraft windows are running for the selected instance. Keep one open for multiplayer.",
      restartHere: "Restart the selected instance from this launcher window and open your world to LAN.",
      gameUnavailable: "The game session could not be verified. Restart the selected instance from this launcher window.",
      gameEnded: "Minecraft has closed. A new invitation is needed to reconnect.",
      closeGuest: "Close the guest Minecraft window before joining again. The launcher will start the game when you accept an invitation.",
      repairGame: "Automatic joining is unavailable. Repair Vanilla 1.21.1 and ask for a new invitation.",
      launchFailed: "Minecraft could not start. Check the launch message and ask for a new invitation.",
      loginTimeout: "Minecraft did not confirm the server login. Check the game window, close it and ask for a new invitation.",
    },
    de: {
      title: "Steam-Raum", disabled: "Gemeinsames Spielen über Steam ist noch nicht verfügbar.",
      missing: "Öffne Steam und melde dich mit deinem Konto an.", context: "Öffne BlockHarbor über deine Steam-Bibliothek und prüfe die Verbindung erneut.",
      idle: "Verbinde dich mit Steam, um Freunde und Einladungen zu sehen.", ready: "Du kannst deine Welt für Freunde öffnen oder eine Einladung annehmen.",
      starting: "Verbindung mit Steam wird hergestellt…", lan: "Eine für LAN geöffnete Welt wird gesucht…", hosting: "Der Raum ist offen. Wähle einen Freund und sende eine Einladung.",
      joining: "Verbindung zum Raum deines Freundes wird hergestellt…", launching: "Minecraft wird zum Beitreten gestartet…",
      joined: "Minecraft hat die Serveranmeldung bestätigt. Die Welt wird im Spielfenster weiter geladen.",
      peerClosed: "Die Verbindung zu deinem Freund wurde beendet. Schließe das Minecraft-Fenster des Gastes und bitte um eine neue Einladung zum erneuten Beitritt.", closing: "Raum wird geschlossen…",
      error: "Die Aktion konnte nicht abgeschlossen werden. Aktualisiere den Raumstatus.", unavailable: "Der Raumstatus ist nicht verfügbar. Aktualisiere ihn vor der nächsten Aktion.",
      uncertain: "Keine Antwort erhalten. Aktualisiere den Raumstatus vor der nächsten Aktion.",
      connect: "Mit Steam verbinden", refreshFriends: "Freunde aktualisieren", refresh: "Status aktualisieren", openSteam: "Steam öffnen", host: "Raum öffnen",
      hostHelp: "Starte Vanilla 1.21.1, öffne eine Einzelspielerwelt für LAN und kehre hierher zurück.", profileHelp: "Wähle für diesen Raum eine Vanilla-1.21.1-Instanz.",
      friends: "Steam-Freunde", chooseFriend: "Freund auswählen", invite: "Einladen", emptyFriends: "Die Freundesliste ist leer.",
      invitations: "Einladungen", emptyInvites: "Keine neuen Einladungen.", accept: "Annehmen und Minecraft starten", dismiss: "Ablehnen", expired: "Diese Einladung ist abgelaufen.",
      reconnect: "Erneut verbinden", peers: "Spieler", emptyPeers: "Noch niemand ist verbunden.", invited: "Einladung gesendet", connecting: "Verbindung wird hergestellt…",
      connected: "Verbindung hergestellt", closed: "Verbindung beendet", revoked: "Zugriff entzogen", revoke: "Zugriff entziehen", close: "Raum schließen", leave: "Raum verlassen",
      friend: "Steam-Freund", peer: "Spieler", relayUnknown: "Die Verfügbarkeit des Steam-Relay-Dienstes wurde noch nicht geprüft.", relayChecking: "Steam-Relay-Dienst wird geprüft…",
      relayAvailable: "Der Steam-Relay-Dienst ist verfügbar.", relayUnavailable: "Der Steam-Relay-Dienst ist derzeit nicht verfügbar.",
      changed: "Der Raumstatus hat sich geändert. Aktualisiere ihn vor der nächsten Aktion.", busy: "Warte, bis die aktuelle Steam-Aktion abgeschlossen ist.",
      inviteExpired: "Die Einladung ist abgelaufen oder wurde bereits verwendet. Bitte deinen Freund um eine neue Einladung.",
      friendUnavailable: "Diese Aktion ist für diesen Freund nicht verfügbar. Aktualisiere deine Freundesliste.",
      gameMode: "Wähle den integrierten lokalen Modus oder die Microsoft-Anmeldung. Der Start über Prism ist für diesen Raum noch nicht verfügbar.",
      singleGame: "Für die ausgewählte Instanz sind mehrere Minecraft-Fenster geöffnet. Lass eines für das gemeinsame Spiel offen.",
      restartHere: "Starte die ausgewählte Instanz über dieses Launcher-Fenster neu und öffne deine Welt für LAN.",
      gameUnavailable: "Die Spielsitzung konnte nicht geprüft werden. Starte die ausgewählte Instanz über dieses Launcher-Fenster neu.",
      gameEnded: "Minecraft wurde geschlossen. Für einen erneuten Beitritt ist eine neue Einladung nötig.",
      closeGuest: "Schließe vor dem erneuten Beitritt das Minecraft-Fenster des Gastes. Nach Annahme einer Einladung startet der Launcher das Spiel.",
      repairGame: "Automatisches Beitreten ist nicht verfügbar. Repariere Vanilla 1.21.1 und bitte um eine neue Einladung.",
      launchFailed: "Minecraft konnte nicht gestartet werden. Prüfe die Startmeldung und bitte um eine neue Einladung.",
      loginTimeout: "Minecraft hat die Serveranmeldung nicht bestätigt. Prüfe das Spielfenster, schließe es und bitte um eine neue Einladung.",
    },
    es: {
      title: "Sala de Steam", disabled: "El juego compartido a través de Steam todavía no está disponible.",
      missing: "Abre Steam e inicia sesión en tu cuenta.", context: "Abre BlockHarbor desde tu biblioteca de Steam y vuelve a comprobar la conexión.",
      idle: "Conéctate a Steam para ver amigos e invitaciones.", ready: "Puedes abrir tu mundo a tus amigos o aceptar una invitación.",
      starting: "Conectando a Steam…", lan: "Buscando un mundo abierto en LAN…", hosting: "La sala está abierta. Elige un amigo y envíale una invitación.",
      joining: "Conectando a la sala de tu amigo…", launching: "Iniciando Minecraft para entrar en la sala…",
      joined: "Minecraft ha confirmado el acceso al servidor. El mundo sigue cargándose en la ventana del juego.",
      peerClosed: "La conexión con tu amigo se ha cerrado. Cierra la ventana de Minecraft del invitado y pide una nueva invitación para volver a entrar.", closing: "Cerrando la sala…",
      error: "No se pudo completar la acción. Actualiza el estado de la sala.", unavailable: "El estado de la sala no está disponible. Actualízalo antes de la siguiente acción.",
      uncertain: "No se ha recibido respuesta. Actualiza el estado de la sala antes de la siguiente acción.",
      connect: "Conectar a Steam", refreshFriends: "Actualizar amigos", refresh: "Actualizar estado", openSteam: "Abrir Steam", host: "Abrir una sala",
      hostHelp: "Inicia Vanilla 1.21.1, abre un mundo individual en LAN y vuelve aquí.", profileHelp: "Selecciona una instancia de Vanilla 1.21.1 para esta sala.",
      friends: "Amigos de Steam", chooseFriend: "Elige un amigo", invite: "Invitar", emptyFriends: "La lista de amigos está vacía.",
      invitations: "Invitaciones", emptyInvites: "No hay nuevas invitaciones.", accept: "Aceptar e iniciar Minecraft", dismiss: "Rechazar", expired: "Esta invitación ha caducado.",
      reconnect: "Volver a conectar", peers: "Jugadores", emptyPeers: "Todavía no se ha conectado nadie.", invited: "Invitación enviada", connecting: "Conectando…",
      connected: "Conexión establecida", closed: "Conexión cerrada", revoked: "Acceso revocado", revoke: "Revocar acceso", close: "Cerrar sala", leave: "Salir de la sala",
      friend: "Amigo de Steam", peer: "Jugador", relayUnknown: "La disponibilidad del servicio de retransmisión de Steam aún no se ha comprobado.", relayChecking: "Comprobando el servicio de retransmisión de Steam…",
      relayAvailable: "El servicio de retransmisión de Steam está disponible.", relayUnavailable: "El servicio de retransmisión de Steam no está disponible en este momento.",
      changed: "El estado de la sala ha cambiado. Actualízalo antes de la siguiente acción.", busy: "Espera a que termine la acción actual de Steam.",
      inviteExpired: "La invitación ha caducado o ya se ha utilizado. Pide a tu amigo que envíe otra.",
      friendUnavailable: "Esta acción no está disponible para ese amigo. Actualiza la lista de amigos.",
      gameMode: "Elige el modo local integrado o el inicio de sesión de Microsoft. El inicio mediante Prism aún no está disponible para esta sala.",
      singleGame: "Hay varias ventanas de Minecraft abiertas para la instancia seleccionada. Deja una abierta para jugar con amigos.",
      restartHere: "Reinicia la instancia seleccionada desde esta ventana del lanzador y abre tu mundo en LAN.",
      gameUnavailable: "No se pudo verificar la sesión de juego. Reinicia la instancia seleccionada desde esta ventana del lanzador.",
      gameEnded: "Minecraft se ha cerrado. Necesitas una nueva invitación para volver a entrar.",
      closeGuest: "Cierra la ventana de Minecraft del invitado antes de volver a entrar. El lanzador iniciará el juego cuando aceptes una invitación.",
      repairGame: "El acceso automático no está disponible. Repara Vanilla 1.21.1 y pide una nueva invitación.",
      launchFailed: "No se pudo iniciar Minecraft. Revisa el mensaje de inicio y pide una nueva invitación.",
      loginTimeout: "Minecraft no ha confirmado el acceso al servidor. Revisa la ventana del juego, ciérrala y pide una nueva invitación.",
    },
    fr: {
      title: "Salon Steam", disabled: "Le jeu à plusieurs via Steam n’est pas encore disponible.",
      missing: "Ouvre Steam et connecte-toi à ton compte.", context: "Ouvre BlockHarbor depuis ta bibliothèque Steam, puis vérifie à nouveau la connexion.",
      idle: "Connecte-toi à Steam pour voir tes amis et tes invitations.", ready: "Tu peux ouvrir ton monde à tes amis ou accepter une invitation.",
      starting: "Connexion à Steam…", lan: "Recherche d’un monde ouvert au réseau local…", hosting: "Le salon est ouvert. Choisis un ami et envoie-lui une invitation.",
      joining: "Connexion au salon de ton ami…", launching: "Démarrage de Minecraft pour rejoindre le salon…",
      joined: "Minecraft a confirmé la connexion au serveur. Le monde continue de charger dans la fenêtre du jeu.",
      peerClosed: "La connexion avec ton ami a été fermée. Ferme la fenêtre Minecraft de l’invité et demande une nouvelle invitation pour revenir.", closing: "Fermeture du salon…",
      error: "L’action n’a pas pu être terminée. Actualise l’état du salon.", unavailable: "L’état du salon est indisponible. Actualise-le avant la prochaine action.",
      uncertain: "Aucune réponse reçue. Actualise l’état du salon avant la prochaine action.",
      connect: "Se connecter à Steam", refreshFriends: "Actualiser les amis", refresh: "Actualiser l’état", openSteam: "Ouvrir Steam", host: "Ouvrir un salon",
      hostHelp: "Lance Vanilla 1.21.1, ouvre un monde solo au réseau local, puis reviens ici.", profileHelp: "Sélectionne une instance Vanilla 1.21.1 pour ce salon.",
      friends: "Amis Steam", chooseFriend: "Choisis un ami", invite: "Inviter", emptyFriends: "La liste d’amis est vide.",
      invitations: "Invitations", emptyInvites: "Aucune nouvelle invitation.", accept: "Accepter et lancer Minecraft", dismiss: "Refuser", expired: "Cette invitation a expiré.",
      reconnect: "Se reconnecter", peers: "Joueurs", emptyPeers: "Personne n’est encore connecté.", invited: "Invitation envoyée", connecting: "Connexion…",
      connected: "Connexion établie", closed: "Connexion fermée", revoked: "Accès révoqué", revoke: "Révoquer l’accès", close: "Fermer le salon", leave: "Quitter le salon",
      friend: "Ami Steam", peer: "Joueur", relayUnknown: "La disponibilité du service de relais Steam n’a pas encore été vérifiée.", relayChecking: "Vérification du service de relais Steam…",
      relayAvailable: "Le service de relais Steam est disponible.", relayUnavailable: "Le service de relais Steam est actuellement indisponible.",
      changed: "L’état du salon a changé. Actualise-le avant la prochaine action.", busy: "Attends la fin de l’action Steam en cours.",
      inviteExpired: "L’invitation a expiré ou a déjà été utilisée. Demande à ton ami d’en envoyer une nouvelle.",
      friendUnavailable: "Cette action est indisponible pour cet ami. Actualise ta liste d’amis.",
      gameMode: "Choisis le mode local intégré ou la connexion Microsoft. Le lancement via Prism n’est pas encore disponible pour ce salon.",
      singleGame: "Plusieurs fenêtres Minecraft sont ouvertes pour l’instance sélectionnée. Garde une seule fenêtre pour jouer à plusieurs.",
      restartHere: "Relance l’instance sélectionnée depuis cette fenêtre du lanceur et ouvre ton monde au réseau local.",
      gameUnavailable: "La session de jeu n’a pas pu être vérifiée. Relance l’instance sélectionnée depuis cette fenêtre du lanceur.",
      gameEnded: "Minecraft a été fermé. Une nouvelle invitation est nécessaire pour revenir.",
      closeGuest: "Ferme la fenêtre Minecraft de l’invité avant de revenir. Le lanceur démarrera le jeu quand tu accepteras une invitation.",
      repairGame: "La connexion automatique est indisponible. Répare Vanilla 1.21.1 et demande une nouvelle invitation.",
      launchFailed: "Minecraft n’a pas pu démarrer. Consulte le message de lancement et demande une nouvelle invitation.",
      loginTimeout: "Minecraft n’a pas confirmé la connexion au serveur. Vérifie la fenêtre du jeu, ferme-la et demande une nouvelle invitation.",
    },
    "pt-BR": {
      title: "Sala Steam", disabled: "Jogar com amigos pelo Steam ainda não está disponível.",
      missing: "Abra o Steam e entre na sua conta.", context: "Abra o BlockHarbor pela sua biblioteca Steam e verifique a conexão novamente.",
      idle: "Conecte-se ao Steam para ver amigos e convites.", ready: "Você pode abrir seu mundo para amigos ou aceitar um convite.",
      starting: "Conectando ao Steam…", lan: "Procurando um mundo aberto para LAN…", hosting: "A sala está aberta. Escolha um amigo e envie um convite.",
      joining: "Conectando à sala do seu amigo…", launching: "Iniciando o Minecraft para entrar na sala…",
      joined: "O Minecraft confirmou a entrada no servidor. O mundo continua carregando na janela do jogo.",
      peerClosed: "A conexão com seu amigo foi encerrada. Feche a janela do Minecraft do convidado e peça um novo convite para entrar novamente.", closing: "Fechando a sala…",
      error: "Não foi possível concluir a ação. Atualize o estado da sala.", unavailable: "O estado da sala está indisponível. Atualize-o antes da próxima ação.",
      uncertain: "Nenhuma resposta recebida. Atualize o estado da sala antes da próxima ação.",
      connect: "Conectar ao Steam", refreshFriends: "Atualizar amigos", refresh: "Atualizar estado", openSteam: "Abrir Steam", host: "Abrir uma sala",
      hostHelp: "Inicie o Vanilla 1.21.1, abra um mundo individual para LAN e volte aqui.", profileHelp: "Selecione uma instância do Vanilla 1.21.1 para esta sala.",
      friends: "Amigos do Steam", chooseFriend: "Escolha um amigo", invite: "Convidar", emptyFriends: "A lista de amigos está vazia.",
      invitations: "Convites", emptyInvites: "Nenhum convite novo.", accept: "Aceitar e iniciar o Minecraft", dismiss: "Recusar", expired: "Este convite expirou.",
      reconnect: "Reconectar", peers: "Jogadores", emptyPeers: "Ninguém se conectou ainda.", invited: "Convite enviado", connecting: "Conectando…",
      connected: "Conexão estabelecida", closed: "Conexão encerrada", revoked: "Acesso revogado", revoke: "Revogar acesso", close: "Fechar sala", leave: "Sair da sala",
      friend: "Amigo do Steam", peer: "Jogador", relayUnknown: "A disponibilidade do serviço de retransmissão do Steam ainda não foi verificada.", relayChecking: "Verificando o serviço de retransmissão do Steam…",
      relayAvailable: "O serviço de retransmissão do Steam está disponível.", relayUnavailable: "O serviço de retransmissão do Steam está indisponível no momento.",
      changed: "O estado da sala mudou. Atualize-o antes da próxima ação.", busy: "Aguarde a conclusão da ação atual do Steam.",
      inviteExpired: "O convite expirou ou já foi usado. Peça ao seu amigo para enviar outro.",
      friendUnavailable: "Esta ação está indisponível para esse amigo. Atualize sua lista de amigos.",
      gameMode: "Escolha o modo local integrado ou o login da Microsoft. A inicialização pelo Prism ainda não está disponível para esta sala.",
      singleGame: "Há várias janelas do Minecraft abertas para a instância selecionada. Deixe apenas uma para jogar com amigos.",
      restartHere: "Reinicie a instância selecionada por esta janela do launcher e abra seu mundo para LAN.",
      gameUnavailable: "Não foi possível verificar a sessão do jogo. Reinicie a instância selecionada por esta janela do launcher.",
      gameEnded: "O Minecraft foi fechado. É necessário um novo convite para entrar novamente.",
      closeGuest: "Feche a janela do Minecraft do convidado antes de entrar novamente. O launcher iniciará o jogo quando você aceitar um convite.",
      repairGame: "A entrada automática está indisponível. Repare o Vanilla 1.21.1 e peça um novo convite.",
      launchFailed: "Não foi possível iniciar o Minecraft. Verifique a mensagem de inicialização e peça um novo convite.",
      loginTimeout: "O Minecraft não confirmou a entrada no servidor. Verifique a janela do jogo, feche-a e peça um novo convite.",
    },
    pl: {
      title: "Pokój Steam", disabled: "Wspólna gra przez Steam nie jest jeszcze dostępna.",
      missing: "Otwórz Steam i zaloguj się na swoje konto.", context: "Otwórz BlockHarbor z biblioteki Steam i ponownie sprawdź połączenie.",
      idle: "Połącz się ze Steam, aby zobaczyć znajomych i zaproszenia.", ready: "Możesz otworzyć swój świat dla znajomych lub przyjąć zaproszenie.",
      starting: "Łączenie ze Steam…", lan: "Wyszukiwanie świata udostępnionego w sieci LAN…", hosting: "Pokój jest otwarty. Wybierz znajomego i wyślij zaproszenie.",
      joining: "Łączenie z pokojem znajomego…", launching: "Uruchamianie Minecrafta, aby wejść do pokoju…",
      joined: "Minecraft potwierdził logowanie na serwer. Świat nadal ładuje się w oknie gry.",
      peerClosed: "Połączenie ze znajomym zostało zamknięte. Zamknij okno Minecrafta gościa i poproś o nowe zaproszenie, aby wejść ponownie.", closing: "Zamykanie pokoju…",
      error: "Nie udało się wykonać działania. Odśwież stan pokoju.", unavailable: "Stan pokoju jest niedostępny. Odśwież go przed kolejnym działaniem.",
      uncertain: "Nie otrzymano odpowiedzi. Odśwież stan pokoju przed kolejnym działaniem.",
      connect: "Połącz ze Steam", refreshFriends: "Odśwież znajomych", refresh: "Odśwież stan", openSteam: "Otwórz Steam", host: "Otwórz pokój",
      hostHelp: "Uruchom Vanilla 1.21.1, udostępnij świat jednoosobowy w sieci LAN i wróć tutaj.", profileHelp: "Wybierz instancję Vanilla 1.21.1 dla tego pokoju.",
      friends: "Znajomi Steam", chooseFriend: "Wybierz znajomego", invite: "Zaproś", emptyFriends: "Lista znajomych jest pusta.",
      invitations: "Zaproszenia", emptyInvites: "Brak nowych zaproszeń.", accept: "Przyjmij i uruchom Minecraft", dismiss: "Odrzuć", expired: "To zaproszenie wygasło.",
      reconnect: "Połącz ponownie", peers: "Gracze", emptyPeers: "Nikt się jeszcze nie połączył.", invited: "Zaproszenie wysłane", connecting: "Łączenie…",
      connected: "Połączenie nawiązane", closed: "Połączenie zamknięte", revoked: "Dostęp cofnięty", revoke: "Cofnij dostęp", close: "Zamknij pokój", leave: "Opuść pokój",
      friend: "Znajomy ze Steam", peer: "Gracz", relayUnknown: "Dostępność usługi przekazywania Steam nie została jeszcze sprawdzona.", relayChecking: "Sprawdzanie usługi przekazywania Steam…",
      relayAvailable: "Usługa przekazywania Steam jest dostępna.", relayUnavailable: "Usługa przekazywania Steam jest obecnie niedostępna.",
      changed: "Stan pokoju się zmienił. Odśwież go przed kolejnym działaniem.", busy: "Poczekaj na zakończenie bieżącego działania Steam.",
      inviteExpired: "Zaproszenie wygasło lub zostało już użyte. Poproś znajomego o nowe.",
      friendUnavailable: "To działanie jest niedostępne dla tego znajomego. Odśwież listę znajomych.",
      gameMode: "Wybierz wbudowany tryb lokalny lub logowanie Microsoft. Uruchamianie przez Prism nie jest jeszcze dostępne dla tego pokoju.",
      singleGame: "Dla wybranej instancji uruchomiono kilka okien Minecrafta. Zostaw jedno do wspólnej gry.",
      restartHere: "Uruchom wybraną instancję ponownie z tego okna launchera i udostępnij swój świat w sieci LAN.",
      gameUnavailable: "Nie udało się zweryfikować sesji gry. Uruchom wybraną instancję ponownie z tego okna launchera.",
      gameEnded: "Minecraft został zamknięty. Do ponownego wejścia potrzebne jest nowe zaproszenie.",
      closeGuest: "Przed ponownym wejściem zamknij okno Minecrafta gościa. Launcher uruchomi grę po przyjęciu zaproszenia.",
      repairGame: "Automatyczne dołączanie jest niedostępne. Napraw Vanilla 1.21.1 i poproś o nowe zaproszenie.",
      launchFailed: "Nie udało się uruchomić Minecrafta. Sprawdź komunikat uruchamiania i poproś o nowe zaproszenie.",
      loginTimeout: "Minecraft nie potwierdził logowania na serwer. Sprawdź okno gry, zamknij je i poproś o nowe zaproszenie.",
    },
    "zh-CN": {
      title: "Steam 房间", disabled: "通过 Steam 联机的功能暂未开放。",
      missing: "请打开 Steam 并登录你的账户。", context: "请从 Steam 库启动 BlockHarbor，然后再次检查连接。",
      idle: "连接 Steam 后即可查看好友和邀请。", ready: "你可以向好友开放自己的世界，或接受邀请。",
      starting: "正在连接 Steam…", lan: "正在查找已对局域网开放的世界…", hosting: "房间已开放。请选择好友并发送邀请。",
      joining: "正在连接好友的房间…", launching: "正在启动 Minecraft 以进入房间…",
      joined: "Minecraft 已确认登录服务器。世界将在游戏窗口中继续加载。",
      peerClosed: "与好友的连接已关闭。请关闭访客的 Minecraft 窗口，并索取新的邀请以再次加入。", closing: "正在关闭房间…",
      error: "无法完成操作。请刷新房间状态。", unavailable: "无法获取房间状态。请刷新后再进行操作。",
      uncertain: "未收到响应。请刷新房间状态后再进行操作。",
      connect: "连接 Steam", refreshFriends: "刷新好友", refresh: "刷新状态", openSteam: "打开 Steam", host: "开放房间",
      hostHelp: "启动 Vanilla 1.21.1，将单人世界对局域网开放，然后返回此处。", profileHelp: "请为此房间选择 Vanilla 1.21.1 实例。",
      friends: "Steam 好友", chooseFriend: "选择好友", invite: "邀请", emptyFriends: "好友列表为空。",
      invitations: "邀请", emptyInvites: "暂无新邀请。", accept: "接受并启动 Minecraft", dismiss: "拒绝", expired: "此邀请已过期。",
      reconnect: "重新连接", peers: "玩家", emptyPeers: "尚无玩家连接。", invited: "邀请已发送", connecting: "正在连接…",
      connected: "连接已建立", closed: "连接已关闭", revoked: "访问权限已撤销", revoke: "撤销访问权限", close: "关闭房间", leave: "离开房间",
      friend: "Steam 好友", peer: "玩家", relayUnknown: "尚未检查 Steam 中继服务的可用性。", relayChecking: "正在检查 Steam 中继服务…",
      relayAvailable: "Steam 中继服务可用。", relayUnavailable: "Steam 中继服务当前不可用。",
      changed: "房间状态已变化。请刷新后再进行操作。", busy: "请等待当前 Steam 操作完成。",
      inviteExpired: "邀请已过期或已使用。请让好友重新发送邀请。",
      friendUnavailable: "无法对这位好友执行此操作。请刷新好友列表。",
      gameMode: "请选择内置本地模式或 Microsoft 登录。此房间暂不支持通过 Prism 启动。",
      singleGame: "所选实例运行了多个 Minecraft 窗口。请仅保留一个用于联机的窗口。",
      restartHere: "请从当前启动器窗口重新启动所选实例，并将世界对局域网开放。",
      gameUnavailable: "无法验证游戏会话。请从当前启动器窗口重新启动所选实例。",
      gameEnded: "Minecraft 已关闭。再次加入需要新的邀请。",
      closeGuest: "再次加入前，请关闭访客的 Minecraft 窗口。接受邀请后，启动器会自动启动游戏。",
      repairGame: "无法自动加入。请修复 Vanilla 1.21.1，并索取新的邀请。",
      launchFailed: "无法启动 Minecraft。请查看启动提示，并索取新的邀请。",
      loginTimeout: "Minecraft 未确认登录服务器。请查看游戏窗口，将其关闭，并索取新的邀请。",
    },
    ja: {
      title: "Steam ルーム", disabled: "Steam で一緒に遊ぶ機能はまだ利用できません。",
      missing: "Steam を開き、自分のアカウントでログインしてください。", context: "Steam ライブラリから BlockHarbor を起動し、もう一度接続を確認してください。",
      idle: "Steam に接続すると、フレンドと招待を確認できます。", ready: "自分のワールドをフレンドに公開するか、招待を受けられます。",
      starting: "Steam に接続中…", lan: "LAN に公開されたワールドを探しています…", hosting: "ルームを公開しました。フレンドを選んで招待を送ってください。",
      joining: "フレンドのルームに接続中…", launching: "ルームに参加するため Minecraft を起動中…",
      joined: "Minecraft がサーバーへのログインを確認しました。ワールドの読み込みはゲーム画面で続きます。",
      peerClosed: "フレンドとの接続が終了しました。ゲスト側の Minecraft ウィンドウを閉じ、新しい招待を送ってもらってから再参加してください。", closing: "ルームを閉じています…",
      error: "操作を完了できませんでした。ルームの状態を更新してください。", unavailable: "ルームの状態を取得できません。次の操作の前に更新してください。",
      uncertain: "応答を受信できませんでした。次の操作の前にルームの状態を更新してください。",
      connect: "Steam に接続", refreshFriends: "フレンドを更新", refresh: "状態を更新", openSteam: "Steam を開く", host: "ルームを公開",
      hostHelp: "Vanilla 1.21.1 を起動し、シングルプレイのワールドを LAN に公開してからここに戻ってください。", profileHelp: "このルームには Vanilla 1.21.1 のインスタンスを選んでください。",
      friends: "Steam フレンド", chooseFriend: "フレンドを選ぶ", invite: "招待", emptyFriends: "フレンド一覧は空です。",
      invitations: "招待", emptyInvites: "新しい招待はありません。", accept: "招待を受けて Minecraft を起動", dismiss: "辞退", expired: "この招待は期限切れです。",
      reconnect: "再接続", peers: "プレイヤー", emptyPeers: "まだ誰も接続していません。", invited: "招待を送信済み", connecting: "接続中…",
      connected: "接続が確立しました", closed: "接続が終了しました", revoked: "アクセスを取り消しました", revoke: "アクセスを取り消す", close: "ルームを閉じる", leave: "ルームから退出",
      friend: "Steam フレンド", peer: "プレイヤー", relayUnknown: "Steam リレーサービスの利用可否はまだ確認されていません。", relayChecking: "Steam リレーサービスを確認中…",
      relayAvailable: "Steam リレーサービスを利用できます。", relayUnavailable: "Steam リレーサービスは現在利用できません。",
      changed: "ルームの状態が変わりました。次の操作の前に更新してください。", busy: "現在の Steam の操作が完了するまでお待ちください。",
      inviteExpired: "招待は期限切れ、または使用済みです。フレンドに新しい招待を送ってもらってください。",
      friendUnavailable: "このフレンドには現在この操作を行えません。フレンド一覧を更新してください。",
      gameMode: "内蔵のローカルモードか Microsoft ログインを選んでください。このルームでは Prism からの起動にまだ対応していません。",
      singleGame: "選択したインスタンスで複数の Minecraft ウィンドウが開いています。一緒に遊ぶためのウィンドウを 1 つだけ残してください。",
      restartHere: "このランチャーのウィンドウから選択したインスタンスを再起動し、ワールドを LAN に公開してください。",
      gameUnavailable: "ゲームセッションを確認できませんでした。このランチャーのウィンドウから選択したインスタンスを再起動してください。",
      gameEnded: "Minecraft が終了しました。再参加には新しい招待が必要です。",
      closeGuest: "再参加する前にゲスト側の Minecraft ウィンドウを閉じてください。招待を受けると、ランチャーがゲームを起動します。",
      repairGame: "自動参加を利用できません。Vanilla 1.21.1 を修復し、新しい招待を送ってもらってください。",
      launchFailed: "Minecraft を起動できませんでした。起動メッセージを確認し、新しい招待を送ってもらってください。",
      loginTimeout: "Minecraft でサーバーへのログインを確認できませんでした。ゲーム画面を確認して閉じ、新しい招待を送ってもらってください。",
    },
    ar: {
      title: "غرفة Steam", disabled: "اللعب مع الأصدقاء عبر Steam غير متاح بعد.",
      missing: "افتح Steam وسجّل الدخول إلى حسابك.", context: "افتح BlockHarbor من مكتبة Steam، ثم تحقّق من الاتصال مجددًا.",
      idle: "اتصل بـ Steam لعرض الأصدقاء والدعوات.", ready: "يمكنك فتح عالمك للأصدقاء أو قبول دعوة.",
      starting: "جارٍ الاتصال بـ Steam…", lan: "جارٍ البحث عن عالم مفتوح للشبكة المحلية…", hosting: "الغرفة مفتوحة. اختر صديقًا وأرسل دعوة.",
      joining: "جارٍ الاتصال بغرفة صديقك…", launching: "جارٍ تشغيل Minecraft للدخول إلى الغرفة…",
      joined: "أكّد Minecraft تسجيل الدخول إلى الخادم. يستمر تحميل العالم في نافذة اللعبة.",
      peerClosed: "أُغلق الاتصال بصديقك. أغلق نافذة Minecraft الخاصة بالضيف واطلب دعوة جديدة للانضمام مجددًا.", closing: "جارٍ إغلاق الغرفة…",
      error: "تعذّر إكمال الإجراء. حدّث حالة الغرفة.", unavailable: "حالة الغرفة غير متاحة. حدّثها قبل الإجراء التالي.",
      uncertain: "لم يصل رد. حدّث حالة الغرفة قبل الإجراء التالي.",
      connect: "الاتصال بـ Steam", refreshFriends: "تحديث الأصدقاء", refresh: "تحديث الحالة", openSteam: "فتح Steam", host: "فتح غرفة",
      hostHelp: "شغّل Vanilla 1.21.1، وافتح عالمًا فرديًا للشبكة المحلية، ثم عُد إلى هنا.", profileHelp: "اختر نسخة Vanilla 1.21.1 لهذه الغرفة.",
      friends: "أصدقاء Steam", chooseFriend: "اختر صديقًا", invite: "دعوة", emptyFriends: "قائمة الأصدقاء فارغة.",
      invitations: "الدعوات", emptyInvites: "لا توجد دعوات جديدة.", accept: "قبول وتشغيل Minecraft", dismiss: "رفض", expired: "انتهت صلاحية هذه الدعوة.",
      reconnect: "إعادة الاتصال", peers: "اللاعبون", emptyPeers: "لم يتصل أحد بعد.", invited: "أُرسلت الدعوة", connecting: "جارٍ الاتصال…",
      connected: "تم إنشاء الاتصال", closed: "أُغلق الاتصال", revoked: "أُلغي الوصول", revoke: "إلغاء الوصول", close: "إغلاق الغرفة", leave: "مغادرة الغرفة",
      friend: "صديق على Steam", peer: "لاعب", relayUnknown: "لم يُتحقّق من توفر خدمة الترحيل في Steam بعد.", relayChecking: "جارٍ التحقق من خدمة الترحيل في Steam…",
      relayAvailable: "خدمة الترحيل في Steam متاحة.", relayUnavailable: "خدمة الترحيل في Steam غير متاحة حاليًا.",
      changed: "تغيّرت حالة الغرفة. حدّثها قبل الإجراء التالي.", busy: "انتظر حتى ينتهي إجراء Steam الحالي.",
      inviteExpired: "انتهت صلاحية الدعوة أو استُخدمت بالفعل. اطلب من صديقك إرسال دعوة جديدة.",
      friendUnavailable: "هذا الإجراء غير متاح لهذا الصديق. حدّث قائمة الأصدقاء.",
      gameMode: "اختر الوضع المحلي المدمج أو تسجيل الدخول بحساب Microsoft. التشغيل عبر Prism غير متاح لهذه الغرفة بعد.",
      singleGame: "هناك عدة نوافذ Minecraft مفتوحة للنسخة المحددة. اترك نافذة واحدة للعب مع الأصدقاء.",
      restartHere: "أعد تشغيل النسخة المحددة من نافذة المشغّل هذه، وافتح عالمك للشبكة المحلية.",
      gameUnavailable: "تعذّر التحقق من جلسة اللعبة. أعد تشغيل النسخة المحددة من نافذة المشغّل هذه.",
      gameEnded: "أُغلق Minecraft. تحتاج إلى دعوة جديدة للانضمام مجددًا.",
      closeGuest: "أغلق نافذة Minecraft الخاصة بالضيف قبل الانضمام مجددًا. سيشغّل المشغّل اللعبة عند قبول الدعوة.",
      repairGame: "الانضمام التلقائي غير متاح. أصلح Vanilla 1.21.1 واطلب دعوة جديدة.",
      launchFailed: "تعذّر تشغيل Minecraft. راجع رسالة التشغيل واطلب دعوة جديدة.",
      loginTimeout: "لم يؤكّد Minecraft تسجيل الدخول إلى الخادم. تحقّق من نافذة اللعبة، ثم أغلقها واطلب دعوة جديدة.",
    },
  };
  const STATES = new Set(["disabled", "steam-missing", "context-blocked", "idle", "network-starting",
    "waiting-lan", "hosting", "joining", "launching", "joined", "peer-closed", "closing", "error"]);
  const PEER_STATES = new Set(["invited", "connecting", "connected", "closed", "revoked"]);
  const RELAY_STATES = new Set(["unknown", "checking", "available", "unavailable"]);
  const ERRORS = Object.freeze({
    "steamworks-release-blocked": "disabled", "steam-service-stale": "changed", "steam-service-busy": "busy",
    "steam-context-unavailable": "context", "steam-command-failed": "error", "steam-invite-expired": "inviteExpired",
    "steam-friend-unavailable": "friendUnavailable", "steam-room-state": "unavailable", "steam-game-version": "profileHelp",
    "steam-game-mode": "gameMode", "steam-game-not-running": "hostHelp", "steam-game-ambiguous": "singleGame",
    "steam-game-not-owned": "restartHere", "steam-game-log-unavailable": "restartHere", "steam-game-path-redirected": "gameUnavailable",
    "steam-game-ended": "gameEnded", "steam-guest-already-running": "closeGuest", "steam-guest-connection-lost": "peerClosed",
    "steam-quick-play-unavailable": "repairGame", "steam-game-launch-failed": "launchFailed",
    "steam-game-login-timeout": "loginTimeout",
  });
  const id = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value) ? value : null;
  const token = value => typeof value === "string" && /^[A-Za-z0-9_-]{20,128}$/.test(value) ? value : null;
  const plain = value => typeof value === "string"
    ? Array.from(value.replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, "")).slice(0, 128).join("").trim() : "";
  const esc = value => String(value).replace(/[&<>"']/g,
    char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
  const runtimeAvailable = () => typeof state !== "undefined" && state?.steam?.runtimeAvailable === true;

  function createController(options = {}) {
    const action = options.action || ((name, data) => act(name, data));
    const available = options.available || runtimeAvailable;
    const language = options.language || (() => root.BlockHarborI18n?.language || "ru");
    const now = options.now || Date.now;
    const startTimer = options.setTimeout || setTimeout, stopTimer = options.clearTimeout || clearTimeout;
    const timeout = Number.isSafeInteger(options.timeout) && options.timeout > 0 ? Math.min(options.timeout, 15000) : 15000;
    const afterAction = options.afterAction || (() => {if (typeof schedulePoll === "function") schedulePoll();});
    let model = null, profile = null, host = null, pending = null, uncertain = false, invalid = false;
    let selectedFriend = null, serial = 0, nextKey = 0, lastMarkup = "";
    const keys = new Map(), expiries = new Map();
    const t = key => TRANSLATIONS[language()]?.[key] || root.BlockHarborI18n?.text(TEXT[key]) || TEXT[key];
    const keyFor = (type, value) => {
      const identity = type + ":" + value;
      if (!keys.has(identity)) keys.set(identity, ++nextKey);
      return keys.get(identity);
    };

    function normalize(raw) {
      if (!raw || typeof raw !== "object" || Array.isArray(raw) || !STATES.has(raw.state)
          || !Number.isSafeInteger(raw.revision) || raw.revision < 0 || !id(raw.sessionGeneration)
          || !["none", "host", "guest"].includes(raw.role)) return null;
      const groups = [["friends", 256], ["invites", 8], ["peers", 8]];
      for (const [name, maximum] of groups)
        if (raw[name] !== undefined && (!Array.isArray(raw[name]) || raw[name].length > maximum)) return null;
      const result = {state: raw.state, revision: raw.revision, sessionGeneration: raw.sessionGeneration,
        role: raw.role, contextReady: raw.contextReady === true, profileName: plain(raw.profileName),
        relayStatus: RELAY_STATES.has(raw.relayStatus) ? raw.relayStatus : "unknown",
        error: Object.hasOwn(ERRORS, raw.error) ? ERRORS[raw.error] : raw.error ? "error" : null,
        friends: [], invites: [], peers: []};
      for (const flag of ["canHost", "canRefreshFriends", "canAccept", "canReconnect", "canClose"])
        result[flag] = raw[flag] === true;
      for (const [name] of groups) {
        const seen = new Set();
        for (const row of raw[name] || []) {
          const ref = row && typeof row === "object" && !Array.isArray(row) && (name === "invites" ? token(row.token) : id(row.id));
          if (!ref || seen.has(ref)) return null;
          seen.add(ref);
          const item = {ref, name: plain(name === "invites" ? row.fromName : row.name)};
          if (name === "friends") item.allowed = row.canInvite === true;
          if (name === "peers") {
            item.allowed = row.canRevoke === true;
            item.state = PEER_STATES.has(row.state) ? row.state : "connecting";
          }
          if (name === "invites") {
            if (!Number.isSafeInteger(row.expiresInSeconds) || row.expiresInSeconds < 0 || row.expiresInSeconds > 3600) return null;
            item.allowed = row.canAccept === true;
            item.ttl = row.expiresInSeconds;
          }
          result[name].push(item);
        }
      }
      return result;
    }

    function receive(raw, context, repaint = true) {
      if (context && Object.hasOwn(context, "profile")) {
        const value = context.profile;
        profile = value && id(value.id) ? {id: value.id, name: plain(value.name), version: value.version, loader: value.loader} : null;
      }
      const next = normalize(raw);
      if (!next) { invalid = true; if (repaint) paint(); return false; }
      // An earlier, valid action acknowledgement may arrive after a newer poll.
      // It still acknowledges the action, but cannot roll the room state back.
      if (model && next.revision < model.revision) {if (repaint) paint(); return true;}
      if (model && next.revision === model.revision && next.sessionGeneration !== model.sessionGeneration) {
        invalid = true;
        if (repaint) paint();
        return false;
      }
      const identities = new Set(), currentInvites = new Set();
      if (model && next.sessionGeneration !== model.sessionGeneration) {keys.clear(); expiries.clear(); selectedFriend = null;}
      for (const group of ["friends", "invites", "peers"]) for (const row of next[group]) {
        identities.add(group + ":" + row.ref);
        row.key = keyFor(group, row.ref);
        if (group === "invites") {
          currentInvites.add(row.ref);
          row.expires = Math.min(expiries.get(row.ref) ?? Infinity, now() + row.ttl * 1000);
          expiries.set(row.ref, row.expires);
          delete row.ttl;
        }
      }
      for (const key of keys.keys()) if (!identities.has(key)) keys.delete(key);
      for (const ref of expiries.keys()) if (!currentInvites.has(ref)) expiries.delete(ref);
      model = next;
      invalid = false;
      if (!model.friends.some(row => row.key === selectedFriend)) selectedFriend = null;
      if (repaint) paint();
      return true;
    }

    const compatible = () => profile?.version === "1.21.1" && profile?.loader === "vanilla";
    const usable = () => available() && model && !invalid && model.state !== "disabled";
    const canMutate = () => usable() && !pending && !uncertain;
    const guestIdle = () => model?.role === "none" && ["idle", "peer-closed", "context-blocked", "error"].includes(model.state);
    const alive = row => row.expires > now();
    const button = (name, label, enabled, key = null, extra = "") =>
      '<button type="button" class="btn ' + extra + '" data-steam-action="' + name + '"' +
      (key === null ? "" : ' data-steam-key="' + key + '"') + (enabled ? "" : " disabled") + '>' + esc(t(label)) + '</button>';
    const person = (row, fallback) => '<bdi>' + esc(row.name || t(fallback)) + '</bdi>';

    function statusText() {
      if (!available() || model?.state === "disabled") return t("disabled");
      if (invalid || !model) return t("unavailable");
      if (model.error) return t(model.error);
      const labels = {"steam-missing": "missing", "context-blocked": "context", idle: model.contextReady ? "ready" : "idle",
        "network-starting": "starting", "waiting-lan": "lan", hosting: "hosting", joining: "joining",
        launching: "launching", joined: "joined", "peer-closed": "peerClosed", closing: "closing", error: "error"};
      return t(labels[model.state]);
    }

    function markup(inner = false) {
      const enabled = canMutate(), friend = model?.friends.find(row => row.key === selectedFriend);
      let body = '<section class="panel steam-room-status"><h2 id="steamRoomTitle">' + esc(t("title")) + '</h2>' +
        '<p role="status" aria-live="polite">' + esc(statusText()) + '</p>' +
        (usable() ? '<p class="note" data-steam-relay>' + esc(t({unknown: "relayUnknown", checking: "relayChecking", available: "relayAvailable", unavailable: "relayUnavailable"}[model.relayStatus])) + '</p>' : "") +
        (uncertain ? '<p class="note steam-room-error" role="alert">' + esc(t("uncertain")) + '</p>' : "") +
        '<div class="actions">';
      if (usable() && model.canRefreshFriends)
        body += button("friends", model.contextReady ? "refreshFriends" : "connect", enabled);
      if (usable() && ["steam-missing", "context-blocked"].includes(model.state))
        body += button("openSteam", "openSteam", !pending);
      if (available()) body += button("refresh", "refresh", !pending);
      if (usable() && model.canClose) body += button("close", model.role === "guest" ? "leave" : "close", enabled);
      body += '</div></section>';
      if (usable()) {
        if (guestIdle()) body += '<section class="panel steam-room-host"><h3>' + esc(t("host")) + '</h3>' +
          (profile ? '<p><bdi>' + esc(profile.name) + '</bdi></p>' : "") + '<p class="note">' + esc(t(compatible() ? "hostHelp" : "profileHelp")) + '</p>' +
          '<div class="actions">' + button("host", "host", enabled && model.contextReady && model.canHost && compatible(), null, "main") + '</div></section>';
        if (model.role === "host" && model.state === "hosting") {
          body += '<section class="panel steam-room-friends"><h3>' + esc(t("friends")) + '</h3>';
          if (!model.friends.length) body += '<p class="note">' + esc(t("emptyFriends")) + '</p>';
          else body += '<label for="steamRoomFriend">' + esc(t("chooseFriend")) + '</label><select id="steamRoomFriend" class="field" data-steam-control="friend"' + (!enabled ? " disabled" : "") + '><option value="">' + esc(t("chooseFriend")) + '</option>' +
            model.friends.map(row => '<option value="' + row.key + '"' + (row.key === selectedFriend ? ' selected' : '') + (!row.allowed ? ' disabled' : '') + '>' + esc(row.name || t("friend")) + '</option>').join("") + '</select>' +
            '<div class="actions">' + button("invite", "invite", enabled && Boolean(friend?.allowed), null, "main") + '</div>';
          body += '</section><section class="panel steam-room-peers"><h3>' + esc(t("peers")) + '</h3>' +
            (model.peers.length ? '<ul class="steam-room-list">' + model.peers.map(row => '<li><div><strong>' + person(row, "peer") + '</strong><span class="note">' + esc(t(row.state)) + '</span></div>' +
              button("revoke", "revoke", enabled && row.allowed, row.key) + '</li>').join("") + '</ul>' : '<p class="note">' + esc(t("emptyPeers")) + '</p>') + '</section>';
        }
        body += '<section class="panel steam-room-invitations"><h3>' + esc(t("invitations")) + '</h3>' +
          (model.invites.length ? '<ul class="steam-room-list">' + model.invites.map(row => {
            const live = alive(row), accept = enabled && model.contextReady && guestIdle() && compatible() && model.canAccept && row.allowed && live;
            return '<li><div><strong>' + person(row, "friend") + '</strong>' + (!live ? '<span class="note">' + esc(t("expired")) + '</span>' : "") + '</div><div class="actions">' +
              (model.state === "peer-closed" && model.canReconnect
                ? button("rejoin", "reconnect", accept, row.key, "main")
                : button("accept", "accept", accept, row.key, "main")) + button("dismiss", "dismiss", enabled, row.key) + '</div></li>';
          }).join("") + '</ul>' : '<p class="note">' + esc(t("emptyInvites")) + '</p>') + '</section>';
      }
      return inner ? body : '<div class="steam-room" data-steam-room aria-labelledby="steamRoomTitle" aria-busy="' + Boolean(pending) + '">' + body + '</div>';
    }

    function paint() {
      if (!host?.isConnected) return;
      const html = markup(true);
      host.setAttribute("aria-busy", String(Boolean(pending)));
      if (html === lastMarkup) return;
      const active = host.ownerDocument?.activeElement;
      const focus = active && host.contains(active) ? {action: active.dataset.steamAction, key: active.dataset.steamKey, control: active.dataset.steamControl} : null;
      host.innerHTML = html;
      lastMarkup = html;
      if (focus) {
        const selector = focus.control === "friend" ? '[data-steam-control="friend"]'
          : focus.action && /^[A-Za-z]+$/.test(focus.action)
            ? '[data-steam-action="' + focus.action + '"]' + (focus.key && /^\d+$/.test(focus.key) ? '[data-steam-key="' + focus.key + '"]' : '') : null;
        if (selector) host.querySelector(selector)?.focus({preventScroll: true});
      }
    }

    async function dispatch(name, rowKey = null) {
      if (pending || !available()) return false;
      const row = (group) => model?.[group].find(item => item.key === rowKey);
      const guard = model ? {expectedRevision: model.revision, sessionGeneration: model.sessionGeneration} : {};
      let command, payload;
      if (name === "refresh") {command = "steamState"; payload = {};}
      else if (name === "openSteam" && usable() && ["steam-missing", "context-blocked"].includes(model.state)) {command = "openSteam"; payload = {};}
      else {
        if (!canMutate()) return false;
        payload = {...guard};
        if (name === "friends" && model.canRefreshFriends) command = "steamFriends";
        else if (name === "host" && guestIdle() && model.contextReady && model.canHost && compatible()) {command = "steamHost"; payload.id = profile.id;}
        else if (name === "invite" && model.state === "hosting" && model.role === "host") {
          const friend = model.friends.find(item => item.key === selectedFriend);
          if (!friend?.allowed) return false;
          command = "steamInvite"; payload.friendId = friend.ref;
        } else if (["accept", "rejoin", "dismiss"].includes(name)) {
          const invite = row("invites");
          if (!invite) return false;
          if (name !== "dismiss" && (!guestIdle() || !model.contextReady || !compatible() || !model.canAccept || !invite.allowed || !alive(invite))) {paint(); return false;}
          if (name === "rejoin" && (model.state !== "peer-closed" || !model.canReconnect)) return false;
          command = name === "dismiss" ? "steamDismiss" : name === "rejoin" ? "steamRejoin" : "steamAccept";
          payload.token = invite.ref;
          if (name !== "dismiss") payload.id = profile.id;
        } else if (name === "revoke" && model.state === "hosting" && model.role === "host" && row("peers")?.allowed) {
          command = "steamRevoke"; payload.peerId = row("peers").ref;
        } else if (name === "close" && model.canClose) command = "steamClose";
        else return false;
      }
      const ticket = ++serial;
      pending = ticket;
      paint();
      let timer;
      try {
        const result = await Promise.race([Promise.resolve().then(() => action(command, payload)),
          new Promise((_, reject) => {timer = startTimer(() => reject(new Error("Steam UI acknowledgement timeout")), timeout);})]);
        if (pending !== ticket) return false;
        if (result?.ok !== true || command !== "openSteam" && !receive(result.room, null, false)) throw new Error("Invalid Steam UI response");
        if (command === "steamState") uncertain = false;
        return true;
      } catch {
        // Never echo transport/helper exceptions, credentials or room tokens.
        // A lost acknowledgement is resolved by reading state, not by replaying.
        uncertain = true;
        return false;
      } finally {
        stopTimer(timer);
        if (pending === ticket) pending = null;
        paint();
        afterAction();
      }
    }

    function click(event) {
      const target = event.target.closest?.("[data-steam-action]");
      if (!target || !host?.contains(target) || target.disabled) return;
      const key = target.dataset.steamKey;
      if (key !== undefined && !/^\d+$/.test(key)) return;
      void dispatch(target.dataset.steamAction, key === undefined ? null : Number(key));
    }
    function change(event) {
      const target = event.target;
      if (!host?.contains(target) || target.dataset.steamControl !== "friend" || !canMutate()) return;
      const key = /^\d+$/.test(target.value) ? Number(target.value) : null;
      selectedFriend = model.friends.some(row => row.key === key && row.allowed) ? key : null;
      paint();
    }
    function mount(next = root.document?.querySelector("[data-steam-room]")) {
      if (host !== next) {
        host?.removeEventListener("click", click);
        host?.removeEventListener("change", change);
        host = next || null;
        lastMarkup = "";
        host?.addEventListener("click", click);
        host?.addEventListener("change", change);
      }
      paint();
    }
    return Object.freeze({render(raw, context) {receive(raw, context, false); return markup();},
      observe: receive, mount, dispatch, unmount() {mount(null);},
      isActive: () => Boolean(available() && (pending || model?.contextReady || ["network-starting", "waiting-lan", "joining", "launching", "closing"].includes(model?.state)))});
  }

  let controller;
  const current = () => controller || (controller = createController());
  return Object.freeze({createController, messages: TEXT, translations: TRANSLATIONS,
    render: (snapshot, context) => current().render(snapshot, context),
    observe: (snapshot, context) => current().observe(snapshot, context),
    isActive: () => controller?.isActive() || false,
    mount: () => current().mount(), unmount: () => current().unmount()});
});
