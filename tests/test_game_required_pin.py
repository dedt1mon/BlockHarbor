"""An explicit preparation recipe cannot be replaced by an instance or catalogue pin."""

from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import minecraft_launcher_lib as mc

from launcher import game, lifecycle, preparation


class RequiredLoaderPinTests(unittest.TestCase):
    version = "1.21.1"
    pin = "21.1.267"
    installed = "neoforge-21.1.267"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "game-cache"
        self.instance = self.root / "staging"
        self.java = self.cache / "runtime" / "fixture-runtime" / "bin" / "java"
        self.provider = mc.mod_loader.get_mod_loader("neoforge")
        self.provider_lookup = self.enterContext(patch.object(mc.mod_loader, "get_mod_loader", return_value=self.provider))
        self.enterContext(patch.object(mc.runtime, "get_executable_path", return_value=str(self.java)))
        self.enterContext(patch.object(preparation, "runtime_problem", side_effect=self._runtime_problem))
        self.prepare = self.enterContext(patch.object(game, "_prepare_files", side_effect=self._prepare))
        self.vendor = self.enterContext(patch.object(self.provider._base, "install", side_effect=self._install_loader))
        self.planned = self.enterContext(patch.object(game.builtin_mods, "planned_pin",
                                                     side_effect=AssertionError("unexpected planned pin")))
        self.latest = self.enterContext(patch.object(game.loader_catalog, "latest_neoforge",
                                                    side_effect=AssertionError("unexpected latest pin")))
        self.enterContext(patch.object(game.loader_catalog, "require_supported"))
        self.enterContext(patch("launcher.asset_overlap.defer_for_installer", side_effect=lambda *args: nullcontext()))
        for target in ("launcher.preparation.urlopen", "launcher.game._get_json", "launcher.loader_catalog._fetch_provider"):
            self.enterContext(patch(target, side_effect=AssertionError("unexpected network")))

    def _runtime_problem(self, _cache, _component, _executable):
        return None if self.java.is_file() and self.java.read_bytes() == b"managed Java" else "Java fixture"

    def _prepare(self, version, _cache, _callbacks, _status):
        self.assertIn(version, (self.version, self.installed))
        game._atomic_json(game._manifest_path(self.cache, self.version), {
            "id": self.version, "type": "release", "mainClass": "fixture.Main",
            "javaVersion": {"component": "fixture-runtime", "majorVersion": 21},
            "libraries": [],
            "downloads": {"client": {"size": 4, "sha1": hashlib.sha1(b"game").hexdigest(),
                                      "url": "https://piston-data.mojang.com/client.jar"}},
            "arguments": {"game": [], "jvm": ["-cp", "${classpath}"]},
        })
        game._manifest_path(self.cache, self.version).with_suffix(".jar").write_bytes(b"game")
        self.java.parent.mkdir(parents=True, exist_ok=True)
        self.java.write_bytes(b"managed Java")

    def _install_loader(self, _version, _cache, **kwargs):
        self.assertEqual(kwargs["loader_version"], self.pin)
        game._atomic_json(game._manifest_path(self.cache, self.installed), {
            "id": self.installed, "inheritsFrom": self.version, "jar": self.version,
            "mainClass": "fixture.Loader", "libraries": [],
        })

    def _install(self, **kwargs):
        return game.install(self.version, "neoforge", self.cache, self.instance,
                            required_loader_version=self.pin, **kwargs)

    def _assert_selected(self):
        record = game._record(self.instance)
        self.assertEqual(record["loader_version"], self.pin)
        self.assertEqual(record["id"], self.installed)
        self.assertEqual(record["cache"], str(self.cache))
        self.assertIsNone(game._missing_install_file(self.cache, self.version, self.installed))
        self.planned.assert_not_called()
        self.latest.assert_not_called()

    def test_missing_stamp_uses_required_pin_and_real_final_file_verification(self):
        self.assertFalse((self.instance / game.STAMP).exists())
        self.assertEqual(self._install(), self.installed)
        self.vendor.assert_called_once()
        self._assert_selected()

    def test_wrong_or_unrelated_stamp_never_selects_its_pin(self):
        cases = [
            {"version": self.version, "loader": "neoforge", "loader_version": "21.1.268"},
            {"version": self.version, "loader": "neoforge", "loader_version": "../../outside"},
            {"version": "1.20.1", "loader": "fabric", "loader_version": "0.16.14"},
        ]
        for index, record in enumerate(cases):
            with self.subTest(record=record):
                self.instance = self.root / str(index)
                game._atomic_json(self.instance / game.STAMP, record)
                self.assertEqual(self._install(), self.installed)
                self._assert_selected()

    def test_stamp_changed_during_preparation_cannot_switch_the_recipe(self):
        def write_other_stamp(*args, **kwargs):
            game._atomic_json(self.instance / game.STAMP, {
                "version": self.version, "loader": "neoforge", "loader_version": "21.1.268",
            })
            self._install_loader(*args, **kwargs)

        self.vendor.side_effect = write_other_stamp
        self.assertEqual(self._install(), self.installed)
        self._assert_selected()

    def test_corrupt_stamp_fails_without_fallback_or_publishing_a_replacement(self):
        self.instance.mkdir()
        stamp = self.instance / game.STAMP
        stamp.write_bytes(b"{invalid")
        with self.assertRaises(ValueError):
            self._install()
        self.assertEqual(stamp.read_bytes(), b"{invalid")
        self.prepare.assert_not_called()
        self.vendor.assert_not_called()
        self.planned.assert_not_called()
        self.latest.assert_not_called()

    def test_invalid_explicit_pins_fail_before_cache_or_installation_work(self):
        for pin in ("", "../other", "21.1.267/next", "CON", "21.1.267\n", 21, False, [], {}):
            with self.subTest(pin=pin):
                with self.assertRaises(ValueError):
                    game.install(self.version, "neoforge", self.cache, self.instance, required_loader_version=pin)
        self.assertFalse(self.cache.exists())
        self.provider_lookup.assert_not_called()
        self.prepare.assert_not_called()
        self.planned.assert_not_called()

    def test_explicit_pin_rejects_vanilla_and_special_recipes_before_dispatch(self):
        for version, loader in ((self.version, "vanilla"), ("b1.7.3", "bta"), ("1.12.2", "cleanroom")):
            with self.subTest(loader=loader):
                with self.assertRaisesRegex(ValueError, "Закреплённая версия"):
                    game.install(version, loader, self.cache, self.instance, required_loader_version=self.pin)
        self.assertFalse(self.cache.exists())
        self.provider_lookup.assert_not_called()

    def test_direct_install_validates_required_pin_before_cleanup(self):
        with patch.object(preparation, "cleanup_interrupted_downloads") as cleanup:
            for loader, pin in (("neoforge", "../bad"), ("vanilla", self.pin)):
                with self.subTest(loader=loader, pin=pin), self.assertRaises(ValueError):
                    game._install(self.version, loader, self.cache, self.instance, game._quiet,
                                  official=False, required_loader_version=pin)
            cleanup.assert_not_called()

    def test_meta_resolver_cannot_replace_pin_or_installed_id(self):
        requested = "0.16.14"
        expected = f"fabric-loader-{requested}-{self.version}"
        for resolved in ((expected, "0.16.15"), ("fabric-loader-0.16.15-1.21.1", requested)):
            with self.subTest(resolved=resolved), patch.object(game, "_meta_profile", return_value=resolved) as meta:
                with self.assertRaisesRegex(ValueError, "не совпали"):
                    game.install(self.version, "fabric", self.cache, self.instance, required_loader_version=requested)
                self.assertEqual(meta.call_args.args[-1], requested)
        self.assertFalse((self.instance / game.STAMP).exists())
        self.prepare.assert_not_called()
        self.planned.assert_not_called()

    def test_forge_coordinate_cannot_replace_pin_before_preparing_vendor_files(self):
        provider = mc.mod_loader.Forge()
        self.provider_lookup.return_value = provider
        with patch.object(game.loader_catalog, "forge_coordinate", return_value="1.21.1-52.1.1") as coordinate:
            with self.assertRaisesRegex(ValueError, "не совпали"):
                game.install(self.version, "forge", self.cache, self.instance, required_loader_version="52.1.0")
            coordinate.assert_called_once_with(self.cache, self.version, "52.1.0")
        self.prepare.assert_not_called()
        self.assertFalse((self.instance / game.STAMP).exists())

    def test_forge_installer_cannot_return_a_different_pin_or_identity(self):
        provider = mc.mod_loader.Forge()
        self.provider_lookup.return_value = provider
        requested = "52.1.0"
        expected = provider.get_installed_version(self.version, requested)
        for resolved in ((expected, "52.1.1"), ("another-installed-id", requested)):
            with self.subTest(resolved=resolved), \
                    patch.object(game.loader_catalog, "forge_coordinate", return_value="1.21.1-52.1.0"), \
                    patch.object(game, "_install_forge", return_value=resolved) as vendor:
                with self.assertRaisesRegex(ValueError, "не совпали"):
                    game.install(self.version, "forge", self.cache, self.instance, required_loader_version=requested)
                self.assertIs(vendor.call_args.kwargs["pinned"], True)
                self.assertFalse((self.instance / game.STAMP).exists())

    def test_installed_id_resolution_cannot_change_after_selection(self):
        with patch.object(self.provider, "get_installed_version", side_effect=[self.installed, "neoforge-21.1.268"]):
            with self.assertRaisesRegex(ValueError, "не совпали"):
                self._install()
        self.prepare.assert_not_called()
        self.vendor.assert_not_called()
        self.assertFalse((self.instance / game.STAMP).exists())

    def test_wrong_local_profile_identity_cannot_publish_full_instance_stamp(self):
        def wrong_metadata(*args, **kwargs):
            self._install_loader(*args, **kwargs)
            path = game._manifest_path(self.cache, self.installed)
            value = json.loads(path.read_bytes())
            value["id"] = "neoforge-21.1.268"
            game._atomic_json(path, value)

        self.vendor.side_effect = wrong_metadata
        with self.assertRaisesRegex(ValueError, "не совпали"):
            self._install()
        self.assertFalse((self.instance / game.STAMP).exists())
        self.assertFalse(game._loader_receipt_path(self.cache, self.installed).exists())

    def test_vendor_failure_does_not_choose_another_pin(self):
        self.vendor.side_effect = preparation.DownloadError("fixture unavailable", status_code=503)
        with self.assertRaises(preparation.DownloadError):
            self._install()
        self.vendor.assert_called_once()
        self.planned.assert_not_called()
        self.latest.assert_not_called()
        self.assertFalse((self.instance / game.STAMP).exists())

    def test_cancellation_before_start_has_no_installation_side_effects(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            scope.cancel()
            self._install()
        self.assertFalse(self.cache.exists())
        self.provider_lookup.assert_not_called()

    def test_cancellation_after_vendor_stops_before_success_stamp(self):
        scope = lifecycle.CancellationScope()

        def cancel_after_install(*args, **kwargs):
            self._install_loader(*args, **kwargs)
            scope.cancel()

        self.vendor.side_effect = cancel_after_install
        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self._install()
        self.assertFalse((self.instance / game.STAMP).exists())
        self.assertFalse(game._loader_receipt_path(self.cache, self.installed).exists())

    def test_default_call_retains_planned_and_latest_selection(self):
        self.planned.side_effect = None
        self.planned.return_value = None
        self.latest.side_effect = None
        self.latest.return_value = self.pin
        self.assertEqual(game.install(self.version, "neoforge", self.cache, self.instance), self.installed)
        self.planned.assert_called_once_with(self.instance, self.version, "neoforge")
        self.latest.assert_called_once_with(self.cache, self.version)
        self.assertEqual(game._record(self.instance)["loader_version"], self.pin)

    def test_default_wrapper_preserves_legacy_install_call_shape(self):
        progress = Mock()
        for options in ({}, {"required_loader_version": None}):
            with self.subTest(options=options), \
                    patch.object(preparation, "job", return_value=nullcontext(progress)), \
                    patch.object(game, "_install", return_value=self.installed) as install:
                self.assertEqual(game.install(self.version, "neoforge", self.cache, self.instance, **options), self.installed)
                install.assert_called_once_with(self.version, "neoforge", self.cache, self.instance, progress, official=False)


if __name__ == "__main__":
    unittest.main()
