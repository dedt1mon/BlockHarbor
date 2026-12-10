"""Local-source recovery preserves owned bytes across actual process exits."""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from launcher import execution_configs, execution_neoforge, game, run_manifest
from launcher import run_copy_recovery as recovery
from launcher.store import Store
from test_run_input_sources import InputFixture, MOD_A, MOD_B, SEED


PROJECT = Path(__file__).resolve().parents[1]
EXIT_CODE = 89
CRASH_SCRIPT = r'''
import os, socket, sys
from pathlib import Path
from launcher import run_copy_recovery as recovery, run_manifest
from launcher.store import Store

root, snapshot_id, copy_id, boundary, donor_file = sys.argv[1:]
def no_network(*args, **kwargs):
    raise AssertionError("No network in local-source recovery")
socket.create_connection = no_network
socket.socket.connect = no_network

if boundary == "partial-donor":
    original_read = run_manifest._read_file
    class PartialOutput:
        def __init__(self, output):
            self.output = output
        def write(self, data):
            self.output.write(data[:min(113, len(data))])
            self.output.flush()
            os.fsync(self.output.fileno())
            os._exit(89)
    def partial_read(path, *, output=None, **kwargs):
        if output is not None and Path(path) == Path(donor_file):
            output = PartialOutput(output)
        return original_read(path, output=output, **kwargs)
    run_manifest._read_file = partial_read
else:
    original_checkpoint = recovery._checkpoint
    def checkpoint(name, operation_id):
        if name == boundary and operation_id == copy_id:
            os._exit(89)
        return original_checkpoint(name, operation_id)
    recovery._checkpoint = checkpoint

recovery.SnapshotCopies(Store(root)).create(snapshot_id, name="Копия после восстановления",
                                          copy_id=copy_id, select_on_commit=False)
raise AssertionError("The requested process-exit boundary was not reached")
'''


class LocalInputRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InputFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No network")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network")))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("No runtime preparation")))

    def crash(self, snapshot, *, boundary="file-copied", donor_file=None):
        copy_id = secrets.token_hex(16)
        command = [sys.executable, "-c", CRASH_SCRIPT, str(self.root), snapshot.snapshot_id,
                   copy_id, boundary, str(donor_file or self.root / "unused-donor")]
        process = subprocess.Popen(command, cwd=PROJECT, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            stdout, stderr = process.communicate(timeout=30)
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
            raise
        self.assertEqual(process.returncode, EXIT_CODE,
                         (stdout + stderr).decode("utf-8", errors="replace"))
        self.store = Store(self.root)
        return copy_id, self.store.instances / copy_id

    def assert_sources(self, result, *, cache=0, local=0, existing=0):
        self.assertEqual(result["inputSources"], {"format": "BlockHarborCopyInputs/1",
                         "cacheFiles": cache, "localFiles": local, "existingFiles": existing})
        self.assertEqual(cache + local + existing, result["fileCount"])

    @staticmethod
    def no_donor_scan(_profile_id):
        raise AssertionError("Existing complete output or cleanup must not scan donor profiles")

    def test_complete_owned_mod_resumes_after_cache_and_donor_disappear(self):
        snapshot = self.fixture.capture({"mods/a.jar": MOD_A, "mods/b.jar": MOD_B})
        missing, = self.fixture.missing(snapshot, "mods/a.jar")
        _pid, donor = self.fixture.donor({"mods/renamed.zip": MOD_A})
        profiles = self.store.all()
        copy_id, folder = self.crash(snapshot)
        self.assertEqual((folder / "mods/a.jar").read_bytes(), MOD_A)
        (donor / "mods/renamed.zip").unlink()
        self.assertFalse(missing.exists())
        self.assertEqual(self.store.all(), profiles)
        result = recovery.SnapshotCopies(self.store, busy=self.no_donor_scan).resume(copy_id)
        self.assert_sources(result, cache=1, existing=1)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual((folder / "mods/a.jar").read_bytes(), MOD_A)
        self.assertEqual((folder / "mods/b.jar").read_bytes(), MOD_B)
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertEqual(len(self.store.all()), len(profiles) + 1)
        self.assertFalse(missing.exists())

    def test_complete_projected_config_resumes_without_any_source(self):
        runtime = dict(execution_neoforge.RUNTIME)
        snapshot = self.fixture.capture({}, config=SEED, runtime=runtime)
        missing, = self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({execution_configs.CONFIG_PATH: SEED + b"# private donor note\n"},
                                         runtime=runtime)
        copy_id, folder = self.crash(snapshot)
        expected = execution_configs.project(SEED)
        self.assertEqual((folder / execution_configs.CONFIG_PATH).read_bytes(), expected)
        (donor / execution_configs.CONFIG_PATH).unlink()
        result = recovery.SnapshotCopies(self.store, busy=self.no_donor_scan).resume(copy_id)
        self.assert_sources(result, existing=1)
        self.assertEqual((folder / execution_configs.CONFIG_PATH).read_bytes(), expected)
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertFalse(missing.exists())

    def test_partial_local_copy_resumes_from_reverified_local_bytes(self):
        snapshot = self.fixture.capture()
        missing, = self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/renamed.jar": MOD_A})
        source = donor / "mods/renamed.jar"
        copy_id, folder = self.crash(snapshot, boundary="partial-donor", donor_file=source)
        target = folder / "mods/required.jar"
        self.assertEqual(target.read_bytes(), MOD_A[:113])
        result = recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assert_sources(result, local=1)
        self.assertEqual(target.read_bytes(), MOD_A)
        self.assertEqual(source.read_bytes(), MOD_A)
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(target.stat(), source.stat()))
        self.assertFalse(missing.exists())

    def test_discard_does_not_search_donors_to_authorize_partial_file_deletion(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/renamed.jar": MOD_A})
        source = donor / "mods/renamed.jar"
        profiles, donor_before = self.store.all(), self.fixture.tree(donor)
        copy_id, folder = self.crash(snapshot, boundary="partial-donor", donor_file=source)
        target = folder / "mods/required.jar"
        before = target.read_bytes()
        read = run_manifest._read_file

        def no_donor_reads(path, **kwargs):
            self.assertFalse(Path(path).is_relative_to(donor), "Cleanup read a donor to authorize deletion")
            return read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=no_donor_reads):
            result = recovery.SnapshotCopies(self.store, busy=self.no_donor_scan).discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["retained"], result)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.fixture.tree(donor), donor_before)
        self.assertEqual(self.store.all(), profiles)

    def test_modified_partial_output_is_not_overwritten_using_a_valid_donor(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/renamed.jar": MOD_A})
        source = donor / "mods/renamed.jar"
        profiles = self.store.all()
        copy_id, folder = self.crash(snapshot, boundary="partial-donor", donor_file=source)
        target = folder / "mods/required.jar"
        before = b"X" + target.read_bytes()[1:]
        target.write_bytes(before)
        with self.assertRaises((OSError, ValueError)):
            recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(source.read_bytes(), MOD_A)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), self.fixture.active)


if __name__ == "__main__":
    unittest.main()
