"""Bundled text for explicitly identified launcher presentation fields.

The compatibility engine supplies a stable reason key and separate parameters.
Parameters are opaque data; translating a sentence never scans a filename,
version constraint, mod name or third-party diagnostic for Russian fragments.
"""

from __future__ import annotations

from string import Formatter


LANGUAGES = ("en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")


def _translations(*values):
    if len(values) != len(LANGUAGES):
        raise ValueError("Incomplete presentation translation")
    return dict(zip(LANGUAGES, values))


FIXED = {
    "Мастер удаления доступен в установленной версии BlockHarbor для Windows.": _translations(
        "The uninstall wizard is available in the installed Windows version of BlockHarbor.",
        "Der Deinstallationsassistent ist in der installierten Windows-Version von BlockHarbor verfügbar.",
        "El asistente de desinstalación está disponible en la versión instalada de BlockHarbor para Windows.",
        "L’assistant de désinstallation est disponible dans la version installée de BlockHarbor pour Windows.",
        "O assistente de desinstalação está disponível na versão instalada do BlockHarbor para Windows.",
        "Kreator odinstalowania jest dostępny w zainstalowanej wersji BlockHarbor dla Windows.",
        "卸载向导仅在已安装的 Windows 版 BlockHarbor 中可用。",
        "アンインストーラーは、インストールされた Windows 版 BlockHarbor で利用できます。",
        "تتوفر أداة إزالة التثبيت في نسخة BlockHarbor المثبّتة لنظام Windows."),
    "Не удалось подтвердить папку установленного BlockHarbor.": _translations(
        "Could not verify the BlockHarbor installation folder.",
        "Der Installationsordner von BlockHarbor konnte nicht bestätigt werden.",
        "No se pudo verificar la carpeta de instalación de BlockHarbor.",
        "Impossible de vérifier le dossier d’installation de BlockHarbor.",
        "Não foi possível verificar a pasta de instalação do BlockHarbor.",
        "Nie udało się potwierdzić folderu instalacji BlockHarbor.",
        "无法验证 BlockHarbor 的安装文件夹。",
        "BlockHarbor のインストール先フォルダーを確認できませんでした。",
        "تعذّر التحقق من مجلد تثبيت BlockHarbor."),
    "Обнови BlockHarbor через установщик, чтобы открывать мастер удаления из настроек.": _translations(
        "Update BlockHarbor using the installer to open the uninstall wizard from Settings.",
        "Aktualisiere BlockHarbor mit dem Installationsprogramm, um die Deinstallation über die Einstellungen zu öffnen.",
        "Actualiza BlockHarbor con el instalador para abrir el asistente de desinstalación desde Ajustes.",
        "Mets BlockHarbor à jour avec le programme d’installation pour ouvrir la désinstallation depuis les paramètres.",
        "Atualize o BlockHarbor pelo instalador para abrir a desinstalação nas configurações.",
        "Zaktualizuj BlockHarbor za pomocą instalatora, aby otworzyć kreator odinstalowania w ustawieniach.",
        "请使用安装程序更新 BlockHarbor，以便从设置中打开卸载向导。",
        "設定からアンインストーラーを開くには、インストーラーを使って BlockHarbor を更新してください。",
        "حدّث BlockHarbor باستخدام برنامج التثبيت لفتح أداة إزالة التثبيت من الإعدادات."),
    "Для удаления через настройки открой установленный BlockHarbor через его ярлык.": _translations(
        "Open the installed BlockHarbor using its shortcut to uninstall it from Settings.",
        "Öffne das installierte BlockHarbor über seine Verknüpfung, um es über die Einstellungen zu deinstallieren.",
        "Abre el BlockHarbor instalado desde su acceso directo para desinstalarlo desde Ajustes.",
        "Ouvre la version installée de BlockHarbor via son raccourci pour la désinstaller depuis les paramètres.",
        "Abra o BlockHarbor instalado pelo atalho para desinstalá-lo nas configurações.",
        "Otwórz zainstalowany BlockHarbor za pomocą jego skrótu, aby odinstalować go w ustawieniach.",
        "请通过快捷方式打开已安装的 BlockHarbor，再从设置中卸载。",
        "設定からアンインストールするには、インストール済みの BlockHarbor をショートカットから開いてください。",
        "افتح BlockHarbor المثبّت من اختصاره لإزالته من الإعدادات."),
    "Для удаления через настройки установи или обнови BlockHarbor с помощью установщика.": _translations(
        "Install or update BlockHarbor using the installer to uninstall it from Settings.",
        "Installiere oder aktualisiere BlockHarbor mit dem Installationsprogramm, um es über die Einstellungen zu deinstallieren.",
        "Instala o actualiza BlockHarbor con el instalador para desinstalarlo desde Ajustes.",
        "Installe ou mets à jour BlockHarbor avec le programme d’installation pour le désinstaller depuis les paramètres.",
        "Instale ou atualize o BlockHarbor pelo instalador para desinstalá-lo nas configurações.",
        "Zainstaluj lub zaktualizuj BlockHarbor za pomocą instalatora, aby odinstalować go w ustawieniach.",
        "请使用安装程序安装或更新 BlockHarbor，以便从设置中卸载。",
        "設定からアンインストールするには、インストーラーを使って BlockHarbor をインストールまたは更新してください。",
        "ثبّت BlockHarbor أو حدّثه باستخدام برنامج التثبيت لإزالته من الإعدادات."),
    "Не удалось подтвердить установленный BlockHarbor.": _translations(
        "Could not verify the installed BlockHarbor.",
        "Die installierte Version von BlockHarbor konnte nicht bestätigt werden.",
        "No se pudo verificar la instalación de BlockHarbor.",
        "Impossible de vérifier l’installation de BlockHarbor.",
        "Não foi possível verificar o BlockHarbor instalado.",
        "Nie udało się potwierdzić instalacji BlockHarbor.",
        "无法验证已安装的 BlockHarbor。",
        "インストール済みの BlockHarbor を確認できませんでした。",
        "تعذّر التحقق من BlockHarbor المثبّت."),
    "Эта копия BlockHarbor не относится к зарегистрированной установке. Открой установленный лаунчер через его ярлык.": _translations(
        "This copy of BlockHarbor does not match the registered installation. Open the installed launcher using its shortcut.",
        "Diese Kopie von BlockHarbor gehört nicht zur registrierten Installation. Öffne den installierten Launcher über seine Verknüpfung.",
        "Esta copia de BlockHarbor no corresponde a la instalación registrada. Abre el lanzador instalado desde su acceso directo.",
        "Cette copie de BlockHarbor ne correspond pas à l’installation enregistrée. Ouvre le lanceur installé via son raccourci.",
        "Esta cópia do BlockHarbor não corresponde à instalação registrada. Abra o launcher instalado pelo atalho.",
        "Ta kopia BlockHarbor nie odpowiada zarejestrowanej instalacji. Otwórz zainstalowany launcher za pomocą jego skrótu.",
        "此 BlockHarbor 副本与已注册的安装不符。请通过快捷方式打开已安装的启动器。",
        "この BlockHarbor は登録済みのインストールと一致しません。インストール済みのランチャーをショートカットから開いてください。",
        "لا تتطابق هذه النسخة من BlockHarbor مع التثبيت المسجّل. افتح المشغّل المثبّت من اختصاره."),
    "Восстановление общего скина не завершилось вовремя. Ник и локальный скин доступны; передача повторится при следующем запуске.": _translations(
        "Shared skin recovery timed out. Your nickname and local skin remain available; sharing will be retried on the next launch.",
        "Die Wiederherstellung des geteilten Skins hat zu lange gedauert. Dein Name und lokaler Skin bleiben verfügbar; die Übertragung wird beim nächsten Start wiederholt.",
        "Se agotó el tiempo para recuperar el aspecto compartido. Tu nombre y aspecto local siguen disponibles; se reintentará al iniciar de nuevo.",
        "La restauration du skin partagé a expiré. Ton pseudo et ton skin local restent disponibles ; le transfert sera réessayé au prochain lancement.",
        "A recuperação da skin compartilhada excedeu o tempo limite. Seu apelido e sua skin local continuam disponíveis; o envio será tentado na próxima inicialização.",
        "Upłynął czas odzyskiwania udostępnionej skórki. Pseudonim i lokalna skórka są dostępne; przesyłanie zostanie ponowione przy następnym uruchomieniu.",
        "共享皮肤恢复超时。昵称和本地皮肤仍可使用；下次启动时将重试传输。",
        "共有スキンの復元がタイムアウトしました。ニックネームとローカルスキンは利用できます。次回起動時に共有を再試行します。",
        "انتهت مهلة استعادة المظهر المشترك. يظل اسمك المستعار ومظهرك المحلي متاحين؛ ستُعاد محاولة المشاركة عند التشغيل التالي."),
    "Не удалось прочитать ключ общего скина.": _translations(
        "Could not read the shared skin key.", "Der Schlüssel des geteilten Skins konnte nicht gelesen werden.",
        "No se pudo leer la clave del aspecto compartido.", "Impossible de lire la clé du skin partagé.",
        "Não foi possível ler a chave da skin compartilhada.", "Nie udało się odczytać klucza udostępnionej skórki.",
        "无法读取共享皮肤密钥。",
        "共有スキンのキーを読み取れませんでした。",
        "تعذّرت قراءة مفتاح المظهر المشترك."),
    "Сервис скинов вернул слишком большой ответ.": _translations(
        "The skin service returned a response that is too large.", "Der Skin-Dienst hat eine zu große Antwort zurückgegeben.",
        "El servicio de aspectos devolvió una respuesta demasiado grande.", "Le service de skins a renvoyé une réponse trop volumineuse.",
        "O serviço de skins retornou uma resposta grande demais.", "Usługa skórek zwróciła zbyt dużą odpowiedź.",
        "皮肤服务返回的响应过大。",
        "スキンサービスからの応答が大きすぎます。",
        "أعادت خدمة المظاهر استجابة أكبر من الحد المسموح."),
    "Общий скин не обновлён: достигнут лимит сервиса. Повтори позже.": _translations(
        "The shared skin was not updated: the service limit was reached. Try again later.",
        "Der geteilte Skin wurde nicht aktualisiert: Das Dienstlimit wurde erreicht. Versuche es später erneut.",
        "No se actualizó el aspecto compartido: se alcanzó el límite del servicio. Inténtalo más tarde.",
        "Le skin partagé n’a pas été mis à jour : la limite du service est atteinte. Réessaie plus tard.",
        "A skin compartilhada não foi atualizada: o limite do serviço foi atingido. Tente mais tarde.",
        "Udostępniona skórka nie została zaktualizowana: osiągnięto limit usługi. Spróbuj później.",
        "共享皮肤未更新：已达到服务限制。请稍后重试。",
        "サービスの利用上限に達したため、共有スキンを更新できませんでした。しばらくしてから再試行してください。",
        "لم يُحدّث المظهر المشترك بسبب بلوغ حد الخدمة. حاول مجددًا لاحقًا."),
    "Сервис отклонил ключ общего скина. Локальный скин сохранён.": _translations(
        "The service rejected the shared skin key. Your local skin has been kept.",
        "Der Dienst hat den Schlüssel des geteilten Skins abgelehnt. Dein lokaler Skin wurde beibehalten.",
        "El servicio rechazó la clave del aspecto compartido. Se ha conservado tu aspecto local.",
        "Le service a refusé la clé du skin partagé. Ton skin local a été conservé.",
        "O serviço recusou a chave da skin compartilhada. Sua skin local foi preservada.",
        "Usługa odrzuciła klucz udostępnionej skórki. Lokalna skórka została zachowana.",
        "服务拒绝了共享皮肤密钥。本地皮肤已保留。",
        "サービスが共有スキンのキーを拒否しました。ローカルスキンは保持されています。",
        "رفضت الخدمة مفتاح المظهر المشترك. حُفظ المظهر المحلي."),
    "Сервис общих скинов временно недоступен. Локальный скин сохранён.": _translations(
        "The shared skin service is temporarily unavailable. Your local skin has been kept.",
        "Der Dienst für geteilte Skins ist vorübergehend nicht verfügbar. Dein lokaler Skin wurde beibehalten.",
        "El servicio de aspectos compartidos no está disponible temporalmente. Se ha conservado tu aspecto local.",
        "Le service de skins partagés est temporairement indisponible. Ton skin local a été conservé.",
        "O serviço de skins compartilhadas está temporariamente indisponível. Sua skin local foi preservada.",
        "Usługa udostępniania skórek jest tymczasowo niedostępna. Lokalna skórka została zachowana.",
        "共享皮肤服务暂时不可用。本地皮肤已保留。",
        "スキン共有サービスは一時的に利用できません。ローカルスキンは保持されています。",
        "خدمة مشاركة المظاهر غير متاحة مؤقتًا. حُفظ المظهر المحلي."),
    "Не удалось передать скин друзьям. Игра запустится с локальным скином; передача повторится при следующем запуске.": _translations(
        "Could not share the skin with friends. The game will use your local skin; sharing will be retried on the next launch.",
        "Der Skin konnte nicht mit Freunden geteilt werden. Das Spiel nutzt deinen lokalen Skin; die Übertragung wird beim nächsten Start wiederholt.",
        "No se pudo compartir el aspecto con amigos. El juego usará tu aspecto local; se reintentará al iniciar de nuevo.",
        "Impossible de partager le skin avec tes amis. Le jeu utilisera ton skin local ; le transfert sera réessayé au prochain lancement.",
        "Não foi possível compartilhar a skin com amigos. O jogo usará sua skin local; o envio será tentado na próxima inicialização.",
        "Nie udało się udostępnić skórki znajomym. Gra użyje lokalnej skórki; przesyłanie zostanie ponowione przy następnym uruchomieniu.",
        "无法与好友共享皮肤。游戏将使用本地皮肤；下次启动时将重试传输。",
        "スキンをフレンドと共有できませんでした。ゲームはローカルスキンで起動し、次回起動時に共有を再試行します。",
        "تعذّرت مشاركة المظهر مع الأصدقاء. ستبدأ اللعبة بالمظهر المحلي؛ وستُعاد محاولة المشاركة عند التشغيل التالي."),
    "Сервис не подтвердил обновление общего скина.": _translations(
        "The service did not confirm the shared skin update.", "Der Dienst hat die Aktualisierung des geteilten Skins nicht bestätigt.",
        "El servicio no confirmó la actualización del aspecto compartido.", "Le service n’a pas confirmé la mise à jour du skin partagé.",
        "O serviço não confirmou a atualização da skin compartilhada.", "Usługa nie potwierdziła aktualizacji udostępnionej skórki.",
        "服务未确认共享皮肤已更新。",
        "サービスから共有スキンの更新確認が得られませんでした。",
        "لم تؤكّد الخدمة تحديث المظهر المشترك."),
    "Не удалось прочитать ключ общего скина. Ник и локальный скин доступны для игры; сохранённые ключи не изменены.": _translations(
        "Could not read the shared skin key. Your nickname and local skin remain available for play; saved keys were not changed.",
        "Der Schlüssel des geteilten Skins konnte nicht gelesen werden. Dein Name und lokaler Skin bleiben zum Spielen verfügbar; gespeicherte Schlüssel wurden nicht geändert.",
        "No se pudo leer la clave del aspecto compartido. Puedes jugar con tu nombre y aspecto local; las claves guardadas no se modificaron.",
        "Impossible de lire la clé du skin partagé. Ton pseudo et ton skin local restent disponibles pour jouer ; les clés enregistrées n’ont pas été modifiées.",
        "Não foi possível ler a chave da skin compartilhada. Seu apelido e sua skin local continuam disponíveis para jogar; as chaves salvas não foram alteradas.",
        "Nie udało się odczytać klucza udostępnionej skórki. Pseudonim i lokalna skórka są dostępne do gry; zapisane klucze nie zostały zmienione.",
        "无法读取共享皮肤密钥。昵称和本地皮肤仍可用于游戏；已保存的密钥未更改。",
        "共有スキンのキーを読み取れませんでした。ニックネームとローカルスキンでプレイできます。保存済みのキーは変更されていません。",
        "تعذّرت قراءة مفتاح المظهر المشترك. يمكنك اللعب باسمك المستعار ومظهرك المحلي؛ ولم تتغيّر المفاتيح المحفوظة."),
    "Обмен общими скинами отключён в настройках.": _translations(
        "Skin sharing is disabled in Settings.", "Das Teilen von Skins ist in den Einstellungen deaktiviert.",
        "El uso compartido de aspectos está desactivado en Ajustes.", "Le partage de skins est désactivé dans les paramètres.",
        "O compartilhamento de skins está desativado nas configurações.", "Udostępnianie skórek jest wyłączone w ustawieniach.",
        "皮肤共享已在设置中关闭。",
        "設定でスキンの共有が無効になっています。",
        "مشاركة المظاهر معطّلة في الإعدادات."),
    "Сервис не подтвердил снятие старого скина.": _translations(
        "The service did not confirm removal of the old skin.", "Der Dienst hat das Entfernen des alten Skins nicht bestätigt.",
        "El servicio no confirmó la retirada del aspecto anterior.", "Le service n’a pas confirmé le retrait de l’ancien skin.",
        "O serviço não confirmou a remoção da skin anterior.", "Usługa nie potwierdziła usunięcia poprzedniej skórki.",
        "服务未确认旧皮肤已移除。",
        "サービスから以前のスキンの公開解除の確認が得られませんでした。",
        "لم تؤكّد الخدمة إلغاء نشر المظهر القديم."),
    ("Для общего скина этого ника нужен прежний ключ владельца. Ник и локальный скин доступны для игры. "
     "Полное удаление очищает локальные ключи и при доступном сервисе снимает свою публикацию. "
     "Запись с утраченным ключом нельзя удалить по одному нику."): _translations(
        "Sharing a skin for this nickname requires the owner's previous key. Your nickname and local skin remain available for play. Full removal clears local keys and removes your publication when the service is available. A record with a lost key cannot be removed using only its nickname.",
        "Für den geteilten Skin dieses Namens wird der bisherige Besitzerschlüssel benötigt. Dein Name und lokaler Skin bleiben zum Spielen verfügbar. Eine vollständige Entfernung löscht lokale Schlüssel und bei erreichbarem Dienst deine Veröffentlichung. Ein Eintrag mit verlorenem Schlüssel kann nicht allein anhand des Namens gelöscht werden.",
        "Compartir un aspecto para este nombre requiere la clave anterior del propietario. Tu nombre y aspecto local siguen disponibles para jugar. La eliminación completa borra las claves locales y retira tu publicación si el servicio está disponible. Un registro cuya clave se ha perdido no puede eliminarse solo con el nombre.",
        "Le partage d’un skin pour ce pseudo nécessite l’ancienne clé du propriétaire. Ton pseudo et ton skin local restent disponibles pour jouer. La suppression complète efface les clés locales et retire ta publication si le service est disponible. Un enregistrement dont la clé est perdue ne peut pas être supprimé avec le seul pseudo.",
        "Compartilhar uma skin para este apelido requer a chave anterior do proprietário. Seu apelido e sua skin local continuam disponíveis para jogar. A remoção completa apaga as chaves locais e retira sua publicação quando o serviço está disponível. Um registro com a chave perdida não pode ser removido apenas pelo apelido.",
        "Udostępnienie skórki dla tego pseudonimu wymaga wcześniejszego klucza właściciela. Pseudonim i lokalna skórka są dostępne do gry. Pełne usunięcie usuwa lokalne klucze oraz twoją publikację, gdy usługa jest dostępna. Wpisu z utraconym kluczem nie można usunąć wyłącznie na podstawie pseudonimu.",
        "共享此昵称的皮肤需要原所有者密钥。昵称和本地皮肤仍可用于游戏。完全卸载会清除本地密钥，并在服务可用时撤下自己的发布记录。密钥丢失的记录无法仅凭昵称删除。",
        "このニックネームのスキンを共有するには、所有者が以前使用していたキーが必要です。ニックネームとローカルスキンでプレイできます。完全削除ではローカルのキーが消去され、サービスが利用可能な場合は自分の公開データも削除されます。キーを紛失したデータは、ニックネームだけでは削除できません。",
        "تتطلب مشاركة المظهر لهذا الاسم المستعار المفتاح السابق الخاص بالمالك. يمكنك اللعب باسمك المستعار ومظهرك المحلي. تؤدي الإزالة الكاملة إلى مسح المفاتيح المحلية وإلغاء نشر بياناتك إذا كانت الخدمة متاحة. لا يمكن حذف سجل فُقد مفتاحه باستخدام الاسم المستعار وحده."),
    "Найти версии в каталоге": _translations(
        "Find versions in the catalog", "Versionen im Katalog suchen", "Buscar versiones en el catálogo", "Chercher des versions dans le catalogue",
        "Buscar versões no catálogo", "Znajdź wersje w katalogu", "在目录中查找版本",
        "カタログでバージョンを探す",
        "البحث عن إصدارات في الكتالوج"),
    "Найти зависимость": _translations(
        "Find dependency", "Abhängigkeit suchen", "Buscar dependencia", "Chercher la dépendance",
        "Buscar dependência", "Znajdź zależność", "查找依赖项",
        "依存 Mod を探す",
        "البحث عن التبعية"),
    "Часть файлов или условий совместимости не удалось проверить полностью.": _translations(
        "Some files or compatibility conditions could not be checked completely.",
        "Einige Dateien oder Kompatibilitätsbedingungen konnten nicht vollständig geprüft werden.",
        "No se pudieron comprobar por completo algunos archivos o requisitos de compatibilidad.",
        "Certains fichiers ou critères de compatibilité n’ont pas pu être entièrement vérifiés.",
        "Não foi possível verificar completamente alguns arquivos ou condições de compatibilidade.",
        "Nie udało się w pełni sprawdzić niektórych plików lub warunków zgodności.",
        "部分文件或兼容性条件未能完成检查。",
        "一部のファイルまたは互換性条件を完全には確認できませんでした。",
        "تعذّر التحقق الكامل من بعض الملفات أو شروط التوافق."),
    "Проверка основана на метаданных включённых модов. Конфликты поведения без такого описания могут проявиться только в игре.": _translations(
        "This check uses the metadata of enabled mods. Behavior conflicts not described there may only appear in the game.",
        "Diese Prüfung verwendet die Metadaten aktivierter Mods. Darin nicht beschriebene Verhaltenskonflikte können erst im Spiel auftreten.",
        "Esta comprobación usa los metadatos de los mods activados. Los conflictos de comportamiento no descritos pueden aparecer solo dentro del juego.",
        "Cette vérification utilise les métadonnées des mods activés. Les conflits de comportement non décrits peuvent n’apparaître qu’en jeu.",
        "Esta verificação usa os metadados dos mods ativados. Conflitos de comportamento não descritos podem aparecer apenas durante o jogo.",
        "Sprawdzenie wykorzystuje metadane włączonych modów. Nieopisane w nich konflikty działania mogą ujawnić się dopiero w grze.",
        "检查依据已启用模组的元数据。元数据中未描述的行为冲突可能仅在游戏中出现。",
        "このチェックは有効な Mod のメタデータに基づいています。メタデータに記載されていない動作上の競合は、ゲーム内で初めて明らかになることがあります。",
        "يعتمد الفحص على بيانات المودات المفعّلة الوصفية. قد لا تظهر تعارضات السلوك غير المذكورة فيها إلا داخل اللعبة."),
    "Выбери клиентский выпуск этого мода для версии Minecraft и загрузчика сборки. Серверный файл можно отключить в списке модов; его зависимости проверяются перед изменением.": _translations(
        "Choose a client release of this mod for the instance's Minecraft version and loader. You can disable the server file in the mod list; dependencies are checked before the change.",
        "Wähle eine Client-Version dieses Mods für die Minecraft-Version und den Loader der Instanz. Die Serverdatei kann in der Mod-Liste deaktiviert werden; Abhängigkeiten werden vorher geprüft.",
        "Elige una versión del mod para cliente compatible con Minecraft y el cargador de la instancia. Puedes desactivar el archivo de servidor en la lista de mods; antes se comprobarán sus dependencias.",
        "Choisis une version cliente du mod adaptée à Minecraft et au chargeur de l’instance. Le fichier serveur peut être désactivé dans la liste des mods ; ses dépendances sont vérifiées avant la modification.",
        "Escolha uma versão cliente do mod para a versão do Minecraft e o carregador da instância. O arquivo de servidor pode ser desativado na lista de mods; as dependências são verificadas antes da alteração.",
        "Wybierz wydanie klienckie moda zgodne z wersją Minecraft i loaderem instancji. Plik serwerowy można wyłączyć na liście modów; przed zmianą zostaną sprawdzone zależności.",
        "请选择与此实例的 Minecraft 版本和加载器匹配的客户端版模组。可在模组列表中禁用服务器文件；更改前会检查依赖关系。",
        "インスタンスの Minecraft バージョンとローダーに対応する、この Mod のクライアント用リリースを選択してください。サーバー用ファイルは Mod 一覧で無効にできます。変更前に依存関係が確認されます。",
        "اختر إصدارًا مخصصًا للعميل من هذا المود يناسب إصدار Minecraft ومحمّل النسخة. يمكنك تعطيل ملف الخادم في قائمة المودات؛ وستُفحص تبعياته قبل التغيير."),
    "Найди выпуск этого мода для загрузчика выбранной сборки. Если автор поддерживает только другой загрузчик, используй отдельную сборку с ним или отключи файл через список модов.": _translations(
        "Find a release of this mod for the selected instance's loader. If the author only supports another loader, use a separate instance with that loader or disable the file in the mod list.",
        "Suche eine Version dieses Mods für den Loader der gewählten Instanz. Unterstützt der Autor nur einen anderen Loader, verwende eine eigene Instanz damit oder deaktiviere die Datei in der Mod-Liste.",
        "Busca una versión del mod para el cargador de la instancia seleccionada. Si el autor solo admite otro cargador, usa una instancia separada con él o desactiva el archivo en la lista de mods.",
        "Cherche une version du mod pour le chargeur de l’instance choisie. Si l’auteur ne prend en charge qu’un autre chargeur, utilise une instance séparée avec celui-ci ou désactive le fichier dans la liste des mods.",
        "Busque uma versão do mod para o carregador da instância selecionada. Se o autor só suporta outro carregador, use uma instância separada com ele ou desative o arquivo na lista de mods.",
        "Znajdź wydanie moda dla loadera wybranej instancji. Jeśli autor obsługuje tylko inny loader, użyj osobnej instancji z nim lub wyłącz plik na liście modów.",
        "请查找适用于所选实例加载器的模组版本。如果作者仅支持其他加载器，请使用相应的独立实例，或在模组列表中禁用此文件。",
        "選択したインスタンスのローダーに対応する、この Mod のリリースを探してください。作者が別のローダーにのみ対応している場合は、そのローダーを使う別のインスタンスを作成するか、Mod 一覧でファイルを無効にしてください。",
        "ابحث عن إصدار من هذا المود يناسب محمّل النسخة المحددة. إذا كان المؤلف يدعم محمّلًا آخر فقط، فاستخدم نسخة منفصلة بذلك المحمّل أو عطّل الملف من قائمة المودات."),
    "Проверь, что это JAR для выбранного загрузчика. Найди оригинальный выпуск у автора и сравни требования. После замены или отключения файла повтори проверку.": _translations(
        "Check that this JAR is for the selected loader. Find the author's original release and compare its requirements. Run the check again after replacing or disabling the file.",
        "Prüfe, ob diese JAR für den gewählten Loader bestimmt ist. Suche die Originalversion beim Autor und vergleiche die Anforderungen. Wiederhole die Prüfung nach dem Ersetzen oder Deaktivieren der Datei.",
        "Comprueba que este JAR sea para el cargador seleccionado. Busca la versión original del autor y compara sus requisitos. Repite la comprobación después de reemplazar o desactivar el archivo.",
        "Vérifie que ce JAR correspond au chargeur choisi. Trouve la version originale de l’auteur et compare ses exigences. Relance la vérification après avoir remplacé ou désactivé le fichier.",
        "Verifique se este JAR é para o carregador selecionado. Encontre a versão original do autor e compare os requisitos. Repita a verificação após substituir ou desativar o arquivo.",
        "Sprawdź, czy ten JAR jest przeznaczony dla wybranego loadera. Znajdź oryginalne wydanie autora i porównaj wymagania. Powtórz sprawdzenie po zastąpieniu lub wyłączeniu pliku.",
        "请确认此 JAR 适用于所选加载器。找到作者的原始版本并比较要求。替换或禁用文件后，请重新检查。",
        "この JAR が選択したローダー用か確認してください。作者が配布する元のリリースを探し、要件を比較してください。ファイルの置き換えまたは無効化後に、もう一度チェックしてください。",
        "تحقّق من أن ملف JAR هذا مخصص للمحمّل المحدد. ابحث عن الإصدار الأصلي لدى المؤلف وقارن المتطلبات. أعد الفحص بعد استبدال الملف أو تعطيله."),
    "Оставь включённым один подходящий выпуск с этим ID. Открой файлы ниже, сравни версии и отключи повтор через переключатель: существующая проверка предупредит, если от него зависят другие моды.": _translations(
        "Keep one suitable release with this ID enabled. Open the files below, compare versions and disable the duplicate with its switch. The existing check will warn you if other mods depend on it.",
        "Lass eine passende Version mit dieser ID aktiviert. Öffne die Dateien unten, vergleiche ihre Versionen und deaktiviere das Duplikat mit dem Schalter. Die Prüfung warnt, falls andere Mods davon abhängen.",
        "Mantén activada una versión adecuada con este ID. Abre los archivos de abajo, compara sus versiones y desactiva el duplicado con el interruptor. La comprobación avisará si otros mods dependen de él.",
        "Garde une seule version adaptée avec cet ID activée. Ouvre les fichiers ci-dessous, compare leurs versions et désactive le doublon avec son interrupteur. La vérification avertira si d’autres mods en dépendent.",
        "Mantenha ativada uma versão adequada com este ID. Abra os arquivos abaixo, compare as versões e desative a duplicata pelo interruptor. A verificação avisará se outros mods dependerem dela.",
        "Pozostaw włączone jedno odpowiednie wydanie o tym ID. Otwórz poniższe pliki, porównaj wersje i wyłącz duplikat przełącznikiem. Sprawdzenie ostrzeże, jeśli zależą od niego inne mody.",
        "请仅保留一个具有此 ID 的合适版本处于启用状态。打开下方文件，比较版本，并使用开关禁用重复项。如果其他模组依赖它，现有检查会发出提示。",
        "この ID の適切なリリースを 1 つだけ有効にしてください。以下のファイルを開いてバージョンを比較し、スイッチで重複を無効にしてください。他の Mod が依存している場合は、チェック機能が警告します。",
        "أبقِ إصدارًا مناسبًا واحدًا بهذا المعرّف مفعّلًا. افتح الملفات أدناه وقارن الإصدارات، ثم عطّل النسخة المكررة باستخدام المفتاح؛ سيحذّرك الفحص إذا كانت مودات أخرى تعتمد عليها."),
    "Выбери выпуск мода, поддерживающий текущие Minecraft и загрузчик. Если нужна другая версия Java или загрузчика, сначала подготовь отдельную совместимую сборку и проверь её состав.": _translations(
        "Choose a mod release that supports the current Minecraft version and loader. If another Java or loader version is required, first prepare a separate compatible instance and check its contents.",
        "Wähle eine Mod-Version für die aktuelle Minecraft-Version und den Loader. Wird eine andere Java- oder Loader-Version benötigt, bereite zuerst eine eigene kompatible Instanz vor und prüfe ihren Inhalt.",
        "Elige una versión del mod compatible con Minecraft y el cargador actuales. Si requiere otra versión de Java o del cargador, prepara primero una instancia compatible separada y revisa su contenido.",
        "Choisis une version du mod compatible avec Minecraft et le chargeur actuels. Si une autre version de Java ou du chargeur est nécessaire, prépare d’abord une instance compatible séparée et vérifie son contenu.",
        "Escolha uma versão do mod compatível com o Minecraft e o carregador atuais. Se outra versão do Java ou do carregador for necessária, prepare primeiro uma instância compatível separada e verifique seu conteúdo.",
        "Wybierz wydanie moda zgodne z bieżącą wersją Minecraft i loaderem. Jeśli wymagana jest inna wersja Java lub loadera, najpierw przygotuj osobną zgodną instancję i sprawdź jej zawartość.",
        "请选择支持当前 Minecraft 版本和加载器的模组版本。如果需要其他 Java 或加载器版本，请先准备独立的兼容实例并检查其内容。",
        "現在の Minecraft とローダーに対応する Mod のリリースを選択してください。別の Java またはローダーのバージョンが必要な場合は、先に互換性のある別のインスタンスを準備し、その構成を確認してください。",
        "اختر إصدارًا من المود يدعم إصدار Minecraft والمحمّل الحاليين. إذا كان يتطلب إصدارًا آخر من Java أو المحمّل، فجهّز أولًا نسخة منفصلة متوافقة وافحص محتوياتها."),
    "Подготовь компоненты игры и повтори проверку. Пока версия Java или загрузчика не подтверждена, соответствие этому требованию остаётся неизвестным.": _translations(
        "Prepare the game components and run the check again. Until the Java or loader version is verified, whether it meets this requirement remains unknown.",
        "Bereite die Spielkomponenten vor und wiederhole die Prüfung. Solange die Java- oder Loader-Version nicht bestätigt ist, bleibt die Erfüllung dieser Anforderung unbekannt.",
        "Prepara los componentes del juego y repite la comprobación. Hasta verificar la versión de Java o del cargador, no se sabe si cumple este requisito.",
        "Prépare les composants du jeu et relance la vérification. Tant que la version de Java ou du chargeur n’est pas confirmée, le respect de cette exigence reste inconnu.",
        "Prepare os componentes do jogo e repita a verificação. Até confirmar a versão do Java ou do carregador, não se sabe se este requisito é atendido.",
        "Przygotuj składniki gry i powtórz sprawdzenie. Dopóki wersja Java lub loadera nie zostanie potwierdzona, spełnienie tego wymagania pozostaje nieznane.",
        "请准备游戏组件并重新检查。在 Java 或加载器版本得到验证之前，是否满足此要求仍不确定。",
        "ゲームのコンポーネントを準備して、もう一度チェックしてください。Java またはローダーのバージョンを確認できるまでは、この要件を満たすかどうかは不明です。",
        "جهّز مكوّنات اللعبة وأعد الفحص. يظل استيفاء هذا المتطلب غير معروف حتى التحقق من إصدار Java أو المحمّل."),
    "Найди выпуск мода без этой несовместимости для текущей сборки. Если подходящего выпуска нет, отключи этот мод через список модов с проверкой зависимостей.": _translations(
        "Find a mod release without this incompatibility for the current instance. If none is available, disable the mod in the mod list, where dependencies will be checked.",
        "Suche eine Mod-Version ohne diese Unverträglichkeit für die aktuelle Instanz. Ist keine verfügbar, deaktiviere den Mod in der Mod-Liste mit Abhängigkeitsprüfung.",
        "Busca una versión del mod sin esta incompatibilidad para la instancia actual. Si no existe, desactívalo en la lista de mods, donde se comprobarán las dependencias.",
        "Cherche une version du mod sans cette incompatibilité pour l’instance actuelle. S’il n’y en a pas, désactive le mod dans la liste, avec vérification des dépendances.",
        "Busque uma versão do mod sem esta incompatibilidade para a instância atual. Se não houver, desative o mod na lista, com verificação de dependências.",
        "Znajdź wydanie moda bez tej niezgodności dla bieżącej instancji. Jeśli go nie ma, wyłącz mod na liście modów ze sprawdzeniem zależności.",
        "请查找适用于当前实例且无此不兼容问题的模组版本。如果没有，请在模组列表中禁用该模组，并进行依赖检查。",
        "現在のインスタンスでこの非互換性が発生しない Mod のリリースを探してください。適切なリリースがない場合は、依存関係を確認したうえで Mod 一覧から無効にしてください。",
        "ابحث عن إصدار من المود لا يتضمن مشكلة التوافق هذه للنسخة الحالية. إن لم يتوفر إصدار مناسب، فعطّل المود من قائمة المودات مع فحص التبعيات."),
    "Автор указал несовместимое сочетание. Сравни выпуски обоих модов и выбери сочетание без этого ограничения. Если его нет, выбери, какой из двух модов оставить, и отключи второй через список модов с проверкой зависимостей.": _translations(
        "The author declared this combination incompatible. Compare both mods' releases and choose a combination without this restriction. If none exists, choose which mod to keep and disable the other in the mod list with dependency checks.",
        "Der Autor hat diese Kombination als inkompatibel angegeben. Vergleiche die Versionen beider Mods und wähle eine Kombination ohne diese Einschränkung. Gibt es keine, wähle einen Mod und deaktiviere den anderen in der Mod-Liste mit Abhängigkeitsprüfung.",
        "El autor declaró incompatible esta combinación. Compara las versiones de ambos mods y elige una combinación sin esta restricción. Si no existe, elige qué mod conservar y desactiva el otro en la lista con comprobación de dependencias.",
        "L’auteur a déclaré cette combinaison incompatible. Compare les versions des deux mods et choisis une combinaison sans cette restriction. S’il n’y en a pas, choisis le mod à garder et désactive l’autre dans la liste avec vérification des dépendances.",
        "O autor declarou esta combinação incompatível. Compare as versões dos dois mods e escolha uma combinação sem essa restrição. Se não houver, escolha qual mod manter e desative o outro na lista com verificação de dependências.",
        "Autor zadeklarował niezgodność tego połączenia. Porównaj wydania obu modów i wybierz połączenie bez tego ograniczenia. Jeśli takiego nie ma, wybierz mod do zachowania i wyłącz drugi na liście ze sprawdzeniem zależności.",
        "作者声明此组合不兼容。请比较两个模组的版本，选择没有此限制的组合。如果不存在，请选择保留其中一个模组，并在模组列表中禁用另一个，同时检查依赖关系。",
        "作者はこの組み合わせに互換性がないとしています。両方の Mod のリリースを比較し、この制限のない組み合わせを選択してください。該当する組み合わせがない場合は、残す Mod を選び、依存関係を確認したうえで Mod 一覧からもう一方を無効にしてください。",
        "أوضح المؤلف أن هذه التركيبة غير متوافقة. قارن إصدارات المودين واختر تركيبة لا تخضع لهذا القيد. إن لم توجد، فاختر المود الذي تريد الاحتفاظ به وعطّل الآخر من قائمة المودات مع فحص التبعيات."),
    "Указана возможная несовместимость, но версия или диапазон не распознаны. Проверь требования обоих выпусков у авторов; пока не выбирай замену только по этому предположению.": _translations(
        "A possible incompatibility is declared, but the version or range was not recognized. Check both releases' requirements with their authors; do not choose a replacement based only on this assumption.",
        "Eine mögliche Unverträglichkeit ist angegeben, aber Version oder Bereich wurden nicht erkannt. Prüfe die Anforderungen beider Versionen bei ihren Autoren; wähle keinen Ersatz nur aufgrund dieser Vermutung.",
        "Se indica una posible incompatibilidad, pero no se reconoció la versión o el rango. Consulta los requisitos de ambas versiones con sus autores; no elijas un reemplazo basándote solo en esta suposición.",
        "Une incompatibilité possible est indiquée, mais la version ou la plage n’a pas été reconnue. Vérifie les exigences des deux versions auprès de leurs auteurs ; ne choisis pas de remplacement sur cette seule hypothèse.",
        "Há uma possível incompatibilidade declarada, mas a versão ou o intervalo não foi reconhecido. Confira os requisitos das duas versões com os autores; não escolha uma substituição apenas com base nessa hipótese.",
        "Wskazano możliwą niezgodność, ale nie rozpoznano wersji lub zakresu. Sprawdź wymagania obu wydań u autorów; nie wybieraj zamiennika wyłącznie na podstawie tego przypuszczenia.",
        "存在已声明的潜在不兼容问题，但版本或范围无法识别。请向作者核对两个版本的要求；暂时不要仅凭此推测选择替代版本。",
        "非互換性の可能性が示されていますが、バージョンまたは範囲を認識できませんでした。両方のリリースの要件を作者の情報で確認してください。この推測だけで置き換え先を決めないでください。",
        "ذُكر احتمال عدم توافق، لكن تعذّر التعرّف على الإصدار أو نطاقه. راجع متطلبات الإصدارين لدى المؤلفين؛ ولا تختر بديلًا اعتمادًا على هذا الافتراض وحده."),
    "Проверь точную версию зависимого файла и требование автора. Каталог проверит версию Minecraft, загрузчик и зависимости выбранного выпуска; одно совпадение названия не подтверждает совместимость.": _translations(
        "Check the dependency file's exact version and the author's requirement. The catalog will check the selected release's Minecraft version, loader and dependencies; a matching name alone does not confirm compatibility.",
        "Prüfe die genaue Version der Abhängigkeit und die Anforderung des Autors. Der Katalog prüft Minecraft-Version, Loader und Abhängigkeiten des gewählten Releases; ein gleicher Name allein bestätigt keine Kompatibilität.",
        "Comprueba la versión exacta de la dependencia y el requisito del autor. El catálogo comprobará Minecraft, el cargador y las dependencias de la versión elegida; un nombre coincidente no confirma compatibilidad.",
        "Vérifie la version exacte de la dépendance et l’exigence de l’auteur. Le catalogue vérifiera Minecraft, le chargeur et les dépendances de la version choisie ; un nom identique ne suffit pas à confirmer la compatibilité.",
        "Confira a versão exata da dependência e o requisito do autor. O catálogo verificará Minecraft, carregador e dependências da versão escolhida; só o nome igual não confirma compatibilidade.",
        "Sprawdź dokładną wersję pliku zależności i wymaganie autora. Katalog sprawdzi wersję Minecraft, loader i zależności wybranego wydania; sama zgodność nazwy nie potwierdza kompatybilności.",
        "请核对依赖文件的确切版本及作者要求。目录会检查所选版本的 Minecraft 版本、加载器和依赖项；仅名称相同并不能确认兼容性。",
        "依存ファイルの正確なバージョンと作者が指定した要件を確認してください。カタログは選択したリリースの Minecraft バージョン、ローダー、依存関係を確認します。名前が一致するだけでは互換性を確認できません。",
        "تحقّق من الإصدار الدقيق لملف التبعية ومتطلبات المؤلف. سيفحص الكتالوج إصدار Minecraft والمحمّل وتبعيات الإصدار المحدد؛ فتطابق الاسم وحده لا يؤكّد التوافق."),
    "Найди эту зависимость в каталоге и выбери выпуск, который подходит версии Minecraft, загрузчику и указанному диапазону. Перед установкой каталог проверит файл и его обязательные зависимости. Затем повтори проверку конфликтов.": _translations(
        "Find this dependency in the catalog and choose a release matching the Minecraft version, loader and specified range. The catalog checks the file and its required dependencies before installation. Then run the conflict check again.",
        "Suche diese Abhängigkeit im Katalog und wähle eine Version passend zu Minecraft, Loader und angegebenem Bereich. Der Katalog prüft die Datei und ihre Pflichtabhängigkeiten vor der Installation. Wiederhole danach die Konfliktprüfung.",
        "Busca esta dependencia en el catálogo y elige una versión compatible con Minecraft, el cargador y el rango indicado. El catálogo comprobará el archivo y sus dependencias obligatorias antes de instalar. Después repite la comprobación de conflictos.",
        "Cherche cette dépendance dans le catalogue et choisis une version adaptée à Minecraft, au chargeur et à la plage indiquée. Le catalogue vérifiera le fichier et ses dépendances obligatoires avant l’installation. Relance ensuite la vérification des conflits.",
        "Busque esta dependência no catálogo e escolha uma versão compatível com Minecraft, carregador e intervalo indicado. O catálogo verificará o arquivo e suas dependências obrigatórias antes de instalar. Depois repita a verificação de conflitos.",
        "Znajdź tę zależność w katalogu i wybierz wydanie pasujące do wersji Minecraft, loadera i wskazanego zakresu. Katalog sprawdzi plik i jego wymagane zależności przed instalacją. Następnie powtórz sprawdzenie konfliktów.",
        "请在目录中查找此依赖项，并选择与 Minecraft 版本、加载器和指定范围匹配的版本。安装前，目录会检查文件及其必需依赖项。然后重新检查冲突。",
        "この依存 Mod をカタログで探し、Minecraft バージョン、ローダー、指定された範囲に合うリリースを選択してください。インストール前に、カタログがファイルと必須の依存関係を確認します。その後、もう一度競合をチェックしてください。",
        "ابحث عن هذه التبعية في الكتالوج واختر إصدارًا يناسب إصدار Minecraft والمحمّل والنطاق المحدد. سيفحص الكتالوج الملف وتبعياته المطلوبة قبل التثبيت. ثم أعد فحص التعارضات."),
    "Найди выпуск этого мода для версии Minecraft выбранной сборки. Для другой версии игры создай отдельную сборку, сохранив текущие миры.": _translations(
        "Find a release of this mod for the selected instance's Minecraft version. For another game version, create a separate instance and keep your current worlds.",
        "Suche eine Version dieses Mods für die Minecraft-Version der gewählten Instanz. Erstelle für eine andere Spielversion eine eigene Instanz und behalte deine aktuellen Welten.",
        "Busca una versión del mod para el Minecraft de la instancia seleccionada. Para otra versión del juego, crea una instancia separada y conserva tus mundos actuales.",
        "Cherche une version du mod adaptée à la version de Minecraft de l’instance choisie. Pour une autre version du jeu, crée une instance séparée en conservant tes mondes actuels.",
        "Busque uma versão do mod para o Minecraft da instância selecionada. Para outra versão do jogo, crie uma instância separada e preserve seus mundos atuais.",
        "Znajdź wydanie moda dla wersji Minecraft wybranej instancji. Dla innej wersji gry utwórz osobną instancję, zachowując obecne światy.",
        "请查找适用于所选实例 Minecraft 版本的模组版本。如果需要其他游戏版本，请创建独立实例并保留当前世界。",
        "選択したインスタンスの Minecraft バージョンに対応する、この Mod のリリースを探してください。別のゲームバージョンを使う場合は、現在のワールドを保持したまま別のインスタンスを作成してください。",
        "ابحث عن إصدار من هذا المود يناسب إصدار Minecraft في النسخة المحددة. لاستخدام إصدار آخر من اللعبة، أنشئ نسخة منفصلة مع الاحتفاظ بعوالمك الحالية."),
    "Выбери выпуск зависимости в указанном диапазоне, совместимый с Minecraft и загрузчиком. Проверь требования остальных модов к этой же зависимости перед заменой.": _translations(
        "Choose a dependency release within the specified range that supports Minecraft and the loader. Before replacing it, check the other mods' requirements for the same dependency.",
        "Wähle eine Version der Abhängigkeit im angegebenen Bereich, passend zu Minecraft und Loader. Prüfe vor dem Ersetzen die Anforderungen anderer Mods an dieselbe Abhängigkeit.",
        "Elige una versión de la dependencia dentro del rango indicado y compatible con Minecraft y el cargador. Antes de reemplazarla, comprueba los requisitos de los demás mods para esa dependencia.",
        "Choisis une version de la dépendance dans la plage indiquée, compatible avec Minecraft et le chargeur. Avant de la remplacer, vérifie les exigences des autres mods pour cette même dépendance.",
        "Escolha uma versão da dependência no intervalo indicado, compatível com Minecraft e carregador. Antes de substituí-la, confira os requisitos dos outros mods para essa mesma dependência.",
        "Wybierz wydanie zależności we wskazanym zakresie, zgodne z Minecraft i loaderem. Przed zastąpieniem sprawdź wymagania pozostałych modów wobec tej samej zależności.",
        "请选择指定范围内且与 Minecraft 和加载器兼容的依赖版本。替换之前，请核对其他模组对此依赖的要求。",
        "指定された範囲内で、Minecraft とローダーに対応する依存 Mod のリリースを選択してください。置き換える前に、他の Mod が同じ依存 Mod に求める要件も確認してください。",
        "اختر إصدارًا من التبعية ضمن النطاق المحدد ومتوافقًا مع Minecraft والمحمّل. قبل الاستبدال، راجع متطلبات المودات الأخرى لهذه التبعية نفسها."),
    "Проверь карточки непрочитанных модов и повтори проверку после исправления файлов. Пока результат неполный, отсутствие других конфликтов не подтверждено.": _translations(
        "Check the entries for unreadable mods and run the check again after fixing the files. While the result is incomplete, the absence of other conflicts is not confirmed.",
        "Prüfe die Einträge der nicht lesbaren Mods und wiederhole die Prüfung nach der Dateikorrektur. Solange das Ergebnis unvollständig ist, ist das Fehlen weiterer Konflikte nicht bestätigt.",
        "Revisa las fichas de los mods que no se pudieron leer y repite la comprobación tras corregir los archivos. Mientras el resultado sea incompleto, no se confirma la ausencia de otros conflictos.",
        "Vérifie les fiches des mods illisibles et relance la vérification après avoir corrigé les fichiers. Tant que le résultat est incomplet, l’absence d’autres conflits n’est pas confirmée.",
        "Confira as informações dos mods não lidos e repita a verificação após corrigir os arquivos. Enquanto o resultado estiver incompleto, a ausência de outros conflitos não está confirmada.",
        "Sprawdź informacje o nieodczytanych modach i powtórz sprawdzenie po poprawieniu plików. Dopóki wynik jest niepełny, brak innych konfliktów nie jest potwierdzony.",
        "请检查无法读取的模组信息，修复文件后重新检查。结果不完整时，无法确认不存在其他冲突。",
        "読み取れなかった Mod の詳細を確認し、ファイルを修正してからもう一度チェックしてください。結果が不完全な間は、他の競合がないとは確認できません。",
        "راجع بطاقات المودات التي تعذّرت قراءتها، وأعد الفحص بعد إصلاح الملفات. ما دامت النتائج غير مكتملة، فلا يمكن تأكيد عدم وجود تعارضات أخرى."),
}


REASONS = {
    "server-only": _translations(
        "{file} is only for a dedicated server and cannot be loaded by the Minecraft client.",
        "{file} ist nur für einen dedizierten Server und wird nicht vom Minecraft-Client geladen.",
        "{file} es solo para un servidor dedicado y no se carga en el cliente de Minecraft.",
        "{file} est réservé à un serveur dédié et n’est pas chargé par le client Minecraft.",
        "{file} é apenas para servidor dedicado e não é carregado pelo cliente do Minecraft.",
        "{file} jest przeznaczony wyłącznie dla serwera dedykowanego i nie jest ładowany przez klienta Minecraft.",
        "{file} 仅适用于专用服务器，无法由 Minecraft 客户端加载。",
        "{file} は専用サーバー向けのため、Minecraft クライアントでは読み込めません。",
        "{file} مخصص للخادم المستقل فقط، ولا يمكن تحميله في عميل Minecraft."),
    "wrong-loader": _translations(
        "{file}: metadata was found for {alternatives}, but no readable metadata for {loader}.",
        "{file}: Metadaten für {alternatives} gefunden, aber keine lesbaren Metadaten für {loader}.",
        "{file}: se encontraron metadatos para {alternatives}, pero no metadatos legibles para {loader}.",
        "{file} : métadonnées trouvées pour {alternatives}, mais aucune métadonnée lisible pour {loader}.",
        "{file}: foram encontrados metadados para {alternatives}, mas não metadados legíveis para {loader}.",
        "{file}: znaleziono metadane dla {alternatives}, ale brak czytelnych metadanych dla {loader}.",
        "{file}：找到了适用于 {alternatives} 的元数据，但没有适用于 {loader} 的可读元数据。",
        "{file}: {alternatives} 用のメタデータは見つかりましたが、{loader} 用の読み取れるメタデータはありません。",
        "{file}: عُثر على بيانات وصفية لـ {alternatives}، لكن لم يُعثر على بيانات وصفية قابلة للقراءة لـ {loader}."),
    "metadata-unreadable": _translations(
        "{file}: the archive has no readable dependency metadata for this loader.",
        "{file}: Das Archiv enthält keine lesbaren Abhängigkeitsmetadaten für diesen Loader.",
        "{file}: el archivo no contiene metadatos de dependencias legibles para este cargador.",
        "{file} : l’archive ne contient pas de métadonnées de dépendances lisibles pour ce chargeur.",
        "{file}: o arquivo não contém metadados de dependências legíveis para este carregador.",
        "{file}: archiwum nie zawiera czytelnych metadanych zależności dla tego loadera.",
        "{file}：归档中没有适用于此加载器的可读依赖元数据。",
        "{file}: アーカイブに、このローダー用の読み取れる依存関係のメタデータがありません。",
        "{file}: لا يحتوي الأرشيف على بيانات وصفية قابلة للقراءة عن التبعيات الخاصة بهذا المحمّل."),
    "duplicate-id": _translations(
        "{files} declare the same mod ({id}). Keep one of the files.",
        "{files} deklarieren denselben Mod ({id}). Behalte eine der Dateien.",
        "{files} declaran el mismo mod ({id}). Conserva uno de los archivos.",
        "{files} déclarent le même mod ({id}). Garde un seul fichier.",
        "{files} declaram o mesmo mod ({id}). Mantenha apenas um dos arquivos.",
        "{files} deklarują ten sam mod ({id}). Zachowaj jeden z plików.",
        "{files} 声明了同一模组（{id}）。请仅保留其中一个文件。",
        "{files} は同じ Mod ({id}) を定義しています。ファイルを 1 つだけ残してください。",
        "تعرّف الملفات {files} المود نفسه ({id}). احتفظ بملف واحد منها."),
    "duplicate-many": _translations(
        "{files} and {count} more files declare the same mod ({id}). Keep one of the files.",
        "{files} und {count} weitere Dateien deklarieren denselben Mod ({id}). Behalte eine der Dateien.",
        "{files} y {count} archivos más declaran el mismo mod ({id}). Conserva uno de los archivos.",
        "{files} et {count} autres fichiers déclarent le même mod ({id}). Garde un seul fichier.",
        "{files} e mais {count} arquivos declaram o mesmo mod ({id}). Mantenha apenas um dos arquivos.",
        "{files} oraz {count} kolejnych plików deklarują ten sam mod ({id}). Zachowaj jeden z plików.",
        "{files} 及另外 {count} 个文件声明了同一模组（{id}）。请仅保留其中一个文件。",
        "{files} と他 {count} 個のファイルは同じ Mod ({id}) を定義しています。ファイルを 1 つだけ残してください。",
        "تعرّف الملفات {files} وملفات أخرى عددها {count} المود نفسه ({id}). احتفظ بملف واحد منها."),
    "platform-version": _translations(
        "{file} requires {id} {range}. The instance uses {version}.",
        "{file} benötigt {id} {range}. Die Instanz verwendet {version}.",
        "{file} requiere {id} {range}. La instancia utiliza {version}.",
        "{file} nécessite {id} {range}. L’instance utilise {version}.",
        "{file} requer {id} {range}. A instância usa {version}.",
        "{file} wymaga {id} {range}. Instancja używa {version}.",
        "{file} 需要 {id} {range}。此实例使用 {version}。",
        "{file} には {id} {range} が必要です。このインスタンスは {version} を使用しています。",
        "يتطلب {file} المكوّن {id} {range}. تستخدم النسخة الإصدار {version}."),
    "platform-unverified": _translations(
        "{file} requires {id} {range}. This component's version is not yet verified. Prepare the game and run the check again.",
        "{file} benötigt {id} {range}. Die Version dieser Komponente ist noch nicht bestätigt. Bereite das Spiel vor und wiederhole die Prüfung.",
        "{file} requiere {id} {range}. La versión de este componente aún no está verificada. Prepara el juego y repite la comprobación.",
        "{file} nécessite {id} {range}. La version de ce composant n’est pas encore confirmée. Prépare le jeu et relance la vérification.",
        "{file} requer {id} {range}. A versão deste componente ainda não foi confirmada. Prepare o jogo e repita a verificação.",
        "{file} wymaga {id} {range}. Wersja tego składnika nie jest jeszcze potwierdzona. Przygotuj grę i powtórz sprawdzenie.",
        "{file} 需要 {id} {range}。此组件的版本尚未验证。请准备游戏并重新检查。",
        "{file} には {id} {range} が必要です。このコンポーネントのバージョンは未確認です。ゲームを準備して、もう一度チェックしてください。",
        "يتطلب {file} المكوّن {id} {range}. لم يُتحقق من إصدار هذا المكوّن بعد. جهّز اللعبة وأعد الفحص."),
    "platform-conflict": _translations(
        "{file}: incompatible with {id} {range}.", "{file}: inkompatibel mit {id} {range}.",
        "{file}: incompatible con {id} {range}.", "{file} : incompatible avec {id} {range}.",
        "{file}: incompatível com {id} {range}.", "{file}: niezgodność z {id} {range}.",
        "{file}：与 {id} {range} 不兼容。",
        "{file}: {id} {range} と互換性がありません。",
        "{file}: غير متوافق مع {id} {range}."),
    "platform-possible-conflict": _translations(
        "{file}: may be incompatible with {id} {range}.", "{file}: möglicherweise inkompatibel mit {id} {range}.",
        "{file}: puede ser incompatible con {id} {range}.", "{file} : incompatibilité possible avec {id} {range}.",
        "{file}: pode ser incompatível com {id} {range}.", "{file}: możliwa niezgodność z {id} {range}.",
        "{file}：可能与 {id} {range} 不兼容。",
        "{file}: {id} {range} と互換性がない可能性があります。",
        "{file}: قد يكون غير متوافق مع {id} {range}."),
    "declared-conflict": _translations(
        "{file} is incompatible with {other} ({id} {range}). Choose another version or remove the conflicting mod.",
        "{file} ist inkompatibel mit {other} ({id} {range}). Wähle eine andere Version oder entferne den konfliktverursachenden Mod.",
        "{file} es incompatible con {other} ({id} {range}). Elige otra versión o retira el mod en conflicto.",
        "{file} est incompatible avec {other} ({id} {range}). Choisis une autre version ou retire le mod en conflit.",
        "{file} é incompatível com {other} ({id} {range}). Escolha outra versão ou remova o mod em conflito.",
        "{file} jest niezgodny z {other} ({id} {range}). Wybierz inną wersję lub usuń konfliktujący mod.",
        "{file} 与 {other}（{id} {range}）不兼容。请选择其他版本或移除冲突模组。",
        "{file} は {other} ({id} {range}) と互換性がありません。別のバージョンを選択するか、競合する Mod を削除してください。",
        "{file} غير متوافق مع {other} ({id} {range}). اختر إصدارًا آخر أو أزل المود المتعارض."),
    "declared-possible-conflict": _translations(
        "{file}: may be incompatible with {other} ({id} {range}).", "{file}: möglicherweise inkompatibel mit {other} ({id} {range}).",
        "{file}: puede ser incompatible con {other} ({id} {range}).", "{file} : incompatibilité possible avec {other} ({id} {range}).",
        "{file}: pode ser incompatível com {other} ({id} {range}).", "{file}: możliwa niezgodność z {other} ({id} {range}).",
        "{file}：可能与 {other}（{id} {range}）不兼容。",
        "{file}: {other} ({id} {range}) と互換性がない可能性があります。",
        "{file}: قد يكون غير متوافق مع {other} ({id} {range})."),
    "dependency-unverified": _translations(
        "{file} requires {id} {range}. The file metadata does not confirm that its version meets this requirement.",
        "{file} benötigt {id} {range}. Die Dateimetadaten bestätigen nicht, dass ihre Version diese Anforderung erfüllt.",
        "{file} requiere {id} {range}. Los metadatos del archivo no confirman que su versión cumpla este requisito.",
        "{file} nécessite {id} {range}. Les métadonnées du fichier ne confirment pas que sa version satisfait cette exigence.",
        "{file} requer {id} {range}. Os metadados do arquivo não confirmam que sua versão atende a esse requisito.",
        "{file} wymaga {id} {range}. Metadane pliku nie potwierdzają, że jego wersja spełnia to wymaganie.",
        "{file} 需要 {id} {range}。文件元数据无法确认其版本满足此要求。",
        "{file} には {id} {range} が必要です。ファイルのメタデータでは、そのバージョンがこの要件を満たすか確認できません。",
        "يتطلب {file} التبعية {id} {range}. لا تؤكّد البيانات الوصفية للملف أن إصدارها يستوفي هذا المتطلب."),
    "missing-dependency": _translations(
        "{file} requires {id} {range}; no enabled mod with this ID was found.",
        "{file} benötigt {id} {range}; kein aktivierter Mod mit dieser ID wurde gefunden.",
        "{file} requiere {id} {range}; no se encontró ningún mod activado con este ID.",
        "{file} nécessite {id} {range} ; aucun mod activé avec cet ID n’a été trouvé.",
        "{file} requer {id} {range}; nenhum mod ativado com esse ID foi encontrado.",
        "{file} wymaga {id} {range}; nie znaleziono włączonego moda o tym ID.",
        "{file} 需要 {id} {range}；未找到具有此 ID 的已启用模组。",
        "{file} には {id} {range} が必要ですが、この ID の有効な Mod が見つかりません。",
        "يتطلب {file} التبعية {id} {range}؛ ولم يُعثر على مود مفعّل بهذا المعرّف."),
    "game-version": _translations(
        "{file} requires {id} {range}. Version {version} is selected.", "{file} benötigt {id} {range}. Version {version} ist ausgewählt.",
        "{file} requiere {id} {range}. Está seleccionada la versión {version}.", "{file} nécessite {id} {range}. La version {version} est sélectionnée.",
        "{file} requer {id} {range}. A versão {version} está selecionada.", "{file} wymaga {id} {range}. Wybrano wersję {version}.",
        "{file} 需要 {id} {range}。当前选择的版本为 {version}。",
        "{file} には {id} {range} が必要です。現在選択されているバージョンは {version} です。",
        "يتطلب {file} استخدام {id} {range}. الإصدار المحدد هو {version}."),
    "dependency-version": _translations(
        "{file} requires {id} {range}. {other} has a different version.", "{file} benötigt {id} {range}. {other} hat eine andere Version.",
        "{file} requiere {id} {range}. {other} tiene una versión diferente.", "{file} nécessite {id} {range}. {other} a une autre version.",
        "{file} requer {id} {range}. {other} tem uma versão diferente.", "{file} wymaga {id} {range}. {other} ma inną wersję.",
        "{file} 需要 {id} {range}。{other} 的版本不符。",
        "{file} には {id} {range} が必要です。{other} のバージョンは一致しません。",
        "يتطلب {file} التبعية {id} {range}. يحتوي {other} على إصدار مختلف."),
}


# Parse only bundled templates. Accepted fields are simple names, never Python
# attributes/index lookups, conversions or user-selected format specifications.
PARAMETERS = {}
for _key, _languages in REASONS.items():
    _expected = None
    for _template in _languages.values():
        _fields = set()
        for _, _field, _format, _conversion in Formatter().parse(_template):
            if _field is None:
                continue
            if not _field.isidentifier() or _format or _conversion:
                raise ValueError("Unsafe bundled reason template")
            _fields.add(_field)
        if _expected is not None and _fields != _expected:
            raise ValueError("Reason translation parameters differ")
        _expected = _fields
    PARAMETERS[_key] = frozenset(_expected)


def reason_text(descriptor, locale):
    """Render an allowlisted reason, returning None for unknown/invalid data."""
    if not isinstance(descriptor, dict) or not isinstance(locale, str) or locale not in LANGUAGES:
        return None
    key, params = descriptor.get("key"), descriptor.get("params")
    if not isinstance(key, str) or key not in REASONS or not isinstance(params, dict):
        return None
    if set(params) != PARAMETERS[key] or any(type(value) is not str or len(value) > 4096 for value in params.values()):
        return None
    return REASONS[key][locale].format_map(params)
