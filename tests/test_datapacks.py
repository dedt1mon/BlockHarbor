"""Isolated datapack scope, review, author-config and rollback acceptance.

No Minecraft process or external antivirus is run. Download fixtures contain
declarative NeoForge metadata and exercise the pinned file verification path.
"""
import io
import json
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import datapacks, lifecycle
from launcher.build_care import BuildCare
from launcher.store import Store


def pack_bytes(fmt=48, *, pack=None, files=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("pack.mcmeta"),
                         json.dumps({"pack": pack or {"pack_format": fmt, "description": "Scope test"}}),
                         compress_type=zipfile.ZIP_DEFLATED)
        for name, data in files or [("data/scope/function/hello.mcfunction", "say datapack-test")]:
            # ZipInfo normalizes backslashes on Windows. Preserve deliberately
            # malformed wire names so this still exercises the archive guard.
            entry = zipfile.ZipInfo(name)
            entry.filename = entry.orig_filename = name
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def mod_bytes(key, version):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("META-INF/neoforge.mods.toml", '\n'.join([
            'modLoader="javafml"', 'loaderVersion="[4,)"', 'license="LGPL"', '[[mods]]',
            'modId="' + key + '"', 'version="' + version + '"', 'displayName="' + key + '"',
            '[[dependencies.' + key + ']]', 'modId="minecraft"', 'type="required"',
            'versionRange="[1.21, 1.22)"', 'side="BOTH"',
        ]))
    return output.getvalue()


class DatapackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bh-datapacks-")
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "data")
        self.pid = self.store.create("First build", "1.21.1", "neoforge")
        self.other = self.store.create("Second build", "1.21.1", "neoforge")
        self.root = self.store.folder(self.pid)
        self.care = BuildCare(self.store)
        self.service = datapacks.DatapackService(self.store, self.care)
        self.scan = patch("launcher.datapacks.local_scan.scan", return_value={"status": "clean", "message": "Test scan", "blocked": False}).start()
        self.addCleanup(patch.stopall)
        self.world("One")
        self.world("Two")
        self.world("Other", self.other)
        self.payloads = {}
        self.catalog = []
        for key, number in (("paxi", "5.1.3"), ("yungsapi", "5.1.9")):
            version = "1.21.1-NeoForge-" + number
            raw = mod_bytes(key, version)
            name = key + ".jar"
            self.payloads[name] = raw
            self.catalog.append({"id": key, "name": key, "version": version, "versionId": key + "Version", "projectId": key + "Project", "filename": name, "url": "https://cdn.modrinth.com/fixture/" + name, "size": len(raw), "sha512": hashlib.sha512(raw).hexdigest()})
        patch("launcher.datapacks.PAXI_CATALOG", self.catalog).start()
        self.downloads = []

        def download(release, destination, transfer=None, status=lambda _x: None):
            self.downloads.append(release.filename)
            destination.write_bytes(self.payloads[release.filename])

        self.download = patch("launcher.datapacks.modrinth._download", side_effect=download).start()

    def world(self, name, pid=None):
        folder = self.store.folder(pid or self.pid) / "saves" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "level.dat").write_bytes(("world " + name).encode())
        return folder

    def preview(self, *, scope="world", world="One", name="test.zip", raw=None, pid=None):
        raw = pack_bytes() if raw is None else raw
        return self.service.preview(pid or self.pid, scope, world, name, io.BytesIO(raw), len(raw))

    def globals(self, raw=None, name="global.zip", consent=True):
        preview = self.preview(scope="build", world="", name=name, raw=raw)
        return self.service.install(preview["token"], consent_paxi=consent, backup=False), preview

    def installed(self, name="test.zip", world="One"):
        return self.root / "saves" / world / "datapacks" / name

    def test_service_is_lazy(self):
        self.assertFalse(self.service.root.exists())
        self.service.state(self.pid, "world", "One")
        self.assertFalse(self.service.root.exists())
        self.assertEqual([], self.downloads)

    def test_world_overview_keeps_local_and_shared_packs_separate_without_walking_saves(self):
        local = self.installed("local.zip")
        local.parent.mkdir()
        local.write_bytes(pack_bytes())
        shared = self.root / "config/paxi/datapacks/shared.zip"
        shared.parent.mkdir(parents=True)
        shared.write_bytes(pack_bytes())
        # A world can contain a large region tree; the overview must never use
        # BuildCare's recursive sizing path just to show selectable worlds.
        with patch.object(self.care, "worlds", side_effect=AssertionError("recursive save walk")), \
                patch.object(self.service, "_paxi", wraps=self.service._paxi) as provider, \
                patch.object(self.service, "_global", wraps=self.service._global) as global_inventory:
            view = self.service.worlds(self.pid)
        provider.assert_called_once()
        global_inventory.assert_called_once()
        self.assertEqual(self.pid, view["id"])
        self.assertEqual("Все миры сборки «First build»", view["targetLabel"])
        worlds = {row["name"]: row for row in view["worlds"]}
        self.assertEqual({"One", "Two"}, set(worlds))
        self.assertEqual(["local.zip"], [row["name"] for row in worlds["One"]["packs"]])
        self.assertEqual([], worlds["Two"]["packs"])
        self.assertTrue(all(row["supported"] for row in worlds.values()))
        row = view["sharedPacks"][0]
        self.assertEqual("shared.zip", row["name"])
        self.assertTrue(row["readOnly"])
        self.assertFalse(row["canChange"])
        self.assertTrue(row["canRemoveFromBuild"])
        self.assertFalse(row["providerReady"])
        self.assertEqual("unconfirmed", row["applicationStatus"])
        self.assertFalse(self.service.root.exists())
        self.assertEqual([], self.downloads)

    def test_world_overview_retains_shared_files_when_author_config_is_invalid(self):
        shared = self.root / "config/paxi/datapacks/shared.zip"
        shared.parent.mkdir(parents=True)
        shared.write_bytes(pack_bytes())
        order = shared.parent.parent / "datapack_load_order.json"
        original = b'{"loadOrder":["../../outside.zip"]}'
        order.write_bytes(original)
        view = self.service.worlds(self.pid)
        self.assertEqual({"One", "Two"}, {row["name"] for row in view["worlds"]})
        self.assertEqual(["shared.zip"], [row["name"] for row in view["sharedPacks"]])
        self.assertFalse(view["sharedPacks"][0]["canRemoveFromBuild"])
        self.assertTrue(view["warnings"])
        self.assertEqual(original, order.read_bytes())
        self.assertEqual([], self.downloads)

    def test_world_overview_does_not_follow_a_redirected_level_file(self):
        outside = Path(self.temp.name) / "outside-level.dat"
        outside.write_bytes(b"outside world")
        level = self.root / "saves/One/level.dat"
        level.unlink()
        try:
            level.symlink_to(outside)
        except OSError:
            self.skipTest("Creating links requires native host privileges")
        view = self.service.worlds(self.pid)
        worlds = {row["name"]: row for row in view["worlds"]}
        self.assertFalse(worlds["One"]["supported"])
        self.assertIn("ссылкой", worlds["One"]["reason"])
        self.assertEqual([], worlds["One"]["packs"])
        self.assertTrue(worlds["Two"]["supported"])
        self.assertEqual(b"outside world", outside.read_bytes())

    def test_world_overview_does_not_follow_a_redirected_shared_provider_folder(self):
        outside = Path(self.temp.name) / "outside-provider"
        outside.mkdir()
        (outside / "datapacks").mkdir()
        raw = pack_bytes()
        (outside / "datapacks/outside.zip").write_bytes(raw)
        config = self.root / "config"
        config.mkdir(exist_ok=True)
        try:
            (config / "paxi").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Creating links requires native host privileges")
        view = self.service.worlds(self.pid)
        self.assertEqual({"One", "Two"}, {row["name"] for row in view["worlds"]})
        self.assertEqual([], view["sharedPacks"])
        self.assertTrue(view["warnings"])
        self.assertEqual(raw, (outside / "datapacks/outside.zip").read_bytes())

    def test_world_local_install_does_not_repair_a_broken_optional_provider(self):
        (self.root / "mods/broken.jar").write_bytes(b"not a zip")
        with patch.object(self.service, "_paxi", side_effect=ValueError("provider metadata is unreadable")):
            view = self.service.worlds(self.pid)
            self.assertTrue(all(row["supported"] for row in view["worlds"]))
            preview = self.preview()
            self.assertEqual([], preview["automaticDependencies"])
            self.service.install(preview["token"], backup=False)
        self.assertTrue(self.installed().exists())
        self.assertEqual(b"not a zip", (self.root / "mods/broken.jar").read_bytes())
        self.assertEqual([], self.downloads)

    def test_world_install_is_isolated_and_backup_restores_exact_world(self):
        before = (self.root / "saves/One/level.dat").read_bytes()
        raw = pack_bytes()
        preview = self.preview(raw=raw)
        self.assertIn("One", preview["targetLabel"])
        self.assertFalse(preview["paxiConsentRequired"])
        result = self.service.install(preview["token"], backup=True)
        self.assertEqual(raw, self.installed().read_bytes())
        self.assertFalse((self.root / "saves/Two/datapacks").exists())
        self.assertFalse((self.store.folder(self.other) / "saves/Other/datapacks").exists())
        self.assertFalse((self.root / "config/paxi").exists())
        self.assertEqual([], self.downloads)
        self.assertEqual(1, len(result["snapshots"]))
        (self.root / "saves/One/level.dat").write_bytes(b"changed world")
        self.care.restore(self.pid, result["snapshots"][0])
        self.assertEqual(before, (self.root / "saves/One/level.dat").read_bytes())
        self.assertFalse(self.installed().exists())

    def test_build_automatically_installs_required_provider_for_existing_and_new_worlds(self):
        preview = self.preview(scope="build", world="")
        self.assertFalse(preview["paxiConsentRequired"])
        self.assertEqual({"paxi", "yungsapi"}, {r["id"] for r in preview["paxi"]["required"]})
        self.assertEqual(preview["paxi"]["required"], preview["automaticDependencies"])
        self.assertEqual([], self.downloads)
        self.assertFalse((self.root / "config/paxi").exists())
        self.service.install(preview["token"], backup=False)
        self.assertEqual(["paxi.jar", "yungsapi.jar"], self.downloads)
        self.assertTrue((self.root / "config/paxi/datapacks/test.zip").exists())
        self.world("New")
        for world in ("One", "Two", "New"):
            self.assertFalse((self.root / "saves" / world / "datapacks").exists())
            inherited = self.service.state(self.pid, "world", world)["packs"]
            self.assertEqual(["test.zip"], [r["name"] for r in inherited])
            self.assertTrue(inherited[0]["readOnly"])
        self.assertEqual([], self.service.state(self.other, "world", "Other")["packs"])
        self.assertEqual([], list((self.store.folder(self.other) / "mods").glob("*.jar")))

    def test_auto_dependencies_add_only_the_missing_mod_and_preserve_existing_paxi(self):
        existing = self.root / "mods/paxi.jar"
        existing.write_bytes(self.payloads["paxi.jar"])
        before = existing.read_bytes()
        preview = self.preview(scope="build", world="")
        self.assertEqual(["yungsapi"], [row["id"] for row in preview["automaticDependencies"]])
        # Legacy clients may still send false; it no longer suppresses a
        # dependency that is required by the requested global installation.
        self.service.install(preview["token"], backup=False, consent_paxi=False)
        self.assertEqual(["yungsapi.jar"], self.downloads)
        self.assertEqual(before, existing.read_bytes())

    def test_reenabling_shared_pack_automatically_adds_missing_required_mods(self):
        path = self.root / "config/paxi/datapacks/global.zip.disabled"
        path.parent.mkdir(parents=True)
        raw = pack_bytes()
        path.write_bytes(raw)
        row = self.service.state(self.pid)["packs"][0]
        self.service.change(self.pid, "build", "", path.name, "enable", expected_sha256=row["sha256"], backup=False)
        self.assertFalse(path.exists())
        self.assertEqual(raw, path.with_suffix("").read_bytes())
        self.assertEqual(["paxi.jar", "yungsapi.jar"], self.downloads)
        self.assertEqual("ready", self.service.state(self.pid)["paxi"]["status"])

    def test_reenabling_shared_pack_keeps_original_when_required_download_fails(self):
        path = self.root / "config/paxi/datapacks/global.zip.disabled"
        path.parent.mkdir(parents=True)
        raw = pack_bytes()
        path.write_bytes(raw)
        row = self.service.state(self.pid)["packs"][0]
        self.payloads["yungsapi.jar"] = b"wrong provider bytes"
        with self.assertRaises(ValueError):
            self.service.change(self.pid, "build", "", path.name, "enable", expected_sha256=row["sha256"], backup=False)
        self.assertEqual(raw, path.read_bytes())
        self.assertFalse(path.with_suffix("").exists())
        self.assertEqual([], list((self.root / "mods").glob("*.jar")))

    def test_reenabling_shared_pack_rolls_back_published_mods_and_original_zip_together(self):
        from launcher import build_care
        path = self.root / "config/paxi/datapacks/global.zip.disabled"
        path.parent.mkdir(parents=True)
        raw = pack_bytes()
        path.write_bytes(raw)
        row = self.service.state(self.pid)["packs"][0]
        original = build_care.publish_new
        count = 0

        def fail_after_dependencies(source, target):
            nonlocal count
            count += 1
            if count == 3:
                raise OSError("injected final pack publication failure")
            return original(source, target)

        with patch("launcher.build_care.publish_new", side_effect=fail_after_dependencies), self.assertRaises(OSError):
            self.service.change(self.pid, "build", "", path.name, "enable", expected_sha256=row["sha256"], backup=False)
        self.assertEqual(3, count)
        self.assertEqual(raw, path.read_bytes())
        self.assertFalse(path.with_suffix("").exists())
        self.assertEqual([], list((self.root / "mods").glob("*.jar")))
        self.assertEqual(b"world One", (self.root / "saves/One/level.dat").read_bytes())

    def test_owned_shared_pack_can_be_removed_without_installing_unsupported_provider(self):
        pid = self.store.create("Vanilla imported build", "1.21.1", "vanilla")
        root = self.store.folder(pid)
        self.world("World", pid)
        path = root / "config/paxi/datapacks/global.zip"
        path.parent.mkdir(parents=True)
        path.write_bytes(pack_bytes())
        row = self.service.worlds(pid)["sharedPacks"][0]
        self.assertTrue(row["canRemoveFromBuild"])
        self.service.change(pid, "build", "", path.name, "remove", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        self.assertFalse(path.exists())
        self.assertEqual([], self.downloads)
        self.assertEqual(b"world World", (root / "saves/World/level.dat").read_bytes())

    def test_global_backups_offer_every_existing_world_and_build(self):
        preview = self.preview(scope="build", world="")
        result = self.service.install(preview["token"], consent_paxi=True, backup=True)
        self.assertEqual(3, len(result["snapshots"]))
        points = self.care.state(self.pid)["snapshots"]
        self.assertEqual({("build", ""), ("world", "One"), ("world", "Two")}, {(p["scope"], p["world"]) for p in points})

    def test_batch_backups_survive_tiny_retention_budget(self):
        preview = self.preview(scope="build", world="")
        with patch.object(self.care, "retention", return_value={"count": 1, "budgetMiB": 0}):
            result = self.service.install(preview["token"], consent_paxi=True, backup=True)
        self.assertEqual(3, len(result["snapshots"]))
        self.assertEqual(set(result["snapshots"]), {r["id"] for r in self.care.state(self.pid)["snapshots"]})

    def test_uppercase_zip_extension_has_reviewed_engine_compatible_destination(self):
        preview = self.preview(name="MyPack.ZIP")
        self.assertEqual("MyPack.zip", preview["name"])
        self.assertEqual("MyPack.ZIP", preview["originalName"])
        self.assertTrue(any(".zip" in message for message in preview["warnings"]))
        self.service.install(preview["token"], backup=False)
        self.assertTrue(self.installed("MyPack.zip").exists())

    def test_vanilla_world_supported_build_scope_explicitly_unavailable(self):
        pid = self.store.create("Vanilla", "1.21.1", "vanilla")
        self.world("World", pid)
        state = self.service.state(pid)
        self.assertFalse(state["supported"])
        preview = self.preview(pid=pid, scope="build", world="")
        self.assertTrue(preview["blocked"])
        with self.assertRaises(ValueError):
            self.service.install(preview["token"], consent_paxi=True, backup=False)
        preview = self.preview(pid=pid, world="World")
        self.service.install(preview["token"], backup=False)
        self.assertEqual([], self.downloads)

    def test_incompatible_or_unknown_formats_are_blocked(self):
        for raw in (pack_bytes(41), pack_bytes(pack={"min_format": 88, "max_format": 88, "description": "modern only"})):
            preview = self.preview(raw=raw)
            self.assertTrue(preview["blocked"])
            with self.assertRaises(ValueError):
                self.service.install(preview["token"], backup=False)
            self.service.discard(preview["token"])
        pid = self.store.create("Unknown game", "26.3", "vanilla")
        self.world("World", pid)
        self.assertEqual("unconfirmed", self.preview(pid=pid, world="World")["compatibility"]["status"])
        self.assertFalse(self.installed().exists())

    def test_same_name_and_case_collision_never_overwrites(self):
        self.service.install(self.preview()["token"], backup=False)
        old = self.installed().read_bytes()
        preview = self.preview(name="TEST.zip", raw=pack_bytes(files=[("data/changed/function/a.mcfunction", "say other")]))
        self.assertTrue(preview["blocked"])
        with self.assertRaises(ValueError):
            self.service.install(preview["token"], backup=False)
        self.assertEqual(old, self.installed().read_bytes())

    def test_global_collision_with_world_pack_is_explained(self):
        self.service.install(self.preview()["token"], backup=False)
        preview = self.preview(scope="build", world="")
        self.assertTrue(preview["blocked"])
        self.assertIn("One", " ".join(preview["errors"]))
        self.assertEqual([], self.downloads)

    def test_reenabling_build_pack_detects_name_added_to_world_while_disabled(self):
        self.globals()
        row = self.service.state(self.pid)["packs"][0]
        self.service.change(self.pid, "build", "", row["name"], "disable", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        target = self.installed("global.zip", "Two")
        target.parent.mkdir()
        target.write_bytes(pack_bytes())
        with self.assertRaisesRegex(ValueError, "Two"):
            self.service.change(self.pid, "build", "", "global.zip.disabled", "enable", expected_sha256=row["sha256"], backup=False)
        self.assertTrue((self.root / "config/paxi/datapacks/global.zip.disabled").exists())
        self.assertFalse((self.root / "config/paxi/datapacks/global.zip").exists())

    def test_world_collision_with_root_paxi_pack_is_blocked(self):
        self.globals()
        (self.root / "datapacks").mkdir()
        (self.root / "datapacks/root.zip").write_bytes(pack_bytes())
        self.assertTrue(self.preview(name="root.zip")["blocked"])

    def test_existing_paxi_declared_minecraft_dependency_is_checked(self):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.payloads["paxi.jar"])) as source, zipfile.ZipFile(out, "w") as target:
            for item in source.infolist():
                target.writestr(item.filename, source.read(item).replace(b'[1.21, 1.22)', b'[1.20, 1.21)'))
        (self.root / "mods/paxi.jar").write_bytes(out.getvalue())
        state = self.service.state(self.pid)
        self.assertFalse(state["supported"])
        self.assertIn("minecraft", state["reason"])

    def test_existing_paxi_yungs_requirement_rejects_too_old_existing_dependency(self):
        raw = self.payloads["paxi.jar"]
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(out, "w") as target:
            for item in source.infolist():
                target.writestr(item.filename, source.read(item) + b'\n[[dependencies.paxi]]\nmodId="yungsapi"\ntype="required"\nversionRange="[1.21.1-NeoForge-5.1.9,)"\nside="BOTH"\n')
        (self.root / "mods/paxi.jar").write_bytes(out.getvalue())
        (self.root / "mods/api.jar").write_bytes(mod_bytes("yungsapi", "1.21.1-NeoForge-5.1.4"))
        self.assertFalse(self.service.state(self.pid)["supported"])

    def test_unknown_neoforge_version_does_not_assume_a_narrow_dependency_matches(self):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.payloads["paxi.jar"])) as source, zipfile.ZipFile(out, "w") as target:
            for item in source.infolist():
                target.writestr(item.filename, source.read(item) + b'\n[[dependencies.paxi]]\nmodId="neoforge"\ntype="required"\nversionRange="[21.1.0,21.1.5)"\nside="BOTH"\n')
        (self.root / "mods/paxi.jar").write_bytes(out.getvalue())
        state = self.service.state(self.pid)
        self.assertFalse(state["supported"])
        self.assertIn("neoforge", state["reason"])

    def test_truncated_stream_cleans_owned_staging(self):
        raw = pack_bytes()
        with self.assertRaisesRegex(ValueError, "прервана"):
            self.service.preview(self.pid, "world", "One", "test.zip", io.BytesIO(raw[:-2]), len(raw))
        self.assertEqual([], list(self.service.root.glob("preview-*")))
        self.assertEqual({}, self.service.previews)

    def test_worldgen_install_and_disable_require_explicit_risk_acknowledgement(self):
        raw = pack_bytes(files=[("data/test/worldgen/biome/test.json", "{}")])
        preview = self.preview(raw=raw)
        self.assertTrue(preview["worldgen"])
        with self.assertRaisesRegex(ValueError, "генерации"):
            self.service.install(preview["token"], backup=False)
        self.service.install(preview["token"], backup=False, acknowledge_risk=True)
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        with self.assertRaisesRegex(ValueError, "риск"):
            self.service.change(self.pid, "world", "One", row["name"], "disable", expected_sha256=row["sha256"], backup=False)
        self.service.change(self.pid, "world", "One", row["name"], "disable", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        self.assertFalse(self.installed().exists())
        self.assertTrue(self.installed("test.zip.disabled").exists())
        self.service.change(self.pid, "world", "One", "test.zip.disabled", "enable", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        self.assertTrue(self.installed().exists())

    def test_remove_with_copy_then_restore_keeps_other_world_untouched(self):
        self.service.install(self.preview()["token"], backup=False)
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        before = (self.root / "saves/Two/level.dat").read_bytes()
        result = self.service.change(self.pid, "world", "One", row["name"], "remove", expected_sha256=row["sha256"], backup=True, acknowledge_risk=True)
        self.assertFalse(self.installed().exists())
        self.care.restore(self.pid, result["snapshots"][0])
        self.assertTrue(self.installed().exists())
        self.assertEqual(before, (self.root / "saves/Two/level.dat").read_bytes())

    def test_remove_build_pack_preserves_author_order_and_all_worlds_and_restores(self):
        self.globals()
        self.service.install(self.preview()["token"], backup=False)
        other_preview = self.preview(pid=self.other, world="Other", name="global.zip")
        self.service.install(other_preview["token"], backup=False)
        order = self.root / "config/paxi/datapack_load_order.json"
        author_order = b'{\n  "loadOrder": [ "global.zip" ]\n}\n'
        order.write_bytes(author_order)
        mods_before = {path.name: path.read_bytes() for path in (self.root / "mods").iterdir()}
        worlds_before = {world: (self.root / "saves" / world / "level.dat").read_bytes() for world in ("One", "Two")}
        row = next(row for row in self.service.state(self.pid)["packs"] if row["name"] == "global.zip")
        result = self.service.change(self.pid, "build", "", row["name"], "remove",
                                     expected_sha256=row["sha256"], backup=True, acknowledge_risk=True)
        self.assertFalse((self.root / "config/paxi/datapacks/global.zip").exists())
        self.assertEqual([], self.service.state(self.pid)["packs"])
        self.assertEqual(author_order, order.read_bytes())
        self.assertEqual(mods_before, {path.name: path.read_bytes() for path in (self.root / "mods").iterdir()})
        self.assertEqual(pack_bytes(), self.installed().read_bytes())
        self.assertEqual(pack_bytes(), (self.store.folder(self.other) / "saves/Other/datapacks/global.zip").read_bytes())
        for world, before in worlds_before.items():
            self.assertEqual(before, (self.root / "saves" / world / "level.dat").read_bytes())
            self.assertFalse(any(row["source"] == "build" for row in self.service.state(self.pid, "world", world)["packs"]))
        snapshots = {row["id"]: row for row in self.care.state(self.pid)["snapshots"]}
        self.assertEqual({("build", ""), ("world", "One"), ("world", "Two")},
                         {(snapshots[sid]["scope"], snapshots[sid]["world"]) for sid in result["snapshots"]})
        build_snapshot = next(sid for sid in result["snapshots"] if snapshots[sid]["scope"] == "build")
        self.care.restore(self.pid, build_snapshot)
        self.assertEqual(pack_bytes(), (self.root / "config/paxi/datapacks/global.zip").read_bytes())
        self.assertEqual(author_order, order.read_bytes())
        for world in worlds_before:
            inherited = [row for row in self.service.state(self.pid, "world", world)["packs"] if row["source"] == "build"]
            self.assertEqual(["global.zip"], [row["name"] for row in inherited])

    def test_existing_paxi_and_author_order_are_preserved_without_download(self):
        for record in self.catalog:
            (self.root / "mods" / ("renamed-" + record["id"] + ".jar")).write_bytes(self.payloads[record["filename"]])
        folder = self.root / "config/paxi"
        folder.mkdir(parents=True)
        (folder / "datapacks").mkdir()
        (folder / "datapacks/author.zip").write_bytes(pack_bytes())
        order = folder / "datapack_load_order.json"
        raw_order = b'{\n  "loadOrder": [ "author.zip" ]\n}\n'
        order.write_bytes(raw_order)
        preview = self.preview(scope="build", world="", name="addition.zip")
        self.assertFalse(preview["paxiConsentRequired"])
        self.service.install(preview["token"], backup=False)
        self.assertEqual(raw_order, order.read_bytes())
        self.assertEqual([], self.downloads)
        self.assertEqual(2, len(list((self.root / "mods").glob("*.jar"))))

    def test_root_and_explicit_paxi_packs_are_readonly_and_names_reserved(self):
        (self.root / "datapacks").mkdir()
        (self.root / "datapacks/root.zip").write_bytes(pack_bytes())
        (self.root / "custom").mkdir()
        (self.root / "custom/explicit.zip").write_bytes(pack_bytes())
        folder = self.root / "config/paxi"
        folder.mkdir(parents=True)
        (folder / "datapack_load_order.json").write_text('{"loadOrder":["custom/explicit.zip"]}')
        state = self.service.state(self.pid)
        self.assertEqual({"root", "configured"}, {r["source"] for r in state["packs"]})
        self.assertTrue(all(r["readOnly"] for r in state["packs"]))
        self.assertTrue(self.preview(scope="build", world="", name="ROOT.zip")["blocked"])

    def test_root_directory_config_is_respected_byte_for_byte(self):
        (self.root / "datapacks").mkdir()
        (self.root / "datapacks/root.zip").write_bytes(pack_bytes())
        config = self.root / "config/paxi-neoforge-1_21.toml"
        config.parent.mkdir(exist_ok=True)
        raw = b'[General]\n"Load from base \'datapacks\' directory" = false\n'
        config.write_bytes(raw)
        self.assertEqual([], self.service.state(self.pid)["packs"])
        self.globals()
        self.assertEqual(raw, config.read_bytes())

    def test_disabled_zip_reference_in_author_order_does_not_reactivate_it(self):
        self.globals()
        order = self.root / "config/paxi/datapack_load_order.json"
        raw = b'{"loadOrder":["global.zip.disabled"]}'
        order.write_bytes(raw)
        row = self.service.state(self.pid)["packs"][0]
        self.service.change(self.pid, "build", "", row["name"], "disable", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        state = self.service.state(self.pid)
        self.assertEqual(["global.zip.disabled"], [row["name"] for row in state["packs"]])
        self.assertFalse(state["packs"][0]["enabled"])
        self.assertTrue(any("без расширения .zip" in value for value in state["warnings"]))
        self.assertEqual(raw, order.read_bytes())

    def test_disabled_or_incompatible_existing_dependency_blocks_duplicate_install(self):
        for filename, raw in (("renamed.jar.disabled", self.payloads["paxi.jar"]), ("old-api.jar", mod_bytes("yungsapi", "1.21.1-NeoForge-5.1.0"))):
            path = self.root / "mods" / filename
            path.write_bytes(raw)
            preview = self.preview(scope="build", world="")
            self.assertTrue(preview["blocked"])
            with self.assertRaises(ValueError):
                self.service.install(preview["token"], backup=False, consent_paxi=True)
            self.assertEqual(raw, path.read_bytes())
            self.service.discard(preview["token"])
            path.unlink()
        self.assertEqual([], self.downloads)

    def test_preview_invalidated_by_world_or_paxi_config_change(self):
        preview = self.preview()
        (self.root / "saves/One/level.dat").write_bytes(b"new version")
        with self.assertRaisesRegex(ValueError, "изменились"):
            self.service.install(preview["token"], backup=False)
        preview = self.preview(scope="build", world="")
        config = self.root / "config/paxi"
        config.mkdir(parents=True)
        (config / "datapack_load_order.json").write_text('{"loadOrder":[]}')
        with self.assertRaisesRegex(ValueError, "изменились"):
            self.service.install(preview["token"], backup=False, consent_paxi=True)
        self.assertEqual([], self.downloads)

    def test_added_name_after_preview_and_changed_hash_after_list_are_rejected(self):
        preview = self.preview()
        self.installed().parent.mkdir()
        self.installed().write_bytes(pack_bytes(41))
        with self.assertRaisesRegex(ValueError, "уже есть"):
            self.service.install(preview["token"], backup=False)
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        self.installed().write_bytes(pack_bytes())
        with self.assertRaisesRegex(ValueError, "изменился"):
            self.service.change(self.pid, "world", "One", "test.zip", "remove", expected_sha256=row["sha256"], backup=False, acknowledge_risk=True)
        self.assertTrue(self.installed().exists())

    def test_enabling_checks_all_zip_crcs_before_publish(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("pack.mcmeta", json.dumps({"pack": {"pack_format": 48, "description": "CRC test"}}))
            archive.writestr("data/test/function/a.mcfunction", b"say original-payload")
        raw = out.getvalue().replace(b"say original-payload", b"say corruptedpayload")
        path = self.installed("broken.zip.disabled")
        path.parent.mkdir()
        path.write_bytes(raw)
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        self.assertEqual("compatible", row["compatibility"]["status"])
        with self.assertRaises(zipfile.BadZipFile):
            self.service.change(self.pid, "world", "One", row["name"], "enable", expected_sha256=row["sha256"], backup=False)
        self.assertTrue(path.exists())
        self.assertFalse(self.installed("broken.zip").exists())

    def test_enabling_runs_local_scan_and_reports_not_performed_honestly(self):
        path = self.installed("test.zip.disabled")
        path.parent.mkdir()
        path.write_bytes(pack_bytes())
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        self.scan.return_value = {"status": "not-performed", "message": "Test scanner unavailable", "blocked": False}
        result = self.service.change(self.pid, "world", "One", row["name"], "enable", expected_sha256=row["sha256"], backup=False)
        self.assertEqual("not-performed", result["scan"]["status"])
        self.assertIn("Test scanner unavailable", result["message"])

    def test_enabling_quarantined_zip_does_not_change_selected_world(self):
        path = self.installed("test.zip.disabled")
        path.parent.mkdir()
        path.write_bytes(pack_bytes())
        row = self.service.state(self.pid, "world", "One")["packs"][0]
        self.scan.return_value = {"status": "threat", "message": "Test threat", "blocked": True}
        with self.assertRaisesRegex(ValueError, "Test threat"):
            self.service.change(self.pid, "world", "One", row["name"], "enable", expected_sha256=row["sha256"], backup=False)
        self.assertTrue(path.exists())
        self.assertFalse(self.installed().exists())

    def test_active_world_guard_runs_again_before_commit(self):
        preview = self.preview()
        with patch("launcher.datapacks.require_idle_files", side_effect=ValueError("Закрой Minecraft")), self.assertRaisesRegex(ValueError, "Minecraft"):
            self.service.install(preview["token"], backup=False)
        self.assertFalse(self.installed().exists())

    def test_failed_paxi_download_or_hash_keeps_build_and_worlds_unchanged(self):
        preview = self.preview(scope="build", world="")
        self.payloads["yungsapi.jar"] = b"not the pinned jar"
        with self.assertRaises(ValueError):
            self.service.install(preview["token"], backup=False, consent_paxi=True)
        self.assertEqual([], list((self.root / "mods").glob("*.jar")))
        self.assertFalse((self.root / "config/paxi").exists())
        self.assertEqual(b"world One", (self.root / "saves/One/level.dat").read_bytes())

    def test_transaction_failure_rolls_back_paxi_and_datapack_as_one_unit(self):
        preview = self.preview(scope="build", world="")
        from launcher import build_care
        original = build_care.publish_new
        count = [0]

        def fail_after_one(source, target):
            count[0] += 1
            if count[0] == 2:
                raise OSError("injected disk failure")
            return original(source, target)

        with patch("launcher.build_care.publish_new", side_effect=fail_after_one), self.assertRaises(OSError):
            self.service.install(preview["token"], backup=False, consent_paxi=True)
        self.assertEqual([], list((self.root / "mods").glob("*.jar")))
        self.assertFalse((self.root / "config/paxi/datapacks/test.zip").exists())

    def test_cancelled_work_and_discard_never_publish(self):
        preview = self.preview()
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                self.service.install(preview["token"], backup=False)
        self.service.discard(preview["token"])
        self.assertFalse(self.installed().exists())
        with self.assertRaisesRegex(ValueError, "истёк"):
            self.service.target(preview["token"])

    def test_symlinked_world_or_target_is_rejected_without_touching_external_files(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "private.txt").write_text("private")
        self.installed().parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "ссылкой"):
            self.preview()
        self.assertEqual(["private.txt"], [p.name for p in outside.iterdir()])

    def test_external_paxi_order_is_blocked_and_never_followed(self):
        folder = self.root / "config/paxi"
        folder.mkdir(parents=True)
        (folder / "datapack_load_order.json").write_text('{"loadOrder":["../../outside.zip"]}')
        with self.assertRaisesRegex(ValueError, "за пределами"):
            self.preview(scope="build", world="")


class DatapackMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "pack.zip"

    def inspect(self, raw):
        self.file.write_bytes(raw)
        return datapacks.inspect_pack(self.file, "1.21.1")

    def test_all_legacy_range_shapes_and_declared_compatibility(self):
        for value in (48, [41, 48], {"min_inclusive": 41, "max_inclusive": 61}):
            info = self.inspect(pack_bytes(pack={"pack_format": 48, "supported_formats": value, "description": {"text": "Hello", "extra": [" world"]}}))
            self.assertEqual("compatible", info["compatibility"]["status"])
            self.assertEqual("Hello world", info["description"])

    def test_legacy_game_ignores_supported_formats_and_new_fields(self):
        value = {"pack": {"pack_format": 12, "supported_formats": [12, 48], "description": "range"}}
        self.assertEqual("incompatible", datapacks.declared_compatibility(value, "1.20.1")["status"])
        self.assertEqual("compatible", datapacks.declared_compatibility(value, "1.21.1")["status"])

    def test_modern_minor_ranges_and_backwards_metadata_requirements(self):
        value = {"pack": {"min_format": [94, 1], "max_format": 94, "description": "modern"}}
        self.assertEqual("compatible", datapacks.declared_compatibility(value, "1.21.11")["status"])
        value["pack"]["max_format"] = [94, 0]
        with self.assertRaises(ValueError):
            datapacks.declared_compatibility(value, "1.21.11")
        with self.assertRaises(ValueError):
            datapacks.declared_compatibility({"pack": {"min_format": 48, "max_format": 94}}, "1.21.11")

    def test_bad_ranges_nonfinite_duplicate_metadata_and_missing_root_are_rejected(self):
        for definition in ({"pack_format": True}, {"pack_format": 48, "supported_formats": [61, 48]}, {"pack_format": 48, "supported_formats": [41, 47]}, {"pack_format": 48, "min_format": 88}):
            with self.subTest(definition=definition), self.assertRaises(ValueError):
                self.inspect(pack_bytes(pack=definition))
        for raw_metadata, name in ((b'{"pack":{"pack_format":NaN}}', "pack.mcmeta"), (b'{"pack":{"pack_format":48,"pack_format":48}}', "pack.mcmeta"), (b'{"pack":{"pack_format":48}}', "wrapper/pack.mcmeta")):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as archive:
                archive.writestr(name, raw_metadata)
            with self.assertRaises(ValueError):
                self.inspect(out.getvalue())

    def test_description_is_required_and_text_components_are_validated(self):
        for value in (None, 4, False, {}, [], {"text": 4}, {"unexpected": "invalid"}, {"text": "color", "color": "no_such_color"}):
            pack = {"pack_format": 48}
            if value is not None:
                pack["description"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "pack.description"):
                self.inspect(pack_bytes(pack=pack))
        for value in ("", "hello", ["hello", {"text": " world", "color": "green"}], {"translate": "test.description", "with": ["argument"]}):
            with self.subTest(value=value):
                self.assertEqual("compatible", self.inspect(pack_bytes(pack={"pack_format": 48, "description": value}))["compatibility"]["status"])

    def test_worldgen_inside_an_overlay_requires_same_warning(self):
        info = self.inspect(pack_bytes(files=[("overlay_1/data/test/worldgen/biome/test.json", "{}")]))
        self.assertTrue(info["worldgen"])

    def test_traversal_symlinks_duplicate_names_and_bombs_are_rejected(self):
        for name in ("../outside", "/absolute", "data\\escape", "data/ns/./bad", "data/ns/C:drive"):
            with self.subTest(name=name):
                raw = pack_bytes(files=[(name, "bad")])
                self.assertIn(name.encode("ascii"), raw, "The ZIP must contain the malformed wire name")
                with self.assertRaises(ValueError):
                    self.inspect(raw)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("pack.mcmeta", '{"pack":{"pack_format":48}}')
            link = zipfile.ZipInfo("data/ns/link")
            link.create_system = 3
            link.external_attr = 0o120777 << 16
            archive.writestr(link, "../../outside")
        with self.assertRaises(ValueError):
            self.inspect(out.getvalue())
        with self.assertRaises(ValueError):
            self.inspect(pack_bytes(files=[("data/ns/a", "first"), ("DATA/ns/a", "second")]))
        with self.assertRaises(ValueError):
            self.inspect(pack_bytes(files=[("data/ns/big", b"0" * (2 * 1024**2))]))

    def test_partial_upload_and_crc_corruption_are_rejected(self):
        raw = bytearray(pack_bytes())
        # Change a compressed byte in the first local file while preserving ZIP metadata.
        raw[45] ^= 255
        with self.assertRaises((ValueError, zipfile.BadZipFile, RuntimeError)):
            self.inspect(bytes(raw))


if __name__ == "__main__":
    unittest.main()
