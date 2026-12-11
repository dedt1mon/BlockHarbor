"""Explicit global ZIP choices preserve legacy authority and capture boundaries."""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_neoforge, run_datapack_inputs as packs, run_manifest
from launcher import run_shared_inputs as shared, run_snapshots
from test_run_shared_inputs import SharedFixture


def pack_bytes(payload=b"say selected\n"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("pack.mcmeta", (2026, 1, 1, 0, 0, 0)),
                         json.dumps({"pack": {"pack_format": 48, "description": "Selected fixture"}}))
        archive.writestr(zipfile.ZipInfo("data/fixture/function/test.mcfunction", (2026, 1, 1, 0, 0, 0)), payload)
    return output.getvalue()


class DatapackSelectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = SharedFixture(self)
        self.store, self.folder, self.root = self.fixture.store, self.fixture.folder, self.fixture.root
        self.profile = self.fixture.profile
        self.runtime = dict(execution_neoforge.RUNTIME)
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No catalog for selected ZIPs")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network for selection")))

    def capture(self):
        return run_manifest.capture(self.root, self.folder, self.runtime,
                                    **shared.capture_options(self.store, self.profile))

    def test_inventory_is_metadata_only_and_does_not_visit_worlds_or_loose_packs(self):
        wanted = {"datapacks/root.zip", "config/paxi/datapacks/shared.zip"}
        for path in wanted:
            self.fixture.write(path, pack_bytes())
        for path in ["datapacks/nested/sub.zip", "datapacks/loose/pack.mcmeta",
                     "datapacks/upper.ZIP", "datapacks/off.zip.disabled",
                     "config/paxi/datapacks/loose/data/private.bin", "config/paxi/datapacks/off.zip.disabled",
                     "saves/PRIVATE_WORLD/serverconfig/a.toml", "saves/PRIVATE_WORLD/datapacks/world.zip"]:
            self.fixture.write(path, b"PRIVATE")
        scanned = []
        original = os.scandir
        def scan(path):
            scanned.append(Path(path).relative_to(self.folder).as_posix())
            return original(path)
        with patch.object(shared.os, "scandir", side_effect=scan), \
                patch.object(run_manifest, "_read_file", side_effect=AssertionError("No body reads")), \
                patch.object(packs, "validate_archive", side_effect=AssertionError("No ZIP parse during selection")):
            result = self.fixture.describe()
            saved = shared.save(self.store, self.profile, sorted(wanted), result["revision"])
        self.assertEqual({r["path"]: r["kind"] for r in result["files"]}, {path: "datapack" for path in wanted})
        self.assertEqual(saved["selected"], sorted(wanted))
        self.assertFalse(any("saves" in path or "/loose" in path or "/nested" in path for path in scanned))
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertFalse((self.root / "run-snapshots").exists())

    def test_new_saved_choice_separates_archive_and_raw_capture_authority(self):
        for path, data in [("datapacks/a.zip", pack_bytes()), ("config/paxi/datapacks/b.zip", pack_bytes()),
                           ("config/setting.toml", b"mode = 1\n")]:
            self.fixture.write(path, data)
        paths = ["datapacks/a.zip", "config/setting.toml", "config/paxi/datapacks/b.zip"]
        self.fixture.select(paths)
        raw = self.store.get(self.fixture.key)
        self.assertEqual(json.loads(raw), {"format": shared.DATAPACK_SELECTION_FORMAT, "paths": sorted(paths)})
        self.assertEqual(shared.capture_options(self.store, self.profile), {
            "shared_paths": ("config/setting.toml",),
            "datapack_paths": ("config/paxi/datapacks/b.zip", "datapacks/a.zip")})
        self.assertEqual(self.store.get(self.fixture.key), raw)

    def test_legacy_paxi_choice_and_manifest_keep_original_raw_semantics_until_save(self):
        path = "config/paxi/datapacks/old.zip"
        self.fixture.write(path, b"legacy raw content was never required to be a ZIP")
        raw = json.dumps({"format": shared.SELECTION_FORMAT, "paths": [path]})
        self.store.set(self.fixture.key, raw)
        self.assertEqual(shared.capture_options(self.store, self.profile), {"shared_paths": (path,), "datapack_paths": ()})
        captured = self.capture()
        before = captured._raw
        self.assertEqual(captured.manifest["policy"], shared.POLICY)
        self.assertEqual(captured.manifest["files"][0]["kind"], "config")
        self.assertEqual(shared.manifest_datapack_paths(captured.manifest), ())
        self.assertEqual(self.store.get(self.fixture.key), raw)
        self.fixture.select([path])
        with self.assertRaises(ValueError):
            self.capture()
        retained = run_manifest.read_manifest(self.root, captured.snapshot_id)
        self.assertEqual(run_manifest._canonical(retained), before)
        self.assertEqual(hashlib.sha256(before).hexdigest(), captured.snapshot_id)

    def test_legacy_record_cannot_grant_root_zip_authority(self):
        self.fixture.write("datapacks/a.zip", pack_bytes())
        raw = json.dumps({"format": shared.SELECTION_FORMAT, "paths": ["datapacks/a.zip"]})
        self.store.set(self.fixture.key, raw)
        with self.assertRaises(ValueError):
            shared.capture_options(self.store, self.profile)
        self.assertEqual(self.store.get(self.fixture.key), raw)

    def test_raw_size_limit_remains_unchanged_while_zip_has_separate_limit(self):
        for relative in ("config/large.toml", "datapacks/large.zip"):
            file = self.fixture.write(relative, b"")
            with file.open("r+b") as stream:
                stream.truncate(shared.MAX_FILE_BYTES + 1)
        choices = {row["path"] for row in self.fixture.describe()["files"]}
        self.assertEqual(choices, {"datapacks/large.zip"})
        self.fixture.select(["datapacks/large.zip"])
        with self.assertRaises(ValueError):
            self.fixture.select(["config/large.toml"])

    def test_archive_count_and_aggregate_have_separate_bounds(self):
        for relative in ("datapacks/a.zip", "datapacks/b.zip", "config/small.toml"):
            self.fixture.write(relative, b"1234")
        with patch.object(packs, "MAX_SELECTED", 1), self.assertRaises(ValueError):
            self.fixture.select(["datapacks/a.zip", "datapacks/b.zip"])
        with patch.object(packs, "MAX_TOTAL_BYTES", 7), self.assertRaises(ValueError):
            self.fixture.select(["datapacks/a.zip", "datapacks/b.zip"])
        with patch.object(packs, "MAX_TOTAL_BYTES", 8), patch.object(shared, "MAX_TOTAL_BYTES", 4):
            self.fixture.select(["datapacks/a.zip", "datapacks/b.zip", "config/small.toml"])
        with patch.object(shared, "MAX_SELECTED", 2), self.assertRaises(ValueError):
            self.fixture.select(["datapacks/a.zip", "datapacks/b.zip", "config/small.toml"])

    def test_disabled_selected_zip_remains_missing_until_explicit_removal(self):
        relative = "datapacks/a.zip"
        file = self.fixture.write(relative, pack_bytes())
        self.fixture.select([relative])
        disabled = file.with_name(file.name + ".disabled")
        file.rename(disabled)
        current = self.fixture.describe()
        self.assertEqual(current["selected"], [relative])
        self.assertEqual(current["files"], [])
        with self.assertRaises(FileNotFoundError):
            self.capture()
        with self.assertRaises(ValueError):
            shared.save(self.store, self.profile, [relative], current["revision"])
        self.fixture.select([])
        self.assertEqual(shared.selected(self.store, self.profile), ())
        self.assertEqual(disabled.read_bytes(), pack_bytes())

    def test_legacy_loose_selection_is_visible_but_not_silently_migrated(self):
        relative = "config/paxi/datapacks/loose/pack.mcmeta"
        self.fixture.write(relative, b"legacy raw selected bytes")
        raw = json.dumps({"format": shared.SELECTION_FORMAT, "paths": [relative]})
        self.store.set(self.fixture.key, raw)
        current = self.fixture.describe()
        self.assertEqual(current["selected"], [relative])
        self.assertEqual(current["files"], [])
        self.assertEqual(self.store.get(self.fixture.key), raw)
        with self.assertRaises(ValueError):
            shared.save(self.store, self.profile, [relative], current["revision"])
        self.assertEqual(shared.save(self.store, self.profile, [], current["revision"])["selected"], [])

    def test_hardlinked_archive_is_neither_listed_nor_captured(self):
        original = self.fixture.write("datapacks/a.zip", pack_bytes())
        self.fixture.select(["datapacks/a.zip"])
        os.link(original, self.folder / "datapacks/b.zip")
        self.assertEqual(self.fixture.describe()["files"], [])
        with self.assertRaises(ValueError):
            self.capture()

    def test_case_and_unicode_aliases_cannot_be_selected_across_same_directory(self):
        for paths in [("datapacks/a.zip", "datapacks/A.zip"),
                      ("datapacks/caf\u00e9.zip", "datapacks/cafe\u0301.zip")]:
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                shared.validate_paths(paths, datapacks=paths)

    def test_new_archive_policy_never_claims_world_or_runtime_consumer_coverage(self):
        self.fixture.write("datapacks/a.zip", pack_bytes())
        self.fixture.write("config/paxi/datapack_load_order.json", b'{"loadOrder":["PRIVATE_REFERENCE"]}')
        self.fixture.write("saves/PRIVATE_WORLD/level.dat", b"private world")
        self.fixture.select(["datapacks/a.zip"])
        captured = self.capture()
        value = captured.manifest
        self.assertEqual(value["policy"], packs.POLICY)
        self.assertEqual(value["coverage"]["world"], "not-captured")
        self.assertFalse(value["coverage"]["complete"])
        self.assertFalse(value["shareable"])
        self.assertEqual([row["path"] for row in value["files"]], ["datapacks/a.zip"])
        self.assertTrue(shared.known_manifest(value))
        for policy in [run_manifest.POLICY, shared.POLICY, "unknown-policy-v1"]:
            malformed = copy.deepcopy(value)
            malformed["policy"] = policy
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                run_manifest.validate_manifest(malformed)

    def test_archive_parsing_receives_retained_stream_and_capture_rejects_source_change(self):
        original = pack_bytes()
        path = self.fixture.write("datapacks/a.zip", original)
        self.fixture.select(["datapacks/a.zip"])
        checked = []
        validate = packs.validate_archive
        def parser(stream):
            checked.append(stream.read())
            self.assertIsInstance(stream, io.BytesIO)
            stream.seek(0)
            validate(stream)
            path.write_bytes(pack_bytes(b"changed source"))
        with patch.object(packs, "validate_archive", side_effect=parser), self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(checked, [original])
        self.assertEqual(list((self.root / "run-snapshots/manifests").iterdir()), [])

    def test_staged_file_aba_cannot_validate_different_bytes_than_manifest(self):
        original = b"not a zip at all"
        self.fixture.write("datapacks/a.zip", original)
        self.fixture.select(["datapacks/a.zip"])
        staged, observed = [], []
        read, validate = run_manifest._read_file, packs.validate_archive
        def checked_read(path, **kwargs):
            if Path(path).suffix == ".part":
                staged.append(Path(path))
            return read(path, **kwargs)
        def aba(stream):
            self.assertTrue(staged)
            self.assertIsInstance(stream, io.BytesIO)
            observed.append(stream.getbuffer().nbytes)
            before = staged[-1].stat()
            staged[-1].write_bytes(pack_bytes())
            try:
                validate(stream)
            finally:
                staged[-1].write_bytes(original)
                os.utime(staged[-1], ns=(before.st_atime_ns, before.st_mtime_ns))
        with patch.object(run_manifest, "_read_file", side_effect=checked_read), \
                patch.object(packs, "validate_archive", side_effect=aba), self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(observed, [len(original)])
        self.assertEqual(list((self.root / "run-snapshots/manifests").iterdir()), [])

    def test_staged_replacement_cannot_change_the_bytes_seen_by_parser(self):
        original = pack_bytes()
        self.fixture.write("datapacks/a.zip", original)
        self.fixture.select(["datapacks/a.zip"])
        staged, parsed = [], []
        read, validate = run_manifest._read_file, packs.validate_archive
        def checked_read(path, **kwargs):
            if Path(path).suffix == ".part":
                staged.append(Path(path))
            return read(path, **kwargs)
        def replace_staged(stream):
            self.assertTrue(staged)
            before = staged[-1].stat()
            staged[-1].write_bytes(b"other filesystem bytes")
            try:
                parsed.append(stream.read())
                stream.seek(0)
                validate(stream)
            finally:
                staged[-1].write_bytes(original)
                os.utime(staged[-1], ns=(before.st_atime_ns, before.st_mtime_ns))
        with patch.object(run_manifest, "_read_file", side_effect=checked_read), \
                patch.object(packs, "validate_archive", side_effect=replace_staged):
            captured = self.capture()
        self.assertEqual(parsed, [original])
        self.assertEqual(run_manifest.verified_object(self.root, captured.manifest["files"][0]).read_bytes(), original)

    def test_noncanonical_paxi_parent_is_not_offered_as_a_v2_raw_input(self):
        relative = "config/PAXI/datapacks/legacy.zip"
        self.fixture.write(relative, b"legacy raw selection")
        raw = json.dumps({"format": shared.SELECTION_FORMAT, "paths": [relative]})
        self.store.set(self.fixture.key, raw)
        result = self.fixture.describe()
        self.assertEqual(result["files"], [])
        self.assertEqual(result["selected"], [relative])
        self.assertEqual(shared.capture_options(self.store, self.profile), {"shared_paths": (relative,), "datapack_paths": ()})
        self.assertEqual(self.store.get(self.fixture.key), raw)

    def test_paxi_namespace_file_is_not_offered_but_keeps_legacy_authority(self):
        self.fixture.write("config/ordinary.toml", b"mode = 1\n")
        for relative in ("config/paxi/datapacks", "config/PAXI/datapacks"):
            with self.subTest(path=relative):
                file = self.fixture.write(relative, b"legacy raw namespace file")
                raw = json.dumps({"format": shared.SELECTION_FORMAT, "paths": [relative]})
                self.store.set(self.fixture.key, raw)
                result = self.fixture.describe()
                self.assertEqual([row["path"] for row in result["files"]], ["config/ordinary.toml"])
                self.assertEqual(result["selected"], [relative])
                self.assertEqual(shared.capture_options(self.store, self.profile),
                                 {"shared_paths": (relative,), "datapack_paths": ()})
                self.assertEqual(self.store.get(self.fixture.key), raw)
                file.unlink()

    def test_invalid_explicit_archive_cannot_fall_back_to_an_untracked_game_launch(self):
        self.fixture.write("datapacks/a.zip", b"not a zip")
        self.fixture.select(["datapacks/a.zip"])
        snapshots = run_snapshots.RunSnapshots(self.root)
        prepared = SimpleNamespace(instance=self.folder, runtime_identity=lambda: dict(self.runtime))
        with self.assertRaisesRegex(ValueError, shared.CAPTURE):
            snapshots.capture("a" * 32, self.profile, 0, prepared,
                              **shared.capture_options(self.store, self.profile))
        self.assertEqual(list((self.root / "run-snapshots/manifests").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
