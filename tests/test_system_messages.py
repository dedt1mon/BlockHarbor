"""System text is localized at presentation boundaries, never in user data."""

import ast
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import compatibility, e4steam, localization, presentation_messages, steam_network, system_messages
from main import App, Handler, Server


class FixedMessageTests(unittest.TestCase):
    def test_request_error_is_available_in_every_supported_language(self):
        source = "Некорректный запрос."
        expected = {
            "ru": source,
            "en": "Invalid request.",
            "de": "Ungültige Anfrage.",
            "es": "Solicitud no válida.",
            "fr": "Requête invalide.",
            "pt-BR": "Solicitação inválida.",
            "pl": "Nieprawidłowe żądanie.",
            "zh-CN": "请求无效。",
            "ja": "無効なリクエストです。",
            "ar": "الطلب غير صالح.",
        }
        self.assertEqual(set(expected), set(localization.LANGUAGES))
        for locale, message in expected.items():
            with self.subTest(locale=locale):
                self.assertEqual(system_messages.translate(source, locale), message)

    def test_catalog_has_all_target_languages_and_plain_nonempty_text(self):
        targets = set(localization.LANGUAGES) - {"ru"}
        for source, translations in system_messages._CATALOG.items():
            with self.subTest(source=source):
                self.assertEqual(set(translations), targets)
                for text in translations.values():
                    self.assertTrue(isinstance(text, str) and text.strip())
                    # This command example is literal text in the wardrobe's
                    # textContent; no other message may introduce markup.
                    plain = text.replace("<file.png>", "") if source == (
                        "У этой версии Skinss+ нет меню. В игре используй /skinss skin classic <файл.png> или /skinss skin slim <файл.png>."
                    ) else text
                    self.assertNotIn("<", plain)
                    self.assertNotIn(">", plain)

    def test_steam_pair_messages_and_bounded_log_summaries_have_all_translations(self):
        messages = list(steam_network._LOG_TEXT.values()) + [
            e4steam.compatibility(version, loader)["message"]
            for version, loader in (("1.21.1", "fabric"), ("1.12.2", "forge"),
                                    ("1.21.1", "vanilla"), ("1.6.4", "fabric"))
        ]
        for source in messages:
            for locale in localization.LANGUAGES[1:]:
                with self.subTest(source=source, locale=locale):
                    self.assertNotEqual(system_messages.translate(source, locale), source)

    def test_builtin_preparation_and_profile_autosave_messages_have_all_translations(self):
        root = Path(__file__).resolve().parents[1]
        sources = {
            "Встроенные компоненты сборки готовы.",
            "Встроенные компоненты начальной сборки готовы.",
            "Сборка создана. Встроенные компоненты готовы.",
            "Этот файл входит во встроенные компоненты выбранной сборки.",
        }
        for name in ("builtin_mods.py", "profile_autosave.py"):
            tree = ast.parse((root / "launcher" / name).read_text("utf-8"))
            sources.update(node.value for node in ast.walk(tree)
                           if isinstance(node, ast.Constant) and isinstance(node.value, str)
                           and any("А" <= char <= "я" or char in "Ёё" for char in node.value))
        self.assertGreaterEqual(len(sources), 23)
        for source in sources:
            self.assertEqual(system_messages.translate(source, "ru"), source)
            for locale in localization.LANGUAGES[1:]:
                with self.subTest(source=source, locale=locale):
                    translated = system_messages.translate(source, locale)
                    self.assertNotEqual(translated, source)
                    if "CustomSkinLoader" in source:
                        self.assertIn("CustomSkinLoader", translated)

    def test_unknown_diagnostics_and_non_strings_are_returned_verbatim(self):
        values = [
            "Unknown mod: Подготовка… / user/file.jar",
            " Подготовка…", "Готово.\n", "Готово..jar",
            "<script>Готово.</script>", "Error {user}: %s",
            None, 123, {"message": "Готово."}, ["Готово."],
        ]
        for value in values:
            for locale in localization.LANGUAGES:
                with self.subTest(value=value, locale=locale):
                    self.assertIs(system_messages.translate(value, locale), value)
        source = "Подготовка…"
        for locale in (None, {}, [], "../en", "en-US", "RU"):
            self.assertIs(system_messages.translate(source, locale), source)
        self.assertEqual(system_messages.translate("Операция не удалась.", "en"), "Operation failed.")

    def test_local_snapshot_copy_status_and_results_have_all_translations(self):
        messages = (
            "Создаём отдельную сборку из сохранённых файлов…",
            "Проверяем файлы новой сборки…",
            "Отдельная сборка создана из сохранённых файлов.",
            "Создание отдельной сборки отменено.",
            "Найдено незавершённое создание сборки. Доступные действия — в разделе «Друзья».",
            "Выбери актуальную незавершённую копию сборки.",
            "Сборка уже создана. Её файлы сохранены.",
            "Создание сборки отменено. Неполные данные сохранены; исходная сборка не изменена.",
            "Незавершённая копия недоступна. Обнови список.",
            "Файлы незавершённой копии изменились или недоступны. Они сохранены.",
            "В другом окне BlockHarbor выполняется работа с копией сборки.",
            "Создание сборки прервалось. Можно продолжить из сохранённых файлов.",
            "Создание отменено. Осталось завершить уборку незавершённой копии.",
            "Слишком много незавершённых копий. Сначала заверши или отмени предыдущие.",
            "Продолжаем создание сборки из сохранённых файлов…",
            "Убираем незавершённую копию сборки…",
        )
        for source in messages:
            for locale in localization.LANGUAGES:
                with self.subTest(source=source, locale=locale):
                    text = system_messages.translate(source, locale)
                    if locale == "ru":
                        self.assertEqual(text, source)
                    else:
                        self.assertNotEqual(text, source)
                        self.assertTrue(text.strip())

    def test_snapshot_preparation_status_and_results_have_all_translations(self):
        messages = (
            "Закреплённая версия поддерживается только для Fabric, Quilt, Forge и NeoForge.",
            "Для подготовки нужна отдельная сборка с сохранённым составом запуска.",
            "Сведения о копии изменились. Обнови список сборок и повтори подготовку.",
            "Выбранные файлы копии отличаются от сохранённого состава. Подготовка остановлена; файлы сохранены.",
            "Сохранённый состав или файлы копии недоступны для проверки.",
            "Подготовка копии пока поддерживает Minecraft 1.21.1 и NeoForge 21.1.267.",
            "Подготовка копии пока доступна на Windows x64.",
            "Эта подготовка предназначена для встроенного запуска. Выбери локальный или прямой режим.",
            "Сборка занята игрой или другой операцией. Дождись её завершения.",
            "Можно подготовить Minecraft и точную версию загрузчика без запуска игры.",
            "Установщик не подтвердил требуемую версию Minecraft и загрузчика. Копия сохранена.",
            "Во время сохранения изменились сведения о сборке. Обе версии сохранены; подготовка не подтверждена.",
            "Объём проверки копии превышает лимит. Подготовка не завершена.",
            "Проверяем выбранные файлы копии…",
            "Подготавливаем Minecraft без запуска игры…",
            "Повторно проверяем выбранные файлы копии…",
            "Подготовка Minecraft для копии доступна в development-сборке.",
            "Для подготовки выбери актуальную копию сборки из снимка.",
            "Minecraft подготовлен. Сборку можно запустить кнопкой «Играть».",
            "Подготовка Minecraft отменена. Сборка и проверенный кэш сохранены.",
            "Укажи точную операцию подготовки Minecraft.",
            "Эта подготовка уже завершена или заменена новой операцией.",
        )
        for source in messages:
            for locale in localization.LANGUAGES:
                with self.subTest(source=source, locale=locale):
                    text = system_messages.translate(source, locale)
                    self.assertLessEqual(len(text), 300)
                    if locale == "ru":
                        self.assertEqual(text, source)
                    else:
                        self.assertNotEqual(text, source)
                        self.assertTrue(text.strip())


    def test_candidate_recheck_statuses_and_errors_have_all_translations(self):
        messages = (
            "Выбери сборку из актуального результата поиска.",
            "Проверяем выбранную местную сборку…",
            "Файлы выбранной сборки изменились во время проверки. Повтори поиск.",
            "Не удалось повторно проверить выбранную сборку. Повтори поиск.",
            "Состав выбранной сборки изменился или отличается. Повтори поиск.",
            "Совпадение выбранной сборки не подтверждено. Повтори поиск.",
            "Выбор по результату поиска доступен в development-сборке.",
            "Повторная проверка выбранной сборки завершена.",
            "Проверка выбранной сборки отменена. Текущий выбор сохранён.",
            "Укажи точную операцию проверки выбранной сборки.",
            "Эта проверка уже завершена или заменена новой операцией.",
            "Результат поиска устарел. Повтори поиск.",
            "Сборка занята игрой или подготовкой. Повтори поиск после их завершения.",
        )
        for source in messages:
            for locale in localization.LANGUAGES:
                with self.subTest(source=source, locale=locale):
                    translated = system_messages.translate(source, locale)
                    self.assertLessEqual(len(translated), 300)
                    if locale == "ru":
                        self.assertEqual(translated, source)
                    else:
                        self.assertNotEqual(translated, source)
                        self.assertTrue(translated.strip())

    def test_local_candidate_search_statuses_and_errors_have_all_translations(self):
        messages = (
            "Поиск по снимку доступен в development-сборке.",
            "Для поиска выбери актуальный снимок игрового запуска.",
            "Проверяем файлы местных сборок…",
            "Проверка местных сборок завершена.",
            "Поиск местных сборок отменён.",
            "Некорректный запрос отмены поиска.",
            "Этот поиск уже завершён или заменён новой операцией.",
            "Объём проверки местных сборок превышает лимит. Поиск не завершён.",
            "Слишком много местных сборок для одной проверки. Поиск не завершён.",
            "Политика этого снимка пока не поддерживает поиск местных сборок.",
            "Не удалось прочитать список местных сборок.",
            "Не удалось подтвердить папку местных сборок.",
            "Список сборок изменился во время проверки. Повтори поиск.",
        )
        for source in messages:
            for locale in localization.LANGUAGES:
                with self.subTest(source=source, locale=locale):
                    translated = system_messages.translate(source, locale)
                    if locale == "ru":
                        self.assertEqual(translated, source)
                    else:
                        self.assertNotEqual(translated, source)
                        self.assertTrue(translated)

    def test_execution_library_statuses_have_all_translations(self):
        messages = ("Подготавливаются отдельные библиотеки запуска…",
                    "Этот способ запуска использует обычные библиотеки.",
                    "Не удалось подтвердить наблюдатель мира этого запуска.",
                    "Некорректный выбор наблюдения локального мира.",
                    "Ревизия библиотек запуска: наблюдатель мира превышает лимит ревизии.",
                    "Ревизия библиотек запуска: недостаточно места для наблюдателя мира.")
        for source in messages:
            for locale in localization.LANGUAGES:
                with self.subTest(source=source, locale=locale):
                    text = system_messages.translate(source, locale)
                    if locale == "ru":
                        self.assertEqual(text, source)
                    else:
                        self.assertNotEqual(text, source)
                        self.assertTrue(text.strip())

    def test_reason_templates_are_complete_and_interpolation_never_interprets_parameters(self):
        opaque = 'Готово. {version} "<&>" [file.__class__] %s.jar'
        descriptor = {"key": "metadata-unreadable", "params": {"file": opaque}}
        before = json.loads(json.dumps(descriptor))
        for locale in localization.LANGUAGES[1:]:
            text = presentation_messages.reason_text(descriptor, locale)
            self.assertEqual(text.count(opaque), 1)
            self.assertNotEqual(text, opaque)
        self.assertEqual(descriptor, before)
        for key, translations in presentation_messages.REASONS.items():
            self.assertEqual(set(translations), set(localization.LANGUAGES) - {"ru"}, key)
            params = {name: "opaque-" + name for name in presentation_messages.PARAMETERS[key]}
            for locale in translations:
                text = presentation_messages.reason_text({"key": key, "params": params}, locale)
                for value in params.values():
                    self.assertIn(value, text)

    def test_invalid_reason_descriptors_keep_the_original_diagnostic(self):
        descriptor = {"key": "metadata-unreadable", "params": {"file": "exact.jar"}}
        invalid = [None, [], "metadata-unreadable", {"key": []},
                   {"key": "../../outside", "params": {"file": "exact.jar"}},
                   {**descriptor, "params": {}},
                   {**descriptor, "params": {"file": 3}},
                   {**descriptor, "params": {"file": "x" * 4097}},
                   {**descriptor, "params": {"file": "exact.jar", "other": "unexpected"}}]
        diagnostic = "Third-party log: Подготовка… in user/file.jar"
        for value in invalid:
            self.assertIsNone(presentation_messages.reason_text(value, "en"))
            report = {"findings": [{"reason": diagnostic, "recommendation": diagnostic,
                                    "reasonMessage": value, "source": {"name": "Готово."}}]}
            self.assertEqual(system_messages.mod_conflicts(report, "en"), {
                "findings": [{"reason": diagnostic, "recommendation": diagnostic, "source": {"name": "Готово."}}]})
        for locale in (None, {}, [], "ru", "en-US", "../../en"):
            self.assertIsNone(presentation_messages.reason_text(descriptor, locale))

    def test_all_conflict_reason_variants_preserve_engine_metadata_and_have_translations(self):
        profile = {"version": "1.20.1", "loader": "fabric", "java_major": 17, "loader_version": "0.16.0"}
        meta = compatibility.Metadata
        mods = {
            "server.jar": meta(server_only=True),
            "quilt.jar": meta(other_loaders={"quilt"}),
            "unknown.jar": meta(),
            "owner.jar": meta(provided={"owner": ("User title", "1")}, direct={"owner"}, rules=[
                ("required", "java", (">=21",)), ("required", "forge", (">=1",)),
                ("hard", "fabricloader", ("*",)), ("soft", "fabricloader", ("*",)),
                ("hard", "duplicate", ("*",)), ("soft", "duplicate", ("*",)),
                ("required", "opaque", (">=2",)), ("required", "missing", (">=2",)),
                ("required", "minecraft", ("1.21.1",)), ("required", "duplicate", (">=3",)),
            ]),
            "opaque.jar": meta(provided={"opaque": ("Opaque", "custom-release")}, direct={"opaque"}),
            **{f"duplicate-{index}.jar": meta(provided={"duplicate": ("Duplicate", "1")}, direct={"duplicate"})
               for index in range(4)},
            **{f"pair-{index}.jar": meta(provided={"pair": ("Pair", "1")}, direct={"pair"})
               for index in range(2)},
        }
        original = compatibility._evaluate_report(profile, {}, mods, mods, explain=True)
        before = json.loads(json.dumps(original))
        self.assertEqual({row["reasonMessage"]["key"] for row in original["findings"]},
                         set(presentation_messages.REASONS))
        for locale in localization.LANGUAGES:
            translated = system_messages.mod_conflicts(original, locale)
            self.assertEqual(translated["conflicts"], original["conflicts"])
            self.assertEqual(translated["warnings"], original["warnings"])
            self.assertEqual(translated["required"], original["required"])
            for source, shown in zip(original["findings"], translated["findings"]):
                self.assertNotIn("reasonMessage", shown)
                for field in ("source", "target", "related", "constraint", "confidence", "severity", "code"):
                    self.assertEqual(shown[field], source[field])
                if locale == "ru":
                    self.assertEqual(shown["reason"], source["reason"])
                    self.assertEqual(shown["recommendation"], source["recommendation"])
                else:
                    self.assertNotEqual(shown["reason"], source["reason"])
                    self.assertNotEqual(shown["recommendation"], source["recommendation"])
                    if source["search"]:
                        self.assertEqual(shown["search"]["query"], source["search"]["query"])
                        self.assertNotEqual(shown["search"]["label"], source["search"]["label"])
        self.assertEqual(original, before)


class SystemMessageBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict(os.environ, {"BLOCKHARBOR_BOOTSTRAP_PREPARED": "0"}):
            self.app = App(Path(temp.name) / "data")
        self.app.store.set("autoUpdate", "0")
        self.addCleanup(self.app.close)

    def start_server(self):
        server = Server(("127.0.0.1", 0), Handler)
        server.app = self.app
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def close():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.addCleanup(close)
        self.server = server
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path, *, body=None, authenticated=True):
        headers = {"Authorization": "Bearer " + self.app.token} if authenticated else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            f"http://127.0.0.1:{self.server.server_port}" + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
        )
        try:
            response = self.opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_only_failed_reply_error_field_changes_and_original_body_is_intact(self):
        self.app.store.set("language", "en")
        source = "Некорректный запрос."
        body = {"error": source, "name": source, "message": source,
                "metadata": {"error": source, "name": source}, "logs": [source]}
        original = json.loads(json.dumps(body))
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(app=self.app)
        handler.send_response = lambda *args: None
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        for code in (400, 200):
            with self.subTest(code=code):
                handler.wfile = io.BytesIO()
                handler.reply(code, body)
                result = json.loads(handler.wfile.getvalue())
                expected = {**original, "error": "Invalid request."} if code == 400 else original
                self.assertEqual(result, expected)
                self.assertEqual(body, original)

    def test_http_errors_use_current_language_and_keep_validation_and_auth(self):
        self.start_server()
        status, result = self.request("/api/action", body={"action": "settings", "language": "bad"})
        self.assertEqual((status, result["error"]), (400, "Выбери язык из списка."))
        self.app.store.set("language", "en")
        status, result = self.request("/api/action", body={"action": "settings", "language": "bad"})
        self.assertEqual((status, result["error"]), (400, "Choose a language from the list."))
        self.assertEqual(self.app.store.get("language"), "en")
        self.app.store.set("language", "de")
        status, result = self.request("/api/state", authenticated=False)
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "Öffne BlockHarbor.exe, um die Sitzung wiederherzustellen.")

    def test_profile_autosave_errors_follow_language_without_saving_invalid_requests(self):
        self.start_server()
        original = self.app.store.get("nickname")
        source = "Некорректный запрос автосохранения профиля."
        for locale in localization.LANGUAGES:
            self.app.store.set("language", locale)
            with self.subTest(locale=locale):
                status, result = self.request(
                    "/api/profile?skinDestination=profile&profileSession=invalid&profileRevision=1&nickname=Changed",
                    body={})
                self.assertEqual(status, 400)
                self.assertEqual(result["error"], system_messages.translate(source, locale))
                self.assertEqual(self.app.store.get("nickname"), original)

    def test_ui_job_follows_language_without_rewriting_internal_state_or_history(self):
        source = "Подготовка…"
        self.app.job.update({"message": source, "label": source, "nested": {"message": source}})
        updates = {
            "error": source, "startupResult": {"message": source},
            "transfers": {"tasks": [{"id": "x", "title": source, "message": source,
                                      "category": "content", "state": "downloading"}]},
        }
        notification = {"notificationUnread": 1, "notificationLatest": {"message": source}}
        with patch.object(self.app.updates, "state", return_value=updates), \
                patch.object(self.app.experience, "notification_state", return_value=notification):
            for locale, expected in (("en", "Preparing…"), ("de", "Vorbereitung…"),
                                     ("ja", "準備中…"), ("ar", "جارٍ التجهيز…"), ("ru", source)):
                self.app.store.set("language", locale)
                snapshot = self.app.ui_job_snapshot(include_activity=False)
                self.assertEqual(snapshot["message"], expected)
                self.assertEqual(self.app.job_snapshot()["message"], source)
                self.assertEqual(snapshot["label"], source)
                self.assertEqual(snapshot["nested"], {"message": source})
                self.assertEqual(snapshot["updater"]["error"], source)
                self.assertEqual(snapshot["updater"]["startupResult"], {"message": source})
                self.assertEqual(snapshot["contentTransfers"]["tasks"][0]["title"], source)
                self.assertEqual(snapshot["contentTransfers"]["tasks"][0]["message"], source)
                self.assertEqual(snapshot["notificationLatest"], {"message": source})
            diagnostic = "File user-mod.jar: Подготовка… failed at line 4"
            self.app.job["message"] = diagnostic
            self.app.store.set("language", "en")
            self.assertEqual(self.app.ui_job_snapshot(include_activity=False)["message"], diagnostic)
        self.assertEqual(updates["error"], source)
        self.assertEqual(notification["notificationLatest"]["message"], source)

    def test_state_translates_steam_but_keeps_user_names_and_content_metadata(self):
        self.app.store.set("language", "en")
        source = "Готово."
        pid = self.app.store.create(source, "1.21.1", "vanilla")
        self.app.account = {"name": source}
        content = {"mods": [], "resourcepacks": [{"name": source, "title": source}], "shaderpacks": []}
        with patch.object(self.app.store, "content", return_value=content):
            state = self.app.state()
        self.assertEqual(state["profiles"][0]["name"], source)
        self.assertEqual(state["active"], pid)
        self.assertEqual(state["account"], source)
        self.assertEqual(state["contents"], content)
        self.assertEqual(state["steam"]["reason"], system_messages.translate("Для Steam нужен загрузчик модов.", "en"))
        self.assertEqual(state["steam"]["message"], system_messages.translate(
            e4steam.compatibility("1.21.1", "vanilla")["message"], "en"))
        self.assertFalse(state["steam"]["supported"])
        self.assertEqual(state["steam"]["twoClientAcceptance"], "NOT_RUN")
        self.assertEqual(self.app.store.profile(pid)["name"], source)

    def test_state_localizes_uninstall_and_skin_status_without_rewriting_saved_or_unknown_text(self):
        self.app.store.set("nickname", "Player")
        uninstall = {"available": False,
                     "reason": "Для удаления через настройки открой установленный BlockHarbor через его ярлык."}
        skin = {"state": "unavailable", "message": "Сервис общих скинов временно недоступен. Локальный скин сохранён.",
                "canPlay": True, "recoverySaved": False}
        original = json.loads(json.dumps([uninstall, skin]))
        with patch("main.uninstall.availability", return_value=uninstall), \
                patch("main.skin_network.sharing_status", return_value=skin):
            for locale in localization.LANGUAGES:
                self.app.store.set("language", locale)
                state = self.app.state()
                self.assertEqual(state["uninstall"], {**uninstall, "reason": system_messages.translate(uninstall["reason"], locale)})
                self.assertEqual(state["skinSharing"], {**skin, "message": system_messages.translate(skin["message"], locale)})
                if locale != "ru":
                    self.assertNotEqual(state["uninstall"]["reason"], uninstall["reason"])
                    self.assertNotEqual(state["skinSharing"]["message"], skin["message"])
            self.assertEqual([uninstall, skin], original)
            self.app.store.set("language", "en")
            diagnostic = "Provider error for Настройки.jar: Готово."
            skin["message"] = diagnostic
            self.assertEqual(self.app.state()["skinSharing"]["message"], diagnostic)

    def test_mod_conflict_http_follows_live_language_and_preserves_raw_names_cache_and_protocol(self):
        self.start_server()
        pid = self.app.store.create("Готово.", "1.20.1", "fabric")
        folder = self.app.store.content_folder(pid, "mods")
        filename = "Настройки {id}.jar"
        with zipfile.ZipFile(folder / filename, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps({"id": "owner", "name": "Готово.", "version": "1",
                                                           "depends": {"missinglib": ">=3"}}))
        with zipfile.ZipFile(folder / "unknown.jar", "w") as archive:
            archive.writestr("readme.txt", "No loader metadata")
        original = compatibility.instance_report(self.app.store, pid, refresh=True)
        before = json.loads(json.dumps(original))
        for locale in localization.LANGUAGES:
            self.app.store.set("language", locale)
            status, result = self.request("/api/mod-conflicts?id=" + pid)
            self.assertEqual(status, 200)
            self.assertEqual(result["revision"], original["revision"])
            self.assertEqual(result["profile"]["name"], "Готово.")
            self.assertEqual(result["summary"], original["summary"])
            self.assertEqual(result["notice"], system_messages.translate(original["notice"], locale))
            missing = next(item for item in result["findings"] if item["code"] == "missing-dependency")
            partial = next(item for item in result["findings"] if item["code"] == "incomplete-analysis")
            self.assertEqual(missing["source"]["file"], filename)
            self.assertEqual(missing["source"]["name"], "Готово.")
            self.assertIn(filename, missing["reason"])
            self.assertEqual(missing["constraint"], ">=3")
            self.assertEqual(missing["search"]["query"], "missinglib")
            self.assertNotIn("reasonMessage", missing)
            if locale != "ru":
                self.assertNotEqual(partial["reason"], "Часть файлов или условий совместимости не удалось проверить полностью.")
                self.assertNotEqual(missing["search"]["label"], "Найти зависимость")
        self.assertEqual(original, before)
        self.assertEqual(compatibility.instance_report(self.app.store, pid)["findings"], original["findings"])

    def test_steam_compatibility_localizes_message_but_preserves_protocol_fields(self):
        self.start_server()
        self.app.store.set("language", "fr")
        for version, loader, reason in (("1.21.1", "vanilla", "vanilla"), ("1.21.1", "fabric", "supported"),
                                        ("1.12.2", "forge", "supported"), ("1.6.4", "fabric", "unsupported")):
            with self.subTest(version=version, loader=loader):
                original = e4steam.compatibility(version, loader)
                status, result = self.request(f"/api/steam/compatibility?version={version}&loader={loader}")
                self.assertEqual(status, 200)
                expected = {**original, "message": system_messages.translate(original["message"], "fr")}
                self.assertEqual(result, expected)
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["twoClientAcceptance"], "NOT_RUN")
                self.assertTrue(result["canContinue"])
                self.assertEqual(e4steam.compatibility(version, loader), original)

    def test_steam_check_translates_only_known_summary_fields_without_rewriting_identifiers(self):
        self.start_server()
        original = {"profile": "Готово. {id}.jar", "version": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.0",
                    "supported": True, "ready": True, "coreVersion": "0.3.8", "addonVersion": "0.1.0",
                    "runtimeAppId": 480, "twoClientAcceptance": "NOT_RUN", "logHistorical": True,
                    "state": "host", "issues": ["host"], "modCode": "FACE-BEEF-1234-5678", "modCount": 4,
                    "log": steam_network._LOG_TEXT["host"], "logTime": 1770000000,
                    "configNote": "Настройки Steam недоступны для чтения.",
                    "modNote": "Код сравнения недоступен. Проверь, что все JAR в папке mods доступны."}
        before = json.loads(json.dumps(original))
        with patch("main.steam_network.check", return_value=original):
            for locale in localization.LANGUAGES:
                self.app.store.set("language", locale)
                status, result = self.request("/api/steam/check?id=fixture")
                self.assertEqual(status, 200)
                expected = {**original, **{field: system_messages.translate(original[field], locale)
                                          for field in ("log", "configNote", "modNote")}}
                self.assertEqual(result, expected)
            self.assertEqual(original, before)
            original["log"] = "Provider error for Настройки.jar: Готово."
            self.app.store.set("language", "en")
            status, result = self.request("/api/steam/check?id=fixture")
            self.assertEqual(status, 200)
            self.assertEqual(result["log"], original["log"])


if __name__ == "__main__":
    unittest.main()
