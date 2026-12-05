"""System text is localized at presentation boundaries, never in user data."""

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import e4steam, localization, system_messages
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
                    self.assertNotIn("<", text)
                    self.assertNotIn(">", text)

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
            for locale, expected in (("en", "Preparing…"), ("de", "Vorbereitung…"), ("ru", source)):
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
        self.assertEqual(state["steam"]["reason"], "Steam support requires a mod loader.")
        self.assertEqual(state["steam"]["message"], system_messages.translate(
            e4steam.compatibility("1.21.1", "vanilla")["message"], "en"))
        self.assertFalse(state["steam"]["supported"])
        self.assertEqual(self.app.store.profile(pid)["name"], source)

    def test_steam_compatibility_localizes_message_but_preserves_protocol_fields(self):
        self.start_server()
        self.app.store.set("language", "fr")
        original = e4steam.compatibility("1.21.1", "vanilla")
        status, result = self.request("/api/steam/compatibility?version=1.21.1&loader=vanilla")
        self.assertEqual(status, 200)
        expected = {**original, "message": system_messages.translate(original["message"], "fr")}
        self.assertEqual(result, expected)
        self.assertEqual(result["reason"], "vanilla")
        self.assertTrue(result["canContinue"])
        self.assertEqual(e4steam.compatibility("1.21.1", "vanilla"), original)


if __name__ == "__main__":
    unittest.main()
