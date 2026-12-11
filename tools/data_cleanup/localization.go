package main

import "strings"

// The language flag changes presentation only. It never selects a data path,
// skips a guard, or changes the meaning of a cleanup result. Low-level Windows
// and filesystem diagnostic details retain their original text for support.
type cleanupCopy struct {
	title, invalid, notStarted, partial, guidance, details string
}

var cleanupTranslations = map[string]cleanupCopy{
	"ru": {
		"Удаление BlockHarbor",
		"Компонент удаления запускается только из деинсталлятора BlockHarbor.",
		"Удаление данных не начато.",
		"Удалены не все данные BlockHarbor. Часть данных уже могла быть удалена, оставшиеся сохранены.",
		"Ярлыки и регистрация приложения сохранены. Закрой окна лаунчера и Minecraft и проверь доступ к папке, затем повтори удаление.",
		"Технические подробности:",
	},
	"en": {
		"Uninstall BlockHarbor",
		"This component must be started by the BlockHarbor uninstaller.",
		"Data removal has not started.",
		"Not all BlockHarbor data was removed. Some data may already have been deleted; the remaining data is kept.",
		"Shortcuts and app registration are kept. Close the launcher and Minecraft, check folder access, then try uninstalling again.",
		"Diagnostic details (original text):",
	},
	"de": {
		"BlockHarbor deinstallieren",
		"Diese Komponente muss vom BlockHarbor-Deinstallationsprogramm gestartet werden.",
		"Die Datenlöschung wurde nicht gestartet.",
		"Nicht alle BlockHarbor-Daten wurden entfernt. Einige Daten können bereits gelöscht sein; die übrigen bleiben erhalten.",
		"Verknüpfungen und App-Registrierung bleiben erhalten. Schließe Launcher und Minecraft, prüfe den Ordnerzugriff und wiederhole die Deinstallation.",
		"Technische Details (Originaltext):",
	},
	"es": {
		"Desinstalar BlockHarbor",
		"Este componente debe iniciarse desde el desinstalador de BlockHarbor.",
		"La eliminación de datos no ha comenzado.",
		"No se eliminaron todos los datos de BlockHarbor. Es posible que algunos ya se hayan borrado; los restantes se conservan.",
		"Los accesos directos y el registro de la aplicación se conservan. Cierra el lanzador y Minecraft, comprueba el acceso a la carpeta y repite la desinstalación.",
		"Detalles técnicos (texto original):",
	},
	"fr": {
		"Désinstaller BlockHarbor",
		"Ce composant doit être lancé par le programme de désinstallation de BlockHarbor.",
		"La suppression des données n’a pas commencé.",
		"Toutes les données BlockHarbor n’ont pas été supprimées. Certaines peuvent déjà être supprimées ; les autres sont conservées.",
		"Les raccourcis et l’enregistrement de l’application sont conservés. Ferme le lanceur et Minecraft, vérifie l’accès au dossier, puis relance la désinstallation.",
		"Détails techniques (texte original) :",
	},
	"pt-BR": {
		"Desinstalar BlockHarbor",
		"Este componente deve ser iniciado pelo desinstalador do BlockHarbor.",
		"A remoção dos dados não começou.",
		"Nem todos os dados do BlockHarbor foram removidos. Alguns já podem ter sido excluídos; os demais foram preservados.",
		"Os atalhos e o registro do aplicativo foram preservados. Feche o inicializador e o Minecraft, verifique o acesso à pasta e tente desinstalar novamente.",
		"Detalhes técnicos (texto original):",
	},
	"pl": {
		"Odinstaluj BlockHarbor",
		"Ten składnik musi zostać uruchomiony przez deinstalator BlockHarbor.",
		"Usuwanie danych nie zostało rozpoczęte.",
		"Nie usunięto wszystkich danych BlockHarbor. Część mogła już zostać usunięta; pozostałe zostały zachowane.",
		"Skróty i rejestracja aplikacji zostały zachowane. Zamknij launcher i Minecraft, sprawdź dostęp do folderu i ponów odinstalowanie.",
		"Szczegóły techniczne (tekst oryginalny):",
	},
	"zh-CN": {
		"卸载 BlockHarbor",
		"此组件必须由 BlockHarbor 卸载程序启动。",
		"数据删除尚未开始。",
		"未能删除所有 BlockHarbor 数据。部分数据可能已被删除，其余数据已保留。",
		"快捷方式和应用注册信息已保留。请关闭启动器和 Minecraft，检查目录权限后重新卸载。",
		"技术详情（原始文本）：",
	},
	"ja": {
		"BlockHarbor をアンインストール",
		"このコンポーネントは BlockHarbor のアンインストーラーから起動してください。",
		"データの削除は始まっていません。",
		"BlockHarbor の全データを削除できませんでした。一部はすでに削除された可能性がありますが、残りは保持されています。",
		"ショートカットとアプリの登録は保持されています。ランチャーと Minecraft を終了し、フォルダーへのアクセス権を確認してから、再度アンインストールしてください。",
		"技術情報（原文）：",
	},
	"ar": {
		"إزالة BlockHarbor",
		"يجب تشغيل هذا المكوّن من برنامج إزالة BlockHarbor.",
		"لم تبدأ إزالة البيانات.",
		"لم تُحذف جميع بيانات BlockHarbor. ربما حُذف بعضها بالفعل؛ البيانات المتبقية محفوظة.",
		"الاختصارات وتسجيل التطبيق محفوظان. أغلق المشغّل وMinecraft، وتحقق من صلاحية الوصول إلى المجلد، ثم أعد محاولة الإزالة.",
		"التفاصيل التقنية (النص الأصلي):",
	},
}

func cleanupLanguage(language string) cleanupCopy {
	messages, ok := cleanupTranslations[language]
	if !ok {
		messages = cleanupTranslations["en"]
	}
	for _, value := range []*string{&messages.title, &messages.invalid, &messages.notStarted, &messages.partial, &messages.guidance, &messages.details} {
		*value = strings.ReplaceAll(*value, "BlockHarbor", productDisplayName)
	}
	return messages
}

func cleanupMessageFlags(errorMessage bool, language string) uintptr {
	flags := uintptr(0x40) // MB_ICONINFORMATION
	if errorMessage {
		flags = 0x10 // MB_ICONERROR
	}
	if language == "ar" {
		flags |= 0x00080000 | 0x00100000 // MB_RIGHT | MB_RTLREADING
	}
	return flags
}
