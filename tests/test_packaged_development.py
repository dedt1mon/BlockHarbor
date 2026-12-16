"""The Windows release gate restores only verified development sources."""

import hashlib
import io
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools import smoke_windows_release as smoke


class PackagedDevelopmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.counter = 0

    def package(self, extra=(), *, missing=()):
        self.counter += 1
        root = self.root / str(self.counter)
        (root / "source").mkdir(parents=True)
        (root / "main.py").write_bytes(b"original runtime")
        files = [(name, b"# packaged smoke script\n", stat.S_IFREG | 0o644)
                 for name in sorted(smoke.REQUIRED_DEVELOPMENT - set(missing))]
        files.extend(extra)
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            for name, contents, mode in files:
                # Assign explicitly so Windows does not normalize malicious
                # backslash names before the extraction gate can reject them.
                info = ZipInfo()
                info.filename = info.orig_filename = name
                info.date_time = (2026, 1, 1, 0, 0, 0)
                info.create_system = 3
                info.external_attr = mode << 16
                info.compress_type = ZIP_DEFLATED
                archive.writestr(info, contents)
        data = buffer.getvalue()
        (root / smoke.DEVELOPMENT_ARCHIVE).write_bytes(data)
        receipt = {"Entries": [{"Name": smoke.DEVELOPMENT_ARCHIVE,
                                "Size": len(data), "Hash": hashlib.sha256(data).hexdigest()}]}
        return root, receipt

    def assert_runtime_untouched(self, root):
        self.assertEqual((root / "main.py").read_bytes(), b"original runtime")
        self.assertFalse(any(root.glob(".ci-development-*")))

    def test_verified_sources_restore_all_development_roots_without_changing_runtime(self):
        extra = [("docs/licenses/example.txt", b"upstream notice", stat.S_IFREG | 0o644),
                 ("bridge/src/Bridge.java", b"bridge source", stat.S_IFREG | 0o644),
                 ("community-registry/catalog.json", b"{}", stat.S_IFREG | 0o644)]
        root, receipt = self.package(extra)
        original = (root / smoke.DEVELOPMENT_ARCHIVE).read_bytes()
        self.assertEqual(smoke.extract_development_sources(root, receipt), 7)
        for name in smoke.REQUIRED_DEVELOPMENT:
            self.assertEqual((root / name).read_bytes(), b"# packaged smoke script\n")
        for name, contents, _ in extra:
            self.assertEqual((root / name).read_bytes(), contents)
        self.assertEqual((root / smoke.DEVELOPMENT_ARCHIVE).read_bytes(), original)
        self.assert_runtime_untouched(root)

    def test_exact_game_adapters_restore_from_the_verified_archive(self):
        project = Path(__file__).resolve().parents[1]
        entries = []
        for adapter in ("csl_26", "vanilla_lan", "vanilla_skin"):
            source = project / "java" / adapter
            self.assertTrue(any(source.rglob("*.java")), adapter)
            for path in source.rglob("*"):
                if path.is_file():
                    entries.append((path.relative_to(project).as_posix(), path.read_bytes(), stat.S_IFREG | 0o644))
        root, receipt = self.package(entries)
        self.assertEqual(smoke.extract_development_sources(root, receipt),
                         len(smoke.REQUIRED_DEVELOPMENT) + len(entries))
        for name, contents, _ in entries:
            self.assertEqual((root / name).read_bytes(), contents)
        self.assert_runtime_untouched(root)

    def test_owned_execution_agent_sources_restore_from_verified_archive(self):
        sources = (
            "java/execution_mod_agent/src/blockharbor/execution/ModRouteAgent.java",
            "java/execution_mod_agent/test/blockharbor/execution/ModRouteHarness.java",
            "java/execution_mod_agent/test/blockharbor/execution/ModRouteGuardHarness.java",
            "java/execution_config_agent/src/blockharbor/execution/config/ConfigRouteAgent.java",
            "java/execution_config_agent/src/blockharbor/execution/config/bridge/ConfigBridge.java",
            "java/execution_world_agent/src/blockharbor/execution/world/WorldObservationAgent.java",
            "java/execution_world_agent/test/blockharbor/execution/world/WorldObserverHarness.java",
            "java/execution_datapack_agent/src/blockharbor/execution/datapack/DatapackRouteAgent.java",
            "java/execution_datapack_agent/src/blockharbor/execution/datapack/bridge/DatapackBridge.java",
            "java/execution_script_agent/src/blockharbor/execution/script/ScriptRouteAgent.java",
            "java/execution_script_agent/src/blockharbor/execution/script/bridge/ScriptBridge.java",
            "java/execution_selected_configs/probe/blockharbor/selectedconfig/probe/SelectedConfigProbe.java",
        )
        extra = [(name, ("// " + name + "\n").encode("utf-8"), stat.S_IFREG | 0o644)
                 for name in sources]
        root, receipt = self.package(extra)
        original = (root / smoke.DEVELOPMENT_ARCHIVE).read_bytes()
        self.assertEqual(smoke.extract_development_sources(root, receipt),
                         len(smoke.REQUIRED_DEVELOPMENT) + len(sources))
        for name, contents, _ in extra:
            self.assertEqual((root / name).read_bytes(), contents)
        self.assertEqual((root / smoke.DEVELOPMENT_ARCHIVE).read_bytes(), original)
        self.assert_runtime_untouched(root)

    def test_owned_resource_fixtures_restore_all_actual_sources(self):
        project = Path(__file__).resolve().parents[1]
        sources = (
            "java/execution_datapack_discovery/probe/blockharbor/discovery/probe/DiscoveryProbe.java",
            "java/execution_datapack_discovery/service/blockharbor/discovery/service/DiscoveryResources.java",
            "java/execution_datapack_discovery/service/module-info.java",
            "java/execution_resource_reload/probe/blockharbor/reload/probe/ResourceReloadProbe.java",
            "java/execution_resource_reload/probe/blockharbor/reload/probe/ServerConfigProbe.java",
            "java/execution_resource_reload/service/blockharbor/reload/service/ReloadResources.java",
            "java/execution_resource_reload/service/module-info.java",
        )
        self.assertEqual({path.relative_to(project).as_posix()
                          for folder in ("execution_datapack_discovery", "execution_resource_reload")
                          for path in (project / "java" / folder).rglob("*.java")},
                         set(sources))
        extra = [(name, (project / name).read_bytes(), stat.S_IFREG | 0o644) for name in sources]
        root, receipt = self.package(extra)
        original = (root / smoke.DEVELOPMENT_ARCHIVE).read_bytes()
        self.assertEqual(smoke.extract_development_sources(root, receipt),
                         len(smoke.REQUIRED_DEVELOPMENT) + len(sources))
        for name, contents, _ in extra:
            self.assertEqual((root / name).read_bytes(), contents)
        self.assertEqual((root / smoke.DEVELOPMENT_ARCHIVE).read_bytes(), original)
        self.assert_runtime_untouched(root)

    def test_actual_world_join_sources_round_trip_through_packager_and_verified_restore(self):
        project = Path(__file__).resolve().parents[1]
        with patch.object(sys, "path", [str(project / "tools"), *sys.path]):
            import build_windows
        sources = {
            "java/world_join_agent/src/blockharbor/join/WorldJoinAgent.java",
            *("java/world_join_agent/src/blockharbor/join/bridge/" + name + ".java" for name in (
                "AppearanceAccess", "AppearanceBridge", "AppearanceCommands", "AppearanceConsumer",
                "AppearanceDescriptor", "AppearanceFiles", "AppearanceHeartbeat", "AppearancePatcher",
                "AppearancePng",
                "Commands", "GameAccess", "JoinBridge", "JoinDescriptor", "JoinFiles", "JoinPrivacy",
                "JoinState", "Json", "PrivacyPatcher", "RuntimeAccess", "RuntimePatcher")),
            *("java/world_join_agent/test/blockharbor/join/bridge/" + name + ".java" for name in (
                "OwnedAppearanceStateHarness", "OwnedAppearanceTransportHarness", "RoomAppearanceHarness",
                "OwnedRuntimeFixture", "OwnedScreenLogFixture", "OwnedWorkerLogFixture", "WorldJoinHarness")),
            "java/world_join_agent/test/dev/architectury/networking/NetworkManager.java",
            "java/world_join_agent/test/link/e4steam/steam/SteamBridgeRegistry.java",
            "java/world_join_agent/test/link/e4steam/steam/SteamConnectionBridge.java",
            "java/world_join_agent/test/net/minecraft/network/protocol/common/custom/CustomPacketPayload.java",
            "java/world_join_agent/test/net/minecraft/resources/ResourceLocation.java",
            "java/world_join_agent/test/net/minecraft/server/level/ServerPlayer.java",
            "java/world_join_agent/test/org/slf4j/Logger.java",
        }
        self.assertEqual({path.relative_to(project).as_posix()
                          for path in (project / "java/world_join_agent").rglob("*.java")}, sources)
        contents = {name: (project / name).read_bytes() for name in sources | smoke.REQUIRED_DEVELOPMENT}
        source, stage = self.root / "packaging-source", self.root / "stage"
        for name, data in contents.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (source / "main.py").write_bytes(b"original runtime")
        stage.mkdir()
        (stage / "BlockHarbor.exe").write_bytes(b"source-archive test stub")
        target = self.root / "packaged.exe"
        # Exercise the actual source selection and ZIP writer. The unrelated
        # pinned NeoForge runtime staging is outside this archive-restore gate.
        with patch.object(build_windows, "PROJECT", source), patch.object(build_windows, "verify_staged"):
            build_windows.pack_program(stage, target)
        with ZipFile(target) as payload:
            self.assertTrue(sources.isdisjoint(payload.namelist()))
            raw = payload.read(smoke.DEVELOPMENT_ARCHIVE)
        with ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(archive.namelist(), sorted(contents))
            for name, data in contents.items():
                self.assertEqual(archive.read(name), data)
        root = self.root / "Восстановленная сборка"
        (root / "source").mkdir(parents=True)
        (root / "main.py").write_bytes(b"original runtime")
        (root / smoke.DEVELOPMENT_ARCHIVE).write_bytes(raw)
        receipt = {"Entries": [{"Name": smoke.DEVELOPMENT_ARCHIVE, "Size": len(raw),
                                "Hash": hashlib.sha256(raw).hexdigest()}]}
        self.assertEqual(smoke.extract_development_sources(root, receipt), len(contents))
        for name, data in contents.items():
            self.assertEqual((root / name).read_bytes(), data)
            self.assertEqual((source / name).read_bytes(), data)
        self.assertEqual((root / smoke.DEVELOPMENT_ARCHIVE).read_bytes(), raw)
        self.assert_runtime_untouched(root)

    def test_actual_tcp_world_sources_round_trip_through_packager_and_verified_restore(self):
        project = Path(__file__).resolve().parents[1]
        with patch.object(sys, "path", [str(project / "tools"), *sys.path]):
            import build_windows
        sources = {
            "java/tcp_world_agent/src/blockharbor/tcpworld/TcpWorldAgent.java",
            *("java/tcp_world_agent/src/blockharbor/tcpworld/bridge/" + name + ".java" for name in (
                "ClientPatcher", "Descriptor", "ObserverFiles", "TcpWorldBridge", "WorldPublisher", "WorldState")),
            "java/tcp_world_agent/test/blockharbor/tcpworld/bridge/FixtureClient.java",
            "java/tcp_world_agent/test/blockharbor/tcpworld/bridge/TcpWorldHarness.java",
        }
        self.assertEqual({path.relative_to(project).as_posix()
                          for path in (project / "java/tcp_world_agent").rglob("*.java")}, sources)
        self.assertEqual(len(sources), 9)
        contents = {name: (project / name).read_bytes() for name in sources | smoke.REQUIRED_DEVELOPMENT}
        source, stage = self.root / "tcp-packaging-source", self.root / "tcp-stage"
        for name, data in contents.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (source / "main.py").write_bytes(b"original runtime")
        stage.mkdir()
        (stage / "BlockHarbor.exe").write_bytes(b"source-archive test stub")
        target = self.root / "tcp-packaged.exe"
        # Keep the actual source selector and both ZIP layers; external
        # executable staging is unrelated to verified source restoration.
        with patch.object(build_windows, "PROJECT", source), patch.object(build_windows, "verify_staged"):
            build_windows.pack_program(stage, target)
        with ZipFile(target) as payload:
            self.assertTrue(sources.isdisjoint(payload.namelist()))
            raw = payload.read(smoke.DEVELOPMENT_ARCHIVE)
        with ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(archive.namelist(), sorted(contents))
            for name, data in contents.items():
                self.assertEqual(archive.read(name), data)
        root = self.root / "Восстановленный TCP observer"
        (root / "source").mkdir(parents=True)
        (root / "main.py").write_bytes(b"original runtime")
        (root / smoke.DEVELOPMENT_ARCHIVE).write_bytes(raw)
        receipt = {"Entries": [{"Name": smoke.DEVELOPMENT_ARCHIVE, "Size": len(raw),
                                "Hash": hashlib.sha256(raw).hexdigest()}]}
        self.assertEqual(smoke.extract_development_sources(root, receipt), len(contents))
        for name, data in contents.items():
            self.assertEqual((root / name).read_bytes(), data)
            self.assertEqual((source / name).read_bytes(), data)
        self.assertEqual((root / smoke.DEVELOPMENT_ARCHIVE).read_bytes(), raw)
        self.assert_runtime_untouched(root)

    def test_absent_archive_or_missing_required_script_never_skips_the_gate(self):
        root, receipt = self.package()
        (root / smoke.DEVELOPMENT_ARCHIVE).unlink()
        with self.assertRaises(FileNotFoundError):
            smoke.extract_development_sources(root, receipt)
        for missing in smoke.REQUIRED_DEVELOPMENT:
            with self.subTest(missing=missing):
                root, receipt = self.package(missing=(missing,))
                with self.assertRaisesRegex(RuntimeError, "missing required"):
                    smoke.extract_development_sources(root, receipt)
                self.assertFalse((root / "tools").exists())
                self.assertFalse((root / "tests").exists())
                self.assert_runtime_untouched(root)

    def test_receipt_size_digest_and_unique_entry_are_required(self):
        for change in ("missing", "duplicate", "size", "digest", "tamper"):
            with self.subTest(change=change):
                root, receipt = self.package()
                row = receipt["Entries"][0]
                if change == "missing":
                    receipt["Entries"].clear()
                elif change == "duplicate":
                    receipt["Entries"].append(dict(row))
                elif change == "size":
                    row["Size"] += 1
                elif change == "digest":
                    row["Hash"] = "0" * 64
                else:
                    path = root / smoke.DEVELOPMENT_ARCHIVE
                    data = bytearray(path.read_bytes())
                    data[len(data) // 2] ^= 1
                    path.write_bytes(data)
                with self.assertRaises(RuntimeError):
                    smoke.extract_development_sources(root, receipt)
                self.assertFalse((root / "tools").exists())
                self.assert_runtime_untouched(root)

    def test_paths_cannot_escape_or_overwrite_runtime_or_include_hidden_artifacts(self):
        names = ("../main.py", "main.py", "launcher/version.py", "runtime/python.exe",
                 "/tools/absolute.py", "tools/../main.py", "tools//script.py", "tools/./script.py",
                 r"tools\script.py", "tools/file:stream", "tools/CON.txt", "tools/trailing. ",
                 "tools/.private/token", "tools/ARTIFACTS/token", "tools/__pycache__/cache.pyc",
                 "tools/cache.PYC", "tools/bad\x00.py", "unknown/script.py",
                 "java/Unknown.java", "java/unknown/Source.java", "java/execution_mod_agent",
                 "java/execution_mod_agent_other/Source.java",
                 "java/execution_mod_agent/../../main.py",
                 "java/execution_mod_agent/../unknown/Source.java",
                 "java/execution_mod_agent//Source.java",
                 r"java/execution_mod_agent\Source.java",
                 "java/execution_mod_agent/.private/token",
                 "java/execution_config_agent", "java/execution_config_agent_other/Source.java",
                 "java/execution_config_agent/../../main.py",
                 "java/execution_config_agent/../unknown/Source.java",
                 "java/execution_config_agent/.private/token",
                 "java/execution_world_agent", "java/execution_world_agent_other/Source.java",
                 "java/execution_world_agent/../../main.py",
                 "java/execution_world_agent/../unknown/Source.java",
                 "java/execution_world_agent//Source.java",
                 "java/execution_world_agent/.private/token",
                 "java/execution_datapack_agent", "java/execution_datapack_agent_other/Source.java",
                 "java/execution_datapack_agent/../../main.py",
                 "java/execution_datapack_agent/../unknown/Source.java",
                 "java/execution_datapack_agent//Source.java",
                 r"java/execution_datapack_agent\Source.java",
                 "java/execution_datapack_agent/.private/token",
                 "java/execution_datapack_discovery", "java/execution_datapack_discovery_other/Source.java",
                 "java/EXECUTION_DATAPACK_DISCOVERY/Source.java",
                 "java/execution_datapack_discovery/../../main.py",
                 "java/execution_datapack_discovery/../unknown/Source.java",
                 "java/execution_datapack_discovery//Source.java",
                 r"java/execution_datapack_discovery\Source.java",
                 "java/execution_datapack_discovery/.private/token",
                 "java/execution_resource_reload", "java/execution_resource_reload_other/Source.java",
                 "java/EXECUTION_RESOURCE_RELOAD/Source.java",
                 "java/execution_resource_reload/../../main.py",
                 "java/execution_resource_reload/../unknown/Source.java",
                 "java/execution_resource_reload//Source.java",
                 r"java/execution_resource_reload\Source.java",
                 "java/execution_resource_reload/.private/token",
                 "java/execution_script_agent", "java/execution_script_agent_other/Source.java",
                 "java/execution_script_agent/../../main.py", "java/execution_script_agent//Source.java",
                 "java/execution_script_agent/.private/token",
                 "java/execution_selected_configs", "java/execution_selected_configs_other/Source.java",
                 "java/execution_selected_configs/../../main.py", "java/execution_selected_configs//Source.java",
                 "java/execution_selected_configs/.private/token",
                 "java/world_join_agent", "java/world_join_agent_other/Source.java",
                 "java/WORLD_JOIN_AGENT/Source.java", "java/world_join_agent/../../main.py",
                 "java/world_join_agent/../unknown/Source.java", "java/world_join_agent//Source.java",
                 r"java/world_join_agent\Source.java", "java/world_join_agent/.private/token",
                 "java/world_join_agent/ARTIFACTS/Source.java", "java/world_join_agent/cache.PYC",
                 "java/world_join_agent/CON.java", "java/world_join_agent/Source.java:stream",
                 "java/tcp_world_agent", "java/tcp_world_agent_other/Source.java",
                 "java/TCP_WORLD_AGENT/Source.java", "java/tcp_world_agent/../../main.py",
                 "java/tcp_world_agent/../unknown/Source.java", "java/tcp_world_agent//Source.java",
                 r"java/tcp_world_agent\Source.java", "java/tcp_world_agent/.private/token",
                 "java/tcp_world_agent/ARTIFACTS/Source.java", "java/tcp_world_agent/cache.PYC",
                 "java/tcp_world_agent/CON.java", "java/tcp_world_agent/Source.java:stream")
        for name in names:
            with self.subTest(name=name):
                root, receipt = self.package([(name, b"untrusted content", stat.S_IFREG | 0o644)])
                with self.assertRaisesRegex(RuntimeError, "Unsafe"):
                    smoke.extract_development_sources(root, receipt)
                self.assertFalse((root / "tools").exists())
                self.assertFalse((root / "java").exists())
                self.assert_runtime_untouched(root)

    def test_symlinks_devices_and_directory_entries_are_rejected(self):
        for mode in (stat.S_IFLNK | 0o777, stat.S_IFCHR | 0o600, stat.S_IFDIR | 0o755):
            for name in ("tools/redirect", "java/execution_datapack_discovery/service/module-info.java",
                         "java/world_join_agent/src/blockharbor/join/WorldJoinAgent.java",
                         "java/tcp_world_agent/src/blockharbor/tcpworld/TcpWorldAgent.java"):
                with self.subTest(mode=mode, name=name):
                    root, receipt = self.package([(name, b"../main.py", mode)])
                    with self.assertRaisesRegex(RuntimeError, "Unsafe"):
                        smoke.extract_development_sources(root, receipt)
                    self.assertFalse((root / "tools").exists())
                    self.assertFalse((root / "java").exists())
                    self.assert_runtime_untouched(root)

    def test_case_duplicates_and_file_directory_conflicts_fail_before_writes(self):
        for names in (("tools/FILE.py", "tools/file.py"), ("tools/parent", "tools/parent/child.py"),
                      ("java/execution_datapack_discovery/service/FILE.java",
                       "java/execution_datapack_discovery/service/file.java"),
                      ("java/execution_datapack_discovery/service/parent",
                       "java/execution_datapack_discovery/service/parent/child.java"),
                      ("java/world_join_agent/src/FILE.java", "java/world_join_agent/src/file.java"),
                      ("java/world_join_agent/src/parent", "java/world_join_agent/src/parent/child.java")):
            with self.subTest(names=names):
                root, receipt = self.package([(name, b"source", stat.S_IFREG | 0o644) for name in names])
                with self.assertRaisesRegex(RuntimeError, "Duplicate|Conflicting"):
                    smoke.extract_development_sources(root, receipt)
                self.assertFalse((root / "tools").exists())
                self.assertFalse((root / "java").exists())
                self.assert_runtime_untouched(root)

    def test_existing_destination_is_never_overwritten(self):
        for destination in ("tools", "java"):
            with self.subTest(destination=destination):
                root, receipt = self.package([
                    ("java/execution_mod_agent/src/blockharbor/execution/ModRouteAgent.java",
                     b"agent source", stat.S_IFREG | 0o644),
                    ("java/execution_datapack_discovery/service/module-info.java",
                     b"discovery source", stat.S_IFREG | 0o644),
                    ("java/world_join_agent/src/blockharbor/join/WorldJoinAgent.java",
                     b"join source", stat.S_IFREG | 0o644),
                ])
                existing = root / destination
                existing.mkdir()
                (existing / "keep.txt").write_bytes(b"preserve")
                with self.assertRaisesRegex(RuntimeError, "overwrite"):
                    smoke.extract_development_sources(root, receipt)
                self.assertEqual((existing / "keep.txt").read_bytes(), b"preserve")
                self.assertFalse((root / "tests").exists())
                self.assert_runtime_untouched(root)


if __name__ == "__main__":
    unittest.main()
