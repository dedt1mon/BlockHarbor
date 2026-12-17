"""The export reads just the selected build's visible error history."""
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import build_errors, error_report, file_exports
from launcher.store import Store
from launcher.experience import Experience


class Export(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.downloads = root / "Загрузки"
        self.downloads.mkdir()
        self.enterContext(patch.object(file_exports, "downloads_directory", return_value=self.downloads))
        self.store = Store(root / "данные")
        self.service = Experience(self.store)
        self.pid = self.store.create("На острове", "1.12", "forge")
        self.other = self.store.create("Другая", "1.16.5", "vanilla")

    def save(self):
        response = self.service.handle("exportBuildErrors", {"id": self.pid, "text": "untrusted", "path": "../test"})
        target = self.downloads / response["name"]
        self.assertEqual(target.suffix, ".json")
        raw = target.read_text("utf-8")
        self.assertIn('  "errors": [', raw)
        self.assertIn("На острове", raw)
        value = json.loads(raw)
        self.assertEqual(value["count"], response["count"])
        self.assertNotIn("untrusted", raw)
        return value, raw

    def test_export_current_snapshot_does_not_alter_history_or_merge_repeated_errors(self):
        self.assertIn("exportBuildErrors", self.service.ACTIONS)
        self.assertNotIn("exportBuildErrors", self.service.READ_ACTIONS)
        build_errors.record_operation(self.store, self.other, "Other", "other build")
        self.store.set("nickname", "SensitiveNick")
        bad = "forge-1.12-14.21.1.2387.jar"
        for stage in ("Скачиваем trove4j-3.0.3.jar", "Проверяем scala-xml_2.11-1.0.2.jar"):
            build_errors.record_operation(self.store, self.pid, stage,
                                          f"Не удалось проверить {bad}: нет контрольной суммы.")
        before = build_errors.history(self.store, self.pid)
        data, raw = self.save()
        self.assertEqual(data["build"], {"name":"На острове", "minecraft":"1.12", "loader":"forge"})
        self.assertEqual(data["count"], 2)
        for event in data["errors"]:
            self.assertEqual(event["stage"], "Проверка файла " + bad)
            self.assertIsNotNone(datetime.fromisoformat(event["time"]).utcoffset())
        self.assertNotIn("SensitiveNick", raw)
        self.assertNotIn("other build", raw)
        self.save()
        self.assertEqual(len(list(self.downloads.iterdir())), 2)
        self.assertEqual(before, build_errors.history(self.store, self.pid))

    def test_native_steam_diagnostic_is_bounded_and_does_not_export_raw_logs(self):
        probe = "phase=before-ready event=read-eof exit=0xC0000005"
        for detail in (probe, probe + " SECRET", "C:/Users/SecretUser", "steam:76561198000000001", ""):
            build_errors.record_steam(self.store, self.pid, "disconnected", "Обрыв связи", 5, True, detail)
        data, text = self.save()
        self.assertEqual(data["count"], 5)
        self.assertEqual(text.count(probe), 1)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("SecretUser", text)
        self.assertNotIn("76561198000000001", text)

    def test_old_entries_redacted_again_and_hidden_advice_skipped(self):
        with self.store.connection() as db:
            for n, category in enumerate(("crash","catalog-advice"), 1):
                db.execute("INSERT INTO build_errors VALUES(?,?,?,?,?,?,?,?)",
                           (n,self.pid,100,category,"old", "a@invalid.test",r"C:\Users\Test Name\AppData\x",
                            "token=rawsecret\nCookie: name=abc12345\n192.0.2.42\n76561198000000001\n"
                            "https://example.net/private_link?q=abc\njava.lang.SomeError: foo.jar"))
        report, raw = self.save()
        self.assertEqual(len(report["errors"]), 1)
        for private in ("catalog-advice", "Test Name", "abc12345", "rawsecret", "192.0.2.42",
                        "76561198000000001", "private_link", "invalid.test"):
            self.assertNotIn(private, raw)
        self.assertIn("java.lang.SomeError: foo.jar", report["errors"][0]["details"])

    def test_missing_empty_unwritable_and_clear(self):
        for pid in (None, "", 7, "removed", self.pid):
            with self.assertRaises(ValueError):
                error_report.save(self.store, pid)
        build_errors.record_steam(self.store, self.pid, "login-required", "Вход в сеть", 5, True)
        with patch.object(file_exports, "save_to_downloads", side_effect=OSError("private path")):
            with self.assertRaisesRegex(ValueError, "Загрузки"):
                self.save()
        self.assertEqual(list(self.downloads.iterdir()), [])
        data, raw = self.save()
        self.assertIn("login-required", raw)
        self.assertEqual(data["errors"][0]["category"], "steam-lan")
        last = build_errors.history(self.store,self.pid)["lastId"]
        build_errors.clear(self.store,self.pid,last)
        with self.assertRaisesRegex(ValueError,"нет сохранённых"):
            self.save()
        self.assertEqual(len(list(self.downloads.iterdir())),1)

    def test_fifty_entries_in_reverse_order_across_categories(self):
        for index in range(52):
            msg = "HTTP 503" if index%2 else "checksum"
            build_errors.record_operation(self.store, self.pid, f"Этап {index}", msg)
        data, _ = self.save()
        self.assertEqual(data["count"], data["historyLimit"])
        self.assertEqual([row["stage"] for row in data["errors"]], [f"Этап {i}" for i in range(51,1,-1)])

    def test_truncated_temporary_file_never_published_and_retry_preserves_history(self):
        build_errors.record_operation(self.store, self.pid, "Запуск", "Сетевая ошибка")
        before = build_errors.history(self.store, self.pid)
        original = self.downloads / "previous.json"
        original.write_bytes(b"original")

        def interrupt(fd):
            self.assertEqual(list(self.downloads.glob("*.json")), [original])
            os.ftruncate(fd, 115)

        with patch.object(file_exports.os, "fsync", side_effect=interrupt), self.assertRaisesRegex(ValueError, "Загрузки"):
            self.save()
        self.assertEqual(list(self.downloads.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"original")
        self.assertEqual(build_errors.history(self.store, self.pid), before)
        report, _ = self.save()
        self.assertEqual(len(report["errors"]), 1)

    def test_truncation_after_publication_does_not_report_success(self):
        build_errors.record_operation(self.store, self.pid, "Запуск", "Сетевая ошибка")
        before = build_errors.history(self.store, self.pid)
        publish = file_exports.save_to_downloads

        def truncate(name, payload, **options):
            path = publish(name, payload, **options)
            path.write_bytes(payload.split(b'"revision"')[0])
            return path

        with patch.object(file_exports, "save_to_downloads", side_effect=truncate), \
                self.assertRaisesRegex(ValueError, "проверить сохранённый отчёт"):
            self.save()
        self.assertEqual(build_errors.history(self.store, self.pid), before)
        self.save()

    def test_parallel_verified_saves_keep_original_and_each_complete_report(self):
        original = self.downloads / "Сборка.json"
        original.write_bytes(b"original")
        payloads = [json.dumps({"errors": [n]}).encode() for n in range(8)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(lambda data: file_exports.save_to_downloads(original.name, data, atomic=True), payloads))
        self.assertEqual([path.read_bytes() for path in paths], payloads)
        self.assertEqual(original.read_bytes(), b"original")
        self.assertEqual(set(self.downloads.iterdir()), {original, *paths})

    @unittest.skipIf(os.name == "nt", "Flatpak is Linux only")
    def test_portal_report_reads_only_the_granted_file(self):
        from launcher import portals
        build_errors.record_operation(self.store, self.pid, "Запуск", "Сетевая ошибка")
        destination = self.downloads / "Выбранное имя.json"
        with patch.object(file_exports.platforms, "flatpak", return_value=True), \
                patch.object(portals, "save_file", return_value=destination), \
                patch.object(file_exports, "downloads_directory", side_effect=AssertionError("unexpected Downloads access")):
            report, _ = self.save()
        self.assertEqual(report["count"], 1)
        self.assertEqual(list(self.downloads.iterdir()), [destination])
