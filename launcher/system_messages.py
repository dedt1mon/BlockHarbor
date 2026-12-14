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
    "Выбери совпадающую сборку из актуального поиска.": {"en":"Choose a matching instance from the current search.","de":"Wähle eine passende Instanz aus der aktuellen Suche.","es":"Elige una instancia coincidente de la búsqueda actual.","fr":"Choisis une instance correspondante dans la recherche actuelle.","pt-BR":"Escolha uma instância correspondente na busca atual.","pl":"Wybierz zgodną instancję z bieżącego wyszukiwania.","zh-CN":"请从当前搜索中选择匹配的实例。","ja":"現在の検索結果から一致するインスタンスを選択してください。","ar":"اختر نسخة مطابقة من البحث الحالي."},
    "Выбери способ подготовки сборки.": {"en":"Choose how to prepare the instance.","de":"Wähle, wie die Instanz vorbereitet werden soll.","es":"Elige cómo preparar la instancia.","fr":"Choisis comment préparer l’instance.","pt-BR":"Escolha como preparar a instância.","pl":"Wybierz sposób przygotowania instancji.","zh-CN":"请选择实例准备方式。","ja":"インスタンスの準備方法を選択してください。","ar":"اختر طريقة تجهيز النسخة."},
    "Выбери файлы из актуального описания передачи.": {"en":"Choose files from the current transfer description.","de":"Wähle Dateien aus der aktuellen Übertragungsbeschreibung.","es":"Elige archivos de la descripción actual de la transferencia.","fr":"Choisis les fichiers de la description actuelle du transfert.","pt-BR":"Escolha arquivos da descrição atual da transferência.","pl":"Wybierz pliki z bieżącego opisu transferu.","zh-CN":"请从当前传输描述中选择文件。","ja":"現在の転送内容からファイルを選択してください。","ar":"اختر الملفات من وصف النقل الحالي."},
    "Для этого описания уже принята другая подготовка.": {"en":"A different preparation has already been accepted for this description.","de":"Für diese Beschreibung wurde bereits eine andere Vorbereitung angenommen.","es":"Ya se ha aceptado otra preparación para esta descripción.","fr":"Une autre préparation a déjà été acceptée pour cette description.","pt-BR":"Outra preparação já foi aceita para esta descrição.","pl":"Dla tego opisu przyjęto już inne przygotowanie.","zh-CN":"此描述已接受另一项准备任务。","ja":"この説明では別の準備がすでに受け付けられています。","ar":"تم قبول تجهيز آخر لهذا الوصف بالفعل."},
    "Достигнут лимит объёма сохранённых получений.": {"en":"The storage limit for retained transfers has been reached.","de":"Das Speicherlimit für gespeicherte Übertragungen wurde erreicht.","es":"Se ha alcanzado el límite de almacenamiento de las transferencias conservadas.","fr":"La limite de stockage des transferts conservés est atteinte.","pt-BR":"O limite de armazenamento das transferências mantidas foi atingido.","pl":"Osiągnięto limit rozmiaru zachowanych transferów.","zh-CN":"已达到保留传输的存储空间上限。","ja":"保存された転送データの容量上限に達しました。","ar":"تم بلوغ حد مساحة عمليات الاستلام المحفوظة."},
    "Достигнут лимит сохранённых получений.": {"en":"The limit for retained transfers has been reached.","de":"Das Limit gespeicherter Übertragungen wurde erreicht.","es":"Se ha alcanzado el límite de transferencias conservadas.","fr":"Le nombre maximal de transferts conservés est atteint.","pt-BR":"O limite de transferências mantidas foi atingido.","pl":"Osiągnięto limit zachowanych transferów.","zh-CN":"已达到保留传输的数量上限。","ja":"保存された転送の件数上限に達しました。","ar":"تم بلوغ الحد الأقصى لعمليات الاستلام المحفوظة."},
    "Достигнут лимит сохранённых участников обмена.": {"en":"The limit for retained exchange participants has been reached.","de":"Das Limit gespeicherter Austauschteilnehmer wurde erreicht.","es":"Se ha alcanzado el límite de participantes de intercambio guardados.","fr":"Le nombre maximal de participants d’échange enregistrés est atteint.","pt-BR":"O limite de participantes de troca salvos foi atingido.","pl":"Osiągnięto limit zapisanych uczestników wymiany.","zh-CN":"已达到保存的交换参与者数量上限。","ja":"保存された共有参加者の上限に達しました。","ar":"تم بلوغ الحد الأقصى لمشاركي التبادل المحفوظين."},
    "Комната или разрешение изменились. Обнови список и выбери их снова.": {"en":"The room or permission changed. Refresh the list and select them again.","de":"Der Raum oder die Erlaubnis hat sich geändert. Aktualisiere die Liste und wähle erneut.","es":"La sala o el permiso han cambiado. Actualiza la lista y vuelve a seleccionarlos.","fr":"Le salon ou l’autorisation a changé. Actualise la liste et sélectionne-les à nouveau.","pt-BR":"A sala ou a permissão mudou. Atualize a lista e selecione novamente.","pl":"Pokój lub zgoda uległy zmianie. Odśwież listę i wybierz je ponownie.","zh-CN":"房间或权限已更改。请刷新列表并重新选择。","ja":"ルームまたは許可が変更されました。一覧を更新して選び直してください。","ar":"تغيّرت الغرفة أو الإذن. حدّث القائمة واخترهما مجددًا."},
    "Мир или состав выбранного запуска изменился либо больше не подтверждён. Обнови список и разрешение передачи.": {"en":"The selected launch's world or contents changed or are no longer confirmed. Refresh the list and transfer permission.","de":"Die Welt oder der Inhalt des gewählten Starts hat sich geändert oder ist nicht mehr bestätigt. Aktualisiere die Liste und die Übertragungserlaubnis.","es":"El mundo o el contenido del inicio seleccionado cambió o ya no está confirmado. Actualiza la lista y el permiso de transferencia.","fr":"Le monde ou le contenu du lancement sélectionné a changé ou n’est plus confirmé. Actualise la liste et l’autorisation de transfert.","pt-BR":"O mundo ou o conteúdo da execução selecionada mudou ou não está mais confirmado. Atualize a lista e a permissão de transferência.","pl":"Świat lub zawartość wybranego uruchomienia zmieniły się albo nie są już potwierdzone. Odśwież listę i zgodę na transfer.","zh-CN":"所选启动的世界或内容已更改，或已无法确认。请刷新列表和传输授权。","ja":"選択した起動のワールドまたは内容が変更されたか、確認できなくなりました。一覧と転送許可を更新してください。","ar":"تغيّر العالم أو محتوى التشغيل المحدد أو لم يعد مؤكّدًا. حدّث القائمة وإذن النقل."},
    "Не удалось подтвердить результат обмена.": {"en":"Could not confirm the exchange result.","de":"Das Austauschergebnis konnte nicht bestätigt werden.","es":"No se pudo confirmar el resultado del intercambio.","fr":"Impossible de confirmer le résultat de l’échange.","pt-BR":"Não foi possível confirmar o resultado da troca.","pl":"Nie udało się potwierdzić wyniku wymiany.","zh-CN":"无法确认交换结果。","ja":"共有の結果を確認できませんでした。","ar":"تعذر تأكيد نتيجة التبادل."},
    "Некорректный запрос обмена.": {"en":"Invalid exchange request.","de":"Ungültige Austauschanfrage.","es":"Solicitud de intercambio no válida.","fr":"Demande d’échange invalide.","pt-BR":"Solicitação de troca inválida.","pl":"Nieprawidłowe żądanie wymiany.","zh-CN":"交换请求无效。","ja":"共有リクエストが無効です。","ar":"طلب التبادل غير صالح."},
    "Некорректный идентификатор обмена.": {"en":"Invalid exchange identifier.","de":"Ungültige Austauschkennung.","es":"Identificador de intercambio no válido.","fr":"Identifiant d’échange invalide.","pt-BR":"Identificador de troca inválido.","pl":"Nieprawidłowy identyfikator wymiany.","zh-CN":"交换标识符无效。","ja":"共有識別子が無効です。","ar":"معرّف التبادل غير صالح."},
    "Обмен комнат доступен в development-сборке.": {"en":"Room exchange is available in the development build.","de":"Raumaustausch ist in der development-Version verfügbar.","es":"El intercambio de salas está disponible en la versión development.","fr":"L’échange de salons est disponible dans la version development.","pt-BR":"A troca de salas está disponível na versão development.","pl":"Wymiana pokojów jest dostępna w wersji development.","zh-CN":"房间交换功能可在 development 版本中使用。","ja":"ルームの共有は development ビルドで利用できます。","ar":"تبادل الغرف متاح في إصدار development."},
    "Обмен остановлен. Проверенные файлы сохранены.": {"en":"Exchange stopped. Verified files have been retained.","de":"Austausch gestoppt. Geprüfte Dateien bleiben erhalten.","es":"Intercambio detenido. Los archivos verificados se conservan.","fr":"Échange arrêté. Les fichiers vérifiés sont conservés.","pt-BR":"Troca interrompida. Os arquivos verificados foram mantidos.","pl":"Wymiana zatrzymana. Zweryfikowane pliki zachowano.","zh-CN":"交换已停止。已验证的文件已保留。","ja":"共有を停止しました。検証済みのファイルは保持されます。","ar":"توقف التبادل. تم الاحتفاظ بالملفات المتحقق منها."},
    "Обмен с участником сейчас недоступен. Сохранённые файлы оставлены на месте.": {"en":"Exchange with this participant is currently unavailable. Retained files have been left in place.","de":"Der Austausch mit diesem Teilnehmer ist derzeit nicht verfügbar. Gespeicherte Dateien bleiben unverändert.","es":"El intercambio con este participante no está disponible ahora. Los archivos guardados permanecen intactos.","fr":"L’échange avec ce participant est actuellement indisponible. Les fichiers conservés restent en place.","pt-BR":"A troca com este participante está indisponível no momento. Os arquivos salvos foram mantidos.","pl":"Wymiana z tym uczestnikiem jest teraz niedostępna. Zapisane pliki pozostawiono na miejscu.","zh-CN":"当前无法与此参与者交换。已保存的文件保持原位。","ja":"現在この参加者とは共有できません。保存済みのファイルはそのまま残ります。","ar":"التبادل مع هذا المشارك غير متاح حاليًا. تُركت الملفات المحفوظة في مكانها."},
    "Описание обмена устарело.": {"en":"The exchange description is out of date.","de":"Die Austauschbeschreibung ist veraltet.","es":"La descripción del intercambio está desactualizada.","fr":"La description de l’échange est périmée.","pt-BR":"A descrição da troca está desatualizada.","pl":"Opis wymiany jest nieaktualny.","zh-CN":"交换描述已过期。","ja":"共有の説明が古くなっています。","ar":"وصف التبادل قديم."},
    "Описание получаемой сборки не подтверждено.": {"en":"The description of the incoming instance is not confirmed.","de":"Die Beschreibung der zu empfangenden Instanz ist nicht bestätigt.","es":"La descripción de la instancia recibida no está confirmada.","fr":"La description de l’instance à recevoir n’est pas confirmée.","pt-BR":"A descrição da instância a receber não está confirmada.","pl":"Opis odbieranej instancji nie jest potwierdzony.","zh-CN":"尚未确认待接收实例的描述。","ja":"受信するインスタンスの説明は未確認です。","ar":"وصف النسخة المراد استلامها غير مؤكّد."},
    "Подтверди разрешения на получение файлов.": {"en":"Confirm the file receiving permissions.","de":"Bestätige die Erlaubnisse zum Dateiempfang.","es":"Confirma los permisos para recibir archivos.","fr":"Confirme les autorisations de réception des fichiers.","pt-BR":"Confirme as permissões para receber arquivos.","pl":"Potwierdź zgody na odbieranie plików.","zh-CN":"请确认文件接收权限。","ja":"ファイルの受信許可を確認してください。","ar":"أكّد أذونات استلام الملفات."},
    "Получение отменено. Проверенные файлы и личные сборки сохранены.": {"en":"Receiving cancelled. Verified files and personal instances are retained.","de":"Empfang abgebrochen. Geprüfte Dateien und persönliche Instanzen bleiben erhalten.","es":"Recepción cancelada. Los archivos verificados y las instancias personales se conservan.","fr":"Réception annulée. Les fichiers vérifiés et les instances personnelles sont conservés.","pt-BR":"Recebimento cancelado. Os arquivos verificados e as instâncias pessoais foram mantidos.","pl":"Odbieranie anulowano. Zweryfikowane pliki i osobiste instancje zachowano.","zh-CN":"接收已取消。已验证的文件和个人实例已保留。","ja":"受信をキャンセルしました。検証済みのファイルと個人のインスタンスは保持されます。","ar":"تم إلغاء الاستلام. حُفظت الملفات المتحقق منها والنسخ الشخصية."},
    "Получение прервано. Проверенные файлы сохранены; его можно продолжить.": {"en":"Receiving was interrupted. Verified files are retained; receiving can be resumed.","de":"Der Empfang wurde unterbrochen. Geprüfte Dateien bleiben erhalten; der Empfang kann fortgesetzt werden.","es":"La recepción se interrumpió. Los archivos verificados se conservan; se puede reanudar.","fr":"La réception a été interrompue. Les fichiers vérifiés sont conservés ; la réception peut reprendre.","pt-BR":"O recebimento foi interrompido. Os arquivos verificados foram mantidos; é possível retomar.","pl":"Odbieranie przerwano. Zweryfikowane pliki zachowano; można wznowić odbieranie.","zh-CN":"接收已中断。已验证的文件已保留，可以继续接收。","ja":"受信が中断されました。検証済みのファイルは保持されており、受信を再開できます。","ar":"توقف الاستلام. حُفظت الملفات المتحقق منها ويمكن استئنافه."},
    "Принятое описание изменилось. Повтори поиск.": {"en":"The accepted description changed. Search again.","de":"Die angenommene Beschreibung hat sich geändert. Suche erneut.","es":"La descripción aceptada cambió. Repite la búsqueda.","fr":"La description acceptée a changé. Relance la recherche.","pt-BR":"A descrição aceita mudou. Repita a busca.","pl":"Przyjęty opis zmienił się. Powtórz wyszukiwanie.","zh-CN":"已接受的描述已更改。请重新搜索。","ja":"受け入れた説明が変更されました。検索し直してください。","ar":"تغيّر الوصف المقبول. أعد البحث."},
    "Результат поиска комнаты устарел. Повтори поиск.": {"en":"The room search result is out of date. Search again.","de":"Das Suchergebnis für den Raum ist veraltet. Suche erneut.","es":"El resultado de búsqueda de la sala está desactualizado. Repite la búsqueda.","fr":"Le résultat de recherche du salon est périmé. Relance la recherche.","pt-BR":"O resultado da busca da sala está desatualizado. Repita a busca.","pl":"Wynik wyszukiwania pokoju jest nieaktualny. Powtórz wyszukiwanie.","zh-CN":"房间搜索结果已过期。请重新搜索。","ja":"ルームの検索結果が古くなっています。検索し直してください。","ar":"نتيجة البحث عن الغرفة قديمة. أعد البحث."},
    "Самостоятельный транспорт комнат пока не подтверждён.": {"en":"A standalone room transport is not yet confirmed.","de":"Ein eigenständiger Raumtransport ist noch nicht bestätigt.","es":"Todavía no se ha confirmado un transporte independiente de salas.","fr":"Un transport autonome pour les salons n’est pas encore confirmé.","pt-BR":"Um transporte independente de salas ainda não foi confirmado.","pl":"Samodzielny transport pokojów nie został jeszcze potwierdzony.","zh-CN":"尚未确认独立的房间传输通道。","ja":"ルーム用の独立した通信経路はまだ確認されていません。","ar":"لم يتم تأكيد وسيلة نقل مستقلة للغرف بعد."},
    "Состояние обмена обновлено.": {"en":"Exchange state updated.","de":"Austauschstatus aktualisiert.","es":"Estado del intercambio actualizado.","fr":"État de l’échange actualisé.","pt-BR":"Estado da troca atualizado.","pl":"Stan wymiany zaktualizowany.","zh-CN":"交换状态已更新。","ja":"共有の状態を更新しました。","ar":"تم تحديث حالة التبادل."},
    "Сохранённые данные получения изменились. Они оставлены без удаления.": {"en":"Retained receive data changed. It has been left in place without deletion.","de":"Gespeicherte Empfangsdaten haben sich geändert. Sie wurden nicht gelöscht.","es":"Los datos de recepción guardados cambiaron. Se han conservado sin eliminarlos.","fr":"Les données de réception conservées ont changé. Elles sont laissées en place sans suppression.","pt-BR":"Os dados de recebimento salvos mudaram. Foram mantidos sem exclusão.","pl":"Zapisane dane odbioru zmieniły się. Pozostawiono je bez usuwania.","zh-CN":"已保存的接收数据已更改。数据已保留，未删除。","ja":"保存済みの受信データが変更されました。削除せずそのまま残しています。","ar":"تغيّرت بيانات الاستلام المحفوظة. تُركت في مكانها دون حذف."},
    "Укажи название отдельной сборки.": {"en":"Enter a name for the separate instance.","de":"Gib einen Namen für die separate Instanz ein.","es":"Indica un nombre para la instancia independiente.","fr":"Saisis le nom de l’instance séparée.","pt-BR":"Informe um nome para a instância separada.","pl":"Podaj nazwę osobnej instancji.","zh-CN":"请为独立实例命名。","ja":"別のインスタンスの名前を入力してください。","ar":"أدخل اسمًا للنسخة المنفصلة."},
    "Изменённые настройки запуска сохранены в папке сборки: .blockharbor-config-backups.": {
        "en": "Changed launch settings were saved in the instance folder: .blockharbor-config-backups.",
        "de": "Geänderte Starteinstellungen wurden im Instanzordner gespeichert: .blockharbor-config-backups.",
        "es": "La configuración modificada se guardó en la carpeta de la instancia: .blockharbor-config-backups.",
        "fr": "Les paramètres modifiés ont été enregistrés dans le dossier de l’instance : .blockharbor-config-backups.",
        "pt-BR": "As configurações alteradas foram salvas na pasta da instância: .blockharbor-config-backups.",
        "pl": "Zmienione ustawienia uruchomienia zapisano w folderze instancji: .blockharbor-config-backups.",
        "zh-CN": "修改后的启动设置已保存在实例文件夹中：.blockharbor-config-backups。",
        "ja": "変更した起動設定をインスタンスのフォルダーに保存しました：.blockharbor-config-backups。",
        "ar": "حُفظت إعدادات التشغيل المعدّلة في مجلد التجميعة: .blockharbor-config-backups."
    },
    "Не удалось подтвердить наблюдатель мира этого запуска.": {
        "en": "Could not verify the world observer for this launch.",
        "de": "Die Weltbeobachtung für diesen Start konnte nicht bestätigt werden.",
        "es": "No se pudo verificar el observador del mundo de este inicio.",
        "fr": "Impossible de vérifier l’observateur du monde pour ce lancement.",
        "pt-BR": "Não foi possível verificar o observador do mundo desta execução.",
        "pl": "Nie udało się zweryfikować obserwatora świata dla tego uruchomienia.",
        "zh-CN": "无法验证此次启动的世界观测组件。",
        "ja": "この起動のワールド監視機能を検証できませんでした。",
        "ar": "تعذّر التحقق من مراقب العالم لهذا التشغيل."
    },
    "Некорректный выбор наблюдения локального мира.": {
        "en": "Invalid local world observation setting.",
        "de": "Ungültige Einstellung für die Beobachtung der lokalen Welt.",
        "es": "La opción de observación del mundo local no es válida.",
        "fr": "Le paramètre d’observation du monde local est invalide.",
        "pt-BR": "A opção de observação do mundo local é inválida.",
        "pl": "Nieprawidłowe ustawienie obserwacji świata lokalnego.",
        "zh-CN": "本地世界观测设置无效。",
        "ja": "ローカルワールドの監視設定が無効です。",
        "ar": "إعداد مراقبة العالم المحلي غير صالح."
    },
    "Ревизия библиотек запуска: наблюдатель мира превышает лимит ревизии.": {
        "en": "Launch library revision: the world observer exceeds the revision limit.",
        "de": "Startbibliotheksrevision: Die Weltbeobachtung überschreitet das Limit der Revision.",
        "es": "Revisión de las bibliotecas de inicio: el observador del mundo supera el límite de la revisión.",
        "fr": "Révision des bibliothèques de lancement : l’observateur du monde dépasse la limite de la révision.",
        "pt-BR": "Revisão das bibliotecas de inicialização: o observador do mundo excede o limite da revisão.",
        "pl": "Rewizja bibliotek uruchomienia: obserwator świata przekracza limit rewizji.",
        "zh-CN": "启动库修订：世界观测组件超出了修订限制。",
        "ja": "起動ライブラリのリビジョン：ワールド監視機能がリビジョンの上限を超えています。",
        "ar": "مراجعة مكتبات التشغيل: يتجاوز مراقب العالم حدّ المراجعة."
    },
    "Ревизия библиотек запуска: недостаточно места для наблюдателя мира.": {
        "en": "Launch library revision: not enough space for the world observer.",
        "de": "Startbibliotheksrevision: Nicht genügend Speicherplatz für die Weltbeobachtung.",
        "es": "Revisión de las bibliotecas de inicio: no hay espacio suficiente para el observador del mundo.",
        "fr": "Révision des bibliothèques de lancement : espace insuffisant pour l’observateur du monde.",
        "pt-BR": "Revisão das bibliotecas de inicialização: não há espaço suficiente para o observador do mundo.",
        "pl": "Rewizja bibliotek uruchomienia: za mało miejsca dla obserwatora świata.",
        "zh-CN": "启动库修订：没有足够空间容纳世界观测组件。",
        "ja": "起動ライブラリのリビジョン：ワールド監視機能に必要な空き容量がありません。",
        "ar": "مراجعة مكتبات التشغيل: لا توجد مساحة كافية لمراقب العالم."
    },
    "Выбери действие из актуального результата поиска сборок.": {
        "en": "Choose an action from the current instance search.",
        "de": "Wähle eine Aktion aus der aktuellen Instanzsuche.",
        "es": "Elige una acción de la búsqueda actual de instancias.",
        "fr": "Choisis une action dans la recherche actuelle des instances.",
        "pt-BR": "Escolha uma ação na busca atual de instâncias.",
        "pl": "Wybierz działanie z aktualnego wyszukiwania instancji.",
        "zh-CN": "请从当前实例搜索结果中选择操作。",
        "ja": "現在のインスタンス検索結果から操作を選択してください。",
        "ar": "اختر إجراءً من نتائج البحث الحالية عن التجميعات."
    },
    "Выбери завершённую подготовку для запуска с проверкой.": {
        "en": "Choose a completed preparation for a checked launch.",
        "de": "Wähle eine abgeschlossene Vorbereitung für einen geprüften Start.",
        "es": "Elige una preparación completada para iniciar con comprobación.",
        "fr": "Choisis une préparation terminée pour un lancement avec vérification.",
        "pt-BR": "Escolha uma preparação concluída para iniciar com verificação.",
        "pl": "Wybierz ukończone przygotowanie do uruchomienia ze sprawdzeniem.",
        "zh-CN": "请选择已完成的准备任务以进行校验启动。",
        "ja": "確認付きで起動するには、完了した準備を選択してください。",
        "ar": "اختر تحضيرًا مكتملًا للتشغيل مع التحقق."
    },
    "Выбери совпадающую сборку из актуального результата поиска.": {
        "en": "Choose a matching instance from the current search result.",
        "de": "Wähle eine passende Instanz aus dem aktuellen Suchergebnis.",
        "es": "Elige una instancia coincidente del resultado de búsqueda actual.",
        "fr": "Choisis une instance correspondante dans le résultat de recherche actuel.",
        "pt-BR": "Escolha uma instância correspondente no resultado atual da busca.",
        "pl": "Wybierz zgodną instancję z aktualnego wyniku wyszukiwania.",
        "zh-CN": "请从当前搜索结果中选择匹配的实例。",
        "ja": "現在の検索結果から一致するインスタンスを選択してください。",
        "ar": "اختر تجميعة مطابقة من نتيجة البحث الحالية."
    },
    "Выбери сохранённую подготовку гостевой сборки.": {
        "en": "Choose a saved guest instance preparation.",
        "de": "Wähle eine gespeicherte Vorbereitung einer Gastinstanz.",
        "es": "Elige una preparación guardada de la instancia invitada.",
        "fr": "Choisis une préparation enregistrée de l’instance invitée.",
        "pt-BR": "Escolha uma preparação salva da instância do convidado.",
        "pl": "Wybierz zapisane przygotowanie instancji gościa.",
        "zh-CN": "请选择已保存的访客实例准备任务。",
        "ja": "保存済みのゲスト用インスタンス準備を選択してください。",
        "ar": "اختر تحضيرًا محفوظًا لتجميعة الضيف."
    },
    "Запуск гостевой сборки с проверкой предназначен для встроенного режима.": {
        "en": "Checked guest launches require the built-in launch mode.",
        "de": "Geprüfte Gaststarts erfordern den integrierten Startmodus.",
        "es": "El inicio con comprobación de la instancia invitada requiere el modo integrado.",
        "fr": "Le lancement vérifié d’une instance invitée nécessite le mode intégré.",
        "pt-BR": "O início verificado da instância do convidado exige o modo integrado.",
        "pl": "Sprawdzane uruchamianie instancji gościa wymaga trybu wbudowanego.",
        "zh-CN": "访客实例校验启动需要内置启动模式。",
        "ja": "ゲスト用インスタンスの確認付き起動には内蔵起動モードが必要です。",
        "ar": "يتطلب تشغيل تجميعة الضيف مع التحقق وضع التشغيل المدمج."
    },
    "По этому поиску уже принята другая подготовка.": {
        "en": "Another preparation has already been accepted for this search.",
        "de": "Für diese Suche wurde bereits eine andere Vorbereitung angenommen.",
        "es": "Ya se aceptó otra preparación para esta búsqueda.",
        "fr": "Une autre préparation a déjà été acceptée pour cette recherche.",
        "pt-BR": "Outra preparação já foi aceita para esta busca.",
        "pl": "Dla tego wyszukiwania przyjęto już inne przygotowanie.",
        "zh-CN": "此搜索已接受另一项准备任务。",
        "ja": "この検索では別の準備がすでに受け付けられています。",
        "ar": "تم قبول تحضير آخر لهذا البحث بالفعل."
    },
    "По этому поиску уже принята подготовка. Проверь её карточку в разделе «Друзья».": {
        "en": "A preparation has already been accepted for this search. Check its card in Friends.",
        "de": "Für diese Suche wurde bereits eine Vorbereitung angenommen. Prüfe ihre Karte unter Freunde.",
        "es": "Ya se aceptó una preparación para esta búsqueda. Revisa su tarjeta en Amigos.",
        "fr": "Une préparation a déjà été acceptée pour cette recherche. Consulte sa fiche dans Amis.",
        "pt-BR": "Uma preparação já foi aceita para esta busca. Confira o cartão em Amigos.",
        "pl": "Dla tego wyszukiwania przyjęto już przygotowanie. Sprawdź jego kartę w sekcji Znajomi.",
        "zh-CN": "此搜索已接受准备任务。请在“好友”中查看其卡片。",
        "ja": "この検索の準備はすでに受け付けられています。「フレンド」のカードを確認してください。",
        "ar": "تم قبول تحضير لهذا البحث بالفعل. تحقق من بطاقته في قسم الأصدقاء."
    },
    "По этому поиску уже создаётся отдельная копия. Проверь сборки и незавершённые копии.": {
        "en": "A separate copy has already been requested for this search. Check your instances and unfinished copies.",
        "de": "Für diese Suche wurde bereits eine separate Kopie angefordert. Prüfe deine Instanzen und unvollständigen Kopien.",
        "es": "Ya se solicitó una copia independiente para esta búsqueda. Revisa tus instancias y copias sin terminar.",
        "fr": "Une copie séparée a déjà été demandée pour cette recherche. Vérifie tes instances et copies inachevées.",
        "pt-BR": "Uma cópia separada já foi solicitada para esta busca. Confira suas instâncias e cópias inacabadas.",
        "pl": "Dla tego wyszukiwania zlecono już osobną kopię. Sprawdź instancje i niedokończone kopie.",
        "zh-CN": "此搜索已请求创建独立副本。请检查实例和未完成的副本。",
        "ja": "この検索では独立したコピーがすでに要求されています。インスタンスと未完了のコピーを確認してください。",
        "ar": "تم طلب نسخة منفصلة لهذا البحث بالفعل. تحقق من التجميعات والنسخ غير المكتملة."
    },
    "Подготовка гостевой сборки доступна в development-сборке.": {
        "en": "Guest instance preparation is available in the Development build.",
        "de": "Die Vorbereitung von Gastinstanzen ist im Development-Build verfügbar.",
        "es": "La preparación de la instancia invitada está disponible en la versión Development.",
        "fr": "La préparation d’une instance invitée est disponible dans la version Development.",
        "pt-BR": "A preparação da instância do convidado está disponível na versão Development.",
        "pl": "Przygotowanie instancji gościa jest dostępne w wersji Development.",
        "zh-CN": "访客实例准备功能在 Development 版本中可用。",
        "ja": "ゲスト用インスタンスの準備はDevelopment版で利用できます。",
        "ar": "يتوفر تحضير تجميعة الضيف في إصدار Development."
    },
    "Подготовка гостевой сборки остановлена. Её состояние сохранено в разделе «Друзья».": {
        "en": "Guest instance preparation stopped. Its state is saved in Friends.",
        "de": "Die Vorbereitung der Gastinstanz wurde angehalten. Ihr Zustand ist unter Freunde gespeichert.",
        "es": "Se detuvo la preparación de la instancia invitada. Su estado se guardó en Amigos.",
        "fr": "La préparation de l’instance invitée est arrêtée. Son état est enregistré dans Amis.",
        "pt-BR": "A preparação da instância do convidado foi interrompida. O estado está salvo em Amigos.",
        "pl": "Przygotowanie instancji gościa zatrzymano. Jego stan zapisano w sekcji Znajomi.",
        "zh-CN": "访客实例准备已停止。状态已保存在“好友”中。",
        "ja": "ゲスト用インスタンスの準備を停止しました。状態は「フレンド」に保存されています。",
        "ar": "توقف تحضير تجميعة الضيف. حُفظت حالته في قسم الأصدقاء."
    },
    "Подготовка гостевой сборки отменена. Сохранённые сборки не удалены.": {
        "en": "Guest instance preparation was cancelled. Saved instances were kept.",
        "de": "Die Vorbereitung der Gastinstanz wurde abgebrochen. Gespeicherte Instanzen wurden behalten.",
        "es": "Se canceló la preparación de la instancia invitada. Se conservaron las instancias guardadas.",
        "fr": "La préparation de l’instance invitée est annulée. Les instances enregistrées sont conservées.",
        "pt-BR": "A preparação da instância do convidado foi cancelada. As instâncias salvas foram mantidas.",
        "pl": "Anulowano przygotowanie instancji gościa. Zachowano zapisane instancje.",
        "zh-CN": "访客实例准备已取消。已保存的实例得到保留。",
        "ja": "ゲスト用インスタンスの準備をキャンセルしました。保存済みのインスタンスは保持されています。",
        "ar": "أُلغي تحضير تجميعة الضيف. تم الاحتفاظ بالتجميعات المحفوظة."
    },
    "Подготовка завершена. Выбранные файлы повторно проверены.": {
        "en": "Preparation is complete. The selected files were checked again.",
        "de": "Die Vorbereitung ist abgeschlossen. Die ausgewählten Dateien wurden erneut geprüft.",
        "es": "La preparación se completó. Se volvieron a comprobar los archivos seleccionados.",
        "fr": "La préparation est terminée. Les fichiers sélectionnés ont été vérifiés à nouveau.",
        "pt-BR": "A preparação foi concluída. Os arquivos selecionados foram verificados novamente.",
        "pl": "Przygotowanie ukończono. Wybrane pliki sprawdzono ponownie.",
        "zh-CN": "准备已完成。所选文件已重新检查。",
        "ja": "準備が完了しました。選択したファイルを再確認しました。",
        "ar": "اكتمل التحضير. أُعيد التحقق من الملفات المحددة."
    },
    "Проверяем сохранённый состав перед игровым запуском…": {
        "en": "Checking the saved composition before launching the game…",
        "de": "Die gespeicherte Zusammenstellung wird vor dem Spielstart geprüft…",
        "es": "Comprobando la composición guardada antes de iniciar el juego…",
        "fr": "Vérification de la composition enregistrée avant le lancement du jeu…",
        "pt-BR": "Verificando a composição salva antes de iniciar o jogo…",
        "pl": "Sprawdzanie zapisanego składu przed uruchomieniem gry…",
        "zh-CN": "正在启动游戏前检查已保存的组成…",
        "ja": "ゲームの起動前に保存済みの構成を確認しています…",
        "ar": "جارٍ التحقق من المكونات المحفوظة قبل تشغيل اللعبة…"
    },
    "Эта копия относится к подготовке гостевой сборки. Используй её карточку в разделе «Друзья».": {
        "en": "This copy belongs to a guest preparation. Use its card in Friends.",
        "de": "Diese Kopie gehört zu einer Gastvorbereitung. Verwende ihre Karte unter Freunde.",
        "es": "Esta copia pertenece a una preparación de invitado. Usa su tarjeta en Amigos.",
        "fr": "Cette copie appartient à une préparation d’invité. Utilise sa fiche dans Amis.",
        "pt-BR": "Esta cópia pertence a uma preparação de convidado. Use o cartão em Amigos.",
        "pl": "Ta kopia należy do przygotowania gościa. Użyj jej karty w sekcji Znajomi.",
        "zh-CN": "此副本属于访客准备任务。请使用“好友”中的对应卡片。",
        "ja": "このコピーはゲスト用準備に属しています。「フレンド」のカードを使ってください。",
        "ar": "تتبع هذه النسخة تحضيرًا للضيف. استخدم بطاقتها في قسم الأصدقاء."
    },
    "Эта подготовка больше недоступна.": {
        "en": "This preparation is no longer available.",
        "de": "Diese Vorbereitung ist nicht mehr verfügbar.",
        "es": "Esta preparación ya no está disponible.",
        "fr": "Cette préparation n’est plus disponible.",
        "pt-BR": "Esta preparação não está mais disponível.",
        "pl": "To przygotowanie nie jest już dostępne.",
        "zh-CN": "此准备任务已不可用。",
        "ja": "この準備は利用できなくなりました。",
        "ar": "لم يعد هذا التحضير متاحًا."
    },
    "Состав игрового запуска не совпадает с сохранённой подготовкой. Java не запущена. Повтори подготовку или используй обычный запуск сборки.": {
        "en": "The game launch composition differs from the saved preparation. Java was not started. Prepare again or use the regular instance launch.",
        "de": "Die Zusammenstellung des Spielstarts weicht von der gespeicherten Vorbereitung ab. Java wurde nicht gestartet. Wiederhole die Vorbereitung oder starte die Instanz regulär.",
        "es": "La composición del inicio del juego difiere de la preparación guardada. Java no se inició. Repite la preparación o inicia la instancia de forma normal.",
        "fr": "La composition du lancement diffère de la préparation enregistrée. Java n’a pas démarré. Recommence la préparation ou lance l’instance normalement.",
        "pt-BR": "A composição do início do jogo difere da preparação salva. O Java não foi iniciado. Prepare novamente ou inicie a instância normalmente.",
        "pl": "Skład uruchamianej gry różni się od zapisanego przygotowania. Java nie została uruchomiona. Powtórz przygotowanie lub uruchom instancję zwykłym sposobem.",
        "zh-CN": "游戏启动的组成与已保存的准备不一致。Java 未启动。请重新准备或使用实例的普通启动方式。",
        "ja": "ゲーム起動時の構成が保存済みの準備と一致しません。Javaは起動されていません。準備をやり直すか、通常の方法でインスタンスを起動してください。",
        "ar": "تختلف مكونات تشغيل اللعبة عن التحضير المحفوظ. لم تُشغّل Java. أعد التحضير أو استخدم التشغيل العادي للتجميعة."
    },
    "В другом окне выполняется подготовка гостевой сборки.": {
        "en": "Guest instance preparation is running in another window.",
        "de": "In einem anderen Fenster wird eine Gastinstanz vorbereitet.",
        "es": "La preparación de la instancia invitada se está ejecutando en otra ventana.",
        "fr": "Une préparation d’instance invitée est en cours dans une autre fenêtre.",
        "pt-BR": "A preparação da instância do convidado está em execução em outra janela.",
        "pl": "Przygotowanie instancji gościa trwa w innym oknie.",
        "zh-CN": "另一个窗口正在准备访客实例。",
        "ja": "別のウィンドウでゲスト用インスタンスを準備しています。",
        "ar": "يجري تحضير تجميعة الضيف في نافذة أخرى."
    },
    "Выбери актуальный результат поиска для подготовки сборки.": {
        "en": "Choose a current search result to prepare the instance.",
        "de": "Wähle ein aktuelles Suchergebnis, um die Instanz vorzubereiten.",
        "es": "Elige un resultado de búsqueda actual para preparar la instancia.",
        "fr": "Choisis un résultat de recherche actuel pour préparer l’instance.",
        "pt-BR": "Escolha um resultado de busca atual para preparar a instância.",
        "pl": "Wybierz aktualny wynik wyszukiwania, aby przygotować instancję.",
        "zh-CN": "请选择当前搜索结果以准备实例。",
        "ja": "インスタンスを準備するには現在の検索結果を選択してください。",
        "ar": "اختر نتيجة بحث حالية لتحضير التجميعة."
    },
    "Выбранный состав проверен. Сборку можно запустить с повторной проверкой.": {
        "en": "The selected composition was checked. The instance can be launched with another check.",
        "de": "Die ausgewählte Zusammenstellung wurde geprüft. Die Instanz kann mit erneuter Prüfung gestartet werden.",
        "es": "Se comprobó la composición seleccionada. Puedes iniciar la instancia con otra comprobación.",
        "fr": "La composition sélectionnée est vérifiée. L’instance peut être lancée avec une nouvelle vérification.",
        "pt-BR": "A composição selecionada foi verificada. A instância pode ser iniciada com nova verificação.",
        "pl": "Wybrany skład sprawdzono. Instancję można uruchomić z ponownym sprawdzeniem.",
        "zh-CN": "所选组成已检查。可在重新校验后启动实例。",
        "ja": "選択した構成を確認しました。再確認付きでインスタンスを起動できます。",
        "ar": "تم التحقق من المكونات المحددة. يمكن تشغيل التجميعة مع تحقق جديد."
    },
    "Можно подготовить выбранную сборку и проверить её перед запуском.": {
        "en": "The selected instance can be prepared and checked before launch.",
        "de": "Die ausgewählte Instanz kann vorbereitet und vor dem Start geprüft werden.",
        "es": "Puedes preparar la instancia seleccionada y comprobarla antes del inicio.",
        "fr": "L’instance sélectionnée peut être préparée et vérifiée avant le lancement.",
        "pt-BR": "A instância selecionada pode ser preparada e verificada antes do início.",
        "pl": "Wybraną instancję można przygotować i sprawdzić przed uruchomieniem.",
        "zh-CN": "可准备所选实例并在启动前进行检查。",
        "ja": "選択したインスタンスを準備し、起動前に確認できます。",
        "ar": "يمكن تحضير التجميعة المحددة والتحقق منها قبل التشغيل."
    },
    "Отмена сохранена. Можно завершить уборку незавершённой подготовки.": {
        "en": "Cancellation is saved. Cleanup of the unfinished preparation can be completed.",
        "de": "Der Abbruch ist gespeichert. Die Bereinigung der unvollständigen Vorbereitung kann abgeschlossen werden.",
        "es": "La cancelación se guardó. Puedes completar la limpieza de la preparación inacabada.",
        "fr": "L’annulation est enregistrée. Le nettoyage de la préparation inachevée peut être terminé.",
        "pt-BR": "O cancelamento foi salvo. A limpeza da preparação inacabada pode ser concluída.",
        "pl": "Anulowanie zapisano. Można dokończyć porządkowanie nieukończonego przygotowania.",
        "zh-CN": "取消请求已保存。可以完成未结束准备任务的清理。",
        "ja": "キャンセルを保存しました。未完了の準備の後片付けを完了できます。",
        "ar": "حُفظ الإلغاء. يمكن إكمال تنظيف التحضير غير المكتمل."
    },
    "Повторно проверяем состав подготовленной сборки…": {
        "en": "Rechecking the prepared instance composition…",
        "de": "Die Zusammenstellung der vorbereiteten Instanz wird erneut geprüft…",
        "es": "Volviendo a comprobar la composición de la instancia preparada…",
        "fr": "Nouvelle vérification de la composition de l’instance préparée…",
        "pt-BR": "Verificando novamente a composição da instância preparada…",
        "pl": "Ponowne sprawdzanie składu przygotowanej instancji…",
        "zh-CN": "正在重新检查已准备实例的组成…",
        "ja": "準備済みインスタンスの構成を再確認しています…",
        "ar": "جارٍ إعادة التحقق من مكونات التجميعة المحضرة…"
    },
    "Подготовка не завершена. Сборка и проверенный кэш сохранены; можно повторить.": {
        "en": "Preparation is unfinished. The instance and verified cache are kept; you can retry.",
        "de": "Die Vorbereitung ist unvollständig. Instanz und geprüfter Cache bleiben erhalten; du kannst es erneut versuchen.",
        "es": "La preparación no terminó. Se conservaron la instancia y la caché verificada; puedes reintentarlo.",
        "fr": "La préparation est inachevée. L’instance et le cache vérifié sont conservés ; tu peux réessayer.",
        "pt-BR": "A preparação não foi concluída. A instância e o cache verificado foram mantidos; tente novamente.",
        "pl": "Przygotowanie nie zostało ukończone. Instancja i sprawdzona pamięć podręczna są zachowane; możesz ponowić próbę.",
        "zh-CN": "准备尚未完成。实例和已验证缓存得到保留；可以重试。",
        "ja": "準備は未完了です。インスタンスと検証済みキャッシュは保持されているため、再試行できます。",
        "ar": "لم يكتمل التحضير. تم الاحتفاظ بالتجميعة وذاكرة التخزين المؤقت المتحقق منها؛ يمكنك إعادة المحاولة."
    },
    "Подготовку можно продолжить с сохранённого этапа.": {
        "en": "Preparation can continue from the saved stage.",
        "de": "Die Vorbereitung kann ab dem gespeicherten Schritt fortgesetzt werden.",
        "es": "La preparación puede continuar desde la etapa guardada.",
        "fr": "La préparation peut reprendre à l’étape enregistrée.",
        "pt-BR": "A preparação pode continuar da etapa salva.",
        "pl": "Przygotowanie można kontynuować od zapisanego etapu.",
        "zh-CN": "可以从已保存的阶段继续准备。",
        "ja": "保存済みの段階から準備を続行できます。",
        "ar": "يمكن متابعة التحضير من المرحلة المحفوظة."
    },
    "Слишком много сохранённых операций подготовки.": {
        "en": "Too many saved preparation operations.",
        "de": "Zu viele gespeicherte Vorbereitungsvorgänge.",
        "es": "Hay demasiadas operaciones de preparación guardadas.",
        "fr": "Trop d’opérations de préparation enregistrées.",
        "pt-BR": "Há muitas operações de preparação salvas.",
        "pl": "Zbyt wiele zapisanych operacji przygotowania.",
        "zh-CN": "已保存的准备任务过多。",
        "ja": "保存済みの準備操作が多すぎます。",
        "ar": "عدد عمليات التحضير المحفوظة كبير جدًا."
    },
    "Сначала заверши или отмени предыдущие подготовки сборок.": {
        "en": "Finish or cancel earlier instance preparations first.",
        "de": "Beende oder storniere zuerst frühere Instanzvorbereitungen.",
        "es": "Primero termina o cancela las preparaciones anteriores de instancias.",
        "fr": "Termine ou annule d’abord les préparations précédentes des instances.",
        "pt-BR": "Conclua ou cancele primeiro as preparações anteriores de instâncias.",
        "pl": "Najpierw ukończ lub anuluj wcześniejsze przygotowania instancji.",
        "zh-CN": "请先完成或取消之前的实例准备任务。",
        "ja": "先に以前のインスタンス準備を完了するかキャンセルしてください。",
        "ar": "أكمل أو ألغِ تحضيرات التجميعات السابقة أولًا."
    },
    "Сохранённая подготовка изменилась или недоступна. Данные сохранены.": {
        "en": "The saved preparation changed or is unavailable. Data was kept.",
        "de": "Die gespeicherte Vorbereitung hat sich geändert oder ist nicht verfügbar. Die Daten wurden behalten.",
        "es": "La preparación guardada cambió o no está disponible. Se conservaron los datos.",
        "fr": "La préparation enregistrée a changé ou est indisponible. Les données sont conservées.",
        "pt-BR": "A preparação salva mudou ou está indisponível. Os dados foram mantidos.",
        "pl": "Zapisane przygotowanie zmieniło się lub jest niedostępne. Dane zachowano.",
        "zh-CN": "已保存的准备任务已更改或不可用。数据得到保留。",
        "ja": "保存済みの準備が変更されたか利用できません。データは保持されています。",
        "ar": "تغير التحضير المحفوظ أو أصبح غير متاح. تم الاحتفاظ بالبيانات."
    },
    "Этот состав пока не поддерживает подготовку гостевой сборки.": {
        "en": "Guest instance preparation is not yet supported for this composition.",
        "de": "Für diese Zusammenstellung wird die Vorbereitung einer Gastinstanz noch nicht unterstützt.",
        "es": "La preparación de la instancia invitada aún no se admite para esta composición.",
        "fr": "La préparation d’une instance invitée n’est pas encore prise en charge pour cette composition.",
        "pt-BR": "A preparação da instância do convidado ainda não é compatível com esta composição.",
        "pl": "Przygotowanie instancji gościa nie obsługuje jeszcze tego składu.",
        "zh-CN": "此组成暂不支持访客实例准备。",
        "ja": "この構成ではゲスト用インスタンスの準備はまだサポートされていません。",
        "ar": "تحضير تجميعة الضيف غير مدعوم بعد لهذه المكونات."
    },
    "Источник файлов копии изменился или недоступен. Повтори создание.": {
        "en": "The copy source changed or is unavailable. Try creating the copy again.",
        "de": "Die Kopierquelle hat sich geändert oder ist nicht verfügbar. Erstelle die Kopie erneut.",
        "es": "La fuente de la copia cambió o no está disponible. Vuelve a crear la copia.",
        "fr": "La source de la copie a changé ou est indisponible. Réessaie de créer la copie.",
        "pt-BR": "A fonte da cópia mudou ou está indisponível. Tente criar a cópia novamente.",
        "pl": "Źródło kopii zmieniło się lub jest niedostępne. Spróbuj utworzyć kopię ponownie.",
        "zh-CN": "副本来源已更改或不可用。请重新创建副本。",
        "ja": "コピー元が変更されたか、利用できません。コピーをもう一度作成してください。",
        "ar": "تغير مصدر النسخة أو أصبح غير متاح. حاول إنشاء النسخة مرة أخرى."
    },
    "Ищем сохранённые файлы в местных сборках…": {
        "en": "Searching local instances for saved files…",
        "de": "Gespeicherte Dateien werden in lokalen Instanzen gesucht…",
        "es": "Buscando archivos guardados en las instancias locales…",
        "fr": "Recherche des fichiers enregistrés dans les instances locales…",
        "pt-BR": "Procurando arquivos salvos nas instâncias locais…",
        "pl": "Szukanie zapisanych plików w lokalnych instancjach…",
        "zh-CN": "正在本地实例中查找已保存的文件…",
        "ja": "ローカルインスタンスで保存済みファイルを探しています…",
        "ar": "جارٍ البحث عن الملفات المحفوظة في النسخ المحلية…"
    },
    "Нужные сохранённые файлы не найдены в кэше и местных сборках.": {
        "en": "The required saved files were not found in the cache or local instances.",
        "de": "Die benötigten gespeicherten Dateien wurden weder im Cache noch in lokalen Instanzen gefunden.",
        "es": "No se encontraron los archivos guardados necesarios en la caché ni en las instancias locales.",
        "fr": "Les fichiers enregistrés nécessaires sont introuvables dans le cache et les instances locales.",
        "pt-BR": "Os arquivos salvos necessários não foram encontrados no cache nem nas instâncias locais.",
        "pl": "Nie znaleziono wymaganych zapisanych plików w pamięci podręcznej ani lokalnych instancjach.",
        "zh-CN": "在缓存和本地实例中均未找到所需的已保存文件。",
        "ja": "必要な保存済みファイルがキャッシュにもローカルインスタンスにも見つかりませんでした。",
        "ar": "لم يُعثر على الملفات المحفوظة المطلوبة في ذاكرة التخزين المؤقت أو النسخ المحلية."
    },
    "Объём проверки источников копии превышает лимит.": {
        "en": "The copy source check exceeds its limit.",
        "de": "Die Prüfung der Kopierquellen überschreitet ihr Limit.",
        "es": "La comprobación de las fuentes de la copia supera su límite.",
        "fr": "La vérification des sources de la copie dépasse sa limite.",
        "pt-BR": "A verificação das fontes da cópia excede o limite.",
        "pl": "Sprawdzanie źródeł kopii przekracza limit.",
        "zh-CN": "副本来源检查超出限制。",
        "ja": "コピー元の確認が上限を超えています。",
        "ar": "يتجاوز فحص مصادر النسخة الحد المسموح به."
    },
    "В поиске есть совпадающие сборки. Выбери подходящую или повтори поиск.": {
        "en": "The search found matching instances. Select one or search again.",
        "de": "Die Suche hat passende Instanzen gefunden. Wähle eine aus oder suche erneut.",
        "es": "La búsqueda encontró instancias coincidentes. Selecciona una o repite la búsqueda.",
        "fr": "La recherche a trouvé des instances correspondantes. Choisis-en une ou relance la recherche.",
        "pt-BR": "A busca encontrou instâncias correspondentes. Selecione uma ou busque novamente.",
        "pl": "Wyszukiwanie znalazło pasujące instancje. Wybierz jedną lub wyszukaj ponownie.",
        "zh-CN": "搜索找到了匹配的实例。请选择一个或重新搜索。",
        "ja": "一致するインスタンスが見つかりました。選択するか、もう一度検索してください。",
        "ar": "عثر البحث على تجميعات متطابقة. اختر واحدة أو أعد البحث."
    },
    "Создание по этому поиску уже запрошено. Проверь сборки и незавершённые копии.": {
        "en": "Copy creation has already been requested for this search. Check your instances and unfinished copies.",
        "de": "Für diese Suche wurde bereits eine Kopie angefordert. Prüfe deine Instanzen und unvollständigen Kopien.",
        "es": "Ya se solicitó crear una copia para esta búsqueda. Revisa tus instancias y las copias sin terminar.",
        "fr": "La création d’une copie a déjà été demandée pour cette recherche. Vérifie tes instances et les copies inachevées.",
        "pt-BR": "A criação de uma cópia já foi solicitada para esta busca. Confira suas instâncias e cópias inacabadas.",
        "pl": "Utworzenie kopii dla tego wyszukiwania zostało już zlecone. Sprawdź instancje i niedokończone kopie.",
        "zh-CN": "已请求为此次搜索创建副本。请检查实例和未完成的副本。",
        "ja": "この検索結果からのコピー作成はすでに要求されています。インスタンスと未完了のコピーを確認してください。",
        "ar": "تم طلب إنشاء نسخة لنتيجة هذا البحث بالفعل. تحقق من التجميعات والنسخ غير المكتملة."
    },
    "Сохранённые файлы для копии недоступны. Повтори поиск.": {
        "en": "The saved files for this copy are unavailable. Search again.",
        "de": "Die gespeicherten Dateien für diese Kopie sind nicht verfügbar. Suche erneut.",
        "es": "Los archivos guardados para esta copia no están disponibles. Repite la búsqueda.",
        "fr": "Les fichiers enregistrés pour cette copie sont indisponibles. Relance la recherche.",
        "pt-BR": "Os arquivos salvos para esta cópia estão indisponíveis. Busque novamente.",
        "pl": "Zapisane pliki tej kopii są niedostępne. Wyszukaj ponownie.",
        "zh-CN": "此副本的已保存文件不可用。请重新搜索。",
        "ja": "このコピーに必要な保存済みファイルを利用できません。もう一度検索してください。",
        "ar": "الملفات المحفوظة لهذه النسخة غير متاحة. أعد البحث."
    },
    "Выбери сборку из актуального результата поиска.": {
        "en": "Select an instance from the current search result.",
        "de": "Wähle eine Instanz aus dem aktuellen Suchergebnis.",
        "es": "Selecciona una instancia del resultado de búsqueda actual.",
        "fr": "Choisis une instance dans le résultat de recherche actuel.",
        "pt-BR": "Selecione uma instância no resultado atual da busca.",
        "pl": "Wybierz instancję z aktualnego wyniku wyszukiwania.",
        "zh-CN": "请从当前搜索结果中选择实例。",
        "ja": "現在の検索結果からインスタンスを選択してください。",
        "ar": "اختر تجميعة من نتيجة البحث الحالية."
    },
    "Проверяем выбранную местную сборку…": {
        "en": "Checking the selected local instance…",
        "de": "Die ausgewählte lokale Instanz wird geprüft…",
        "es": "Comprobando la instancia local seleccionada…",
        "fr": "Vérification de l’instance locale sélectionnée…",
        "pt-BR": "Verificando a instância local selecionada…",
        "pl": "Sprawdzanie wybranej lokalnej instancji…",
        "zh-CN": "正在检查所选本地实例…",
        "ja": "選択したローカルインスタンスを確認しています…",
        "ar": "جارٍ فحص التجميعة المحلية المحددة…"
    },
    "Файлы выбранной сборки изменились во время проверки. Повтори поиск.": {
        "en": "The selected instance's files changed during verification. Search again.",
        "de": "Die Dateien der ausgewählten Instanz haben sich während der Prüfung geändert. Suche erneut.",
        "es": "Los archivos de la instancia seleccionada cambiaron durante la comprobación. Repite la búsqueda.",
        "fr": "Les fichiers de l’instance sélectionnée ont changé pendant la vérification. Relance la recherche.",
        "pt-BR": "Os arquivos da instância selecionada mudaram durante a verificação. Busque novamente.",
        "pl": "Pliki wybranej instancji zmieniły się podczas sprawdzania. Wyszukaj ponownie.",
        "zh-CN": "所选实例的文件在检查期间发生了变化。请重新搜索。",
        "ja": "確認中に選択したインスタンスのファイルが変更されました。もう一度検索してください。",
        "ar": "تغيّرت ملفات التجميعة المحددة أثناء الفحص. أعد البحث."
    },
    "Не удалось повторно проверить выбранную сборку. Повтори поиск.": {
        "en": "Could not recheck the selected instance. Search again.",
        "de": "Die ausgewählte Instanz konnte nicht erneut geprüft werden. Suche erneut.",
        "es": "No se pudo volver a comprobar la instancia seleccionada. Repite la búsqueda.",
        "fr": "Impossible de vérifier à nouveau l’instance sélectionnée. Relance la recherche.",
        "pt-BR": "Não foi possível verificar novamente a instância selecionada. Busque novamente.",
        "pl": "Nie udało się ponownie sprawdzić wybranej instancji. Wyszukaj ponownie.",
        "zh-CN": "无法重新检查所选实例。请重新搜索。",
        "ja": "選択したインスタンスを再確認できませんでした。もう一度検索してください。",
        "ar": "تعذّر إعادة فحص التجميعة المحددة. أعد البحث."
    },
    "Состав выбранной сборки изменился или отличается. Повтори поиск.": {
        "en": "The selected instance's composition has changed or differs. Search again.",
        "de": "Die Zusammenstellung der ausgewählten Instanz hat sich geändert oder weicht ab. Suche erneut.",
        "es": "La composición de la instancia seleccionada ha cambiado o es diferente. Repite la búsqueda.",
        "fr": "La composition de l’instance sélectionnée a changé ou diffère. Relance la recherche.",
        "pt-BR": "A composição da instância selecionada mudou ou é diferente. Busque novamente.",
        "pl": "Skład wybranej instancji zmienił się lub jest inny. Wyszukaj ponownie.",
        "zh-CN": "所选实例的组成已更改或不匹配。请重新搜索。",
        "ja": "選択したインスタンスの構成が変更されたか一致しません。もう一度検索してください。",
        "ar": "تغيّرت مكونات التجميعة المحددة أو أصبحت مختلفة. أعد البحث."
    },
    "Совпадение выбранной сборки не подтверждено. Повтори поиск.": {
        "en": "The selected instance's match could not be confirmed. Search again.",
        "de": "Die Übereinstimmung der ausgewählten Instanz konnte nicht bestätigt werden. Suche erneut.",
        "es": "No se pudo confirmar la coincidencia de la instancia seleccionada. Repite la búsqueda.",
        "fr": "La correspondance de l’instance sélectionnée n’a pas pu être confirmée. Relance la recherche.",
        "pt-BR": "Não foi possível confirmar a correspondência da instância selecionada. Busque novamente.",
        "pl": "Nie potwierdzono zgodności wybranej instancji. Wyszukaj ponownie.",
        "zh-CN": "无法确认所选实例是否匹配。请重新搜索。",
        "ja": "選択したインスタンスの一致を確認できませんでした。もう一度検索してください。",
        "ar": "لم يتم تأكيد تطابق التجميعة المحددة. أعد البحث."
    },
    "Выбор по результату поиска доступен в development-сборке.": {
        "en": "Selection from search results is available in the development build.",
        "de": "Die Auswahl aus Suchergebnissen ist in der Development-Version verfügbar.",
        "es": "La selección desde los resultados está disponible en la versión de desarrollo.",
        "fr": "La sélection depuis les résultats de recherche est disponible dans la version de développement.",
        "pt-BR": "A seleção pelos resultados da busca está disponível na versão de desenvolvimento.",
        "pl": "Wybór z wyników wyszukiwania jest dostępny w wersji deweloperskiej.",
        "zh-CN": "从搜索结果中选择实例的功能仅在开发版本中可用。",
        "ja": "検索結果からの選択は開発版で利用できます。",
        "ar": "يتوفر الاختيار من نتائج البحث في نسخة التطوير."
    },
    "Повторная проверка выбранной сборки завершена.": {
        "en": "The selected instance has been rechecked.",
        "de": "Die erneute Prüfung der ausgewählten Instanz ist abgeschlossen.",
        "es": "Se completó la nueva comprobación de la instancia seleccionada.",
        "fr": "La nouvelle vérification de l’instance sélectionnée est terminée.",
        "pt-BR": "A nova verificação da instância selecionada foi concluída.",
        "pl": "Zakończono ponowne sprawdzanie wybranej instancji.",
        "zh-CN": "所选实例的重新检查已完成。",
        "ja": "選択したインスタンスの再確認が完了しました。",
        "ar": "اكتملت إعادة فحص التجميعة المحددة."
    },
    "Проверка выбранной сборки отменена. Текущий выбор сохранён.": {
        "en": "The selected instance check was cancelled. The current selection has been preserved.",
        "de": "Die Prüfung der ausgewählten Instanz wurde abgebrochen. Die aktuelle Auswahl bleibt erhalten.",
        "es": "Se canceló la comprobación de la instancia seleccionada. Se conservó la selección actual.",
        "fr": "La vérification de l’instance sélectionnée a été annulée. La sélection actuelle est conservée.",
        "pt-BR": "A verificação da instância selecionada foi cancelada. A seleção atual foi mantida.",
        "pl": "Anulowano sprawdzanie wybranej instancji. Zachowano bieżący wybór.",
        "zh-CN": "已取消检查所选实例。当前选择已保留。",
        "ja": "選択したインスタンスの確認をキャンセルしました。現在の選択は保持されています。",
        "ar": "أُلغي فحص التجميعة المحددة. تم الاحتفاظ بالاختيار الحالي."
    },
    "Укажи точную операцию проверки выбранной сборки.": {
        "en": "Specify the exact selected-instance check operation.",
        "de": "Gib den genauen Prüfvorgang der ausgewählten Instanz an.",
        "es": "Especifica la operación exacta de comprobación de la instancia seleccionada.",
        "fr": "Indique l’opération exacte de vérification de l’instance sélectionnée.",
        "pt-BR": "Especifique a operação exata de verificação da instância selecionada.",
        "pl": "Wskaż dokładną operację sprawdzania wybranej instancji.",
        "zh-CN": "请指定所选实例的确切检查任务。",
        "ja": "選択したインスタンスの確認処理を正確に指定してください。",
        "ar": "حدد عملية فحص التجميعة المحددة بدقة."
    },
    "Эта проверка уже завершена или заменена новой операцией.": {
        "en": "This check has already finished or been replaced by a new operation.",
        "de": "Diese Prüfung ist bereits abgeschlossen oder wurde durch einen neuen Vorgang ersetzt.",
        "es": "Esta comprobación ya terminó o fue reemplazada por una nueva operación.",
        "fr": "Cette vérification est déjà terminée ou a été remplacée par une nouvelle opération.",
        "pt-BR": "Esta verificação já terminou ou foi substituída por uma nova operação.",
        "pl": "To sprawdzanie już się zakończyło lub zostało zastąpione nową operacją.",
        "zh-CN": "此检查已完成或已被新任务替代。",
        "ja": "この確認は既に完了したか、新しい処理に置き換えられました。",
        "ar": "انتهى هذا الفحص بالفعل أو استُبدل بعملية جديدة."
    },
    "Результат поиска устарел. Повтори поиск.": {
        "en": "The search result is outdated. Search again.",
        "de": "Das Suchergebnis ist veraltet. Suche erneut.",
        "es": "El resultado de la búsqueda está desactualizado. Repite la búsqueda.",
        "fr": "Le résultat de recherche est obsolète. Relance la recherche.",
        "pt-BR": "O resultado da busca está desatualizado. Busque novamente.",
        "pl": "Wynik wyszukiwania jest nieaktualny. Wyszukaj ponownie.",
        "zh-CN": "搜索结果已过期。请重新搜索。",
        "ja": "検索結果が古くなっています。もう一度検索してください。",
        "ar": "نتيجة البحث قديمة. أعد البحث."
    },
    "Сборка занята игрой или подготовкой. Повтори поиск после их завершения.": {
        "en": "The instance is busy with a game or preparation. Search again when it finishes.",
        "de": "Die Instanz wird von einem Spiel oder einer Vorbereitung verwendet. Suche danach erneut.",
        "es": "La instancia está ocupada con un juego o una preparación. Repite la búsqueda cuando termine.",
        "fr": "L’instance est occupée par un jeu ou une préparation. Relance la recherche à la fin.",
        "pt-BR": "A instância está ocupada com um jogo ou preparação. Busque novamente após o término.",
        "pl": "Instancja jest zajęta przez grę lub przygotowanie. Wyszukaj ponownie po zakończeniu.",
        "zh-CN": "实例正被游戏或准备任务占用。结束后请重新搜索。",
        "ja": "インスタンスはゲームまたは準備処理で使用中です。終了後にもう一度検索してください。",
        "ar": "التجميعة مشغولة بلعبة أو بعملية تجهيز. أعد البحث بعد انتهائها."
    },
    "Закреплённая версия поддерживается только для Fabric, Quilt, Forge и NeoForge.": {
        "en": "A pinned version is supported only for Fabric, Quilt, Forge and NeoForge.",
        "de": "Eine festgelegte Version wird nur für Fabric, Quilt, Forge und NeoForge unterstützt.",
        "es": "Solo Fabric, Quilt, Forge y NeoForge admiten una versión fijada.",
        "fr": "Une version fixée est prise en charge uniquement pour Fabric, Quilt, Forge et NeoForge.",
        "pt-BR": "Uma versão fixada é compatível apenas com Fabric, Quilt, Forge e NeoForge.",
        "pl": "Przypięta wersja jest obsługiwana tylko dla Fabric, Quilt, Forge i NeoForge.",
        "zh-CN": "仅 Fabric、Quilt、Forge 和 NeoForge 支持固定版本。",
        "ja": "バージョンの固定に対応しているのは Fabric、Quilt、Forge、NeoForge のみです。",
        "ar": "يُدعم الإصدار المثبّت فقط مع Fabric وQuilt وForge وNeoForge."
    },
    "Для подготовки нужна отдельная сборка с сохранённым составом запуска.": {
        "en": "Preparation requires a separate instance with a saved launch composition.",
        "de": "Zur Vorbereitung ist eine eigene Instanz mit gespeicherter Startzusammenstellung erforderlich.",
        "es": "La preparación requiere una instancia independiente con la composición de inicio guardada.",
        "fr": "La préparation nécessite une instance séparée dont la composition de lancement est enregistrée.",
        "pt-BR": "A preparação exige uma instância separada com a composição de inicialização salva.",
        "pl": "Przygotowanie wymaga osobnej instancji z zapisanym składem uruchomienia.",
        "zh-CN": "准备需要具有已保存启动组成的独立实例。",
        "ja": "準備には、起動構成が保存された独立したインスタンスが必要です。",
        "ar": "يتطلب التجهيز تجميعة منفصلة ذات مكونات تشغيل محفوظة."
    },
    "Сведения о копии изменились. Обнови список сборок и повтори подготовку.": {
        "en": "The copy's details have changed. Refresh the instance list and retry preparation.",
        "de": "Die Angaben zur Kopie haben sich geändert. Aktualisiere die Instanzliste und wiederhole die Vorbereitung.",
        "es": "Los datos de la copia han cambiado. Actualiza la lista de instancias y vuelve a intentar la preparación.",
        "fr": "Les informations de la copie ont changé. Actualise la liste des instances et relance la préparation.",
        "pt-BR": "Os dados da cópia mudaram. Atualize a lista de instâncias e tente preparar novamente.",
        "pl": "Dane kopii się zmieniły. Odśwież listę instancji i ponów przygotowanie.",
        "zh-CN": "副本信息已更改。请刷新实例列表并重新准备。",
        "ja": "コピーの情報が変更されました。インスタンス一覧を更新して準備をやり直してください。",
        "ar": "تغيّرت معلومات النسخة. حدّث قائمة التجميعات وأعد التجهيز."
    },
    "Выбранные файлы копии отличаются от сохранённого состава. Подготовка остановлена; файлы сохранены.": {
        "en": "The copy's selected files differ from the saved composition. Preparation stopped; the files have been preserved.",
        "de": "Die ausgewählten Dateien der Kopie weichen von der gespeicherten Zusammenstellung ab. Die Vorbereitung wurde gestoppt; die Dateien bleiben erhalten.",
        "es": "Los archivos seleccionados de la copia difieren de la composición guardada. La preparación se detuvo; los archivos se conservaron.",
        "fr": "Les fichiers sélectionnés de la copie diffèrent de la composition enregistrée. La préparation s’est arrêtée ; les fichiers sont conservés.",
        "pt-BR": "Os arquivos selecionados da cópia diferem da composição salva. A preparação foi interrompida; os arquivos foram preservados.",
        "pl": "Wybrane pliki kopii różnią się od zapisanego składu. Przygotowanie zatrzymano; pliki zostały zachowane.",
        "zh-CN": "副本的所选文件与已保存的组成不同。准备已停止；文件已保留。",
        "ja": "コピーの選択対象ファイルが保存された構成と異なります。準備を停止しました。ファイルは保持されています。",
        "ar": "تختلف ملفات النسخة المحددة عن المكونات المحفوظة. توقف التجهيز؛ وتم الاحتفاظ بالملفات."
    },
    "Сохранённый состав или файлы копии недоступны для проверки.": {
        "en": "The saved composition or the copy's files are unavailable for verification.",
        "de": "Die gespeicherte Zusammenstellung oder die Dateien der Kopie sind für die Prüfung nicht verfügbar.",
        "es": "La composición guardada o los archivos de la copia no están disponibles para verificar.",
        "fr": "La composition enregistrée ou les fichiers de la copie sont indisponibles pour la vérification.",
        "pt-BR": "A composição salva ou os arquivos da cópia estão indisponíveis para verificação.",
        "pl": "Zapisany skład lub pliki kopii są niedostępne do sprawdzenia.",
        "zh-CN": "无法验证已保存的组成或副本文件。",
        "ja": "保存された構成またはコピーのファイルを検証できません。",
        "ar": "المكونات المحفوظة أو ملفات النسخة غير متاحة للتحقق."
    },
    "Подготовка копии пока поддерживает Minecraft 1.21.1 и NeoForge 21.1.267.": {
        "en": "Copy preparation currently supports Minecraft 1.21.1 with NeoForge 21.1.267.",
        "de": "Die Vorbereitung von Kopien unterstützt derzeit Minecraft 1.21.1 mit NeoForge 21.1.267.",
        "es": "La preparación de copias admite por ahora Minecraft 1.21.1 con NeoForge 21.1.267.",
        "fr": "La préparation de copies prend actuellement en charge Minecraft 1.21.1 avec NeoForge 21.1.267.",
        "pt-BR": "A preparação de cópias é compatível atualmente com Minecraft 1.21.1 e NeoForge 21.1.267.",
        "pl": "Przygotowanie kopii obsługuje obecnie Minecraft 1.21.1 z NeoForge 21.1.267.",
        "zh-CN": "副本准备目前支持 Minecraft 1.21.1 和 NeoForge 21.1.267。",
        "ja": "コピーの準備は現在 Minecraft 1.21.1 と NeoForge 21.1.267 に対応しています。",
        "ar": "يدعم تجهيز النسخة حاليًا Minecraft 1.21.1 مع NeoForge 21.1.267."
    },
    "Подготовка копии пока доступна на Windows x64.": {
        "en": "Copy preparation is currently available on Windows x64.",
        "de": "Die Vorbereitung von Kopien ist derzeit unter Windows x64 verfügbar.",
        "es": "La preparación de copias está disponible por ahora en Windows x64.",
        "fr": "La préparation de copies est actuellement disponible sous Windows x64.",
        "pt-BR": "A preparação de cópias está disponível atualmente no Windows x64.",
        "pl": "Przygotowanie kopii jest obecnie dostępne na Windows x64.",
        "zh-CN": "副本准备目前可用于 Windows x64。",
        "ja": "コピーの準備は現在 Windows x64 で利用できます。",
        "ar": "يتوفر تجهيز النسخة حاليًا على Windows x64."
    },
    "Эта подготовка предназначена для встроенного запуска. Выбери локальный или прямой режим.": {
        "en": "This preparation is for the built-in launcher. Select local or direct mode.",
        "de": "Diese Vorbereitung ist für die integrierte Startfunktion vorgesehen. Wähle den lokalen oder direkten Modus.",
        "es": "Esta preparación es para el inicio integrado. Selecciona el modo local o directo.",
        "fr": "Cette préparation concerne le lancement intégré. Choisis le mode local ou direct.",
        "pt-BR": "Esta preparação é para a inicialização integrada. Selecione o modo local ou direto.",
        "pl": "To przygotowanie dotyczy wbudowanego uruchamiania. Wybierz tryb lokalny lub bezpośredni.",
        "zh-CN": "此准备功能用于内置启动方式。请选择本地或直接模式。",
        "ja": "この準備は内蔵ランチャー用です。ローカルまたは直接モードを選択してください。",
        "ar": "هذا التجهيز مخصص للتشغيل المدمج. اختر الوضع المحلي أو المباشر."
    },
    "Сборка занята игрой или другой операцией. Дождись её завершения.": {
        "en": "The instance is in use by a game or another operation. Wait for it to finish.",
        "de": "Die Instanz wird von einem Spiel oder einem anderen Vorgang verwendet. Warte, bis dieser beendet ist.",
        "es": "La instancia está siendo usada por un juego u otra operación. Espera a que termine.",
        "fr": "L’instance est utilisée par un jeu ou une autre opération. Attends sa fin.",
        "pt-BR": "A instância está sendo usada por um jogo ou outra operação. Aguarde a conclusão.",
        "pl": "Instancja jest używana przez grę lub inną operację. Poczekaj na jej zakończenie.",
        "zh-CN": "实例正被游戏或其他任务使用。请等待其结束。",
        "ja": "インスタンスはゲームまたは別の処理で使用中です。終了するまでお待ちください。",
        "ar": "التجميعة قيد الاستخدام بواسطة لعبة أو عملية أخرى. انتظر انتهاءها."
    },
    "Можно подготовить Minecraft и точную версию загрузчика без запуска игры.": {
        "en": "You can prepare Minecraft and the exact loader version without starting the game.",
        "de": "Du kannst Minecraft und die genaue Loader-Version vorbereiten, ohne das Spiel zu starten.",
        "es": "Puedes preparar Minecraft y la versión exacta del cargador sin iniciar el juego.",
        "fr": "Tu peux préparer Minecraft et la version exacte du chargeur sans démarrer le jeu.",
        "pt-BR": "Você pode preparar o Minecraft e a versão exata do carregador sem iniciar o jogo.",
        "pl": "Możesz przygotować Minecrafta i dokładną wersję programu ładującego bez uruchamiania gry.",
        "zh-CN": "可以准备 Minecraft 和确切的加载器版本，而无需启动游戏。",
        "ja": "ゲームを起動せずに Minecraft と指定のローダーバージョンを準備できます。",
        "ar": "يمكنك تجهيز Minecraft وإصدار المحمّل المحدد دون تشغيل اللعبة."
    },
    "Установщик не подтвердил требуемую версию Minecraft и загрузчика. Копия сохранена.": {
        "en": "The installer did not confirm the required Minecraft and loader versions. The copy has been preserved.",
        "de": "Der Installer hat die erforderlichen Minecraft- und Loader-Versionen nicht bestätigt. Die Kopie bleibt erhalten.",
        "es": "El instalador no confirmó las versiones requeridas de Minecraft y del cargador. La copia se conservó.",
        "fr": "L’installateur n’a pas confirmé les versions requises de Minecraft et du chargeur. La copie est conservée.",
        "pt-BR": "O instalador não confirmou as versões exigidas do Minecraft e do carregador. A cópia foi preservada.",
        "pl": "Instalator nie potwierdził wymaganych wersji Minecrafta i programu ładującego. Kopia została zachowana.",
        "zh-CN": "安装程序未确认所需的 Minecraft 和加载器版本。副本已保留。",
        "ja": "インストーラーが必要な Minecraft とローダーのバージョンを確認できませんでした。コピーは保持されています。",
        "ar": "لم يؤكد المثبّت إصداري Minecraft والمحمّل المطلوبين. تم الاحتفاظ بالنسخة."
    },
    "Во время сохранения изменились сведения о сборке. Обе версии сохранены; подготовка не подтверждена.": {
        "en": "The instance details changed while saving. Both versions have been preserved; preparation is unconfirmed.",
        "de": "Die Instanzangaben haben sich beim Speichern geändert. Beide Versionen bleiben erhalten; die Vorbereitung ist nicht bestätigt.",
        "es": "Los datos de la instancia cambiaron al guardar. Se conservaron ambas versiones; la preparación no está confirmada.",
        "fr": "Les informations de l’instance ont changé pendant l’enregistrement. Les deux versions sont conservées ; la préparation n’est pas confirmée.",
        "pt-BR": "Os dados da instância mudaram durante o salvamento. Ambas as versões foram preservadas; a preparação não foi confirmada.",
        "pl": "Dane instancji zmieniły się podczas zapisu. Zachowano obie wersje; przygotowanie nie jest potwierdzone.",
        "zh-CN": "保存时实例信息发生变化。两个版本均已保留；准备尚未确认。",
        "ja": "保存中にインスタンス情報が変更されました。両方のバージョンを保持しました。準備の完了は確認されていません。",
        "ar": "تغيّرت معلومات التجميعة أثناء الحفظ. تم الاحتفاظ بالإصدارين؛ ولم يتم تأكيد التجهيز."
    },
    "Объём проверки копии превышает лимит. Подготовка не завершена.": {
        "en": "The copy verification exceeds its limit. Preparation is incomplete.",
        "de": "Die Prüfung der Kopie überschreitet das Limit. Die Vorbereitung ist unvollständig.",
        "es": "La verificación de la copia supera el límite. La preparación está incompleta.",
        "fr": "La vérification de la copie dépasse la limite. La préparation est inachevée.",
        "pt-BR": "A verificação da cópia excede o limite. A preparação está incompleta.",
        "pl": "Sprawdzanie kopii przekracza limit. Przygotowanie nie zostało ukończone.",
        "zh-CN": "副本验证量超出限制。准备未完成。",
        "ja": "コピーの検証量が上限を超えています。準備は完了していません。",
        "ar": "يتجاوز التحقق من النسخة الحد المسموح. لم يكتمل التجهيز."
    },
    "Проверяем выбранные файлы копии…": {
        "en": "Checking the copy's selected files…",
        "de": "Ausgewählte Dateien der Kopie werden geprüft…",
        "es": "Comprobando los archivos seleccionados de la copia…",
        "fr": "Vérification des fichiers sélectionnés de la copie…",
        "pt-BR": "Verificando os arquivos selecionados da cópia…",
        "pl": "Sprawdzanie wybranych plików kopii…",
        "zh-CN": "正在检查副本的所选文件…",
        "ja": "コピーの選択対象ファイルを確認中…",
        "ar": "جارٍ التحقق من ملفات النسخة المحددة…"
    },
    "Подготавливаем Minecraft без запуска игры…": {
        "en": "Preparing Minecraft without starting the game…",
        "de": "Minecraft wird vorbereitet, ohne das Spiel zu starten…",
        "es": "Preparando Minecraft sin iniciar el juego…",
        "fr": "Préparation de Minecraft sans démarrer le jeu…",
        "pt-BR": "Preparando o Minecraft sem iniciar o jogo…",
        "pl": "Przygotowywanie Minecrafta bez uruchamiania gry…",
        "zh-CN": "正在准备 Minecraft，不启动游戏…",
        "ja": "ゲームを起動せずに Minecraft を準備中…",
        "ar": "جارٍ تجهيز Minecraft دون تشغيل اللعبة…"
    },
    "Повторно проверяем выбранные файлы копии…": {
        "en": "Rechecking the copy's selected files…",
        "de": "Ausgewählte Dateien der Kopie werden erneut geprüft…",
        "es": "Volviendo a comprobar los archivos seleccionados de la copia…",
        "fr": "Nouvelle vérification des fichiers sélectionnés de la copie…",
        "pt-BR": "Verificando novamente os arquivos selecionados da cópia…",
        "pl": "Ponowne sprawdzanie wybranych plików kopii…",
        "zh-CN": "正在重新检查副本的所选文件…",
        "ja": "コピーの選択対象ファイルを再確認中…",
        "ar": "جارٍ إعادة التحقق من ملفات النسخة المحددة…"
    },
    "Подготовка Minecraft для копии доступна в development-сборке.": {
        "en": "Minecraft preparation for a copy is available in the development build.",
        "de": "Die Minecraft-Vorbereitung für eine Kopie ist im Development-Build verfügbar.",
        "es": "La preparación de Minecraft para una copia está disponible en la versión de desarrollo.",
        "fr": "La préparation de Minecraft pour une copie est disponible dans la version de développement.",
        "pt-BR": "A preparação do Minecraft para uma cópia está disponível na versão de desenvolvimento.",
        "pl": "Przygotowanie Minecrafta dla kopii jest dostępne w wersji rozwojowej.",
        "zh-CN": "副本的 Minecraft 准备功能仅在开发版中提供。",
        "ja": "コピーの Minecraft 準備機能は開発版で利用できます。",
        "ar": "يتوفر تجهيز Minecraft لنسخة في إصدار التطوير."
    },
    "Для подготовки выбери актуальную копию сборки из снимка.": {
        "en": "Select a current instance copy made from a snapshot to prepare it.",
        "de": "Wähle zur Vorbereitung eine aktuelle, aus einem Snapshot erstellte Instanzkopie.",
        "es": "Para preparar, selecciona una copia actual de instancia creada a partir de una captura.",
        "fr": "Pour la préparation, sélectionne une copie actuelle d’instance créée à partir d’un instantané.",
        "pt-BR": "Para preparar, selecione uma cópia atual de instância criada a partir de um snapshot.",
        "pl": "Aby przygotować grę, wybierz aktualną kopię instancji utworzoną z migawki.",
        "zh-CN": "请选择从快照创建的有效实例副本进行准备。",
        "ja": "準備するには、スナップショットから作成した現在のインスタンスコピーを選択してください。",
        "ar": "اختر نسخة حالية من التجميعة أُنشئت من لقطة لتجهيزها."
    },
    "Minecraft подготовлен. Сборку можно запустить кнопкой «Играть».": {
        "en": "Minecraft is prepared. You can start this instance with the Play button.",
        "de": "Minecraft ist vorbereitet. Du kannst die Instanz über „Spielen“ starten.",
        "es": "Minecraft está preparado. Puedes iniciar la instancia con el botón Jugar.",
        "fr": "Minecraft est prêt. Tu peux démarrer l’instance avec le bouton Jouer.",
        "pt-BR": "O Minecraft está preparado. Você pode iniciar a instância pelo botão Jogar.",
        "pl": "Minecraft jest przygotowany. Możesz uruchomić instancję przyciskiem Graj.",
        "zh-CN": "Minecraft 已准备好。可使用“开始游戏”按钮启动此实例。",
        "ja": "Minecraft の準備ができました。「プレイ」ボタンでインスタンスを起動できます。",
        "ar": "تم تجهيز Minecraft. يمكنك تشغيل التجميعة بزر «العب»."
    },
    "Подготовка Minecraft отменена. Сборка и проверенный кэш сохранены.": {
        "en": "Minecraft preparation was cancelled. The instance and verified cache have been preserved.",
        "de": "Die Minecraft-Vorbereitung wurde abgebrochen. Instanz und geprüfter Cache bleiben erhalten.",
        "es": "Se canceló la preparación de Minecraft. La instancia y la caché verificada se han conservado.",
        "fr": "La préparation de Minecraft a été annulée. L’instance et le cache vérifié sont conservés.",
        "pt-BR": "A preparação do Minecraft foi cancelada. A instância e o cache verificado foram preservados.",
        "pl": "Anulowano przygotowanie Minecrafta. Instancja i zweryfikowana pamięć podręczna zostały zachowane.",
        "zh-CN": "Minecraft 准备已取消。实例和已验证的缓存已保留。",
        "ja": "Minecraft の準備をキャンセルしました。インスタンスと検証済みキャッシュは保持されています。",
        "ar": "أُلغي تجهيز Minecraft. تم الاحتفاظ بالتجميعة والذاكرة المؤقتة التي تم التحقق منها."
    },
    "Укажи точную операцию подготовки Minecraft.": {
        "en": "Specify the exact Minecraft preparation operation.",
        "de": "Gib den genauen Vorgang der Minecraft-Vorbereitung an.",
        "es": "Indica la operación exacta de preparación de Minecraft.",
        "fr": "Indique l’opération exacte de préparation de Minecraft.",
        "pt-BR": "Informe a operação exata de preparação do Minecraft.",
        "pl": "Wskaż dokładną operację przygotowania Minecrafta.",
        "zh-CN": "请指定确切的 Minecraft 准备任务。",
        "ja": "対象の Minecraft 準備処理を正確に指定してください。",
        "ar": "حدّد عملية تجهيز Minecraft المعنية بدقة."
    },
    "Эта подготовка уже завершена или заменена новой операцией.": {
        "en": "This preparation has already finished or been replaced by another operation.",
        "de": "Diese Vorbereitung ist bereits beendet oder wurde durch einen anderen Vorgang ersetzt.",
        "es": "Esta preparación ya ha terminado o ha sido reemplazada por otra operación.",
        "fr": "Cette préparation est déjà terminée ou a été remplacée par une autre opération.",
        "pt-BR": "Esta preparação já terminou ou foi substituída por outra operação.",
        "pl": "To przygotowanie już się zakończyło lub zostało zastąpione inną operacją.",
        "zh-CN": "此准备任务已完成或已被另一任务替代。",
        "ja": "この準備処理は完了したか、別の処理に置き換えられました。",
        "ar": "انتهى هذا التجهيز بالفعل أو استُبدل بعملية أخرى."
    },
    "Незавершённая копия недоступна. Обнови список.": {
        "en": "The unfinished copy is unavailable. Refresh the list.",
        "de": "Die unvollständige Kopie ist nicht verfügbar. Aktualisiere die Liste.",
        "es": "La copia sin terminar no está disponible. Actualiza la lista.",
        "fr": "La copie inachevée est indisponible. Actualise la liste.",
        "pt-BR": "A cópia incompleta está indisponível. Atualize a lista.",
        "pl": "Niedokończona kopia jest niedostępna. Odśwież listę.",
        "zh-CN": "未完成的副本不可用。请刷新列表。",
        "ja": "未完了のコピーを利用できません。一覧を更新してください。",
        "ar": "النسخة غير المكتملة غير متاحة. حدّث القائمة."
    },
    "Файлы незавершённой копии изменились или недоступны. Они сохранены.": {
        "en": "The unfinished copy's files have changed or are unavailable. They have been preserved.",
        "de": "Dateien der unvollständigen Kopie wurden geändert oder sind nicht verfügbar. Sie bleiben erhalten.",
        "es": "Los archivos de la copia sin terminar han cambiado o no están disponibles. Se han conservado.",
        "fr": "Les fichiers de la copie inachevée ont changé ou sont indisponibles. Ils sont conservés.",
        "pt-BR": "Os arquivos da cópia incompleta foram alterados ou estão indisponíveis. Eles foram preservados.",
        "pl": "Pliki niedokończonej kopii zmieniły się lub są niedostępne. Zostały zachowane.",
        "zh-CN": "未完成副本的文件已更改或不可用。文件已保留。",
        "ja": "未完了のコピーのファイルが変更されたか利用できません。ファイルは保持されています。",
        "ar": "تغيّرت ملفات النسخة غير المكتملة أو أصبحت غير متاحة. تم الاحتفاظ بها."
    },
    "В другом окне BlockHarbor выполняется работа с копией сборки.": {
        "en": "Another BlockHarbor window is working on an instance copy.",
        "de": "Ein anderes BlockHarbor-Fenster bearbeitet eine Instanzkopie.",
        "es": "Otra ventana de BlockHarbor está trabajando en una copia de instancia.",
        "fr": "Une autre fenêtre BlockHarbor traite une copie d’instance.",
        "pt-BR": "Outra janela do BlockHarbor está trabalhando em uma cópia de instância.",
        "pl": "Inne okno BlockHarbor pracuje nad kopią instancji.",
        "zh-CN": "另一个 BlockHarbor 窗口正在处理实例副本。",
        "ja": "別の BlockHarbor ウィンドウがインスタンスのコピーを処理しています。",
        "ar": "تعمل نافذة أخرى من BlockHarbor على نسخة من التجميعة."
    },
    "Создание сборки прервалось. Можно продолжить из сохранённых файлов.": {
        "en": "Instance creation was interrupted. You can resume using the saved files.",
        "de": "Die Instanzerstellung wurde unterbrochen. Du kannst sie mit den gespeicherten Dateien fortsetzen.",
        "es": "Se interrumpió la creación de la instancia. Puedes continuar con los archivos guardados.",
        "fr": "La création de l’instance a été interrompue. Tu peux reprendre avec les fichiers enregistrés.",
        "pt-BR": "A criação da instância foi interrompida. Você pode continuar usando os arquivos salvos.",
        "pl": "Tworzenie instancji zostało przerwane. Możesz je wznowić z zapisanych plików.",
        "zh-CN": "实例创建已中断。可以使用已保存的文件继续。",
        "ja": "インスタンスの作成が中断されました。保存されたファイルから再開できます。",
        "ar": "توقّف إنشاء النسخة. يمكنك المتابعة باستخدام الملفات المحفوظة."
    },
    "Создание отменено. Осталось завершить уборку незавершённой копии.": {
        "en": "Creation was cancelled. Cleanup of the unfinished copy still needs to finish.",
        "de": "Die Erstellung wurde abgebrochen. Die Bereinigung der unvollständigen Kopie muss noch abgeschlossen werden.",
        "es": "La creación se canceló. Falta terminar la limpieza de la copia incompleta.",
        "fr": "La création a été annulée. Le nettoyage de la copie inachevée reste à terminer.",
        "pt-BR": "A criação foi cancelada. Falta concluir a limpeza da cópia incompleta.",
        "pl": "Tworzenie anulowano. Trzeba jeszcze dokończyć usuwanie niedokończonej kopii.",
        "zh-CN": "创建已取消。仍需完成未完成副本的清理。",
        "ja": "作成はキャンセルされました。未完了のコピーの後片付けを完了する必要があります。",
        "ar": "أُلغي الإنشاء. لا يزال تنظيف النسخة غير المكتملة بحاجة إلى إكمال."
    },
    "Слишком много незавершённых копий. Сначала заверши или отмени предыдущие.": {
        "en": "There are too many unfinished copies. Finish or cancel the previous ones first.",
        "de": "Es gibt zu viele unvollständige Kopien. Schließe zuerst frühere Kopien ab oder brich sie ab.",
        "es": "Hay demasiadas copias sin terminar. Primero completa o cancela las anteriores.",
        "fr": "Il y a trop de copies inachevées. Termine ou annule d’abord les précédentes.",
        "pt-BR": "Há muitas cópias incompletas. Primeiro conclua ou cancele as anteriores.",
        "pl": "Jest zbyt wiele niedokończonych kopii. Najpierw dokończ lub anuluj poprzednie.",
        "zh-CN": "未完成的副本过多。请先完成或取消之前的副本。",
        "ja": "未完了のコピーが多すぎます。先に以前のコピーを完了するかキャンセルしてください。",
        "ar": "هناك نسخ غير مكتملة كثيرة جدًا. أكمل النسخ السابقة أو ألغها أولًا."
    },
    "Продолжаем создание сборки из сохранённых файлов…": {
        "en": "Resuming instance creation from saved files…",
        "de": "Instanzerstellung aus gespeicherten Dateien wird fortgesetzt…",
        "es": "Continuando la creación de la instancia con los archivos guardados…",
        "fr": "Reprise de la création de l’instance avec les fichiers enregistrés…",
        "pt-BR": "Continuando a criação da instância com os arquivos salvos…",
        "pl": "Wznawianie tworzenia instancji z zapisanych plików…",
        "zh-CN": "正在使用已保存的文件继续创建实例…",
        "ja": "保存されたファイルからインスタンスの作成を再開中…",
        "ar": "جارٍ استئناف إنشاء النسخة من الملفات المحفوظة…"
    },
    "Убираем незавершённую копию сборки…": {
        "en": "Cleaning up the unfinished instance copy…",
        "de": "Unvollständige Instanzkopie wird bereinigt…",
        "es": "Limpiando la copia de instancia sin terminar…",
        "fr": "Nettoyage de la copie d’instance inachevée…",
        "pt-BR": "Limpando a cópia de instância incompleta…",
        "pl": "Usuwanie niedokończonej kopii instancji…",
        "zh-CN": "正在清理未完成的实例副本…",
        "ja": "未完了のインスタンスコピーを片付け中…",
        "ar": "جارٍ تنظيف نسخة التجميعة غير المكتملة…"
    },
    "Найдено незавершённое создание сборки. Доступные действия — в разделе «Друзья».": {
        "en": "An unfinished instance creation was found. Available actions are in Friends.",
        "de": "Eine unvollständige Instanzerstellung wurde gefunden. Verfügbare Aktionen stehen unter Freunde.",
        "es": "Se encontró una creación de instancia sin terminar. Las acciones disponibles están en Amigos.",
        "fr": "Une création d’instance inachevée a été trouvée. Les actions disponibles se trouvent dans Amis.",
        "pt-BR": "Foi encontrada uma criação de instância incompleta. As ações disponíveis estão em Amigos.",
        "pl": "Znaleziono niedokończone tworzenie instancji. Dostępne działania są w sekcji Znajomi.",
        "zh-CN": "发现未完成的实例创建。可用操作位于“好友”页面。",
        "ja": "未完了のインスタンス作成が見つかりました。「フレンド」で操作を選べます。",
        "ar": "عُثر على إنشاء نسخة غير مكتمل. الإجراءات المتاحة في قسم الأصدقاء."
    },
    "Выбери актуальную незавершённую копию сборки.": {
        "en": "Select a current unfinished instance copy.",
        "de": "Wähle eine aktuelle unvollständige Instanzkopie.",
        "es": "Selecciona una copia de instancia sin terminar que siga disponible.",
        "fr": "Sélectionne une copie d’instance inachevée encore disponible.",
        "pt-BR": "Selecione uma cópia de instância incompleta ainda disponível.",
        "pl": "Wybierz aktualną niedokończoną kopię instancji.",
        "zh-CN": "请选择当前可用的未完成实例副本。",
        "ja": "現在利用できる未完了のインスタンスコピーを選択してください。",
        "ar": "اختر نسخة غير مكتملة ومتاحة حاليًا."
    },
    "Сборка уже создана. Её файлы сохранены.": {
        "en": "The instance has already been created. Its files have been preserved.",
        "de": "Die Instanz wurde bereits erstellt. Ihre Dateien bleiben erhalten.",
        "es": "La instancia ya se ha creado. Sus archivos se han conservado.",
        "fr": "L’instance a déjà été créée. Ses fichiers sont conservés.",
        "pt-BR": "A instância já foi criada. Seus arquivos foram preservados.",
        "pl": "Instancja została już utworzona. Jej pliki zostały zachowane.",
        "zh-CN": "实例已经创建。其文件已保留。",
        "ja": "インスタンスはすでに作成されています。ファイルは保持されています。",
        "ar": "تم إنشاء النسخة بالفعل. حُفظت ملفاتها."
    },
    "Создание сборки отменено. Неполные данные сохранены; исходная сборка не изменена.": {
        "en": "Instance creation was cancelled. Incomplete data has been preserved; the original instance was not changed.",
        "de": "Die Instanzerstellung wurde abgebrochen. Unvollständige Daten bleiben erhalten; die ursprüngliche Instanz wurde nicht geändert.",
        "es": "Se canceló la creación de la instancia. Se conservaron los datos incompletos; la instancia original no se modificó.",
        "fr": "La création de l’instance a été annulée. Les données incomplètes sont conservées ; l’instance d’origine n’a pas été modifiée.",
        "pt-BR": "A criação da instância foi cancelada. Os dados incompletos foram preservados; a instância original não foi alterada.",
        "pl": "Tworzenie instancji zostało anulowane. Niekompletne dane zachowano; instancja źródłowa nie została zmieniona.",
        "zh-CN": "实例创建已取消。不完整的数据已保留，原始实例未被修改。",
        "ja": "インスタンスの作成をキャンセルしました。未完了のデータは保持され、元のインスタンスは変更されていません。",
        "ar": "أُلغي إنشاء النسخة. حُفظت البيانات غير المكتملة ولم تُغيّر النسخة الأصلية."
    },
    "Поиск по снимку доступен в development-сборке.": {
        "en": "Snapshot search is available in the development build.",
        "de": "Die Suche anhand eines Snapshots ist in der Development-Version verfügbar.",
        "es": "La búsqueda por captura está disponible en la versión de desarrollo.",
        "fr": "La recherche par instantané est disponible dans la version de développement.",
        "pt-BR": "A busca por snapshot está disponível na versão de desenvolvimento.",
        "pl": "Wyszukiwanie według migawki jest dostępne w wersji deweloperskiej.",
        "zh-CN": "快照搜索仅在开发版中可用。",
        "ja": "スナップショットによる検索は開発版で利用できます。",
        "ar": "يتوفر البحث باستخدام اللقطة في نسخة التطوير."
    },
    "Для поиска выбери актуальный снимок игрового запуска.": {
        "en": "Select a current game launch snapshot to search.",
        "de": "Wähle für die Suche einen aktuellen Snapshot eines Spielstarts.",
        "es": "Selecciona una captura actual de inicio del juego para buscar.",
        "fr": "Sélectionne un instantané actuel de lancement du jeu pour rechercher.",
        "pt-BR": "Selecione um snapshot atual de uma execução do jogo para buscar.",
        "pl": "Wybierz aktualną migawkę uruchomienia gry, aby wyszukać.",
        "zh-CN": "请选择当前游戏启动的快照进行搜索。",
        "ja": "検索するには現在のゲーム起動のスナップショットを選択してください。",
        "ar": "اختر لقطة حالية لتشغيل اللعبة للبحث."
    },
    "Проверяем файлы местных сборок…": {
        "en": "Checking local instance files…",
        "de": "Dateien lokaler Instanzen werden geprüft…",
        "es": "Comprobando los archivos de las instancias locales…",
        "fr": "Vérification des fichiers des instances locales…",
        "pt-BR": "Verificando os arquivos das instâncias locais…",
        "pl": "Sprawdzanie plików lokalnych instancji…",
        "zh-CN": "正在检查本地实例文件…",
        "ja": "ローカルインスタンスのファイルを確認中…",
        "ar": "جارٍ فحص ملفات النسخ المحلية…"
    },
    "Проверка местных сборок завершена.": {
        "en": "Local instance check complete.",
        "de": "Prüfung lokaler Instanzen abgeschlossen.",
        "es": "Comprobación de instancias locales completada.",
        "fr": "Vérification des instances locales terminée.",
        "pt-BR": "Verificação das instâncias locais concluída.",
        "pl": "Zakończono sprawdzanie lokalnych instancji.",
        "zh-CN": "本地实例检查已完成。",
        "ja": "ローカルインスタンスの確認が完了しました。",
        "ar": "اكتمل فحص النسخ المحلية."
    },
    "Поиск местных сборок отменён.": {
        "en": "Local instance search cancelled.",
        "de": "Suche nach lokalen Instanzen abgebrochen.",
        "es": "Búsqueda de instancias locales cancelada.",
        "fr": "Recherche des instances locales annulée.",
        "pt-BR": "Busca de instâncias locais cancelada.",
        "pl": "Anulowano wyszukiwanie lokalnych instancji.",
        "zh-CN": "已取消本地实例搜索。",
        "ja": "ローカルインスタンスの検索をキャンセルしました。",
        "ar": "أُلغي البحث عن النسخ المحلية."
    },
    "Некорректный запрос отмены поиска.": {
        "en": "Invalid search cancellation request.",
        "de": "Ungültige Anfrage zum Abbrechen der Suche.",
        "es": "Solicitud de cancelación de búsqueda no válida.",
        "fr": "Demande d’annulation de recherche invalide.",
        "pt-BR": "Solicitação inválida de cancelamento da busca.",
        "pl": "Nieprawidłowe żądanie anulowania wyszukiwania.",
        "zh-CN": "取消搜索请求无效。",
        "ja": "検索のキャンセル要求が無効です。",
        "ar": "طلب إلغاء البحث غير صالح."
    },
    "Этот поиск уже завершён или заменён новой операцией.": {
        "en": "This search has finished or been replaced by another operation.",
        "de": "Diese Suche ist bereits beendet oder wurde durch einen anderen Vorgang ersetzt.",
        "es": "Esta búsqueda ya ha terminado o se ha sustituido por otra operación.",
        "fr": "Cette recherche est terminée ou a été remplacée par une autre opération.",
        "pt-BR": "Esta busca já terminou ou foi substituída por outra operação.",
        "pl": "To wyszukiwanie zakończyło się lub zostało zastąpione inną operacją.",
        "zh-CN": "此搜索已完成或已被其他操作替代。",
        "ja": "この検索は完了したか、別の操作に置き換えられました。",
        "ar": "انتهى هذا البحث أو استُبدل بعملية أخرى."
    },
    "Объём проверки местных сборок превышает лимит. Поиск не завершён.": {
        "en": "The local instance check exceeds the size limit. The search did not complete.",
        "de": "Der Umfang der lokalen Instanzprüfung überschreitet das Limit. Die Suche wurde nicht abgeschlossen.",
        "es": "La comprobación de instancias locales supera el límite de tamaño. La búsqueda no se ha completado.",
        "fr": "La vérification des instances locales dépasse la limite de taille. La recherche n’est pas terminée.",
        "pt-BR": "A verificação das instâncias locais excede o limite de tamanho. A busca não foi concluída.",
        "pl": "Rozmiar sprawdzania lokalnych instancji przekracza limit. Wyszukiwanie nie zostało ukończone.",
        "zh-CN": "本地实例检查的数据量超出限制。搜索未完成。",
        "ja": "ローカルインスタンスの確認対象がサイズ制限を超えています。検索は完了していません。",
        "ar": "يتجاوز حجم فحص النسخ المحلية الحد المسموح. لم يكتمل البحث."
    },
    "Слишком много местных сборок для одной проверки. Поиск не завершён.": {
        "en": "There are too many local instances for one check. The search did not complete.",
        "de": "Für eine Prüfung sind zu viele lokale Instanzen vorhanden. Die Suche wurde nicht abgeschlossen.",
        "es": "Hay demasiadas instancias locales para una sola comprobación. La búsqueda no se ha completado.",
        "fr": "Il y a trop d’instances locales pour une seule vérification. La recherche n’est pas terminée.",
        "pt-BR": "Há instâncias locais demais para uma única verificação. A busca não foi concluída.",
        "pl": "Zbyt wiele lokalnych instancji do jednego sprawdzenia. Wyszukiwanie nie zostało ukończone.",
        "zh-CN": "本地实例数量超出单次检查限制。搜索未完成。",
        "ja": "一度に確認できるローカルインスタンスの数を超えています。検索は完了していません。",
        "ar": "عدد النسخ المحلية أكبر من حد الفحص الواحد. لم يكتمل البحث."
    },
    "Политика этого снимка пока не поддерживает поиск местных сборок.": {
        "en": "This snapshot policy does not yet support local instance search.",
        "de": "Die Richtlinie dieses Snapshots unterstützt die Suche nach lokalen Instanzen noch nicht.",
        "es": "La política de esta captura todavía no admite la búsqueda de instancias locales.",
        "fr": "La politique de cet instantané ne permet pas encore la recherche d’instances locales.",
        "pt-BR": "A política deste snapshot ainda não permite buscar instâncias locais.",
        "pl": "Zasady tej migawki nie obsługują jeszcze wyszukiwania lokalnych instancji.",
        "zh-CN": "此快照策略尚不支持搜索本地实例。",
        "ja": "このスナップショットの方式はまだローカルインスタンスの検索に対応していません。",
        "ar": "لا تدعم سياسة هذه اللقطة البحث عن النسخ المحلية بعد."
    },
    "Не удалось прочитать список местных сборок.": {
        "en": "Could not read the local instance list.",
        "de": "Die Liste lokaler Instanzen konnte nicht gelesen werden.",
        "es": "No se pudo leer la lista de instancias locales.",
        "fr": "Impossible de lire la liste des instances locales.",
        "pt-BR": "Não foi possível ler a lista de instâncias locais.",
        "pl": "Nie można odczytać listy lokalnych instancji.",
        "zh-CN": "无法读取本地实例列表。",
        "ja": "ローカルインスタンスの一覧を読み取れませんでした。",
        "ar": "تعذّرت قراءة قائمة النسخ المحلية."
    },
    "Не удалось подтвердить папку местных сборок.": {
        "en": "Could not verify the local instance folder.",
        "de": "Der Ordner der lokalen Instanzen konnte nicht bestätigt werden.",
        "es": "No se pudo verificar la carpeta de las instancias locales.",
        "fr": "Impossible de vérifier le dossier des instances locales.",
        "pt-BR": "Não foi possível verificar a pasta das instâncias locais.",
        "pl": "Nie można zweryfikować folderu lokalnych instancji.",
        "zh-CN": "无法验证本地实例文件夹。",
        "ja": "ローカルインスタンスのフォルダーを確認できませんでした。",
        "ar": "تعذّر التحقق من مجلد النسخ المحلية."
    },
    "Список сборок изменился во время проверки. Повтори поиск.": {
        "en": "The instance list changed during the check. Search again.",
        "de": "Die Instanzliste hat sich während der Prüfung geändert. Suche erneut.",
        "es": "La lista de instancias cambió durante la comprobación. Repite la búsqueda.",
        "fr": "La liste des instances a changé pendant la vérification. Relance la recherche.",
        "pt-BR": "A lista de instâncias mudou durante a verificação. Busque novamente.",
        "pl": "Lista instancji zmieniła się podczas sprawdzania. Wyszukaj ponownie.",
        "zh-CN": "检查期间实例列表发生了变化。请重新搜索。",
        "ja": "確認中にインスタンスの一覧が変更されました。再検索してください。",
        "ar": "تغيّرت قائمة النسخ أثناء الفحص. أعد البحث."
    },
    "Подготавливаются отдельные библиотеки запуска…": {
        "en": "Preparing separate launch libraries…",
        "de": "Separate Startbibliotheken werden vorbereitet…",
        "es": "Preparando bibliotecas de inicio separadas…",
        "fr": "Préparation des bibliothèques de lancement séparées…",
        "pt-BR": "Preparando bibliotecas de inicialização separadas…",
        "pl": "Przygotowywanie oddzielnych bibliotek uruchomienia…",
        "zh-CN": "正在准备独立的启动库…",
        "ja": "分離した起動ライブラリを準備中…",
        "ar": "جارٍ تجهيز مكتبات تشغيل منفصلة…"
    },
    "Этот способ запуска использует обычные библиотеки.": {
        "en": "This launch method uses the standard library files.",
        "de": "Diese Startmethode verwendet die üblichen Bibliotheksdateien.",
        "es": "Este método de inicio utiliza los archivos de biblioteca habituales.",
        "fr": "Cette méthode de lancement utilise les fichiers de bibliothèque habituels.",
        "pt-BR": "Este método de inicialização usa os arquivos de biblioteca habituais.",
        "pl": "Ten sposób uruchamiania korzysta ze zwykłych plików bibliotek.",
        "zh-CN": "此启动方式使用常规库文件。",
        "ja": "この起動方法では通常のライブラリファイルを使用します。",
        "ar": "تستخدم طريقة التشغيل هذه ملفات المكتبات المعتادة."
    },
    "Создаём отдельную сборку из сохранённых файлов…": {
        "en": "Creating a separate instance from the saved files…",
        "de": "Separate Instanz wird aus den gespeicherten Dateien erstellt…",
        "es": "Creando una instancia independiente a partir de los archivos guardados…",
        "fr": "Création d’une instance séparée à partir des fichiers enregistrés…",
        "pt-BR": "Criando uma instância separada a partir dos arquivos salvos…",
        "pl": "Tworzenie osobnej instancji z zapisanych plików…",
        "zh-CN": "正在使用保存的文件创建独立实例…",
        "ja": "保存済みファイルから別のインスタンスを作成中…",
        "ar": "جارٍ إنشاء نسخة مستقلة من الملفات المحفوظة…"
    },
    "Проверяем файлы новой сборки…": {
        "en": "Verifying the new instance’s files…",
        "de": "Dateien der neuen Instanz werden überprüft…",
        "es": "Verificando los archivos de la nueva instancia…",
        "fr": "Vérification des fichiers de la nouvelle instance…",
        "pt-BR": "Verificando os arquivos da nova instância…",
        "pl": "Sprawdzanie plików nowej instancji…",
        "zh-CN": "正在验证新实例的文件…",
        "ja": "新しいインスタンスのファイルを検証中…",
        "ar": "جارٍ التحقق من ملفات النسخة الجديدة…"
    },
    "Отдельная сборка создана из сохранённых файлов.": {
        "en": "A separate instance has been created from the saved files.",
        "de": "Eine separate Instanz wurde aus den gespeicherten Dateien erstellt.",
        "es": "Se ha creado una instancia independiente a partir de los archivos guardados.",
        "fr": "Une instance séparée a été créée à partir des fichiers enregistrés.",
        "pt-BR": "Uma instância separada foi criada a partir dos arquivos salvos.",
        "pl": "Utworzono osobną instancję z zapisanych plików.",
        "zh-CN": "已使用保存的文件创建独立实例。",
        "ja": "保存済みファイルから別のインスタンスを作成しました。",
        "ar": "أُنشئت نسخة مستقلة من الملفات المحفوظة."
    },
    "Создание отдельной сборки отменено.": {
        "en": "Creation of the separate instance was cancelled.",
        "de": "Die Erstellung der separaten Instanz wurde abgebrochen.",
        "es": "Se canceló la creación de la instancia independiente.",
        "fr": "La création de l’instance séparée a été annulée.",
        "pt-BR": "A criação da instância separada foi cancelada.",
        "pl": "Anulowano tworzenie osobnej instancji.",
        "zh-CN": "已取消创建独立实例。",
        "ja": "別のインスタンスの作成をキャンセルしました。",
        "ar": "أُلغي إنشاء النسخة المستقلة."
    },
    "Файлы подготовки встроенных модов перенаправлены. Файлы сохранены.": {
        "en": "The built-in mod preparation files are redirected. The files have been preserved.",
        "de": "Die Vorbereitungsdateien der integrierten Mods sind umgeleitet. Die Dateien wurden beibehalten.",
        "es": "Los archivos de preparación de los mods integrados están redirigidos. Los archivos se han conservado.",
        "fr": "Les fichiers de préparation des mods intégrés sont redirigés. Les fichiers ont été conservés.",
        "pt-BR": "Os arquivos de preparação dos mods integrados estão redirecionados. Os arquivos foram preservados.",
        "pl": "Pliki przygotowania wbudowanych modów są przekierowane. Pliki zostały zachowane.",
        "zh-CN": "内置模组的准备文件被重定向。文件已保留。",
        "ja": "組み込み Mod の準備ファイルがリダイレクトされています。ファイルは保持されています。",
        "ar": "تمت إعادة توجيه ملفات تجهيز المودات المدمجة. تم الاحتفاظ بالملفات."
    },
    "Повреждена запись подготовки встроенных модов.": {
        "en": "The built-in mod preparation record is corrupted.",
        "de": "Der Vorbereitungseintrag der integrierten Mods ist beschädigt.",
        "es": "El registro de preparación de los mods integrados está dañado.",
        "fr": "L’enregistrement de préparation des mods intégrés est corrompu.",
        "pt-BR": "O registro de preparação dos mods integrados está corrompido.",
        "pl": "Zapis przygotowania wbudowanych modów jest uszkodzony.",
        "zh-CN": "内置模组的准备记录已损坏。",
        "ja": "組み込み Mod の準備記録が破損しています。",
        "ar": "سجل تجهيز المودات المدمجة تالف."
    },
    "Список встроенных модов слишком велик.": {
        "en": "The built-in mod list is too large.",
        "de": "Die Liste der integrierten Mods ist zu groß.",
        "es": "La lista de mods integrados es demasiado grande.",
        "fr": "La liste des mods intégrés est trop volumineuse.",
        "pt-BR": "A lista de mods integrados é muito grande.",
        "pl": "Lista wbudowanych modów jest zbyt duża.",
        "zh-CN": "内置模组列表过大。",
        "ja": "組み込み Mod のリストが大きすぎます。",
        "ar": "قائمة المودات المدمجة كبيرة جدًا."
    },
    "План встроенных модов изменился во время подготовки. Повтори операцию.": {
        "en": "The built-in mod plan changed during preparation. Try the operation again.",
        "de": "Der Plan der integrierten Mods wurde während der Vorbereitung geändert. Wiederhole den Vorgang.",
        "es": "El plan de mods integrados cambió durante la preparación. Repite la operación.",
        "fr": "Le plan des mods intégrés a changé pendant la préparation. Réessaie l’opération.",
        "pt-BR": "O plano dos mods integrados mudou durante a preparação. Repita a operação.",
        "pl": "Plan wbudowanych modów zmienił się podczas przygotowania. Powtórz operację.",
        "zh-CN": "内置模组计划在准备期间发生了变化。请重试操作。",
        "ja": "準備中に組み込み Mod の計画が変更されました。もう一度操作してください。",
        "ar": "تغيّرت خطة المودات المدمجة أثناء التجهيز. أعد المحاولة."
    },
    "Повреждён план загрузчика встроенных модов.": {
        "en": "The loader plan for the built-in mods is corrupted.",
        "de": "Der Loader-Plan der integrierten Mods ist beschädigt.",
        "es": "El plan del cargador para los mods integrados está dañado.",
        "fr": "Le plan du chargeur pour les mods intégrés est corrompu.",
        "pt-BR": "O plano do carregador dos mods integrados está corrompido.",
        "pl": "Plan programu ładującego dla wbudowanych modów jest uszkodzony.",
        "zh-CN": "内置模组的加载器计划已损坏。",
        "ja": "組み込み Mod 用のローダー計画が破損しています。",
        "ar": "خطة المحمّل الخاصة بالمودات المدمجة تالفة."
    },
    "Для выбранного загрузчика нет подготовки встроенных модов.": {
        "en": "Built-in mod preparation is unavailable for the selected loader.",
        "de": "Für den ausgewählten Loader ist keine Vorbereitung integrierter Mods verfügbar.",
        "es": "La preparación de mods integrados no está disponible para el cargador seleccionado.",
        "fr": "La préparation des mods intégrés n’est pas disponible pour le chargeur sélectionné.",
        "pt-BR": "A preparação dos mods integrados não está disponível para o carregador selecionado.",
        "pl": "Przygotowanie wbudowanych modów jest niedostępne dla wybranego programu ładującego.",
        "zh-CN": "所选加载器不支持准备内置模组。",
        "ja": "選択したローダーでは組み込み Mod の準備を利用できません。",
        "ar": "تجهيز المودات المدمجة غير متاح للمحمّل المحدد."
    },
    "Повреждена квитанция встроенных модов.": {
        "en": "The built-in mod receipt is corrupted.",
        "de": "Der Beleg der integrierten Mods ist beschädigt.",
        "es": "El comprobante de los mods integrados está dañado.",
        "fr": "Le reçu des mods intégrés est corrompu.",
        "pt-BR": "O comprovante dos mods integrados está corrompido.",
        "pl": "Potwierdzenie wbudowanych modów jest uszkodzone.",
        "zh-CN": "内置模组的凭据已损坏。",
        "ja": "組み込み Mod の記録ファイルが破損しています。",
        "ar": "إيصال المودات المدمجة تالف."
    },
    "В сборке включены два компонента смены скина. Проверь список модов перед запуском.": {
        "en": "Two skin-changing components are enabled in this instance. Check the mod list before launching.",
        "de": "In dieser Instanz sind zwei Komponenten zum Skin-Wechsel aktiviert. Prüfe vor dem Start die Mod-Liste.",
        "es": "Hay dos componentes para cambiar de aspecto activados en esta instancia. Revisa la lista de mods antes de iniciarla.",
        "fr": "Deux composants de changement de skin sont activés dans cette instance. Vérifie la liste des mods avant le lancement.",
        "pt-BR": "Dois componentes de troca de skin estão ativados nesta instância. Verifique a lista de mods antes de iniciar.",
        "pl": "W tej instancji włączono dwa komponenty zmiany skórki. Sprawdź listę modów przed uruchomieniem.",
        "zh-CN": "此实例启用了两个皮肤切换组件。请在启动前检查模组列表。",
        "ja": "このインスタンスではスキン変更コンポーネントが 2 つ有効になっています。起動前に Mod リストを確認してください。",
        "ar": "تم تفعيل مكوّنين لتغيير المظهر في هذه النسخة. تحقّق من قائمة المودات قبل التشغيل."
    },
    "Встроенный гардероб не соответствует версии сборки. Файлы сохранены; проверь список модов.": {
        "en": "The built-in wardrobe does not match the instance version. The files have been preserved; check the mod list.",
        "de": "Die integrierte Garderobe passt nicht zur Version der Instanz. Die Dateien wurden beibehalten; prüfe die Mod-Liste.",
        "es": "El guardarropa integrado no coincide con la versión de la instancia. Los archivos se han conservado; revisa la lista de mods.",
        "fr": "La garde-robe intégrée ne correspond pas à la version de l’instance. Les fichiers ont été conservés ; vérifie la liste des mods.",
        "pt-BR": "O guarda-roupa integrado não corresponde à versão da instância. Os arquivos foram preservados; verifique a lista de mods.",
        "pl": "Wbudowana garderoba nie pasuje do wersji instancji. Pliki zostały zachowane; sprawdź listę modów.",
        "zh-CN": "内置衣柜与实例版本不匹配。文件已保留；请检查模组列表。",
        "ja": "組み込みワードローブがインスタンスのバージョンと一致しません。ファイルは保持されています。Mod リストを確認してください。",
        "ar": "خزانة المظاهر المدمجة لا تتوافق مع إصدار النسخة. تم الاحتفاظ بالملفات؛ تحقّق من قائمة المودات."
    },
    "Комплект встроенного гардероба неполон. Повтори подготовку сборки перед запуском.": {
        "en": "The built-in wardrobe is missing components. Prepare the instance again before launching.",
        "de": "Der integrierten Garderobe fehlen Komponenten. Bereite die Instanz vor dem Start erneut vor.",
        "es": "Faltan componentes del guardarropa integrado. Vuelve a preparar la instancia antes de iniciarla.",
        "fr": "Il manque des composants à la garde-robe intégrée. Prépare à nouveau l’instance avant de la lancer.",
        "pt-BR": "Faltam componentes do guarda-roupa integrado. Prepare a instância novamente antes de iniciar.",
        "pl": "Brakuje komponentów wbudowanej garderoby. Przygotuj instancję ponownie przed uruchomieniem.",
        "zh-CN": "内置衣柜缺少组件。请在启动前重新准备实例。",
        "ja": "組み込みワードローブのコンポーネントが不足しています。起動前にインスタンスをもう一度準備してください。",
        "ar": "بعض مكوّنات خزانة المظاهر المدمجة مفقودة. أعد تجهيز النسخة قبل تشغيلها."
    },
    "Встроенные моды подготовлены для другой сборки. Файлы сохранены.": {
        "en": "The built-in mods were prepared for a different instance. The files have been preserved.",
        "de": "Die integrierten Mods wurden für eine andere Instanz vorbereitet. Die Dateien wurden beibehalten.",
        "es": "Los mods integrados se prepararon para otra instancia. Los archivos se han conservado.",
        "fr": "Les mods intégrés ont été préparés pour une autre instance. Les fichiers ont été conservés.",
        "pt-BR": "Os mods integrados foram preparados para outra instância. Os arquivos foram preservados.",
        "pl": "Wbudowane mody zostały przygotowane dla innej instancji. Pliki zostały zachowane.",
        "zh-CN": "内置模组是为另一个实例准备的。文件已保留。",
        "ja": "組み込み Mod は別のインスタンス用に準備されています。ファイルは保持されています。",
        "ar": "تم تجهيز المودات المدمجة لنسخة أخرى. تم الاحتفاظ بالملفات."
    },
    "CustomSkinLoader отключён в сборке. Файл сохранён; включи его в списке модов.": {
        "en": "CustomSkinLoader is disabled in this instance. The file has been preserved; enable it in the mod list.",
        "de": "CustomSkinLoader ist in dieser Instanz deaktiviert. Die Datei wurde beibehalten; aktiviere ihn in der Mod-Liste.",
        "es": "CustomSkinLoader está desactivado en esta instancia. El archivo se ha conservado; actívalo en la lista de mods.",
        "fr": "CustomSkinLoader est désactivé dans cette instance. Le fichier a été conservé ; active-le dans la liste des mods.",
        "pt-BR": "O CustomSkinLoader está desativado nesta instância. O arquivo foi preservado; ative-o na lista de mods.",
        "pl": "CustomSkinLoader jest wyłączony w tej instancji. Plik został zachowany; włącz go na liście modów.",
        "zh-CN": "此实例中的 CustomSkinLoader 已禁用。文件已保留；请在模组列表中启用它。",
        "ja": "このインスタンスでは CustomSkinLoader が無効になっています。ファイルは保持されています。Mod リストで有効にしてください。",
        "ar": "تم تعطيل CustomSkinLoader في هذه النسخة. تم الاحتفاظ بالملف؛ فعّله من قائمة المودات."
    },
    "Готовим встроенный CustomSkinLoader…": {
        "en": "Preparing built-in CustomSkinLoader…",
        "de": "Integrierten CustomSkinLoader vorbereiten…",
        "es": "Preparando CustomSkinLoader integrado…",
        "fr": "Préparation de CustomSkinLoader intégré…",
        "pt-BR": "Preparando o CustomSkinLoader integrado…",
        "pl": "Przygotowywanie wbudowanego CustomSkinLoader…",
        "zh-CN": "正在准备内置 CustomSkinLoader…",
        "ja": "組み込み CustomSkinLoader を準備中…",
        "ar": "جارٍ تجهيز CustomSkinLoader المدمج…"
    },
    "Некорректный запрос автосохранения профиля.": {
        "en": "Invalid profile autosave request.",
        "de": "Ungültige Anfrage zum automatischen Speichern des Profils.",
        "es": "Solicitud de guardado automático del perfil no válida.",
        "fr": "Requête d’enregistrement automatique du profil invalide.",
        "pt-BR": "Solicitação de salvamento automático do perfil inválida.",
        "pl": "Nieprawidłowe żądanie automatycznego zapisu profilu.",
        "zh-CN": "个人资料自动保存请求无效。",
        "ja": "プロフィールの自動保存リクエストが無効です。",
        "ar": "طلب الحفظ التلقائي للملف الشخصي غير صالح."
    },
    "Открыто слишком много сессий автосохранения профиля.": {
        "en": "Too many profile autosave sessions are open.",
        "de": "Es sind zu viele Sitzungen zum automatischen Speichern des Profils geöffnet.",
        "es": "Hay demasiadas sesiones de guardado automático del perfil abiertas.",
        "fr": "Trop de sessions d’enregistrement automatique du profil sont ouvertes.",
        "pt-BR": "Há muitas sessões de salvamento automático do perfil abertas.",
        "pl": "Otwartych jest zbyt wiele sesji automatycznego zapisu profilu.",
        "zh-CN": "打开的个人资料自动保存会话过多。",
        "ja": "プロフィールの自動保存セッションが多すぎます。",
        "ar": "هناك عدد كبير جدًا من جلسات الحفظ التلقائي للملف الشخصي المفتوحة."
    },
    "Выбери скин в формате PNG.": {
        "en": "Choose a skin in PNG format.",
        "de": "Wähle einen Skin im PNG-Format.",
        "es": "Elige un aspecto en formato PNG.",
        "fr": "Choisis un skin au format PNG.",
        "pt-BR": "Escolha uma skin no formato PNG.",
        "pl": "Wybierz skórkę w formacie PNG.",
        "zh-CN": "请选择 PNG 格式的皮肤。",
        "ja": "PNG 形式のスキンを選択してください。",
        "ar": "اختر مظهرًا بصيغة PNG."
    },
    "Файл скина превышает 1 МБ.": {
        "en": "The skin file exceeds 1 MB.",
        "de": "Die Skin-Datei ist größer als 1 MB.",
        "es": "El archivo del aspecto supera 1 MB.",
        "fr": "Le fichier du skin dépasse 1 Mo.",
        "pt-BR": "O arquivo da skin excede 1 MB.",
        "pl": "Plik skórki przekracza 1 MB.",
        "zh-CN": "皮肤文件超过 1 MB。",
        "ja": "スキンファイルが 1 MB を超えています。",
        "ar": "يتجاوز حجم ملف المظهر 1 ميغابايت."
    },
    "Укажи имя своего профиля Minecraft.": {
        "en": "Enter your Minecraft profile name.",
        "de": "Gib den Namen deines Minecraft-Profils ein.",
        "es": "Introduce el nombre de tu perfil de Minecraft.",
        "fr": "Saisis le nom de ton profil Minecraft.",
        "pt-BR": "Informe o nome do seu perfil do Minecraft.",
        "pl": "Podaj nazwę swojego profilu Minecraft.",
        "zh-CN": "请输入你的 Minecraft 个人资料名称。",
        "ja": "Minecraft のプロフィール名を入力してください。",
        "ar": "أدخل اسم ملفك الشخصي في Minecraft."
    },
    "Успешно сохранено": {
        "en": "Saved successfully",
        "de": "Erfolgreich gespeichert",
        "es": "Guardado correctamente",
        "fr": "Enregistré avec succès",
        "pt-BR": "Salvo com sucesso",
        "pl": "Zapisano pomyślnie",
        "zh-CN": "保存成功",
        "ja": "保存しました",
        "ar": "تم الحفظ بنجاح"
    },
    "Встроенные компоненты сборки готовы.": {
        "en": "The instance’s built-in components are ready.",
        "de": "Die integrierten Komponenten der Instanz sind bereit.",
        "es": "Los componentes integrados de la instancia están listos.",
        "fr": "Les composants intégrés de l’instance sont prêts.",
        "pt-BR": "Os componentes integrados da instância estão prontos.",
        "pl": "Wbudowane komponenty instancji są gotowe.",
        "zh-CN": "实例的内置组件已准备就绪。",
        "ja": "インスタンスの組み込みコンポーネントの準備ができました。",
        "ar": "المكوّنات المدمجة للنسخة جاهزة."
    },
    "Встроенные компоненты начальной сборки готовы.": {
        "en": "The starter instance’s built-in components are ready.",
        "de": "Die integrierten Komponenten der Startinstanz sind bereit.",
        "es": "Los componentes integrados de la instancia inicial están listos.",
        "fr": "Les composants intégrés de l’instance initiale sont prêts.",
        "pt-BR": "Os componentes integrados da instância inicial estão prontos.",
        "pl": "Wbudowane komponenty początkowej instancji są gotowe.",
        "zh-CN": "初始实例的内置组件已准备就绪。",
        "ja": "初期インスタンスの組み込みコンポーネントの準備ができました。",
        "ar": "المكوّنات المدمجة للنسخة الأولية جاهزة."
    },
    "Сборка создана. Встроенные компоненты готовы.": {
        "en": "Instance created. The built-in components are ready.",
        "de": "Instanz erstellt. Die integrierten Komponenten sind bereit.",
        "es": "Instancia creada. Los componentes integrados están listos.",
        "fr": "Instance créée. Les composants intégrés sont prêts.",
        "pt-BR": "Instância criada. Os componentes integrados estão prontos.",
        "pl": "Instancja została utworzona. Wbudowane komponenty są gotowe.",
        "zh-CN": "实例已创建。内置组件已准备就绪。",
        "ja": "インスタンスを作成しました。組み込みコンポーネントの準備ができました。",
        "ar": "تم إنشاء النسخة. المكوّنات المدمجة جاهزة."
    },
    "Этот файл входит во встроенные компоненты выбранной сборки.": {
        "en": "This file is part of the selected instance’s built-in components.",
        "de": "Diese Datei gehört zu den integrierten Komponenten der ausgewählten Instanz.",
        "es": "Este archivo forma parte de los componentes integrados de la instancia seleccionada.",
        "fr": "Ce fichier fait partie des composants intégrés de l’instance sélectionnée.",
        "pt-BR": "Este arquivo faz parte dos componentes integrados da instância selecionada.",
        "pl": "Ten plik jest częścią wbudowanych komponentów wybranej instancji.",
        "zh-CN": "此文件属于所选实例的内置组件。",
        "ja": "このファイルは選択したインスタンスの組み込みコンポーネントの一部です。",
        "ar": "هذا الملف جزء من المكوّنات المدمجة للنسخة المحددة."
    },
    "Не удалось сохранить выбранный скин Skinss+. Прежний компонент и файлы оставлены без изменений.": {
        "en": "Could not preserve the selected Skinss+ skin. The previous component and files were left unchanged.",
        "de": "Der ausgewählte Skinss+-Skin konnte nicht erhalten werden. Die bisherige Komponente und die Dateien bleiben unverändert.",
        "es": "No se pudo conservar el aspecto seleccionado de Skinss+. El componente anterior y los archivos se dejaron sin cambios.",
        "fr": "Impossible de conserver le skin Skinss+ sélectionné. L’ancien composant et les fichiers ont été laissés intacts.",
        "pt-BR": "Não foi possível preservar a skin selecionada do Skinss+. O componente anterior e os arquivos foram mantidos sem alterações.",
        "pl": "Nie udało się zachować wybranej skórki Skinss+. Poprzedni komponent i pliki pozostały bez zmian.",
        "zh-CN": "无法保留所选的 Skinss+ 皮肤。之前的组件和文件均保持不变。",
        "ja": "選択した Skinss+ のスキンを保持できませんでした。以前のコンポーネントとファイルは変更されていません。",
        "ar": "تعذّر الاحتفاظ بمظهر Skinss+ المحدد. تُرك المكوّن السابق والملفات دون تغيير."
    },
    "У этой версии Skinss+ нет меню. В игре используй /skinss skin classic <файл.png> или /skinss skin slim <файл.png>.": {
        "en": "This version of Skinss+ has no menu. In the game, use /skinss skin classic <file.png> or /skinss skin slim <file.png>.",
        "de": "Diese Version von Skinss+ hat kein Menü. Verwende im Spiel /skinss skin classic <file.png> oder /skinss skin slim <file.png>.",
        "es": "Esta versión de Skinss+ no tiene menú. En el juego, usa /skinss skin classic <file.png> o /skinss skin slim <file.png>.",
        "fr": "Cette version de Skinss+ n’a pas de menu. Dans le jeu, utilise /skinss skin classic <file.png> ou /skinss skin slim <file.png>.",
        "pt-BR": "Esta versão do Skinss+ não tem menu. No jogo, use /skinss skin classic <file.png> ou /skinss skin slim <file.png>.",
        "pl": "Ta wersja Skinss+ nie ma menu. W grze użyj /skinss skin classic <file.png> lub /skinss skin slim <file.png>.",
        "zh-CN": "此版本的 Skinss+ 没有菜单。请在游戏中使用 /skinss skin classic <file.png> 或 /skinss skin slim <file.png>。",
        "ja": "このバージョンの Skinss+ にはメニューがありません。ゲーム内で /skinss skin classic <file.png> または /skinss skin slim <file.png> を使ってください。",
        "ar": "لا تحتوي هذه النسخة من Skinss+ على قائمة. داخل اللعبة استخدم /skinss skin classic <file.png> أو /skinss skin slim <file.png>."
    },
    "Не удалось определить версию загрузчика для гардероба. Повтори запуск сборки после её подготовки.": {
        "en": "Could not determine the loader version for the wardrobe. Launch the instance again after preparing it.",
        "de": "Die Loader-Version für die Garderobe konnte nicht ermittelt werden. Starte die Instanz nach der Vorbereitung erneut.",
        "es": "No se pudo determinar la versión del cargador para el guardarropa. Vuelve a iniciar la instancia después de prepararla.",
        "fr": "Impossible de déterminer la version du chargeur pour la garde-robe. Relance l’instance après sa préparation.",
        "pt-BR": "Não foi possível determinar a versão do carregador para o guarda-roupa. Inicie a instância novamente após prepará-la.",
        "pl": "Nie udało się ustalić wersji programu ładującego dla garderoby. Uruchom instancję ponownie po jej przygotowaniu.",
        "zh-CN": "无法确定衣柜所需的加载器版本。请在准备实例后重新启动。",
        "ja": "ワードローブ用のローダーバージョンを確認できませんでした。インスタンスの準備後にもう一度起動してください。",
        "ar": "تعذّر تحديد إصدار المحمّل لخزانة المظاهر. أعد تشغيل النسخة بعد تجهيزها."
    },
    "У сборки пока нет журнала. Войди в настольный Steam и запусти сборку через BlockHarbor.": {
        "en": "This instance has no log yet. Sign in to the Steam desktop app and launch the instance through BlockHarbor.",
        "de": "Diese Instanz hat noch kein Protokoll. Melde dich in der Steam-Desktop-App an und starte die Instanz über BlockHarbor.",
        "es": "Esta instancia aún no tiene un registro. Inicia sesión en la aplicación de escritorio de Steam e inicia la instancia desde BlockHarbor.",
        "fr": "Cette instance n’a pas encore de journal. Connecte-toi à l’application de bureau Steam et lance l’instance via BlockHarbor.",
        "pt-BR": "Esta instância ainda não tem um registro. Entre no aplicativo Steam para desktop e inicie a instância pelo BlockHarbor.",
        "pl": "Ta instancja nie ma jeszcze dziennika. Zaloguj się do aplikacji Steam i uruchom instancję przez BlockHarbor.",
        "zh-CN": "此实例尚无日志。请登录 Steam 桌面客户端，然后通过 BlockHarbor 启动实例。",
        "ja": "このインスタンスにはまだログがありません。Steam のデスクトップアプリにサインインし、BlockHarbor からインスタンスを起動してください。",
        "ar": "لا يوجد سجل لهذه النسخة بعد. سجّل الدخول إلى تطبيق Steam لسطح المكتب وشغّل النسخة عبر BlockHarbor."
    },
    "В прочитанной части последнего журнала нет сведений о соединении e4steam.": {
        "en": "The part of the latest log that was read contains no e4steam connection information.",
        "de": "Der gelesene Teil des letzten Protokolls enthält keine Angaben zur e4steam-Verbindung.",
        "es": "La parte leída del último registro no contiene información sobre la conexión de e4steam.",
        "fr": "La partie consultée du dernier journal ne contient aucune information sur la connexion e4steam.",
        "pt-BR": "A parte lida do registro mais recente não contém informações sobre a conexão do e4steam.",
        "pl": "Odczytany fragment najnowszego dziennika nie zawiera informacji o połączeniu e4steam.",
        "zh-CN": "已读取的最新日志片段中没有 e4steam 连接信息。",
        "ja": "最新ログの読み取った部分には、e4steam の接続情報がありません。",
        "ar": "لا يحتوي الجزء المقروء من أحدث سجل على معلومات عن اتصال e4steam."
    },
    "Steam API подключился. Хозяин может открыть одиночный мир для друзей.": {
        "en": "The Steam API connected. The host can open a single-player world to friends.",
        "de": "Die Steam-API wurde verbunden. Der Host kann eine Einzelspielerwelt für Freunde öffnen.",
        "es": "La API de Steam se conectó. El anfitrión puede abrir un mundo individual para sus amigos.",
        "fr": "La connexion à l’API Steam a été établie. L’hôte peut ouvrir un monde solo à ses amis.",
        "pt-BR": "A API do Steam se conectou. O anfitrião pode abrir um mundo individual para os amigos.",
        "pl": "Nawiązano połączenie z API Steam. Gospodarz może udostępnić znajomym świat jednoosobowy.",
        "zh-CN": "Steam API 已连接。房主可以向好友开放单人世界。",
        "ja": "Steam API に接続しました。ホストはシングルプレイのワールドをフレンドに公開できます。",
        "ar": "تم الاتصال بواجهة Steam API. يمكن للمضيف فتح عالم فردي للأصدقاء."
    },
    "e4steam открыл мир через Steam. Используй приглашение или зелёный адрес этого сеанса.": {
        "en": "e4steam opened the world through Steam. Use an invitation or the green address for this session.",
        "de": "e4steam hat die Welt über Steam geöffnet. Nutze eine Einladung oder die grüne Adresse dieser Sitzung.",
        "es": "e4steam abrió el mundo a través de Steam. Usa una invitación o la dirección verde de esta sesión.",
        "fr": "e4steam a ouvert le monde via Steam. Utilise une invitation ou l’adresse verte de cette session.",
        "pt-BR": "O e4steam abriu o mundo pelo Steam. Use um convite ou o endereço verde desta sessão.",
        "pl": "e4steam udostępnił świat przez Steam. Użyj zaproszenia lub zielonego adresu tej sesji.",
        "zh-CN": "e4steam 已通过 Steam 开放世界。请使用邀请或本次会话的绿色地址。",
        "ja": "e4steam が Steam 経由でワールドを公開しました。招待またはこのセッションの緑色のアドレスを使ってください。",
        "ar": "فتح e4steam العالم عبر Steam. استخدم دعوة أو العنوان الأخضر لهذه الجلسة."
    },
    "e4steam открыл локальное соединение к Steam хозяина. Завершение входа подтверждается в самом мире.": {
        "en": "e4steam opened a local connection to the host's Steam. Joining is confirmed only inside the world.",
        "de": "e4steam hat eine lokale Verbindung zum Steam des Hosts geöffnet. Der erfolgreiche Beitritt wird erst in der Welt bestätigt.",
        "es": "e4steam abrió una conexión local al Steam del anfitrión. La entrada se confirma dentro del propio mundo.",
        "fr": "e4steam a ouvert une connexion locale au Steam de l’hôte. L’entrée n’est confirmée qu’une fois dans le monde.",
        "pt-BR": "O e4steam abriu uma conexão local com o Steam do anfitrião. A entrada só é confirmada dentro do mundo.",
        "pl": "e4steam otworzył lokalne połączenie ze Steam gospodarza. Dołączenie jest potwierdzone dopiero wewnątrz świata.",
        "zh-CN": "e4steam 已建立连接房主 Steam 的本地连接。是否成功加入需要在世界中确认。",
        "ja": "e4steam がホストの Steam へのローカル接続を開きました。参加完了はワールド内で確認してください。",
        "ar": "فتح e4steam اتصالًا محليًا بـ Steam لدى المضيف. لا يتأكد اكتمال الدخول إلا داخل العالم."
    },
    "Minecraft не подключился к Steam. Войди в Steam, затем запусти сборку из BlockHarbor. Обе программы открой от одного пользователя Windows с обычными правами.": {
        "en": "Minecraft did not connect to Steam. Sign in to Steam, then launch the instance from BlockHarbor. Run both programs under the same Windows account with normal permissions.",
        "de": "Minecraft konnte keine Verbindung zu Steam herstellen. Melde dich bei Steam an und starte die Instanz aus BlockHarbor. Öffne beide Programme mit demselben Windows-Konto und normalen Rechten.",
        "es": "Minecraft no se conectó a Steam. Inicia sesión en Steam y luego inicia la instancia desde BlockHarbor. Abre ambos programas con la misma cuenta de Windows y permisos normales.",
        "fr": "Minecraft ne s’est pas connecté à Steam. Connecte-toi à Steam, puis lance l’instance depuis BlockHarbor. Ouvre les deux programmes avec le même compte Windows et des droits normaux.",
        "pt-BR": "O Minecraft não se conectou ao Steam. Entre no Steam e inicie a instância pelo BlockHarbor. Abra os dois programas com a mesma conta do Windows e permissões normais.",
        "pl": "Minecraft nie połączył się ze Steam. Zaloguj się do Steam, a następnie uruchom instancję z BlockHarbor. Otwórz oba programy na tym samym koncie Windows ze zwykłymi uprawnieniami.",
        "zh-CN": "Minecraft 未连接到 Steam。请登录 Steam，然后从 BlockHarbor 启动实例。两个程序应使用同一 Windows 账户并以普通权限运行。",
        "ja": "Minecraft が Steam に接続できませんでした。Steam にサインインしてから BlockHarbor で起動してください。両方のプログラムを同じ Windows アカウントで、通常の権限で実行してください。",
        "ar": "لم يتصل Minecraft بـ Steam. سجّل الدخول إلى Steam ثم شغّل النسخة من BlockHarbor. افتح البرنامجين من حساب Windows نفسه بصلاحيات عادية."
    },
    "Steam повторяет создание лобби. Оставь мир открытым и дождись зелёного адреса в чате.": {
        "en": "Steam is retrying lobby creation. Keep the world open and wait for the green address in chat.",
        "de": "Steam versucht erneut, eine Lobby zu erstellen. Lass die Welt offen und warte auf die grüne Adresse im Chat.",
        "es": "Steam está reintentando crear la sala. Mantén el mundo abierto y espera la dirección verde en el chat.",
        "fr": "Steam réessaie de créer le salon. Laisse le monde ouvert et attends l’adresse verte dans le chat.",
        "pt-BR": "O Steam está tentando criar a sala novamente. Mantenha o mundo aberto e espere o endereço verde no chat.",
        "pl": "Steam ponawia tworzenie lobby. Pozostaw świat otwarty i poczekaj na zielony adres na czacie.",
        "zh-CN": "Steam 正在重试创建大厅。请保持世界开启，等待聊天中出现绿色地址。",
        "ja": "Steam がロビーの作成を再試行しています。ワールドを開いたまま、チャットに緑色のアドレスが表示されるのを待ってください。",
        "ar": "يعيد Steam محاولة إنشاء الردهة. أبقِ العالم مفتوحًا وانتظر ظهور العنوان الأخضر في الدردشة."
    },
    "Лобби приглашений недоступно, но e4steam продолжает делиться миром по адресу. В режиме «Для друзей Steam» друг может вставить новый зелёный адрес в «Прямое подключение».": {
        "en": "The invitation lobby is unavailable, but e4steam is still sharing the world by address. In Friends on Steam mode, your friend can paste the new green address into Direct Connection.",
        "de": "Die Einladungs-Lobby ist nicht verfügbar, aber e4steam teilt die Welt weiterhin über eine Adresse. Im Modus „Für Steam-Freunde“ kann dein Freund die neue grüne Adresse unter „Direkt verbinden“ einfügen.",
        "es": "La sala de invitaciones no está disponible, pero e4steam sigue compartiendo el mundo por dirección. En el modo «Para amigos de Steam», tu amigo puede pegar la nueva dirección verde en «Conexión directa».",
        "fr": "Le salon d’invitations est indisponible, mais e4steam partage toujours le monde par adresse. En mode « Pour les amis Steam », ton ami peut coller la nouvelle adresse verte dans « Connexion directe ».",
        "pt-BR": "A sala de convites está indisponível, mas o e4steam continua compartilhando o mundo por endereço. No modo «Para amigos do Steam», seu amigo pode colar o novo endereço verde em «Conexão direta».",
        "pl": "Lobby zaproszeń jest niedostępne, ale e4steam nadal udostępnia świat przez adres. W trybie „Dla znajomych Steam” znajomy może wkleić nowy zielony adres w polu „Połączenie bezpośrednie”.",
        "zh-CN": "邀请大厅不可用，但 e4steam 仍可通过地址分享世界。在“Steam 好友”模式下，好友可以将新的绿色地址粘贴到“直接连接”中。",
        "ja": "招待ロビーは利用できませんが、e4steam はアドレス経由でワールドを共有し続けています。「Steam フレンド向け」モードでは、フレンドが新しい緑色のアドレスを「ダイレクト接続」に貼り付けて参加できます。",
        "ar": "ردهة الدعوات غير متاحة، لكن e4steam ما زال يشارك العالم عبر العنوان. في وضع «لأصدقاء Steam»، يستطيع صديقك لصق العنوان الأخضر الجديد في «الاتصال المباشر»."
    },
    "Steam не создал лобби. Открой мир заново в режиме «Для друзей Steam» и дождись зелёного адреса. Проверь, что на обоих компьютерах сеть пропускает игровой трафик Steam.": {
        "en": "Steam did not create a lobby. Reopen the world in Friends on Steam mode and wait for the green address. Check that the network allows Steam game traffic on both PCs.",
        "de": "Steam hat keine Lobby erstellt. Öffne die Welt erneut im Modus „Für Steam-Freunde“ und warte auf die grüne Adresse. Prüfe, ob das Netzwerk auf beiden PCs Steam-Spielverkehr zulässt.",
        "es": "Steam no creó una sala. Vuelve a abrir el mundo en el modo «Para amigos de Steam» y espera la dirección verde. Comprueba que la red permita el tráfico de juegos de Steam en ambos PC.",
        "fr": "Steam n’a pas créé de salon. Rouvre le monde en mode « Pour les amis Steam » et attends l’adresse verte. Vérifie que le réseau autorise le trafic de jeu Steam sur les deux PC.",
        "pt-BR": "O Steam não criou uma sala. Reabra o mundo no modo «Para amigos do Steam» e espere o endereço verde. Verifique se a rede permite o tráfego de jogos do Steam nos dois PCs.",
        "pl": "Steam nie utworzył lobby. Otwórz świat ponownie w trybie „Dla znajomych Steam” i poczekaj na zielony adres. Sprawdź, czy sieć na obu komputerach przepuszcza ruch gier Steam.",
        "zh-CN": "Steam 未创建大厅。请以“Steam 好友”模式重新开放世界并等待绿色地址。请确认两台电脑的网络都允许 Steam 游戏流量。",
        "ja": "Steam がロビーを作成できませんでした。「Steam フレンド向け」モードでワールドを開き直し、緑色のアドレスを待ってください。両方の PC で Steam のゲーム通信が許可されているか確認してください。",
        "ar": "لم ينشئ Steam ردهة. أعد فتح العالم في وضع «لأصدقاء Steam» وانتظر العنوان الأخضر. تحقّق من سماح الشبكة بحركة ألعاب Steam على الجهازين."
    },
    "Последняя попытка связи с участником завершилась ошибкой транспорта Steam. Проверь игровой трафик Steam на обоих компьютерах и повтори вход с актуальным адресом.": {
        "en": "The latest connection attempt to a participant ended with a Steam transport error. Check Steam game traffic on both PCs and try joining again with the current address.",
        "de": "Der letzte Verbindungsversuch zu einem Teilnehmer endete mit einem Steam-Transportfehler. Prüfe den Steam-Spielverkehr auf beiden PCs und versuche den Beitritt mit der aktuellen Adresse erneut.",
        "es": "El último intento de conexión con un participante terminó con un error de transporte de Steam. Revisa el tráfico de juegos de Steam en ambos PC e intenta entrar con la dirección actual.",
        "fr": "La dernière tentative de connexion à un participant a échoué avec une erreur de transport Steam. Vérifie le trafic de jeu Steam sur les deux PC et réessaie avec l’adresse actuelle.",
        "pt-BR": "A última tentativa de conexão com um participante terminou com um erro de transporte do Steam. Verifique o tráfego de jogos do Steam nos dois PCs e tente entrar com o endereço atual.",
        "pl": "Ostatnia próba połączenia z uczestnikiem zakończyła się błędem transportu Steam. Sprawdź ruch gier Steam na obu komputerach i ponów wejście z aktualnym adresem.",
        "zh-CN": "最近一次与玩家连接的尝试出现 Steam 传输错误。请检查两台电脑的 Steam 游戏流量，并使用当前地址重新加入。",
        "ja": "参加者への直近の接続試行で Steam の通信エラーが発生しました。両方の PC の Steam ゲーム通信を確認し、現在のアドレスで再度参加してください。",
        "ar": "انتهت آخر محاولة اتصال بأحد المشاركين بخطأ في نقل Steam. تحقّق من حركة ألعاب Steam على الجهازين وأعد الدخول باستخدام العنوان الحالي."
    },
    "Гостю не удалось открыть соединение. Сверь сборки и режим доступа, затем попроси у хозяина приглашение или адрес текущего сеанса.": {
        "en": "The guest could not open a connection. Compare the instances and access mode, then ask the host for an invitation or the current session address.",
        "de": "Der Gast konnte keine Verbindung öffnen. Gleiche die Instanzen und den Zugriffsmodus ab und bitte den Host um eine Einladung oder die Adresse der aktuellen Sitzung.",
        "es": "El invitado no pudo abrir la conexión. Compara las instancias y el modo de acceso, y pide al anfitrión una invitación o la dirección de la sesión actual.",
        "fr": "L’invité n’a pas pu ouvrir de connexion. Comparez les instances et le mode d’accès, puis demande une invitation ou l’adresse de la session actuelle à l’hôte.",
        "pt-BR": "O convidado não conseguiu abrir uma conexão. Compare as instâncias e o modo de acesso e peça ao anfitrião um convite ou o endereço da sessão atual.",
        "pl": "Gość nie mógł otworzyć połączenia. Porównaj instancje i tryb dostępu, a następnie poproś gospodarza o zaproszenie lub adres bieżącej sesji.",
        "zh-CN": "访客无法建立连接。请核对实例和访问模式，然后向房主索取邀请或当前会话地址。",
        "ja": "ゲストが接続を開けませんでした。インスタンスとアクセス設定を照合し、ホストに招待または現在のセッションのアドレスを依頼してください。",
        "ar": "تعذّر على الضيف فتح اتصال. قارن النسخ ووضع الوصول، ثم اطلب من المضيف دعوة أو عنوان الجلسة الحالية."
    },
    "e4steam обнаружил чужой App ID в папке сборки. После закрытия игры здесь можно восстановить ID 480.": {
        "en": "e4steam found a different App ID in the instance folder. After closing the game, you can restore ID 480 here.",
        "de": "e4steam hat eine andere App ID im Instanzordner gefunden. Nach dem Schließen des Spiels kannst du hier ID 480 wiederherstellen.",
        "es": "e4steam encontró otro App ID en la carpeta de la instancia. Tras cerrar el juego, puedes restaurar el ID 480 aquí.",
        "fr": "e4steam a détecté un autre App ID dans le dossier de l’instance. Après avoir fermé le jeu, tu peux rétablir l’ID 480 ici.",
        "pt-BR": "O e4steam encontrou outro App ID na pasta da instância. Após fechar o jogo, você pode restaurar o ID 480 aqui.",
        "pl": "e4steam wykrył inne App ID w folderze instancji. Po zamknięciu gry możesz przywrócić tutaj ID 480.",
        "zh-CN": "e4steam 在实例文件夹中检测到不同的 App ID。关闭游戏后，可以在此恢复 ID 480。",
        "ja": "e4steam がインスタンスのフォルダー内で別の App ID を検出しました。ゲームを終了すると、ここで ID 480 を復元できます。",
        "ar": "اكتشف e4steam قيمة App ID مختلفة في مجلد النسخة. بعد إغلاق اللعبة يمكنك استعادة ID 480 هنا."
    },
    "e4steam не смог проверить владельца кэша нативных библиотек. Войди в Steam под той же учётной записью Windows, из которой запускаешь BlockHarbor.": {
        "en": "e4steam could not verify the owner of the native library cache. Sign in to Steam under the same Windows account you use to run BlockHarbor.",
        "de": "e4steam konnte den Besitzer des Caches für native Bibliotheken nicht prüfen. Melde dich bei Steam mit demselben Windows-Konto an, mit dem du BlockHarbor startest.",
        "es": "e4steam no pudo verificar el propietario de la caché de bibliotecas nativas. Inicia sesión en Steam con la misma cuenta de Windows que usas para ejecutar BlockHarbor.",
        "fr": "e4steam n’a pas pu vérifier le propriétaire du cache des bibliothèques natives. Connecte-toi à Steam avec le même compte Windows que celui utilisé pour lancer BlockHarbor.",
        "pt-BR": "O e4steam não conseguiu verificar o proprietário do cache de bibliotecas nativas. Entre no Steam com a mesma conta do Windows usada para executar o BlockHarbor.",
        "pl": "e4steam nie mógł sprawdzić właściciela pamięci podręcznej bibliotek natywnych. Zaloguj się do Steam na tym samym koncie Windows, z którego uruchamiasz BlockHarbor.",
        "zh-CN": "e4steam 无法验证本机库缓存的所有者。请使用运行 BlockHarbor 的同一 Windows 账户登录 Steam。",
        "ja": "e4steam がネイティブライブラリのキャッシュの所有者を確認できませんでした。BlockHarbor を起動するのと同じ Windows アカウントで Steam にサインインしてください。",
        "ar": "تعذّر على e4steam التحقق من مالك ذاكرة التخزين المؤقت للمكتبات الأصلية. سجّل الدخول إلى Steam من حساب Windows نفسه الذي تشغّل منه BlockHarbor."
    },
    "Не загрузились нативные библиотеки Steam. Проверь историю защиты Windows для этой сборки и используй 64-битную Java.": {
        "en": "The native Steam libraries did not load. Check Windows protection history for this instance and use 64-bit Java.",
        "de": "Die nativen Steam-Bibliotheken wurden nicht geladen. Prüfe den Windows-Schutzverlauf für diese Instanz und verwende 64-Bit-Java.",
        "es": "No se cargaron las bibliotecas nativas de Steam. Revisa el historial de protección de Windows para esta instancia y usa Java de 64 bits.",
        "fr": "Les bibliothèques natives de Steam n’ont pas été chargées. Vérifie l’historique de protection Windows pour cette instance et utilise Java 64 bits.",
        "pt-BR": "As bibliotecas nativas do Steam não foram carregadas. Verifique o histórico de proteção do Windows para esta instância e use Java de 64 bits.",
        "pl": "Nie załadowano natywnych bibliotek Steam. Sprawdź historię ochrony Windows dla tej instancji i użyj 64-bitowej Javy.",
        "zh-CN": "Steam 本机库未能加载。请检查 Windows 安全中心中与此实例有关的保护历史记录，并使用 64 位 Java。",
        "ja": "Steam のネイティブライブラリを読み込めませんでした。このインスタンスに関する Windows の保護の履歴を確認し、64 ビット版 Java を使ってください。",
        "ar": "لم تُحمّل مكتبات Steam الأصلية. تحقّق من سجل حماية Windows لهذه النسخة واستخدم Java بإصدار 64 بت."
    },
    "Настройки Steam или журнал сборки перенаправлены за пределы обычного каталога.": {
        "en": "The Steam settings or instance log have been redirected outside their normal folder.",
        "de": "Die Steam-Einstellungen oder das Instanzprotokoll wurden aus ihrem normalen Ordner umgeleitet.",
        "es": "Los ajustes de Steam o el registro de la instancia se han redirigido fuera de su carpeta habitual.",
        "fr": "Les paramètres Steam ou le journal de l’instance ont été redirigés hors de leur dossier habituel.",
        "pt-BR": "As configurações do Steam ou o registro da instância foram redirecionados para fora da pasta normal.",
        "pl": "Ustawienia Steam lub dziennik instancji zostały przekierowane poza zwykły folder.",
        "zh-CN": "Steam 设置或实例日志被重定向到了正常目录之外。",
        "ja": "Steam の設定またはインスタンスのログが、通常のフォルダーの外に転送されています。",
        "ar": "تمت إعادة توجيه إعدادات Steam أو سجل النسخة إلى خارج المجلد المعتاد."
    },
    "Файл настроек Steam слишком велик для автоматической проверки.": {
        "en": "The Steam settings file is too large for automatic checking.",
        "de": "Die Steam-Einstellungsdatei ist für die automatische Prüfung zu groß.",
        "es": "El archivo de ajustes de Steam es demasiado grande para comprobarlo automáticamente.",
        "fr": "Le fichier des paramètres Steam est trop volumineux pour une vérification automatique.",
        "pt-BR": "O arquivo de configurações do Steam é grande demais para a verificação automática.",
        "pl": "Plik ustawień Steam jest zbyt duży do automatycznego sprawdzenia.",
        "zh-CN": "Steam 设置文件过大，无法自动检查。",
        "ja": "Steam の設定ファイルが大きすぎるため、自動確認できません。",
        "ar": "ملف إعدادات Steam أكبر من أن يُفحص تلقائيًا."
    },
    "Не удалось прочитать настройки e4steam в config/e4steam/e4steam.toml.": {
        "en": "Could not read the e4steam settings in config/e4steam/e4steam.toml.",
        "de": "Die e4steam-Einstellungen in config/e4steam/e4steam.toml konnten nicht gelesen werden.",
        "es": "No se pudieron leer los ajustes de e4steam en config/e4steam/e4steam.toml.",
        "fr": "Impossible de lire les paramètres e4steam dans config/e4steam/e4steam.toml.",
        "pt-BR": "Não foi possível ler as configurações do e4steam em config/e4steam/e4steam.toml.",
        "pl": "Nie udało się odczytać ustawień e4steam z config/e4steam/e4steam.toml.",
        "zh-CN": "无法读取 config/e4steam/e4steam.toml 中的 e4steam 设置。",
        "ja": "config/e4steam/e4steam.toml の e4steam 設定を読み込めませんでした。",
        "ar": "تعذّرت قراءة إعدادات e4steam في config/e4steam/e4steam.toml."
    },
    "В mods есть ссылка или нечитаемый JAR. Код сравнения недоступен.": {
        "en": "The mods folder contains a link or an unreadable JAR. The comparison code is unavailable.",
        "de": "Im Ordner mods befindet sich ein Link oder eine unlesbare JAR. Der Vergleichscode ist nicht verfügbar.",
        "es": "La carpeta mods contiene un enlace o un JAR ilegible. El código de comparación no está disponible.",
        "fr": "Le dossier mods contient un lien ou un JAR illisible. Le code de comparaison est indisponible.",
        "pt-BR": "A pasta mods contém um link ou um JAR ilegível. O código de comparação está indisponível.",
        "pl": "Folder mods zawiera dowiązanie lub nieczytelny plik JAR. Kod porównania jest niedostępny.",
        "zh-CN": "mods 文件夹中存在链接或无法读取的 JAR。比较代码不可用。",
        "ja": "mods フォルダーにリンクまたは読み取れない JAR があります。比較コードは利用できません。",
        "ar": "يحتوي مجلد mods على رابط أو ملف JAR غير قابل للقراءة. رمز المقارنة غير متاح."
    },
    "Настройки Steam недоступны для чтения.": {
        "en": "The Steam settings cannot be read.",
        "de": "Die Steam-Einstellungen können nicht gelesen werden.",
        "es": "No se pueden leer los ajustes de Steam.",
        "fr": "Les paramètres Steam ne peuvent pas être lus.",
        "pt-BR": "Não é possível ler as configurações do Steam.",
        "pl": "Nie można odczytać ustawień Steam.",
        "zh-CN": "无法读取 Steam 设置。",
        "ja": "Steam の設定を読み取れません。",
        "ar": "لا يمكن قراءة إعدادات Steam."
    },
    "Журнал этой сборки недоступен для чтения.": {
        "en": "The log for this instance cannot be read.",
        "de": "Das Protokoll dieser Instanz kann nicht gelesen werden.",
        "es": "No se puede leer el registro de esta instancia.",
        "fr": "Le journal de cette instance ne peut pas être lu.",
        "pt-BR": "Não é possível ler o registro desta instância.",
        "pl": "Nie można odczytać dziennika tej instancji.",
        "zh-CN": "无法读取此实例的日志。",
        "ja": "このインスタンスのログを読み取れません。",
        "ar": "لا يمكن قراءة سجل هذه النسخة."
    },
    "Код сравнения недоступен. Проверь, что все JAR в папке mods доступны.": {
        "en": "The comparison code is unavailable. Check that all JAR files in the mods folder are accessible.",
        "de": "Der Vergleichscode ist nicht verfügbar. Prüfe, ob alle JAR-Dateien im Ordner mods zugänglich sind.",
        "es": "El código de comparación no está disponible. Comprueba que todos los JAR de la carpeta mods sean accesibles.",
        "fr": "Le code de comparaison est indisponible. Vérifie que tous les fichiers JAR du dossier mods sont accessibles.",
        "pt-BR": "O código de comparação está indisponível. Verifique se todos os arquivos JAR da pasta mods estão acessíveis.",
        "pl": "Kod porównania jest niedostępny. Sprawdź, czy wszystkie pliki JAR w folderze mods są dostępne.",
        "zh-CN": "比较代码不可用。请确认 mods 文件夹中的所有 JAR 文件均可访问。",
        "ja": "比較コードは利用できません。mods フォルダー内のすべての JAR ファイルにアクセスできるか確認してください。",
        "ar": "رمز المقارنة غير متاح. تأكد من إمكانية الوصول إلى جميع ملفات JAR في مجلد mods."
    },
    "Параметр hostEnabled в нестандартном формате. Используй настройки e4steam в игре.": {
        "en": "The hostEnabled setting has a nonstandard format. Use the e4steam settings in the game.",
        "de": "Die Einstellung hostEnabled hat ein ungewöhnliches Format. Verwende die e4steam-Einstellungen im Spiel.",
        "es": "El parámetro hostEnabled tiene un formato no estándar. Usa los ajustes de e4steam dentro del juego.",
        "fr": "Le paramètre hostEnabled a un format inhabituel. Utilise les paramètres e4steam dans le jeu.",
        "pt-BR": "A configuração hostEnabled está em um formato não padrão. Use as configurações do e4steam dentro do jogo.",
        "pl": "Parametr hostEnabled ma niestandardowy format. Użyj ustawień e4steam w grze.",
        "zh-CN": "hostEnabled 参数格式异常。请使用游戏中的 e4steam 设置。",
        "ja": "hostEnabled の形式が標準と異なります。ゲーム内の e4steam 設定を使ってください。",
        "ar": "إعداد hostEnabled بتنسيق غير معتاد. استخدم إعدادات e4steam داخل اللعبة."
    },
    "Настройки открытия мира уже готовы.": {
        "en": "The world hosting settings are already ready.",
        "de": "Die Einstellungen zum Freigeben der Welt sind bereits vorbereitet.",
        "es": "Los ajustes para abrir el mundo ya están listos.",
        "fr": "Les paramètres d’ouverture du monde sont déjà prêts.",
        "pt-BR": "As configurações para abrir o mundo já estão prontas.",
        "pl": "Ustawienia udostępniania świata są już gotowe.",
        "zh-CN": "世界开放设置已准备就绪。",
        "ja": "ワールドを公開する設定はすでに整っています。",
        "ar": "إعدادات فتح العالم جاهزة بالفعل."
    },
    "Настройки изменились во время исправления. Повтори проверку.": {
        "en": "The settings changed during the repair. Run the check again.",
        "de": "Die Einstellungen wurden während der Korrektur verändert. Wiederhole die Prüfung.",
        "es": "Los ajustes cambiaron durante la reparación. Repite la comprobación.",
        "fr": "Les paramètres ont changé pendant la correction. Relance la vérification.",
        "pt-BR": "As configurações mudaram durante o reparo. Repita a verificação.",
        "pl": "Ustawienia zmieniły się podczas naprawy. Ponów sprawdzenie.",
        "zh-CN": "修复过程中设置发生了变化。请重新检查。",
        "ja": "修正中に設定が変更されました。もう一度確認してください。",
        "ar": "تغيّرت الإعدادات أثناء الإصلاح. أعد الفحص."
    },
    "Настройки открытия мира исправлены. Копия сохранена в blockharbor-backups/steam.": {
        "en": "The world hosting settings have been fixed. A backup was saved in blockharbor-backups/steam.",
        "de": "Die Einstellungen zum Freigeben der Welt wurden korrigiert. Eine Sicherung wurde in blockharbor-backups/steam gespeichert.",
        "es": "Se han corregido los ajustes para abrir el mundo. Se guardó una copia en blockharbor-backups/steam.",
        "fr": "Les paramètres d’ouverture du monde ont été corrigés. Une sauvegarde a été enregistrée dans blockharbor-backups/steam.",
        "pt-BR": "As configurações para abrir o mundo foram corrigidas. Um backup foi salvo em blockharbor-backups/steam.",
        "pl": "Ustawienia udostępniania świata zostały naprawione. Kopię zapisano w blockharbor-backups/steam.",
        "zh-CN": "世界开放设置已修复。备份已保存至 blockharbor-backups/steam。",
        "ja": "ワールドを公開する設定を修正しました。バックアップは blockharbor-backups/steam に保存しました。",
        "ar": "أُصلحت إعدادات فتح العالم. حُفظت نسخة احتياطية في blockharbor-backups/steam."
    },
    "Для этой версии доступен авторский e4steam с автоматической установкой. Проверка игры на двух ПК ещё не выполнена.": {
        "en": "The original e4steam is available with automatic installation for this version. Multiplayer on two PCs has not been tested yet.",
        "de": "Für diese Version ist das originale e4steam mit automatischer Installation verfügbar. Das Spielen auf zwei PCs wurde noch nicht getestet.",
        "es": "El e4steam original está disponible con instalación automática para esta versión. Aún no se ha probado el juego entre dos PC.",
        "fr": "La version originale d’e4steam est disponible avec installation automatique pour cette version. Le jeu entre deux PC n’a pas encore été testé.",
        "pt-BR": "O e4steam original está disponível com instalação automática para esta versão. O jogo entre dois PCs ainda não foi testado.",
        "pl": "Dla tej wersji dostępny jest oryginalny e4steam z automatyczną instalacją. Gra na dwóch komputerach nie została jeszcze przetestowana.",
        "zh-CN": "此版本可自动安装原作者的 e4steam。尚未完成两台电脑之间的联机测试。",
        "ja": "このバージョンでは作者のオリジナル e4steam を自動インストールできます。2 台の PC でのプレイ検証はまだ行われていません。",
        "ar": "يتوفر e4steam الأصلي مع التثبيت التلقائي لهذا الإصدار. لم يُختبر اللعب بين جهازَي كمبيوتر بعد."
    },
    "Подтверждение продолжения без Steam должно быть true или false.": {
        "en": "Confirmation to continue without Steam must be true or false.",
        "de": "Die Bestätigung zum Fortfahren ohne Steam muss true oder false sein.",
        "es": "La confirmación para continuar sin Steam debe ser true o false.",
        "fr": "La confirmation pour continuer sans Steam doit être true ou false.",
        "pt-BR": "A confirmação para continuar sem Steam deve ser true ou false.",
        "pl": "Potwierdzenie kontynuowania bez Steam musi mieć wartość true lub false.",
        "zh-CN": "不使用 Steam 继续的确认值必须为 true 或 false。",
        "ja": "Steam なしで続行するかどうかの確認値は true または false にしてください。",
        "ar": "يجب أن تكون قيمة تأكيد المتابعة دون Steam هي true أو false."
    },
    "Папка модов находится за пределами сборки или перенаправлена.": {
        "en": "The mods folder is outside the instance or has been redirected.",
        "de": "Der Mod-Ordner liegt außerhalb der Instanz oder wurde umgeleitet.",
        "es": "La carpeta de mods está fuera de la instancia o ha sido redirigida.",
        "fr": "Le dossier des mods se trouve hors de l’instance ou a été redirigé.",
        "pt-BR": "A pasta de mods está fora da instância ou foi redirecionada.",
        "pl": "Folder modów znajduje się poza instancją lub został przekierowany.",
        "zh-CN": "模组文件夹位于实例目录之外或已被重定向。",
        "ja": "MOD フォルダーがインスタンスの外にあるか、別の場所に転送されています。",
        "ar": "مجلد المودات خارج مجلد النسخة أو تمت إعادة توجيهه."
    },
    "Папка резервных копий e4steam перенаправлена. Проверь папку сборки.": {
        "en": "The e4steam backup folder has been redirected. Check the instance folder.",
        "de": "Der e4steam-Sicherungsordner wurde umgeleitet. Prüfe den Instanzordner.",
        "es": "La carpeta de copias de seguridad de e4steam ha sido redirigida. Revisa la carpeta de la instancia.",
        "fr": "Le dossier des sauvegardes e4steam a été redirigé. Vérifie le dossier de l’instance.",
        "pt-BR": "A pasta de backups do e4steam foi redirecionada. Verifique a pasta da instância.",
        "pl": "Folder kopii zapasowych e4steam został przekierowany. Sprawdź folder instancji.",
        "zh-CN": "e4steam 备份文件夹已被重定向。请检查实例文件夹。",
        "ja": "e4steam のバックアップフォルダーが別の場所に転送されています。インスタンスのフォルダーを確認してください。",
        "ar": "تمت إعادة توجيه مجلد النسخ الاحتياطية لـ e4steam. تحقّق من مجلد النسخة."
    },
    "Прежний e4steam изменился во время обновления. Повтори подготовку.": {
        "en": "The previous e4steam file changed during the update. Retry preparation.",
        "de": "Die bisherige e4steam-Datei wurde während des Updates verändert. Wiederhole die Vorbereitung.",
        "es": "El archivo anterior de e4steam cambió durante la actualización. Repite la preparación.",
        "fr": "L’ancien fichier e4steam a changé pendant la mise à jour. Relance la préparation.",
        "pt-BR": "O arquivo anterior do e4steam mudou durante a atualização. Repita a preparação.",
        "pl": "Poprzedni plik e4steam zmienił się podczas aktualizacji. Ponów przygotowanie.",
        "zh-CN": "更新过程中旧的 e4steam 文件发生了变化。请重新准备。",
        "ja": "更新中に以前の e4steam ファイルが変更されました。準備をやり直してください。",
        "ar": "تغيّر ملف e4steam السابق أثناء التحديث. أعد التجهيز."
    },
    "Не удалось проверить резервную копию прежнего e4steam.": {
        "en": "The backup of the previous e4steam file could not be verified.",
        "de": "Die Sicherung der bisherigen e4steam-Datei konnte nicht überprüft werden.",
        "es": "No se pudo verificar la copia de seguridad del archivo anterior de e4steam.",
        "fr": "Impossible de vérifier la sauvegarde de l’ancien fichier e4steam.",
        "pt-BR": "Não foi possível verificar o backup do arquivo anterior do e4steam.",
        "pl": "Nie udało się zweryfikować kopii zapasowej poprzedniego pliku e4steam.",
        "zh-CN": "无法验证旧 e4steam 文件的备份。",
        "ja": "以前の e4steam ファイルのバックアップを検証できませんでした。",
        "ar": "تعذّر التحقق من النسخة الاحتياطية لملف e4steam السابق."
    },
    "Проверь соединение с сервером загрузки.": {
        "en": "Check the connection to the download server.",
        "de": "Prüfe die Verbindung zum Downloadserver.",
        "es": "Comprueba la conexión con el servidor de descargas.",
        "fr": "Vérifie la connexion au serveur de téléchargement.",
        "pt-BR": "Verifique a conexão com o servidor de download.",
        "pl": "Sprawdź połączenie z serwerem pobierania.",
        "zh-CN": "请检查与下载服务器的连接。",
        "ja": "ダウンロードサーバーへの接続を確認してください。",
        "ar": "تحقّق من الاتصال بخادم التنزيل."
    },
    "Размер загрузки отличается от опубликованного размера.": {
        "en": "The download size differs from the published size.",
        "de": "Die Downloadgröße weicht von der veröffentlichten Größe ab.",
        "es": "El tamaño de la descarga no coincide con el tamaño publicado.",
        "fr": "La taille du téléchargement diffère de la taille publiée.",
        "pt-BR": "O tamanho do download difere do tamanho publicado.",
        "pl": "Rozmiar pobranego pliku różni się od opublikowanego rozmiaru.",
        "zh-CN": "下载文件的大小与公布的大小不符。",
        "ja": "ダウンロードしたファイルのサイズが公開されているサイズと異なります。",
        "ar": "حجم التنزيل يختلف عن الحجم المنشور."
    },
    "Контрольная сумма файла не совпадает с опубликованной.": {
        "en": "The file checksum does not match the published checksum.",
        "de": "Die Prüfsumme der Datei stimmt nicht mit der veröffentlichten Prüfsumme überein.",
        "es": "La suma de verificación del archivo no coincide con la publicada.",
        "fr": "La somme de contrôle du fichier ne correspond pas à celle publiée.",
        "pt-BR": "A soma de verificação do arquivo não corresponde à publicada.",
        "pl": "Suma kontrolna pliku nie zgadza się z opublikowaną sumą.",
        "zh-CN": "文件校验和与公布的校验和不符。",
        "ja": "ファイルのチェックサムが公開されている値と一致しません。",
        "ar": "المجموع الاختباري للملف لا يطابق المجموع المنشور."
    },
    "Прокси требует авторизации. Проверь учётные данные в настройках сети.": {
        "en": "The proxy requires authentication. Check the credentials in the network settings.",
        "de": "Der Proxy erfordert eine Anmeldung. Prüfe die Zugangsdaten in den Netzwerkeinstellungen.",
        "es": "El proxy requiere autenticación. Revisa las credenciales en los ajustes de red.",
        "fr": "Le proxy exige une authentification. Vérifie les identifiants dans les paramètres réseau.",
        "pt-BR": "O proxy exige autenticação. Verifique as credenciais nas configurações de rede.",
        "pl": "Serwer proxy wymaga uwierzytelnienia. Sprawdź dane logowania w ustawieniach sieci.",
        "zh-CN": "代理需要身份验证。请检查网络设置中的凭据。",
        "ja": "プロキシの認証が必要です。ネットワーク設定の認証情報を確認してください。",
        "ar": "يتطلب الوكيل مصادقة. تحقّق من بيانات الاعتماد في إعدادات الشبكة."
    },
    "Передача прервалась. Проверь маршрут к серверу загрузки и повтори.": {
        "en": "The transfer was interrupted. Check the route to the download server and try again.",
        "de": "Die Übertragung wurde unterbrochen. Prüfe den Netzwerkweg zum Downloadserver und versuche es erneut.",
        "es": "La transferencia se interrumpió. Revisa la ruta al servidor de descargas y vuelve a intentarlo.",
        "fr": "Le transfert a été interrompu. Vérifie la route réseau vers le serveur de téléchargement et réessaie.",
        "pt-BR": "A transferência foi interrompida. Verifique a rota até o servidor de download e tente novamente.",
        "pl": "Transfer został przerwany. Sprawdź trasę do serwera pobierania i spróbuj ponownie.",
        "zh-CN": "传输已中断。请检查到下载服务器的网络路径后重试。",
        "ja": "転送が中断されました。ダウンロードサーバーへのネットワーク経路を確認して、もう一度お試しください。",
        "ar": "انقطع النقل. تحقّق من مسار الاتصال بخادم التنزيل وحاول مجددًا."
    },
    "Сервер загрузки недоступен. Проверь интернет и настройки прокси для приложений.": {
        "en": "The download server is unavailable. Check your internet connection and application proxy settings.",
        "de": "Der Downloadserver ist nicht erreichbar. Prüfe die Internetverbindung und die Proxy-Einstellungen für Anwendungen.",
        "es": "El servidor de descargas no está disponible. Revisa la conexión a Internet y los ajustes de proxy de las aplicaciones.",
        "fr": "Le serveur de téléchargement est indisponible. Vérifie la connexion Internet et les paramètres de proxy des applications.",
        "pt-BR": "O servidor de download está indisponível. Verifique a conexão com a internet e as configurações de proxy dos aplicativos.",
        "pl": "Serwer pobierania jest niedostępny. Sprawdź połączenie internetowe i ustawienia proxy dla aplikacji.",
        "zh-CN": "下载服务器不可用。请检查互联网连接和应用程序代理设置。",
        "ja": "ダウンロードサーバーに接続できません。インターネット接続とアプリのプロキシ設定を確認してください。",
        "ar": "خادم التنزيل غير متاح. تحقّق من اتصال الإنترنت وإعدادات الوكيل للتطبيقات."
    },
    "Во время подготовки изменилось содержимое папки mods. Повтори запуск.": {
        "en": "The contents of the mods folder changed during preparation. Try launching again.",
        "de": "Der Inhalt des Ordners mods wurde während der Vorbereitung verändert. Starte erneut.",
        "es": "El contenido de la carpeta mods cambió durante la preparación. Intenta iniciar de nuevo.",
        "fr": "Le contenu du dossier mods a changé pendant la préparation. Réessaie de lancer le jeu.",
        "pt-BR": "O conteúdo da pasta mods mudou durante a preparação. Tente iniciar novamente.",
        "pl": "Zawartość folderu mods zmieniła się podczas przygotowania. Spróbuj uruchomić ponownie.",
        "zh-CN": "准备过程中 mods 文件夹的内容发生了变化。请重新启动。",
        "ja": "準備中に mods フォルダーの内容が変更されました。もう一度起動してください。",
        "ar": "تغيّرت محتويات مجلد mods أثناء التجهيز. حاول التشغيل مجددًا."
    },
    "e4steam обновлён. Прежний проверенный JAR сохранён в blockharbor-backups/steam.": {
        "en": "e4steam has been updated. The previous verified JAR was saved in blockharbor-backups/steam.",
        "de": "e4steam wurde aktualisiert. Die bisherige überprüfte JAR wurde in blockharbor-backups/steam gespeichert.",
        "es": "e4steam se ha actualizado. El JAR anterior verificado se guardó en blockharbor-backups/steam.",
        "fr": "e4steam a été mis à jour. L’ancien JAR vérifié a été sauvegardé dans blockharbor-backups/steam.",
        "pt-BR": "O e4steam foi atualizado. O JAR anterior verificado foi salvo em blockharbor-backups/steam.",
        "pl": "e4steam został zaktualizowany. Poprzedni zweryfikowany plik JAR zapisano w blockharbor-backups/steam.",
        "zh-CN": "e4steam 已更新。之前经过验证的 JAR 已保存至 blockharbor-backups/steam。",
        "ja": "e4steam を更新しました。以前の検証済み JAR は blockharbor-backups/steam に保存しました。",
        "ar": "تم تحديث e4steam. حُفظ ملف JAR السابق الذي تم التحقق منه في blockharbor-backups/steam."
    },
    "Совместная игра через Steam пока недоступна в этом выпуске. Одиночная игра, обычные серверы и LAN доступны.": {
        "en": "Steam co-op is not available in this release yet. Single-player, regular servers and LAN are available.",
        "de": "Gemeinsames Spielen über Steam ist in dieser Version noch nicht verfügbar. Einzelspieler, normale Server und LAN sind verfügbar.",
        "es": "El juego cooperativo por Steam aún no está disponible en esta versión. Puedes jugar en solitario, en servidores normales y por LAN.",
        "fr": "Le jeu coopératif via Steam n’est pas encore disponible dans cette version. Le jeu solo, les serveurs classiques et le réseau local sont disponibles.",
        "pt-BR": "O modo cooperativo pelo Steam ainda não está disponível nesta versão. O modo individual, os servidores comuns e a rede local estão disponíveis.",
        "pl": "Wspólna gra przez Steam nie jest jeszcze dostępna w tym wydaniu. Dostępna jest gra jednoosobowa, zwykłe serwery i sieć LAN.",
        "zh-CN": "此版本暂不支持通过 Steam 联机。单人游戏、普通服务器和局域网游戏仍然可用。",
        "ja": "このリリースでは Steam を使った協力プレイはまだ利用できません。シングルプレイ、通常のサーバー、LAN プレイは利用できます。",
        "ar": "اللعب التعاوني عبر Steam غير متاح بعد في هذا الإصدار. يمكنك اللعب الفردي أو عبر الخوادم العادية أو الشبكة المحلية."
    },
    "В сборке включены устаревшие компоненты Steam. Открой «Содержимое → Моды» и отключи указанные файлы перед запуском.": {
        "en": "This build has legacy Steam components enabled. Open Content → Mods and disable the listed files before playing.",
        "de": "In diesem Profil sind veraltete Steam-Komponenten aktiviert. Öffne Inhalt → Mods und deaktiviere die aufgelisteten Dateien vor dem Spielen.",
        "es": "Esta instalación tiene componentes antiguos de Steam activados. Abre Contenido → Mods y desactiva los archivos indicados antes de jugar.",
        "fr": "Cette configuration contient des composants Steam obsolètes activés. Ouvre Contenu → Mods et désactive les fichiers indiqués avant de jouer.",
        "pt-BR": "Esta instalação tem componentes antigos do Steam ativados. Abra Conteúdo → Mods e desative os arquivos indicados antes de jogar.",
        "pl": "W tej instancji są włączone przestarzałe komponenty Steam. Otwórz Zawartość → Mody i wyłącz wskazane pliki przed grą.",
        "zh-CN": "此实例启用了旧版 Steam 组件。请打开“内容 → 模组”，在启动前禁用列出的文件。",
        "ja": "このインスタンスでは古い Steam コンポーネントが有効になっています。「コンテンツ → Mod」を開き、起動前に表示されたファイルを無効にしてください。",
        "ar": "تحتوي هذه النسخة على مكونات Steam قديمة مفعّلة. افتح «المحتوى → المودات» وعطّل الملفات المذكورة قبل التشغيل."
    },
    "Выбери язык из списка.": {
        "en": "Choose a language from the list.",
        "de": "Wähle eine Sprache aus der Liste.",
        "es": "Elige un idioma de la lista.",
        "fr": "Choisis une langue dans la liste.",
        "pt-BR": "Escolha um idioma da lista.",
        "pl": "Wybierz język z listy.",
        "zh-CN": "请从列表中选择语言。",
        "ja": "一覧から言語を選択してください。",
        "ar": "اختر لغة من القائمة."
    },
    "Дождись завершения текущей операции.": {
        "en": "Wait for the current operation to finish.",
        "de": "Warte, bis der aktuelle Vorgang abgeschlossen ist.",
        "es": "Espera a que termine la operación actual.",
        "fr": "Attends la fin de l’opération en cours.",
        "pt-BR": "Aguarde a operação atual terminar.",
        "pl": "Poczekaj na zakończenie bieżącej operacji.",
        "zh-CN": "请等待当前操作完成。",
        "ja": "現在の操作が完了するまでお待ちください。",
        "ar": "انتظر حتى تكتمل العملية الحالية."
    },
    "Действие не найдено.": {
        "en": "Action not found.",
        "de": "Aktion nicht gefunden.",
        "es": "Acción no encontrada.",
        "fr": "Action introuvable.",
        "pt-BR": "Ação não encontrada.",
        "pl": "Nie znaleziono działania.",
        "zh-CN": "未找到此操作。",
        "ja": "操作が見つかりません。",
        "ar": "لم يُعثر على الإجراء."
    },
    "Некорректный запрос.": {
        "en": "Invalid request.",
        "de": "Ungültige Anfrage.",
        "es": "Solicitud no válida.",
        "fr": "Requête invalide.",
        "pt-BR": "Solicitação inválida.",
        "pl": "Nieprawidłowe żądanie.",
        "zh-CN": "请求无效。",
        "ja": "無効なリクエストです。",
        "ar": "الطلب غير صالح."
    },
    "Неизвестная операция.": {
        "en": "Unknown operation.",
        "de": "Unbekannter Vorgang.",
        "es": "Operación desconocida.",
        "fr": "Opération inconnue.",
        "pt-BR": "Operação desconhecida.",
        "pl": "Nieznana operacja.",
        "zh-CN": "未知操作。",
        "ja": "不明な操作です。",
        "ar": "عملية غير معروفة."
    },
    "Доступ только из локального окна.": {
        "en": "Access is allowed only from the local window.",
        "de": "Zugriff nur über das lokale Fenster.",
        "es": "Solo se permite acceso desde la ventana local.",
        "fr": "Accès autorisé uniquement depuis la fenêtre locale.",
        "pt-BR": "Acesso permitido apenas pela janela local.",
        "pl": "Dostęp jest dozwolony tylko z lokalnego okna.",
        "zh-CN": "仅允许从本地窗口访问。",
        "ja": "このコンピューターのウィンドウからのみアクセスできます。",
        "ar": "الوصول متاح فقط من النافذة المحلية."
    },
    "Открой BlockHarbor.exe, чтобы восстановить сессию.": {
        "en": "Open BlockHarbor.exe to restore the session.",
        "de": "Öffne BlockHarbor.exe, um die Sitzung wiederherzustellen.",
        "es": "Abre BlockHarbor.exe para restaurar la sesión.",
        "fr": "Ouvre BlockHarbor.exe pour rétablir la session.",
        "pt-BR": "Abra BlockHarbor.exe para restaurar a sessão.",
        "pl": "Otwórz BlockHarbor.exe, aby przywrócić sesję.",
        "zh-CN": "请打开 BlockHarbor.exe 以恢复会话。",
        "ja": "セッションを復元するには、BlockHarbor.exe を開いてください。",
        "ar": "افتح BlockHarbor.exe لاستعادة الجلسة."
    },
    "Страница не найдена.": {
        "en": "Page not found.",
        "de": "Seite nicht gefunden.",
        "es": "Página no encontrada.",
        "fr": "Page introuvable.",
        "pt-BR": "Página não encontrada.",
        "pl": "Nie znaleziono strony.",
        "zh-CN": "未找到页面。",
        "ja": "ページが見つかりません。",
        "ar": "لم يُعثر على الصفحة."
    },
    "Некорректная длина запроса.": {
        "en": "Invalid request length.",
        "de": "Ungültige Anfragelänge.",
        "es": "Longitud de solicitud no válida.",
        "fr": "Longueur de requête invalide.",
        "pt-BR": "Tamanho da solicitação inválido.",
        "pl": "Nieprawidłowa długość żądania.",
        "zh-CN": "请求长度无效。",
        "ja": "リクエストの長さが無効です。",
        "ar": "طول الطلب غير صالح."
    },
    "Передача запроса прервана.": {
        "en": "Request transfer interrupted.",
        "de": "Übertragung der Anfrage unterbrochen.",
        "es": "Transmisión de la solicitud interrumpida.",
        "fr": "Transfert de la requête interrompu.",
        "pt-BR": "Transferência da solicitação interrompida.",
        "pl": "Przesyłanie żądania przerwane.",
        "zh-CN": "请求传输已中断。",
        "ja": "リクエストの送信が中断されました。",
        "ar": "انقطع إرسال الطلب."
    },
    "В запросе повторяется имя поля.": {
        "en": "The request contains a duplicate field name.",
        "de": "Die Anfrage enthält einen doppelten Feldnamen.",
        "es": "La solicitud contiene un nombre de campo duplicado.",
        "fr": "La requête contient un nom de champ en double.",
        "pt-BR": "A solicitação contém um nome de campo duplicado.",
        "pl": "Żądanie zawiera zduplikowaną nazwę pola.",
        "zh-CN": "请求包含重复字段名。",
        "ja": "リクエストに重複するフィールド名があります。",
        "ar": "يحتوي الطلب على اسم حقل مكرر."
    },
    "Некорректное число в запросе.": {
        "en": "Invalid number in request.",
        "de": "Ungültige Zahl in der Anfrage.",
        "es": "Número no válido en la solicitud.",
        "fr": "Nombre invalide dans la requête.",
        "pt-BR": "Número inválido na solicitação.",
        "pl": "Nieprawidłowa liczba w żądaniu.",
        "zh-CN": "请求中的数字无效。",
        "ja": "リクエストに無効な数値が含まれています。",
        "ar": "يحتوي الطلب على رقم غير صالح."
    },
    "Ожидается объект запроса.": {
        "en": "A request object is required.",
        "de": "Ein Anfrageobjekt ist erforderlich.",
        "es": "Se requiere un objeto de solicitud.",
        "fr": "Un objet de requête est requis.",
        "pt-BR": "É necessário um objeto de solicitação.",
        "pl": "Wymagany jest obiekt żądania.",
        "zh-CN": "需要请求对象。",
        "ja": "リクエストはオブジェクト形式で指定してください。",
        "ar": "يجب أن يكون الطلب كائنًا."
    },
    "Некорректное событие окна.": {
        "en": "Invalid window event.",
        "de": "Ungültiges Fensterereignis.",
        "es": "Evento de ventana no válido.",
        "fr": "Événement de fenêtre invalide.",
        "pt-BR": "Evento de janela inválido.",
        "pl": "Nieprawidłowe zdarzenie okna.",
        "zh-CN": "窗口事件无效。",
        "ja": "無効なウィンドウイベントです。",
        "ar": "حدث النافذة غير صالح."
    },
    "Недопустимый размер файла.": {
        "en": "Invalid file size.",
        "de": "Ungültige Dateigröße.",
        "es": "Tamaño de archivo no válido.",
        "fr": "Taille de fichier invalide.",
        "pt-BR": "Tamanho de arquivo inválido.",
        "pl": "Nieprawidłowy rozmiar pliku.",
        "zh-CN": "文件大小无效。",
        "ja": "ファイルサイズが無効です。",
        "ar": "حجم الملف غير صالح."
    },
    "Передача файла прервана.": {
        "en": "File transfer interrupted.",
        "de": "Dateiübertragung unterbrochen.",
        "es": "Transferencia de archivo interrumpida.",
        "fr": "Transfert du fichier interrompu.",
        "pt-BR": "Transferência do arquivo interrompida.",
        "pl": "Przesyłanie pliku przerwane.",
        "zh-CN": "文件传输已中断。",
        "ja": "ファイルの転送が中断されました。",
        "ar": "انقطع نقل الملف."
    },
    "Недостаточно места на диске для ZIP сборки.": {
        "en": "Not enough disk space for the instance ZIP.",
        "de": "Nicht genügend Speicherplatz für die Instanz-ZIP.",
        "es": "No hay suficiente espacio en disco para el ZIP de la instancia.",
        "fr": "Espace disque insuffisant pour le ZIP de l’instance.",
        "pt-BR": "Espaço em disco insuficiente para o ZIP da instância.",
        "pl": "Za mało miejsca na dysku na ZIP instancji.",
        "zh-CN": "磁盘空间不足，无法保存实例 ZIP。",
        "ja": "インスタンスの ZIP を保存するためのディスク空き容量が不足しています。",
        "ar": "لا توجد مساحة كافية على القرص لحفظ ملف ZIP للنسخة."
    },
    "Неизвестная модель.": {
        "en": "Unknown model.",
        "de": "Unbekanntes Modell.",
        "es": "Modelo desconocido.",
        "fr": "Modèle inconnu.",
        "pt-BR": "Modelo desconhecido.",
        "pl": "Nieznany model.",
        "zh-CN": "未知模型。",
        "ja": "不明なモデルです。",
        "ar": "نموذج غير معروف."
    },
    "Client ID должен быть в формате UUID.": {
        "en": "Client ID must be a UUID.",
        "de": "Client ID muss im UUID-Format vorliegen.",
        "es": "Client ID debe tener formato UUID.",
        "fr": "Le Client ID doit être au format UUID.",
        "pt-BR": "O Client ID deve estar no formato UUID.",
        "pl": "Client ID musi mieć format UUID.",
        "zh-CN": "Client ID 必须采用 UUID 格式。",
        "ja": "Client ID は UUID 形式で入力してください。",
        "ar": "يجب أن يكون Client ID بتنسيق UUID."
    },
    "Неизвестный режим запуска.": {
        "en": "Unknown launch mode.",
        "de": "Unbekannter Startmodus.",
        "es": "Modo de inicio desconocido.",
        "fr": "Mode de lancement inconnu.",
        "pt-BR": "Modo de inicialização desconhecido.",
        "pl": "Nieznany tryb uruchamiania.",
        "zh-CN": "未知启动模式。",
        "ja": "不明な起動モードです。",
        "ar": "وضع تشغيل غير معروف."
    },
    "Можно выделить от 1024 до 32768 МБ памяти.": {
        "en": "You can allocate between 1024 and 32768 MB of memory.",
        "de": "Du kannst zwischen 1024 und 32768 MB Speicher zuweisen.",
        "es": "Puedes asignar entre 1024 y 32768 MB de memoria.",
        "fr": "Tu peux allouer entre 1024 et 32768 Mo de mémoire.",
        "pt-BR": "Você pode alocar entre 1024 e 32768 MB de memória.",
        "pl": "Możesz przydzielić od 1024 do 32768 MB pamięci.",
        "zh-CN": "可分配 1024 至 32768 MB 内存。",
        "ja": "メモリは 1024〜32768 MB の範囲で割り当ててください。",
        "ar": "يمكن تخصيص ذاكرة من 1024 إلى 32768 ميغابايت."
    },
    "Подтверди выбор автоматического запуска Steam.": {
        "en": "Confirm your Steam auto-start preference.",
        "de": "Bestätige die Einstellung zum automatischen Steam-Start.",
        "es": "Confirma tu preferencia de inicio automático de Steam.",
        "fr": "Confirme ton choix de démarrage automatique de Steam.",
        "pt-BR": "Confirme sua preferência de inicialização automática do Steam.",
        "pl": "Potwierdź wybór automatycznego uruchamiania Steam.",
        "zh-CN": "请确认 Steam 自动启动选项。",
        "ja": "Steam の自動起動設定を確認してください。",
        "ar": "أكّد اختيارك بشأن تشغيل Steam تلقائيًا."
    },
    "Выбери, публиковать ли ник и скин для друзей.": {
        "en": "Choose whether to share your nickname and skin with friends.",
        "de": "Wähle, ob Spitzname und Skin für Freunde veröffentlicht werden sollen.",
        "es": "Elige si quieres compartir tu nombre y skin con amigos.",
        "fr": "Choisis de partager ou non ton pseudo et ton skin avec tes amis.",
        "pt-BR": "Escolha se deseja compartilhar seu apelido e skin com amigos.",
        "pl": "Wybierz, czy udostępniać znajomym nick i skórkę.",
        "zh-CN": "请选择是否向好友公开昵称和皮肤。",
        "ja": "ニックネームとスキンをフレンドに公開するか選択してください。",
        "ar": "اختر ما إذا كنت تريد مشاركة اسمك المستعار ومظهرك مع الأصدقاء."
    },
    "Сначала создай или выбери сборку.": {
        "en": "Create or select an instance first.",
        "de": "Erstelle oder wähle zuerst eine Instanz.",
        "es": "Primero crea o selecciona una instancia.",
        "fr": "Crée ou sélectionne d’abord une instance.",
        "pt-BR": "Crie ou selecione uma instância primeiro.",
        "pl": "Najpierw utwórz lub wybierz instancję.",
        "zh-CN": "请先创建或选择实例。",
        "ja": "先にインスタンスを作成または選択してください。",
        "ar": "أنشئ نسخة أو اختر واحدة أولًا."
    },
    "Для Steam нужен загрузчик модов.": {
        "en": "Steam support requires a mod loader.",
        "de": "Für Steam-Unterstützung ist ein Mod-Loader erforderlich.",
        "es": "La compatibilidad con Steam requiere un cargador de mods.",
        "fr": "La prise en charge Steam nécessite un chargeur de mods.",
        "pt-BR": "O suporte ao Steam requer um carregador de mods.",
        "pl": "Obsługa Steam wymaga programu ładującego mody.",
        "zh-CN": "Steam 支持需要模组加载器。",
        "ja": "Steam の利用には Mod ローダーが必要です。",
        "ar": "يتطلب دعم Steam محمّل مودات."
    },
    "Для этой версии и загрузчика нет совместимого комплекта e4steam и Public Servers.": {
        "en": "No compatible e4steam and Public Servers bundle exists for this version and loader.",
        "de": "Für diese Version und diesen Loader gibt es kein kompatibles Paket aus e4steam und Public Servers.",
        "es": "No existe un conjunto compatible de e4steam y Public Servers para esta versión y cargador.",
        "fr": "Aucun ensemble e4steam et Public Servers compatible avec cette version et ce chargeur.",
        "pt-BR": "Não há um conjunto compatível de e4steam e Public Servers para esta versão e carregador.",
        "pl": "Dla tej wersji i programu ładującego nie ma zgodnego zestawu e4steam i Public Servers.",
        "zh-CN": "此版本和加载器没有兼容的 e4steam 与 Public Servers 组件组合。",
        "ja": "このバージョンとローダーに対応する e4steam と Public Servers の組み合わせはありません。",
        "ar": "لا تتوفر حزمة متوافقة من e4steam وPublic Servers لهذا الإصدار والمحمّل."
    },
    "Для этой версии доступна встроенная игра с друзьями через Steam.": {
        "en": "Built-in play with friends through Steam is available for this version.",
        "de": "Für diese Version ist integriertes Spielen mit Freunden über Steam verfügbar.",
        "es": "Esta versión permite jugar con amigos mediante la conexión integrada con Steam.",
        "fr": "Cette version permet de jouer avec des amis grâce à la connexion Steam intégrée.",
        "pt-BR": "Esta versão permite jogar com amigos pela conexão integrada com o Steam.",
        "pl": "Ta wersja obsługuje wbudowaną grę ze znajomymi przez Steam.",
        "zh-CN": "此版本支持通过内置 Steam 连接与好友游玩。",
        "ja": "このバージョンでは、Steam 経由でフレンドと遊ぶ機能が組み込まれています。",
        "ar": "تتوفر لهذا الإصدار ميزة مدمجة للعب مع الأصدقاء عبر Steam."
    },
    "В Vanilla нет встроенной игры через Steam. Можно продолжить без Steam, сохранив выбранную версию и загрузчик.": {
        "en": "Vanilla has no built-in play through Steam. You can continue without Steam, keeping the selected version and loader.",
        "de": "Vanilla bietet kein integriertes Spielen über Steam. Du kannst ohne Steam fortfahren und die gewählte Version und den Loader beibehalten.",
        "es": "Vanilla no tiene juego integrado mediante Steam. Puedes continuar sin Steam manteniendo la versión y el cargador elegidos.",
        "fr": "Vanilla ne propose pas de jeu via Steam intégré. Tu peux continuer sans Steam en conservant la version et le chargeur choisis.",
        "pt-BR": "O Vanilla não tem jogo integrado pelo Steam. Você pode continuar sem Steam, mantendo a versão e o carregador escolhidos.",
        "pl": "Vanilla nie ma wbudowanej gry przez Steam. Możesz kontynuować bez Steam, zachowując wybraną wersję i program ładujący.",
        "zh-CN": "原版不支持内置 Steam 联机。你可以保留所选版本和加载器，不使用 Steam 并继续。",
        "ja": "Vanilla には Steam 経由で遊ぶ機能が組み込まれていません。選択したバージョンとローダーを維持したまま、Steam なしで続行できます。",
        "ar": "لا تتضمن Vanilla ميزة مدمجة للعب عبر Steam. يمكنك المتابعة دون Steam مع الاحتفاظ بالإصدار والمحمّل المحددين."
    },
    "Для этой версии и загрузчика нет проверенного совместимого комплекта Steam/e4steam. Можно продолжить без Steam.": {
        "en": "No verified compatible Steam/e4steam bundle exists for this version and loader. You can continue without Steam.",
        "de": "Für diese Version und diesen Loader gibt es kein geprüftes kompatibles Steam/e4steam-Paket. Du kannst ohne Steam fortfahren.",
        "es": "No hay un conjunto Steam/e4steam compatible y verificado para esta versión y cargador. Puedes continuar sin Steam.",
        "fr": "Aucun ensemble Steam/e4steam compatible et vérifié pour cette version et ce chargeur. Tu peux continuer sans Steam.",
        "pt-BR": "Não há um conjunto Steam/e4steam compatível e verificado para esta versão e carregador. Você pode continuar sem Steam.",
        "pl": "Dla tej wersji i programu ładującego nie ma sprawdzonego zgodnego zestawu Steam/e4steam. Możesz kontynuować bez Steam.",
        "zh-CN": "此版本和加载器没有经过验证的兼容 Steam/e4steam 组件组合。可以不使用 Steam 并继续。",
        "ja": "このバージョンとローダーには、互換性を検証済みの Steam/e4steam の組み合わせがありません。Steam なしで続行できます。",
        "ar": "لا تتوفر حزمة Steam/e4steam متوافقة ومتحقق منها لهذا الإصدار والمحمّل. يمكنك المتابعة دون Steam."
    },
    "Выбери совместимую сетевую сборку.": {
        "en": "Choose a compatible multiplayer instance.",
        "de": "Wähle eine kompatible Mehrspieler-Instanz.",
        "es": "Elige una instancia multijugador compatible.",
        "fr": "Choisis une instance multijoueur compatible.",
        "pt-BR": "Escolha uma instância multijogador compatível.",
        "pl": "Wybierz zgodną instancję do gry sieciowej.",
        "zh-CN": "请选择兼容的联机实例。",
        "ja": "マルチプレイに対応したインスタンスを選択してください。",
        "ar": "اختر نسخة متوافقة للعب الجماعي."
    },
    "Закрой игру и повтори подготовку Steam.": {
        "en": "Close the game and retry Steam preparation.",
        "de": "Beende das Spiel und wiederhole die Steam-Vorbereitung.",
        "es": "Cierra el juego y repite la preparación de Steam.",
        "fr": "Ferme le jeu et réessaie la préparation de Steam.",
        "pt-BR": "Feche o jogo e repita a preparação do Steam.",
        "pl": "Zamknij grę i ponów przygotowanie Steam.",
        "zh-CN": "请关闭游戏后重新准备 Steam。",
        "ja": "ゲームを終了して、Steam の準備をやり直してください。",
        "ar": "أغلق اللعبة وأعد تجهيز Steam."
    },
    "Переход на Fabric для этой сборки недоступен.": {
        "en": "Switching this instance to Fabric is unavailable.",
        "de": "Diese Instanz kann nicht auf Fabric umgestellt werden.",
        "es": "No se puede cambiar esta instancia a Fabric.",
        "fr": "Le passage de cette instance à Fabric est indisponible.",
        "pt-BR": "Não é possível mudar esta instância para Fabric.",
        "pl": "Przełączenie tej instancji na Fabric jest niedostępne.",
        "zh-CN": "无法将此实例切换到 Fabric。",
        "ja": "このインスタンスは Fabric に切り替えられません。",
        "ar": "لا يمكن تحويل هذه النسخة إلى Fabric."
    },
    "Закрой Minecraft перед изменением загрузчика.": {
        "en": "Close Minecraft before changing the loader.",
        "de": "Beende Minecraft vor dem Wechsel des Loaders.",
        "es": "Cierra Minecraft antes de cambiar el cargador.",
        "fr": "Ferme Minecraft avant de changer le chargeur.",
        "pt-BR": "Feche o Minecraft antes de alterar o carregador.",
        "pl": "Zamknij Minecraft przed zmianą programu ładującego.",
        "zh-CN": "更改加载器前请关闭 Minecraft。",
        "ja": "ローダーを変更する前に Minecraft を終了してください。",
        "ar": "أغلق Minecraft قبل تغيير المحمّل."
    },
    "Войди в Microsoft в настройках выбранного режима.": {
        "en": "Sign in to Microsoft in the selected mode’s settings.",
        "de": "Melde dich in den Einstellungen des gewählten Modus bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en los ajustes del modo elegido.",
        "fr": "Connecte-toi à Microsoft dans les paramètres du mode choisi.",
        "pt-BR": "Entre na Microsoft nas configurações do modo escolhido.",
        "pl": "Zaloguj się do Microsoft w ustawieniach wybranego trybu.",
        "zh-CN": "请在所选模式的设置中登录 Microsoft。",
        "ja": "選択したモードの設定で Microsoft にサインインしてください。",
        "ar": "سجّل الدخول إلى Microsoft من إعدادات وضع التشغيل المحدد."
    },
    "Укажи одобренный Client ID в настройках.": {
        "en": "Enter an approved Client ID in settings.",
        "de": "Trage eine genehmigte Client ID in den Einstellungen ein.",
        "es": "Introduce un Client ID aprobado en ajustes.",
        "fr": "Saisis un Client ID approuvé dans les paramètres.",
        "pt-BR": "Informe um Client ID aprovado nas configurações.",
        "pl": "Podaj zatwierdzony Client ID w ustawieniach.",
        "zh-CN": "请在设置中填写获批的 Client ID。",
        "ja": "設定で承認済みの Client ID を入力してください。",
        "ar": "أدخل Client ID معتمدًا في الإعدادات."
    },
    "Нужен вход Microsoft во вкладке настроек.": {
        "en": "Sign in to Microsoft in the settings tab.",
        "de": "Melde dich im Einstellungen-Tab bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en la pestaña de ajustes.",
        "fr": "Connecte-toi à Microsoft dans l’onglet des paramètres.",
        "pt-BR": "Entre na Microsoft na aba de configurações.",
        "pl": "Zaloguj się do Microsoft na karcie ustawień.",
        "zh-CN": "请在设置选项卡中登录 Microsoft。",
        "ja": "設定タブで Microsoft にサインインしてください。",
        "ar": "سجّل الدخول إلى Microsoft من تبويب الإعدادات."
    },
    "Подготовка…": {
        "en": "Preparing…",
        "de": "Vorbereitung…",
        "es": "Preparando…",
        "fr": "Préparation…",
        "pt-BR": "Preparando…",
        "pl": "Przygotowywanie…",
        "zh-CN": "正在准备…",
        "ja": "準備中…",
        "ar": "جارٍ التجهيز…"
    },
    "Готово.": {
        "en": "Done.",
        "de": "Fertig.",
        "es": "Listo.",
        "fr": "Terminé.",
        "pt-BR": "Concluído.",
        "pl": "Gotowe.",
        "zh-CN": "完成。",
        "ja": "完了しました。",
        "ar": "تم."
    },
    "Операция не удалась.": {
        "en": "Operation failed.",
        "de": "Vorgang fehlgeschlagen.",
        "es": "La operación falló.",
        "fr": "L’opération a échoué.",
        "pt-BR": "A operação falhou.",
        "pl": "Operacja nie powiodła się.",
        "zh-CN": "操作失败。",
        "ja": "操作に失敗しました。",
        "ar": "فشلت العملية."
    },
    "Лаунчер закрыт. Операция остановлена.": {
        "en": "Launcher closed. Operation stopped.",
        "de": "Launcher geschlossen. Vorgang gestoppt.",
        "es": "Lanzador cerrado. Operación detenida.",
        "fr": "Lanceur fermé. Opération arrêtée.",
        "pt-BR": "Launcher fechado. Operação interrompida.",
        "pl": "Launcher zamknięty. Operacja zatrzymana.",
        "zh-CN": "启动器已关闭。操作已停止。",
        "ja": "ランチャーが閉じられたため、操作を停止しました。",
        "ar": "أُغلق المشغّل. توقفت العملية."
    },
    "Установка отменена. Уже установленные группы сохранены.": {
        "en": "Installation cancelled. Groups already installed are preserved.",
        "de": "Installation abgebrochen. Bereits installierte Gruppen bleiben erhalten.",
        "es": "Instalación cancelada. Se conservan los grupos ya instalados.",
        "fr": "Installation annulée. Les groupes déjà installés sont conservés.",
        "pt-BR": "Instalação cancelada. Os grupos já instalados são preservados.",
        "pl": "Instalacja anulowana. Już zainstalowane grupy zostały zachowane.",
        "zh-CN": "安装已取消。已安装的分组会保留。",
        "ja": "インストールをキャンセルしました。インストール済みのグループは保持されています。",
        "ar": "أُلغي التثبيت. حُفظت المجموعات التي ثُبّتت بالفعل."
    },
    "Операция с датапаком отменена.": {
        "en": "Data pack operation cancelled.",
        "de": "Datenpaket-Vorgang abgebrochen.",
        "es": "Operación de paquete de datos cancelada.",
        "fr": "Opération sur le pack de données annulée.",
        "pt-BR": "Operação com pacote de dados cancelada.",
        "pl": "Anulowano operację na pakiecie danych.",
        "zh-CN": "数据包操作已取消。",
        "ja": "データパックの操作をキャンセルしました。",
        "ar": "أُلغيت عملية حزمة البيانات."
    },
    "Компоненты BlockHarbor подготовлены. Лаунчер готов к работе.": {
        "en": "BlockHarbor components are prepared. The launcher is ready.",
        "de": "BlockHarbor-Komponenten sind vorbereitet. Der Launcher ist bereit.",
        "es": "Los componentes de BlockHarbor están preparados. El lanzador está listo.",
        "fr": "Les composants de BlockHarbor sont prêts. Le lanceur est opérationnel.",
        "pt-BR": "Os componentes do BlockHarbor estão preparados. O launcher está pronto.",
        "pl": "Składniki BlockHarbor są przygotowane. Launcher jest gotowy.",
        "zh-CN": "BlockHarbor 组件已准备完成。启动器已就绪。",
        "ja": "BlockHarbor のコンポーネントの準備が完了しました。ランチャーを使用できます。",
        "ar": "اكتمل تجهيز مكوّنات BlockHarbor. المشغّل جاهز للاستخدام."
    },
    "Ожидаем завершения другой операции в этом окне BlockHarbor…": {
        "en": "Waiting for another operation in this BlockHarbor window to finish…",
        "de": "Warten auf Abschluss eines anderen Vorgangs in diesem BlockHarbor-Fenster…",
        "es": "Esperando a que termine otra operación en esta ventana de BlockHarbor…",
        "fr": "Attente de la fin d’une autre opération dans cette fenêtre BlockHarbor…",
        "pt-BR": "Aguardando outra operação nesta janela do BlockHarbor terminar…",
        "pl": "Oczekiwanie na zakończenie innej operacji w tym oknie BlockHarbor…",
        "zh-CN": "正在等待此 BlockHarbor 窗口中的其他操作完成…",
        "ja": "この BlockHarbor ウィンドウで別の操作が完了するのを待っています…",
        "ar": "بانتظار اكتمال عملية أخرى في نافذة BlockHarbor هذه…"
    },
    "Ожидаем завершения подготовки в другом окне BlockHarbor…": {
        "en": "Waiting for preparation in another BlockHarbor window to finish…",
        "de": "Warten auf Abschluss der Vorbereitung in einem anderen BlockHarbor-Fenster…",
        "es": "Esperando a que termine la preparación en otra ventana de BlockHarbor…",
        "fr": "Attente de la fin de la préparation dans une autre fenêtre BlockHarbor…",
        "pt-BR": "Aguardando a preparação em outra janela do BlockHarbor terminar…",
        "pl": "Oczekiwanie na zakończenie przygotowania w innym oknie BlockHarbor…",
        "zh-CN": "正在等待另一个 BlockHarbor 窗口中的准备完成…",
        "ja": "別の BlockHarbor ウィンドウで準備が完了するのを待っています…",
        "ar": "بانتظار اكتمال التجهيز في نافذة BlockHarbor أخرى…"
    },
    "Проверяем локальные файлы игры…": {
        "en": "Checking local game files…",
        "de": "Lokale Spieldateien werden geprüft…",
        "es": "Comprobando archivos locales del juego…",
        "fr": "Vérification des fichiers locaux du jeu…",
        "pt-BR": "Verificando arquivos locais do jogo…",
        "pl": "Sprawdzanie lokalnych plików gry…",
        "zh-CN": "正在检查本地游戏文件…",
        "ja": "ローカルのゲームファイルを確認中…",
        "ar": "جارٍ التحقق من ملفات اللعبة المحلية…"
    },
    "Устанавливаем Java 8 для этой версии Minecraft…": {
        "en": "Installing Java 8 for this Minecraft version…",
        "de": "Java 8 wird für diese Minecraft-Version installiert…",
        "es": "Instalando Java 8 para esta versión de Minecraft…",
        "fr": "Installation de Java 8 pour cette version de Minecraft…",
        "pt-BR": "Instalando Java 8 para esta versão do Minecraft…",
        "pl": "Instalowanie Java 8 dla tej wersji Minecraft…",
        "zh-CN": "正在为此 Minecraft 版本安装 Java 8…",
        "ja": "この Minecraft バージョン用の Java 8 をインストール中…",
        "ar": "جارٍ تثبيت Java 8 لهذا الإصدار من Minecraft…"
    },
    "Проверка профиля Minecraft Java Edition…": {
        "en": "Checking Minecraft Java Edition profile…",
        "de": "Minecraft-Java-Edition-Profil wird geprüft…",
        "es": "Comprobando perfil de Minecraft Java Edition…",
        "fr": "Vérification du profil Minecraft Java Edition…",
        "pt-BR": "Verificando perfil do Minecraft Java Edition…",
        "pl": "Sprawdzanie profilu Minecraft Java Edition…",
        "zh-CN": "正在检查 Minecraft Java Edition 资料…",
        "ja": "Minecraft Java Edition のプロフィールを確認中…",
        "ar": "جارٍ التحقق من ملف Minecraft Java Edition الشخصي…"
    },
    "Запускается Minecraft…": {
        "en": "Starting Minecraft…",
        "de": "Minecraft wird gestartet…",
        "es": "Iniciando Minecraft…",
        "fr": "Démarrage de Minecraft…",
        "pt-BR": "Iniciando Minecraft…",
        "pl": "Uruchamianie Minecraft…",
        "zh-CN": "正在启动 Minecraft…",
        "ja": "Minecraft を起動中…",
        "ar": "جارٍ تشغيل Minecraft…"
    },
    "Войди в Microsoft в открывшемся браузере.": {
        "en": "Sign in to Microsoft in the browser that opened.",
        "de": "Melde dich im geöffneten Browser bei Microsoft an.",
        "es": "Inicia sesión en Microsoft en el navegador que se abrió.",
        "fr": "Connecte-toi à Microsoft dans le navigateur qui s’est ouvert.",
        "pt-BR": "Entre na Microsoft no navegador que abriu.",
        "pl": "Zaloguj się do Microsoft w otwartej przeglądarce.",
        "zh-CN": "请在已打开的浏览器中登录 Microsoft。",
        "ja": "開いたブラウザーで Microsoft にサインインしてください。",
        "ar": "سجّل الدخول إلى Microsoft في المتصفح الذي فُتح."
    },
    "Загружаем список релизов Minecraft…": {
        "en": "Loading Minecraft releases…",
        "de": "Minecraft-Veröffentlichungen werden geladen…",
        "es": "Cargando versiones de Minecraft…",
        "fr": "Chargement des versions de Minecraft…",
        "pt-BR": "Carregando versões do Minecraft…",
        "pl": "Wczytywanie wydań Minecraft…",
        "zh-CN": "正在加载 Minecraft 版本列表…",
        "ja": "Minecraft のリリース一覧を読み込み中…",
        "ar": "جارٍ تحميل قائمة إصدارات Minecraft…"
    },
    "Готовим компоненты для игры с друзьями…": {
        "en": "Preparing components for playing with friends…",
        "de": "Komponenten für das Spielen mit Freunden werden vorbereitet…",
        "es": "Preparando componentes para jugar con amigos…",
        "fr": "Préparation des composants pour jouer entre amis…",
        "pt-BR": "Preparando componentes para jogar com amigos…",
        "pl": "Przygotowywanie składników do gry ze znajomymi…",
        "zh-CN": "正在准备与好友游玩所需的组件…",
        "ja": "フレンドと遊ぶためのコンポーネントを準備中…",
        "ar": "جارٍ تجهيز مكوّنات اللعب مع الأصدقاء…"
    },
    "Проверяем настройки открытия мира…": {
        "en": "Checking world hosting settings…",
        "de": "Einstellungen zum Öffnen der Welt werden geprüft…",
        "es": "Comprobando ajustes para compartir el mundo…",
        "fr": "Vérification des paramètres de partage du monde…",
        "pt-BR": "Verificando configurações de compartilhamento do mundo…",
        "pl": "Sprawdzanie ustawień udostępniania świata…",
        "zh-CN": "正在检查开放世界设置…",
        "ja": "ワールド公開の設定を確認中…",
        "ar": "جارٍ التحقق من إعدادات فتح العالم للآخرين…"
    },
    "Для выбранной версии встроенный Steam недоступен. Продолжаем без Steam.": {
        "en": "Built-in Steam is unavailable for this version. Continuing without Steam.",
        "de": "Integriertes Steam ist für diese Version nicht verfügbar. Fortfahren ohne Steam.",
        "es": "Steam integrado no está disponible para esta versión. Se continúa sin Steam.",
        "fr": "Steam intégré est indisponible pour cette version. Poursuite sans Steam.",
        "pt-BR": "O Steam integrado está indisponível para esta versão. Continuando sem Steam.",
        "pl": "Wbudowany Steam jest niedostępny dla tej wersji. Kontynuowanie bez Steam.",
        "zh-CN": "此版本不支持内置 Steam。正在不使用 Steam 的情况下继续。",
        "ja": "選択したバージョンでは内蔵の Steam 連携を利用できません。Steam なしで続行します。",
        "ar": "تكامل Steam المدمج غير متاح للإصدار المحدد. جارٍ المتابعة دون Steam."
    },
    "Подготовка файлов NeoForge · проверяем контрольную сумму…": {
        "en": "Preparing NeoForge files · checking checksum…",
        "de": "NeoForge-Dateien vorbereiten · Prüfsumme wird geprüft…",
        "es": "Preparando archivos de NeoForge · comprobando suma de verificación…",
        "fr": "Préparation des fichiers NeoForge · vérification de la somme de contrôle…",
        "pt-BR": "Preparando arquivos do NeoForge · verificando soma de verificação…",
        "pl": "Przygotowywanie plików NeoForge · sprawdzanie sumy kontrolnej…",
        "zh-CN": "正在准备 NeoForge 文件 · 检查校验和…",
        "ja": "NeoForge のファイルを準備中 · チェックサムを確認中…",
        "ar": "تجهيز ملفات NeoForge · جارٍ التحقق من المجموع الاختباري…"
    },
    "Подготовка файлов NeoForge · проверяем сохранённый установщик…": {
        "en": "Preparing NeoForge files · checking saved installer…",
        "de": "NeoForge-Dateien vorbereiten · gespeicherter Installer wird geprüft…",
        "es": "Preparando archivos de NeoForge · comprobando instalador guardado…",
        "fr": "Préparation des fichiers NeoForge · vérification de l’installeur enregistré…",
        "pt-BR": "Preparando arquivos do NeoForge · verificando instalador salvo…",
        "pl": "Przygotowywanie plików NeoForge · sprawdzanie zapisanego instalatora…",
        "zh-CN": "正在准备 NeoForge 文件 · 检查已保存的安装程序…",
        "ja": "NeoForge のファイルを準備中 · 保存済みインストーラーを確認中…",
        "ar": "تجهيز ملفات NeoForge · جارٍ التحقق من برنامج التثبيت المحفوظ…"
    },
    "Подготовка файлов Forge · проверяем контрольную сумму…": {
        "en": "Preparing Forge files · checking checksum…",
        "de": "Forge-Dateien vorbereiten · Prüfsumme wird geprüft…",
        "es": "Preparando archivos de Forge · comprobando suma de verificación…",
        "fr": "Préparation des fichiers Forge · vérification de la somme de contrôle…",
        "pt-BR": "Preparando arquivos do Forge · verificando soma de verificação…",
        "pl": "Przygotowywanie plików Forge · sprawdzanie sumy kontrolnej…",
        "zh-CN": "正在准备 Forge 文件 · 检查校验和…",
        "ja": "Forge のファイルを準備中 · チェックサムを確認中…",
        "ar": "تجهيز ملفات Forge · جارٍ التحقق من المجموع الاختباري…"
    },
    "Подготовка файлов Forge · проверяем сохранённый установщик…": {
        "en": "Preparing Forge files · checking saved installer…",
        "de": "Forge-Dateien vorbereiten · gespeicherter Installer wird geprüft…",
        "es": "Preparando archivos de Forge · comprobando instalador guardado…",
        "fr": "Préparation des fichiers Forge · vérification de l’installeur enregistré…",
        "pt-BR": "Preparando arquivos do Forge · verificando instalador salvo…",
        "pl": "Przygotowywanie plików Forge · sprawdzanie zapisanego instalatora…",
        "zh-CN": "正在准备 Forge 文件 · 检查已保存的安装程序…",
        "ja": "Forge のファイルを準備中 · 保存済みインストーラーを確認中…",
        "ar": "تجهيز ملفات Forge · جارٍ التحقق من برنامج التثبيت المحفوظ…"
    },
    "Обнови предпросмотр перед импортом.": {
        "en": "Refresh the preview before importing.",
        "de": "Aktualisiere die Vorschau vor dem Import.",
        "es": "Actualiza la vista previa antes de importar.",
        "fr": "Actualise l’aperçu avant l’importation.",
        "pt-BR": "Atualize a prévia antes de importar.",
        "pl": "Odśwież podgląd przed importem.",
        "zh-CN": "导入前请刷新预览。",
        "ja": "インポートする前にプレビューを更新してください。",
        "ar": "حدّث المعاينة قبل الاستيراد."
    },
    "Нет изображения.": {
        "en": "No image.",
        "de": "Kein Bild.",
        "es": "No hay imagen.",
        "fr": "Aucune image.",
        "pt-BR": "Nenhuma imagem.",
        "pl": "Brak obrazu.",
        "zh-CN": "没有图片。",
        "ja": "画像がありません。",
        "ar": "لا توجد صورة."
    },
    "Изображение не найдено.": {
        "en": "Image not found.",
        "de": "Bild nicht gefunden.",
        "es": "Imagen no encontrada.",
        "fr": "Image introuvable.",
        "pt-BR": "Imagem não encontrada.",
        "pl": "Nie znaleziono obrazu.",
        "zh-CN": "未找到图片。",
        "ja": "画像が見つかりません。",
        "ar": "لم يُعثر على الصورة."
    },
    "Некорректный режим проверки модов.": {
        "en": "Invalid mod check mode.",
        "de": "Ungültiger Mod-Prüfmodus.",
        "es": "Modo de comprobación de mods no válido.",
        "fr": "Mode de vérification des mods invalide.",
        "pt-BR": "Modo de verificação de mods inválido.",
        "pl": "Nieprawidłowy tryb sprawdzania modów.",
        "zh-CN": "模组检查模式无效。",
        "ja": "Mod のチェックモードが無効です。",
        "ar": "وضع فحص المودات غير صالح."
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
