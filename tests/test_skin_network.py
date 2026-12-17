import hashlib
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import patch

from PIL import Image

from launcher import product, skin_identity, skin_network, skin_sync, skins
from launcher.store import Store


class SkinNetworkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.instance = self.root / "game"
        self.instance.mkdir()
        image = io.BytesIO()
        Image.new("RGBA", (64, 64), (32, 48, 64, 255)).save(image, format="PNG")
        self.png = image.getvalue()

    def test_observer_without_png_gets_receiver_and_preserves_official_sources(self):
        with patch.object(skin_network.aliases, "ensure_skin_support") as install:
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1",
                                                 "neoforge", "Friend")
        install.assert_called_once_with(self.instance, "1.21.1", "neoforge")
        self.assertTrue(result["supported"])
        data = json.loads((self.instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertEqual(data["loadlist"][0]["type"], "CustomSkinAPI")
        self.assertEqual(data["loadlist"][0]["root"], skin_network.ROOT)
        self.assertEqual(data["loadlist"][1]["type"], "MojangAPI")
        skin_network.configure_receiver(self.instance, "Friend", local_profile=False)
        data = json.loads((self.instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertEqual(data["loadlist"][0]["type"], "MojangAPI")

    def test_changed_name_does_not_leave_old_local_texture_over_friend(self):
        skins.install_local_skin(self.png, self.instance, "OldPlayer", "classic")
        skins.install_local_skin(self.png, self.instance, "NewPlayer", "slim")
        config = skin_network.configure_receiver(self.instance, "NewPlayer", has_skin=True)
        data = json.loads(config.read_text())
        self.assertEqual(data["loadlist"][0]["name"], "BlockHarbor newplayer")
        self.assertEqual(data["loadlist"][0]["model"], "slim")
        self.assertFalse(any(site["name"] == "BlockHarbor oldplayer" for site in data["loadlist"]))
        before = config.stat().st_mtime_ns
        skin_network.configure_receiver(self.instance, "NewPlayer", has_skin=True)
        self.assertEqual(before, config.stat().st_mtime_ns)

    def test_publication_refresh_change_parallel_names_and_remove_keep_owner_private(self):
        class API:
            origin = "https://skin-test.invalid"
            calls = []

            def request(self, method, name, token, pixels=None, model="classic"):
                self.calls.append((method, name, token, pixels, model))
                return ({"removed": True} if method == "DELETE" else
                        {"username": name, "sha256": hashlib.sha256(pixels).hexdigest(), "model": model})

        api = API()
        first = skin_network.synchronize(self.store, "Player", self.png, "slim", api=api, now=1000)
        self.assertTrue(first["shared"])
        cached = skin_network.synchronize(self.store, "Player", self.png, "slim", api=api, now=1001)
        self.assertTrue(cached["cached"])
        skin_network.synchronize(self.store, "Player", self.png, "classic", api=api, now=1002)
        skin_network.synchronize(self.store, "Renamed", self.png, "classic", api=api, now=1003)
        still_playing = skin_network.synchronize(self.store, "Player", self.png, "classic", api=api, now=1003)
        self.assertTrue(still_playing["shared"] and still_playing["cached"])
        skin_network.synchronize(self.store, "Renamed", api=api, now=1004)
        self.assertEqual([call[:2] for call in api.calls],
                         [("PUT", "Player"), ("PUT", "Player"), ("PUT", "Renamed"), ("DELETE", "Renamed")])
        self.assertEqual(api.calls[0][2], api.calls[1][2])
        self.assertEqual(api.calls[2][2], api.calls[3][2])
        self.assertNotEqual(api.calls[0][2], api.calls[2][2])
        self.assertRegex(api.calls[0][2], r"^[a-f0-9]{64}$")
        self.assertNotIn(api.calls[0][2], json.dumps(first))

    def test_failed_publication_does_not_claim_success_or_prevent_launch(self):
        notices = []
        with (patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network.SkinAPI, "request", side_effect=skin_network.SkinNetworkError("Сервис недоступен")) as request):
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge",
                                                 "Player", self.png, notify=lambda *a, **k: notices.append((a, k)))
            self.assertFalse(result["shared"])
            self.assertEqual(result["warning"], "Сервис недоступен")
            retry = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player", self.png)
            self.assertTrue(retry["deferred"])
            request.assert_called_once()
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][0], ("Сервис недоступен", "error"))
        self.assertTrue(notices[0][1]["event_key"].startswith("skin-network:"))
        state = skin_network.sharing_status(self.store, "Player")
        self.assertEqual(state["state"], "unavailable")
        self.assertEqual(state["message"], "Сервис недоступен")
        self.assertTrue(state["canPlay"])
        config = json.loads((self.instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertEqual(config["loadlist"][0]["name"], "BlockHarbor player")
        self.assertEqual(config["loadlist"][1]["type"], "CustomSkinAPI")

    def test_vanilla_and_authenticated_names_are_not_published_as_offline_claims(self):
        # A packaged stable 3.0.1 on Windows x64 can pin a Vanilla texture
        # locally. A source tree and an unsupported host still cannot.
        revision = "1" * 40
        with (patch.object(skin_network.aliases, "ensure_skin_support") as install,
              patch.object(skin_network, "synchronize") as publish,
              patch.object(product.platform, "machine", return_value="AMD64")):
            for channel, build_id, host, supported in (
                ("stable", "", "win32", False),
                ("stable", revision, "linux", False),
                ("stable", revision, "win32", True),
                ("development", revision, "win32", True),
            ):
                with (self.subTest(channel=channel, packaged=bool(build_id), host=host),
                      patch.object(product, "_identity", product.make_identity(channel, build_id)),
                      patch.object(product, "sys", SimpleNamespace(platform=host, maxsize=2**63 - 1))):
                    result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "vanilla", "Player", self.png)
                    self.assertEqual(result["supported"], supported)
                    self.assertEqual("vanilla" in result, supported)
                    self.assertFalse(result.get("shared", False))
            install.assert_not_called()
            publish.assert_not_called()

    def test_authenticated_profiles_never_claim_offline_names_or_offer_a_lan_skin(self):
        with (patch.object(product, "sys", SimpleNamespace(platform="win32", maxsize=2**63 - 1)),
              patch.object(product.platform, "machine", return_value="AMD64"),
              patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network, "synchronize") as publish,
              patch.object(skin_network.SkinAPI, "request") as request):
            cases = itertools.product(("stable", "development"), ("direct", "prism"),
                                      ("vanilla", "neoforge"), (self.png, None))
            for channel, mode, loader, image in cases:
                with (self.subTest(channel=channel, mode=mode, loader=loader, has_skin=image is not None),
                      patch.object(product, "_identity", product.make_identity(channel, "1" * 40))):
                    self.assertTrue(skin_network.privacy.skin_sharing_enabled(self.store))
                    result = skin_network.prepare_player(
                        self.store, self.instance, "1.21.1", loader, "OnlinePlayer", image, mode=mode)
                    self.assertNotIn("warning", result)
                    if loader == "neoforge":
                        self.assertTrue(result["supported"])
                    self.assertFalse(result.get("shared", False))
                    self.assertNotIn("vanilla", result)
                    self.assertNotIn("lan_skin", result)
                    publish.assert_not_called()
                    request.assert_not_called()

    def test_http_conflict_is_about_shared_skin_ownership_not_a_forbidden_local_nickname(self):
        error = HTTPError(skin_network.ORIGIN, 409, "Conflict", {}, io.BytesIO(b"{}"))
        with patch.object(skin_network, "build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(skin_network.SkinNetworkError) as caught:
                skin_network.SkinAPI().request("PUT", "Player", "a" * 64, self.png)
        self.assertEqual(caught.exception.code, "conflict")
        self.assertIn("Ник и локальный скин доступны для игры", str(caught.exception))
        self.assertNotIn("выбери другой ник", str(caught.exception).lower())

    @staticmethod
    def denial(status, body, kind="application/json; charset=utf-8"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return HTTPError(skin_network.ORIGIN, status, "Denied", {"Content-Type": kind}, io.BytesIO(raw))

    def test_generic_denials_are_not_an_owner_conflict_and_do_not_send_recovery_keys(self):
        for i, (code, body, kind) in enumerate((
            (401, b"<html>sign in</html>", "text/html"),
            (403, {"error": "Нет ключа владельца скина."}, "application/json"),
            (403, {"error": "Этот скин принадлежит другому профилю.",
                   "code": "skin_owner_key_missing"}, "application/json"),
            (403, {"error": "Не удалось подтвердить сетевой адрес для публикации."}, "application/json"),
            (403, b"[" * 4096, "application/json"),
            (403, b"x" * 4097, "application/json"),
            (403, {"error": "Этот скин принадлежит другому профилю."}, "text/plain"),
        )):
            name = "Player" + str(i)
            with (self.subTest(case=i), patch.object(skin_network, "build_opener") as opener):
                error = self.denial(code, body, kind)
                opener.return_value.open.side_effect = error
                skin_network._identity(self.store, skin_network.ORIGIN, name)
                with patch.object(skin_identity, "recovery_keys", side_effect=AssertionError("not an owner conflict")):
                    with self.assertRaises(skin_network.SkinNetworkError) as caught:
                        skin_network.synchronize(self.store, name, self.png, now=1000)
                self.assertEqual(caught.exception.code, "unavailable")
                self.assertEqual(str(caught.exception), skin_network._UNAVAILABLE)
                self.assertTrue(error.closed)
                opener.return_value.open.assert_called_once()
                status = skin_network.sharing_status(self.store, name)
                self.assertTrue(status["canPlay"])
                self.assertEqual(status["state"], "unavailable")
                self.assertEqual(status["message"], skin_network._UNAVAILABLE)

    def test_explicit_owner_denial_recovers_a_saved_key_and_validates_the_upload_receipt(self):
        first = skin_network._identity(self.store, skin_network.ORIGIN, "Player")["token"]
        saved = "a" * 64
        digest = hashlib.sha256(skin_sync._texture(self.png, "slim")).hexdigest()
        receipt = io.BytesIO(json.dumps({"username": "Player", "sha256": digest, "model": "slim"}).encode())
        with (patch.object(skin_network, "build_opener") as opener,
              patch.object(skin_identity, "recovery_keys", return_value=[first, saved]) as recovery):
            opener.return_value.open.side_effect = [
                self.denial(403, {"code": "skin_owner_mismatch"}), receipt]
            result = skin_network.synchronize(self.store, "Player", self.png, "slim", now=1000)
        recovery.assert_called_once_with(self.store, skin_network.ORIGIN, "player")
        requests = [call.args[0] for call in opener.return_value.open.call_args_list]
        self.assertEqual([request.get_header("Authorization") for request in requests],
                         ["Bearer " + first, "Bearer " + saved])
        self.assertTrue(all(req.full_url == skin_network.ROOT + "profile/Player" for req in requests))
        self.assertTrue(result["shared"])
        self.assertEqual(skin_network._identity(self.store, skin_network.ORIGIN, "Player")["token"], saved)

    def test_forbidden_delete_only_marks_explicitly_foreign_profiles_as_claimed(self):
        for message, expected in (
            ("Этот скин принадлежит другому профилю.", "conflict"),
            ("Нет ключа владельца скина.", "unavailable"),
        ):
            with (self.subTest(message=message), patch.object(skin_network, "build_opener") as opener):
                opener.return_value.open.side_effect = self.denial(403, {"error": message})
                with self.assertRaises(skin_network.SkinNetworkError) as caught:
                    skin_network.SkinAPI().request("DELETE", "Player", "a" * 64)
                self.assertEqual(caught.exception.code, expected)

    def test_denied_registry_preserves_local_file_and_peer_snapshot_on_all_four_loaders(self):
        with (patch.object(product, "_identity", product.make_identity("development", "1" * 40)),
              patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network, "build_opener") as opener):
            for i, (version, loader) in enumerate((("1.14", "fabric"), ("1.17", "quilt"),
                                                   ("1.20.1", "forge"), ("26.1", "neoforge"))):
                with self.subTest(loader=loader):
                    opener.return_value.open.side_effect = self.denial(403, b"<html>denied</html>", "text/html")
                    instance, name = self.instance / loader, "Player" + str(i)
                    result = skin_network.prepare_player(self.store, instance, version, loader, name, self.png, "slim")
                    self.assertTrue(result["supported"])
                    self.assertFalse(result["shared"])
                    self.assertEqual(result["warning"], skin_network._UNAVAILABLE)
                    self.assertEqual(result["lan_skin"], skin_network.vanilla_skin.capture(self.png, "slim"))
                    local = instance / "CustomSkinLoader/LauncherSkins" / name.lower() / ("skin-" + name + ".png")
                    self.assertTrue(local.is_file())
                    self.assertEqual(skins._load_skin(local).size, (64, 64))
        self.assertEqual(opener.return_value.open.call_count, 4)


if __name__ == "__main__":
    unittest.main()
