"""An existing exact profile need not persist the source's sharing selection."""

import copy
import os
from unittest.mock import patch
import unittest

import test_run_guest_launch as guest_launch
from test_run_datapack_integration import pack_bytes
from launcher import execution_configs, run_manifest, run_materialize, run_shared_inputs as shared


RAW = "config/guest-example.toml"
SCRIPT = "kubejs/server_scripts/guest.js"
PAXI = "config/paxi/datapacks/guest.zip"
PAYLOADS = {RAW: b"value = 17\n", SCRIPT: b"console.info('guest fixture');\n", PAXI: pack_bytes("guest")}


class GuestCaptureOptionsTests(unittest.TestCase):
    # Reuse mechanics only; importing another TestCase must not duplicate it.
    stop_all = guest_launch.GuestLaunchTests.stop_all
    install = guest_launch.GuestLaunchTests.install
    spawn_child = guest_launch.GuestLaunchTests.spawn_child
    wait_job = guest_launch.GuestLaunchTests.wait_job
    play = guest_launch.GuestLaunchTests.play
    assert_not_started = guest_launch.GuestLaunchTests.assert_not_started

    def setUp(self):
        original_fixture = guest_launch.fixtures.CandidateFixture

        def fixture(store):
            value = original_fixture(store)
            for folder in (value.source, value.folder):
                for relative, content in PAYLOADS.items():
                    guest_launch.fixtures.write_bytes(folder, relative, content)
            shared.save(store, value.original, list(PAYLOADS), shared.describe(store, value.original)["revision"])
            value.snapshot = run_manifest.capture(value.root, value.source, guest_launch.fixtures.RUNTIME,
                configuration=execution_configs.select(value.source, guest_launch.fixtures.RUNTIME),
                **shared.capture_options(store, value.original))
            value.manifest = value.snapshot.manifest
            self.assertEqual(shared.selected(store, value.pid), ())
            return value

        self.enterContext(patch.object(guest_launch.fixtures, "CandidateFixture", side_effect=fixture))
        guest_launch.GuestLaunchTests.setUp(self)

    def test_existing_ready_captures_required_raw_and_paxi_without_changing_personal_selection(self):
        self.assertEqual(shared.capture_options(self.app.store, self.fixture.pid),
                         {"shared_paths": (), "datapack_paths": ()})
        self.assertFalse((self.fixture.folder / run_materialize.RECEIPT).exists())
        selection = shared.selection_binding(self.app.store, self.fixture.pid)
        personal = {relative: (self.fixture.folder / relative).read_bytes() for relative in
                    (*PAYLOADS, execution_configs.CONFIG_PATH, "options.txt", "saves/Private/level.dat")}
        active = self.app.store.get("active")
        result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.received_pins, ["21.1.267"])
        row = self.app.state()["runSnapshots"]["runs"][0]
        self.assertEqual(row["snapshotId"], self.fixture.snapshot.snapshot_id)
        manifest = run_manifest.read_manifest(self.app.store.root, row["snapshotId"])
        self.assertEqual(manifest, self.fixture.manifest)
        self.assertEqual(shared.manifest_datapack_paths(manifest), (PAXI,))
        self.assertEqual(shared.selection_binding(self.app.store, self.fixture.pid), selection)
        self.assertEqual(self.app.store.get("active"), active)
        self.assertFalse((self.fixture.folder / run_materialize.RECEIPT).exists())
        for relative, content in personal.items():
            self.assertEqual((self.fixture.folder / relative).read_bytes(), content)

    def test_same_size_required_raw_mutation_blocks_before_install_and_preserves_writer_bytes(self):
        path = self.fixture.folder / RAW
        before = path.stat()
        changed = b"value = 18\n"
        self.assertEqual(len(changed), before.st_size)
        path.write_bytes(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assert_not_started(self.play())
        self.installer.assert_not_called()
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(shared.selected(self.app.store, self.fixture.pid), ())

    def test_changed_required_paxi_blocks_before_install_without_persisting_selection(self):
        path = self.fixture.folder / PAXI
        changed = pack_bytes("later")
        path.write_bytes(changed)
        self.assert_not_started(self.play())
        self.installer.assert_not_called()
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(shared.selected(self.app.store, self.fixture.pid), ())

    def test_required_authority_keeps_extra_personal_paths_for_the_strict_capture_comparison(self):
        extra = "scripts/extra.zs"
        guest_launch.fixtures.write_bytes(self.fixture.folder, extra, b"print('extra');\n")
        shared.save(self.app.store, self.fixture.pid, [extra], shared.describe(self.app.store, self.fixture.pid)["revision"])
        before = shared.selection_binding(self.app.store, self.fixture.pid)
        options = shared.capture_options(self.app.store, self.fixture.pid, required_manifest=self.fixture.manifest)
        self.assertEqual(options, {"shared_paths": tuple(sorted((RAW, SCRIPT, extra))), "datapack_paths": (PAXI,)})
        from types import SimpleNamespace
        prepared = SimpleNamespace(instance=self.fixture.folder, runtime_identity=lambda: dict(guest_launch.fixtures.RUNTIME))
        with self.assertRaises(ValueError):
            self.app.run_snapshots.capture("e" * 32, self.fixture.pid, 0, prepared,
                                           required_manifest=self.fixture.manifest, **options)
        self.assertEqual(shared.selection_binding(self.app.store, self.fixture.pid), before)
        self.spawn.assert_not_called()

    def test_unknown_or_incomplete_manifest_cannot_add_read_authority(self):
        unknown = copy.deepcopy(self.fixture.manifest)
        unknown["policy"] = "unknown-policy-v1"
        incomplete = copy.deepcopy(self.fixture.manifest)
        incomplete["coverage"]["issues"] = ["unknown-input"]
        before = self.app.store.settings()
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Options must not read bodies")):
            for value in (unknown, incomplete, {}):
                with self.subTest(value=value.get("policy")), self.assertRaises(ValueError):
                    shared.capture_options(self.app.store, self.fixture.pid, required_manifest=value)
        self.assertEqual(self.app.store.settings(), before)
        self.assertEqual(shared.selected(self.app.store, self.fixture.pid), ())


if __name__ == "__main__":
    unittest.main()
