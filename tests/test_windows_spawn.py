"""Ownership-before-resume, explicit rollback outcomes and native ABI checks."""

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import windows_spawn as spawn


class FakeApi:
    def __init__(self):
        self.events = []
        self.fail = {}
        self.next_handle = 300
        self.handles = set()
        self.child = False
        self.dead = False
        self.kill_flag = False
        self.terminate_works = True
        self.job_close_works = True
        self.exit = 1

    def event(self, name, *values):
        self.events.append((name, *values))
        error = self.fail.get(name)
        if error is not None:
            raise error

    def job(self):
        self.event("job")
        self.handles.add(10)
        return 10

    def kill_on_close(self, job, enabled):
        self.event("protect" if enabled else "release", job)
        self.kill_flag = enabled

    def stdio(self, stderr):
        self.event("stdio", stderr)
        self.handles.update({11, 12, 13})
        return [11, 12, 13]

    def attributes(self, job, handles):
        self.event("attributes", job, tuple(handles))
        return "attributes"

    def delete_attributes(self, value):
        self.event("delete-attributes", value)

    def create_process(self, command, cwd, environment, handles, attributes):
        self.event("create", command, cwd, environment, tuple(handles), attributes)
        self.child = True
        self.handles.update({20, 21})
        return 20, 21, 1234

    def identity(self, handle, pid):
        self.event("identity", handle, pid)
        return {"pid": pid, "birth": "123456789"}

    def resume(self, handle):
        self.event("resume", handle)

    def duplicate(self, handle, *, inherit=False):
        self.event("duplicate", handle, inherit)
        assert handle in self.handles
        self.next_handle += 1
        self.handles.add(self.next_handle)
        return self.next_handle

    def close(self, handle):
        self.event("close", handle)
        self.handles.remove(handle)
        if handle == 10 and self.child and self.kill_flag and self.job_close_works:
            self.dead = True

    def wait(self, handle, milliseconds):
        self.event("wait", handle, milliseconds)
        return self.dead

    def exit_code(self, handle):
        self.event("exit-code", handle)
        assert self.dead, "An unsignaled process must not be classified by exit code 259"
        return self.exit

    def terminate(self, handle):
        self.event("terminate", handle)
        if self.terminate_works:
            self.dead = True


class WindowsSpawnTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.enterContext(patch.object(spawn, "_get_api", return_value=self.api))
        self.command = [r"C:\Program Files\Java\javaw.exe", "space value", 'quote"value', "тест\\"]
        self.env = {"SystemRoot": r"C:\Windows", "PATH": "C:\\工具\\bin", "BH_TEST": "ёж=да"}

    def prepare(self, **kwargs):
        return spawn.prepare(self.command, cwd=r"C:\Мир игрока", env=self.env,
                             stderr=subprocess.DEVNULL, **kwargs)

    def names(self):
        return [row[0] for row in self.api.events]

    def fail_start(self, prepared=None, *, bind=lambda _: True, checkpoint=None):
        with prepared or self.prepare() as prepared:
            with self.assertRaises(spawn.SpawnFailure) as caught:
                prepared.start(bind=bind, _checkpoint=checkpoint)
        return caught.exception

    def test_identity_is_durable_before_resume_and_job_release(self):
        phases = []

        def bind(process):
            self.assertEqual(process.identity, {"pid": 1234, "birth": "123456789"})
            self.assertNotIn("resume", self.names())
            self.api.event("bound-write")
            return True

        def checkpoint(name, process):
            phases.append(name)
            if name == "before-create":
                self.assertIsNone(process)
            if name == "created":
                self.assertEqual(process.pid, 1234)
                self.assertIsNone(process.identity)

        with self.prepare() as prepared:
            self.assertNotIn("create", self.names())
            process = prepared.start(bind=bind, _checkpoint=checkpoint)
        self.addCleanup(process.close)
        self.assertEqual(phases, ["before-create", "created", "identified", "bound", "resumed", "released"])
        names = self.names()
        self.assertLess(names.index("bound-write"), names.index("resume"))
        self.assertLess(names.index("resume"), names.index("release"))
        self.assertFalse(self.api.dead)
        self.assertEqual(self.api.handles, {20})
        self.assertNotIn("terminate", names)

    def test_command_environment_cwd_and_standard_handles_are_preserved(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        create = next(row for row in self.api.events if row[0] == "create")
        self.assertEqual(create[1], subprocess.list2cmdline(self.command))
        self.assertEqual(create[2], r"C:\Мир игрока")
        self.assertTrue(create[3].endswith("\0\0"))
        self.assertEqual(create[3][:-2].split("\0"), ["BH_TEST=ёж=да", "PATH=C:\\工具\\bin", "SystemRoot=C:\\Windows"])
        self.assertEqual(create[4], (11, 12, 13))
        self.assertNotIn(10, create[4])

    def test_bind_false_never_resumes_and_returns_confirmed_rollback(self):
        for response in (False, None, 1, "yes"):
            with self.subTest(response=response):
                self.api = FakeApi()
                with patch.object(spawn, "_get_api", return_value=self.api):
                    error = self.fail_start(bind=lambda _: response)
                self.assertTrue(error.cleanup_safe)
                self.assertEqual(error.process.poll(), 1)
                self.assertNotIn("resume", self.names())
                self.assertEqual(self.api.handles, set())

    def test_every_pre_release_checkpoint_failure_rolls_back_exact_child(self):
        for phase in ("before-create", "created", "identified", "bound", "resumed"):
            with self.subTest(phase=phase):
                self.api = FakeApi()

                def checkpoint(name, _):
                    if name == phase:
                        raise OSError("fixture fault")

                with patch.object(spawn, "_get_api", return_value=self.api):
                    error = self.fail_start(checkpoint=checkpoint)
                self.assertTrue(error.cleanup_safe)
                self.assertEqual(error.stage, phase)
                self.assertEqual(self.api.handles, set())
                if phase == "before-create":
                    self.assertIsNone(error.process)
                    self.assertFalse(self.api.child)
                else:
                    self.assertEqual(error.process.poll(), 1)

    def test_callback_failure_after_release_still_returns_live_process(self):
        def checkpoint(name, _):
            if name == "released":
                raise RuntimeError("optional finalizer failed")
        with self.prepare(_checkpoint=checkpoint) as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.assertIsNone(process.poll())
        self.assertFalse(self.api.dead)
        self.assertNotIn("terminate", self.names())

    def test_preallocated_python_owner_failure_cannot_lose_a_created_process(self):
        with patch.object(spawn, "Process", side_effect=MemoryError("fixture allocation")):
            error = self.fail_start()
        self.assertTrue(error.cleanup_safe)
        self.assertIsNone(error.process)
        self.assertNotIn("create", self.names())
        self.assertEqual(self.api.handles, set())

    def test_job_close_error_after_release_cannot_hide_live_process(self):
        original = self.api.close

        def close(handle):
            if handle == 10:
                raise OSError("fixture close error")
            return original(handle)

        self.api.close = close
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.assertIsNone(process.poll())
        self.assertFalse(self.api.dead)
        self.api.close = original
        self.api.close(10)

    def test_birth_or_journal_failure_never_resumes(self):
        self.api.fail["identity"] = OSError("cannot get birth")
        error = self.fail_start()
        self.assertTrue(error.cleanup_safe)
        self.assertIsNone(error.process.identity)
        self.assertEqual(error.process.wait(), 1)
        self.assertNotIn("resume", self.names())

    def test_job_release_failure_is_failed_start_and_waits_for_rollback(self):
        self.api.fail["release"] = OSError("cannot clear temporary limit")
        error = self.fail_start()
        self.assertTrue(error.cleanup_safe)
        self.assertIn("resume", self.names())
        self.assertIn("terminate", self.names())
        self.assertEqual(error.process.returncode, 1)

    def test_uncertain_rollback_explicitly_forbids_file_cleanup(self):
        self.api.fail["release"] = OSError("release failed")
        self.api.terminate_works = self.api.job_close_works = False
        error = self.fail_start()
        self.addCleanup(error.process.close)
        self.assertFalse(error.cleanup_safe)
        self.assertIsNone(error.process.poll())
        self.assertEqual(error.process.identity["pid"], 1234)
        self.assertEqual(self.api.handles, {20})

    def test_termination_request_without_signaled_handle_does_not_prove_exit(self):
        self.api.fail["identity"] = OSError("birth failed")
        self.api.terminate_works = self.api.job_close_works = False
        error = self.fail_start()
        self.addCleanup(error.process.close)
        self.assertFalse(error.cleanup_safe)
        self.assertNotIn("exit-code", self.names())

    def test_create_false_and_unknown_creation_exception_are_distinguished(self):
        known = spawn._CreateProcessFailed("missing program")
        known.winerror = 2
        self.api.fail["create"] = known
        error = self.fail_start()
        self.assertTrue(error.cleanup_safe)
        self.assertEqual(error.winerror, 2)
        self.assertIsNone(error.process)
        self.api = FakeApi()
        self.api.fail["create"] = RuntimeError("unexpected failure during creation")
        with patch.object(spawn, "_get_api", return_value=self.api):
            error = self.fail_start()
        self.assertFalse(error.cleanup_safe)
        self.assertIsNone(error.process)

    def test_unsupported_capability_is_reported_before_any_child(self):
        self.api.fail["attributes"] = spawn.UnsupportedHandoff("fixture capability")
        with self.assertRaises(spawn.UnsupportedHandoff):
            self.prepare()
        self.assertFalse(self.api.child)
        self.assertEqual(self.api.handles, set())

    def test_prepare_io_failure_is_not_an_unsupported_fallback(self):
        self.api.fail["protect"] = OSError("job limit failed")
        with self.assertRaises(OSError):
            self.prepare()
        self.assertFalse(self.api.child)
        self.assertEqual(self.api.handles, set())

    def test_unused_prepare_context_closes_every_handle(self):
        with self.prepare():
            self.assertEqual(self.api.handles, {10, 11, 12, 13})
        self.assertEqual(self.api.handles, set())
        self.assertFalse(self.api.child)

    def test_prepare_is_one_shot(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
            self.addCleanup(process.close)
            with self.assertRaises(ValueError):
                prepared.start(bind=lambda _: True)
        self.assertEqual(self.names().count("create"), 1)

    def test_wait_uses_exact_handle_and_accepts_exit_code_259_after_signaled(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.api.exit = 259
        self.assertIsNone(process.poll())
        self.assertNotIn("exit-code", self.names())
        self.api.dead = True
        self.assertEqual(process.wait(timeout=1), 259)
        process.close()
        self.assertEqual(process.poll(), 259)
        self.assertEqual(process.wait(), 259)
        self.assertEqual(self.api.handles, set())

    def test_timeout_does_not_disclose_command_and_does_not_kill(self):
        self.command.append("secret-authentication-token")
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            process.wait(timeout=.125)
        self.assertNotIn("secret-authentication-token", str(caught.exception))
        self.assertNotIn("terminate", self.names())
        self.assertIn(125, [row[2] for row in self.api.events if row[0] == "wait"])

    def fail_borrowed_close(self):
        original = self.api.close

        def close(handle):
            original(handle)
            if handle >= 300:
                raise OSError("fixture borrowed handle finalizer failed")

        self.api.close = close

    def test_borrowed_close_failure_preserves_confirmed_exit_code(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        identity = dict(process.identity)
        self.fail_borrowed_close()
        self.api.dead, self.api.exit = True, 259
        self.assertEqual(process.wait(timeout=1), 259)
        self.assertEqual(process.returncode, 259)
        self.assertEqual(process.poll(), 259)
        self.assertEqual(process.identity, identity)
        self.assertEqual(self.api.handles, {20})

    def test_borrowed_close_failure_preserves_timeout_and_live_owner(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.fail_borrowed_close()
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=.125)
        self.assertIsNone(process.poll())
        self.assertIsNone(process.returncode)
        self.assertFalse(self.api.dead)
        self.assertNotIn("terminate", self.names())
        self.assertEqual(self.api.handles, {20})

    def test_borrowed_close_failure_preserves_successful_terminate(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.fail_borrowed_close()
        self.assertIsNone(process.terminate())
        # TerminateProcess is only a request. Exit is still established by
        # waiting on the owned process, never by cleanup of a duplicate.
        self.assertIsNone(process.returncode)
        self.assertEqual(process.wait(timeout=1), 1)
        self.assertEqual(process.poll(), 1)
        self.assertEqual(self.api.handles, {20})

    def test_close_live_process_only_closes_ownership_handle(self):
        with self.prepare() as prepared:
            process = prepared.start(bind=lambda _: True)
        process.close()
        process.close()
        self.assertFalse(self.api.dead)
        self.assertEqual(self.api.handles, set())
        with self.assertRaises(OSError):
            process.poll()

    def test_input_validation_precedes_resource_creation(self):
        invalid = [(["java", "bad\0arg"], self.env),
                   (["java"], {"BAD=KEY": "x"}),
                   (["java"], {"X": "x\0y"}),
                   (["java"], {"PATH": "a", "Path": "b"})]
        for command, env in invalid:
            with self.subTest(command=command, env=env), self.assertRaises(ValueError):
                spawn.prepare(command, cwd="C:\\", env=env, stderr=subprocess.DEVNULL)
        self.assertEqual(self.api.events, [])

    def test_windows_length_limit_counts_utf16_not_python_codepoints(self):
        self.assertLess(len("java " + "🧱" * 17000), 32767)
        with self.assertRaises(ValueError):
            spawn._command_line(["java", "🧱" * 17000])

    def test_unexpected_resume_counts_are_not_success(self):
        api = object.__new__(spawn._Win32)
        api.error = lambda: OSError("ResumeThread error")
        for count in (0, 2, 0xFFFFFFFF):
            with self.subTest(count=count), self.assertRaises(OSError):
                api.kernel = SimpleNamespace(ResumeThread=lambda _: count)
                api.resume(123)
        api.kernel = SimpleNamespace(ResumeThread=lambda _: 1)
        self.assertIsNone(api.resume(123))

    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "x64 ABI")
    def test_native_structures_use_fixed_windows_widths(self):
        for structure, size in ((spawn._StartupInfo, 104), (spawn._StartupInfoEx, 112),
                                (spawn._ProcessInformation, 24), (spawn._BasicJobLimits, 64),
                                (spawn._IoCounters, 48), (spawn._JobLimits, 144)):
            self.assertEqual(ctypes.sizeof(structure), size, structure.__name__)
        self.assertEqual(spawn._StartupInfo.stdin.offset, 80)
        self.assertEqual(spawn._StartupInfoEx.attributes.offset, 104)
        self.assertEqual(spawn.CREATION_FLAGS, 0x08080404)


@unittest.skipUnless(os.name == "nt", "native Windows process API")
class NativeWindowsSpawnTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "Мир 玩家"
        self.root.mkdir()
        self.env = dict(os.environ, BH_HANDOFF_TEST="скин=海港")

    def test_native_child_receives_unicode_arguments_environment_cwd_and_stderr(self):
        result = self.root / "result.json"
        error_file = self.root / "stderr.txt"
        code = ("import json,os,sys;from pathlib import Path;"
                "Path(sys.argv[1]).write_text(json.dumps({'args':sys.argv[2:],'cwd':os.getcwd(),"
                "'env':os.environ['BH_HANDOFF_TEST'],'stdin':sys.stdin.read()},ensure_ascii=False),encoding='utf-8');"
                "sys.stderr.write('native stderr ok\\n')")
        arguments = ["argument space", 'quote"value', "trailing\\", "ключ🧱"]
        with error_file.open("wb", buffering=0) as stderr:
            prepared = spawn.prepare([sys.executable, "-c", code, str(result), *arguments],
                                     cwd=self.root, env=self.env, stderr=stderr)
        # The original stderr handle can close: only our explicit duplicate
        # is inherited. The job itself must never be in that inheritance list.
        with prepared:
            def bind(process):
                self.assertEqual(process.pid, process.identity["pid"])
                self.assertGreater(int(process.identity["birth"]), 0)
                self.assertFalse(result.exists())
                return True
            process = prepared.start(bind=bind)
        self.addCleanup(process.close)
        self.assertEqual(process.wait(timeout=10), 0)
        data = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(data, {"args": arguments, "cwd": str(self.root), "env": self.env["BH_HANDOFF_TEST"], "stdin": ""})
        self.assertIn("native stderr ok", error_file.read_text(encoding="utf-8"))

    def test_native_bind_failure_keeps_child_from_executing(self):
        marker = self.root / "should-not-exist"
        code = "from pathlib import Path;import sys;Path(sys.argv[1]).write_text('ran')"
        with spawn.prepare([sys.executable, "-c", code, str(marker)], cwd=self.root,
                           env=self.env, stderr=subprocess.DEVNULL) as prepared:
            with self.assertRaises(spawn.SpawnFailure) as caught:
                prepared.start(bind=lambda _: False)
        self.assertTrue(caught.exception.cleanup_safe)
        self.assertIsInstance(caught.exception.process.poll(), int)
        self.assertFalse(marker.exists())

    def test_native_exit_259_is_observed_as_finished(self):
        with spawn.prepare([sys.executable, "-c", "import os;os._exit(259)"], cwd=self.root,
                           env=self.env, stderr=subprocess.DEVNULL) as prepared:
            process = prepared.start(bind=lambda _: True)
        self.addCleanup(process.close)
        self.assertEqual(process.wait(timeout=10), 259)
        self.assertEqual(process.poll(), 259)

    def test_native_missing_program_has_confirmed_no_child(self):
        with spawn.prepare([str(self.root / "missing.exe")], cwd=self.root,
                           env=self.env, stderr=subprocess.DEVNULL) as prepared:
            with self.assertRaises(spawn.SpawnFailure) as caught:
                prepared.start(bind=lambda _: self.fail("No process should reach bind"))
        self.assertTrue(caught.exception.cleanup_safe)
        self.assertIsNone(caught.exception.process)
        self.assertIn(caught.exception.winerror, (2, 3))


if __name__ == "__main__":
    unittest.main()
