"""Reject invented scope, world transitions and resource bytes in M1 evidence."""

import base64
from contextlib import chdir, contextmanager, redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from launcher import execution_revision, run_composition, run_effective_resources
from tools import verify_execution_m1_composition as verifier
from tools import verify_m2_current_comparison as current_verifier


def phases(slot=0, pid=12345):
    result = []
    for index, name in enumerate(verifier.PHASES, 1):
        command = "say M1_" + verifier.LABELS[index - 1] + "_" + str(slot)
        closed = index == 6
        result.append({"schema": 1, "index": index, "phase": name, "pid": pid,
            "worldSessionId": None if closed else ("b" if index == 7 else "a") * 32,
            "appliedGeneration": verifier.GENERATIONS[index - 1],
            "worldState": "closed" if closed else "open", "appliedStatus": "unavailable" if closed else "applied",
            "effectiveStatus": "observed" if index in (1, 2, 5, 7) else "unavailable",
            "serverConfigStatus": "unavailable" if closed else "observed",
            "functionCommands": [command], "sourceSha256": hashlib.sha256((command + "\n").encode("ascii")).hexdigest(),
            "supplierCalls": 1, "successfulLoads": verifier.LOADS[index - 1], "scope": dict(verifier.JAVA_SCOPE)})
    return result


def result(slot=0, pid=12345):
    return {"schema": 1, "status": "passed", "scope": dict(verifier.JAVA_SCOPE), "phase": "finished", "pid": pid,
        "phases": phases(slot, pid), "successfulLoads": 4, "originalSupplierCalls": 4, "earlyCandidates": 0,
        "discoveredMods": 2, "officialNeoForgeAT": True, "actualResourceLoadCompletion": True,
        "automaticEffectiveCapture": True,
        "actualCompiledFunctions": [["say M1_" + name + "_" + str(slot)] for name in ("INITIAL", "RELOAD", "RECOVERED", "REOPENED")],
        "sameCapturedServerManagers": True, "productionReceiptWriters": True, "supportsControlledHeartbeatPause": True,
        "liveWorldAcceptance": "NOT_RUN",
        "diagnostics": {"world": {"started": True, "producerBound": True, "resourcesEnabled": True,
                                  "effectiveResourcesEnabled": True, "dynamicResourcesEnabled": True, "disabled": False,
                                  "successfulLoads": 4, "failedLoads": 0, "cancelledLoads": 0},
                        "scripts": {"started": True, "disabled": False, "authenticatedWorldCallbacks": 12, "selected": 3}}}


def catalog(phase):
    payload = (phase["functionCommands"][0] + "\n").encode("ascii")
    digest, size = hashlib.sha256(payload).hexdigest(), len(payload)
    key = "blockharbor_m1:function/probe.mcfunction"
    preimage = ("BlockHarborCapturedKubeJS/1\n" + verifier.script_consumer.KUBEJS["sha256"]
                + "\ndev/latvian/mods/kubejs/script/data/VirtualDataPack\n"
                + key + "\t" + str(size) + "\t" + digest + "\n")
    member = {"provider": 0, "sha256": digest, "size": size}
    value = {"format": run_effective_resources.FORMAT, "policy": run_effective_resources.POLICY,
        "providers": [{"kind": "captured-kubejs", "digest": hashlib.sha256(preimage.encode("ascii")).hexdigest()}],
        "resources": [{"key": key, "stack": [member], "winner": member}],
        "containers": [{"sha256": digest, "size": size}],
        "blobs": [{"sha256": digest, "size": size, "containerSha256": digest, "offset": 0}]}
    receipt = {"status": "observed", "digest": hashlib.sha256(execution_revision._canonical(value) + b"\n").hexdigest(),
               "resourceCount": 1, "stackCount": 1, "providerCount": 1, "unknownProviders": 0}
    return {"catalog": value, "containers": {digest: base64.b64encode(payload).decode("ascii")}}, receipt


def heartbeat_samples():
    composition = {"status": "complete", "sequence": 10, "digest": "a" * 64,
        "generations": {"scripts": 7, "sharedConfigs": 6, "serverConfig": 1, "worldResources": 1},
        "components": {name: "observed" for name in run_composition.COMPONENTS}, "reasons": []}
    before = {"state": "open", "worldSessionId": "a" * 32, "composition": composition,
              "appliedResources": {"generation": 1, "effectiveResources": {"status": "observed", "digest": "c" * 64}},
              "serverConfig": {"status": "observed", "generation": 1, "digest": "d" * 64}}
    after = copy.deepcopy(before)
    after["composition"].update(sequence=12, digest="b" * 64)
    after["composition"]["generations"]["scripts"] = 9
    expired = {"state": "unavailable", "worldSessionId": None, "composition": run_composition.unavailable()}
    scripts_before = {"generation": 7, "sequence": 22, "scopes": {"server": {"generation": 1, "digest": "e" * 64}},
                      "worldBinding": {"worldSessionId": "a" * 32, "resourceGeneration": 1}}
    scripts_after = {**copy.deepcopy(scripts_before), "generation": 9, "sequence": 30}
    return before, expired, after, scripts_before, scripts_after


class M1CompositionEvidenceTests(unittest.TestCase):
    def test_genuine_checkpoint_publisher_keeps_held_previous_and_rejects_duplicate(self):
        java = shutil.which("java")
        self.assertIsNotNone(java, "Validation supplies the pinned full JDK")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); classes = root / "classes"; classes.mkdir()
            driver = root / "CheckpointPublicationProbe.java"
            driver.write_text('''package blockharbor.m1fixture;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileAlreadyExistsException;
import java.nio.file.Path;
public final class CheckpointPublicationProbe {
    public static void main(String[] args) throws Exception {
        try { CheckpointFiles.writeNew(Path.of(args[0]), args[1].getBytes(StandardCharsets.UTF_8)); }
        catch (FileAlreadyExistsException duplicate) { System.out.println("duplicate"); System.exit(23); }
    }
}
''', encoding="utf-8")
            helper = verifier.FIXTURE / "blockharbor/m1fixture/CheckpointFiles.java"
            verifier.config_builder.compile_sources(java, [helper, driver], classes)
            def publish(path, raw):
                return subprocess.run([java, "-cp", str(classes), "blockharbor.m1fixture.CheckpointPublicationProbe",
                                       str(path), raw.decode("utf-8")], capture_output=True, timeout=15, check=False)
            first, second = (verifier._phase_path(root, index) for index in (1, 2))
            old, new = b'{"index":1}\n', b'{"index":2}\n'
            initial = publish(first, old)
            self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
            with first.open("rb") as held:
                advanced = publish(second, new)
                self.assertEqual(advanced.returncode, 0, advanced.stdout + advanced.stderr)
                self.assertEqual(held.read(), old)
                self.assertEqual(second.read_bytes(), new)
                with second.open("rb") as existing:
                    duplicate = publish(second, b'{"index":999}\n')
                    self.assertEqual(duplicate.returncode, 23, duplicate.stdout + duplicate.stderr)
                    self.assertEqual(duplicate.stdout.strip(), b"duplicate")
                    self.assertEqual(existing.read(), new)
            self.assertEqual(first.read_bytes(), old)
            self.assertEqual(second.read_bytes(), new)
            self.assertFalse(second.with_name(second.name + ".tmp").exists())

    def test_both_phase_readers_reject_first_present_wrong_index_or_pid_without_retry(self):
        for use_current in (False, True):
            for change in ({"index": 2}, {"pid": 54321}):
                with self.subTest(current=use_current, change=change), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    value = {**phases()[0], **change}
                    verifier._phase_path(root, 1).write_text(json.dumps(value), encoding="utf-8")
                    prepared = {"root": root, "stateRoot": root, "slot": 0, "phases": [],
                                "child": SimpleNamespace(pid=12345, poll=lambda: None)}
                    with mock.patch.object(verifier.worlds, "WorldObservations", return_value=object()), \
                         mock.patch.object(verifier.time, "sleep", side_effect=RuntimeError("Invalid checkpoint was retried")) as slept:
                        with self.assertRaises(AssertionError):
                            if use_current:
                                current_verifier._wait_phase(prepared, 1)
                            else:
                                verifier._drive([prepared])
                        slept.assert_not_called()
                    self.assertEqual(prepared["phases"], [])
        for index in (True, 0, 8, "1"):
            with self.subTest(index=index), self.assertRaises(AssertionError):
                verifier._phase_path(Path("owned"), index)

    def test_phase_reader_never_falls_back_to_old_mutable_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "m1-phase.json").write_text(json.dumps(phases()[1]), encoding="utf-8")
            verifier._phase_path(root, 1).write_text(json.dumps(phases()[0]), encoding="utf-8")
            prepared = {"root": root, "phases": [phases()[0]], "child": SimpleNamespace(pid=12345, poll=lambda: None)}
            with mock.patch.object(verifier.time, "monotonic", side_effect=(0, .1, 2)), \
                 mock.patch.object(verifier.time, "sleep"), mock.patch.object(verifier, "_json") as read:
                with self.assertRaises(TimeoutError):
                    current_verifier._wait_phase(prepared, 2, timeout=1)
                read.assert_not_called()
            self.assertEqual(len(prepared["phases"]), 1)

    def test_live_json_uses_one_shared_snapshot_and_keeps_bounds_and_invalidity_strict(self):
        for raw, error in ((b"{invalid", json.JSONDecodeError),
                           (b" " * (verifier.MAX_JSON_BYTES + 1), ValueError)):
            with self.subTest(error=error):
                stream = io.BytesIO(raw)
                read = mock.Mock(wraps=stream.read)
                stream.read = read
                with mock.patch.object(verifier.sessions, "_record_reader", return_value=stream) as opened, \
                     mock.patch.object(Path, "read_bytes", side_effect=AssertionError("ordinary live-file handle")), \
                     self.assertRaises(error):
                    verifier._json(Path("owned-live-receipt.json"))
                opened.assert_called_once()
                read.assert_called_once_with(verifier.MAX_JSON_BYTES + 1)

    def test_held_live_snapshot_returns_old_json_while_new_record_is_published(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            verifier.sessions.atomic_json(path, {"sequence": 1})
            original = verifier.sessions._record_reader
            @contextmanager
            def replace_while_opened(value):
                with original(value) as stream:
                    verifier.sessions.atomic_json(path, {"sequence": 2})
                    yield stream
            with mock.patch.object(verifier.sessions, "_record_reader", side_effect=replace_while_opened):
                self.assertEqual(verifier._json(path), {"sequence": 1})
            self.assertEqual(verifier._json(path), {"sequence": 2})

    @unittest.skipUnless(os.name == "nt", "Native Windows Python/selected-writer publication sharing")
    def test_native_selected_writer_recovers_after_python_snapshots_and_rejects_terminal_faults(self):
        java = shutil.which("java")
        self.assertIsNotNone(java, "Windows validation supplies the pinned full JDK")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            classes = base / "classes"; classes.mkdir()
            source = verifier.ROOT / "java/execution_config_agent/test/blockharbor/execution/config/bridge/SelectedConfigPublicationHarness.java"
            artifact = verifier.config_builder.ARTIFACT
            verifier.config_builder.compile_sources(java, [source], classes, artifact)
            classpath = os.pathsep.join((str(classes), str(artifact)))
            original = verifier.sessions._record_reader
            cases = (("ordinary", "recover", lambda path: path.open("rb")),
                     ("shared", "recover", original), ("persistent", "persistent", original),
                     ("tamper", "tamper", original))
            for label, mode, opener in cases:
                with self.subTest(case=label):
                    root = base / label; root.mkdir()
                    log = root / "child.log"
                    with log.open("wb") as stream:
                        child = subprocess.Popen([java, "-cp", classpath,
                            "blockharbor.execution.config.bridge.SelectedConfigPublicationHarness", str(root), mode],
                            stdout=stream, stderr=subprocess.STDOUT)
                        def wait_marker(name):
                            deadline = time.monotonic() + 10
                            while not (root / name).is_dir() and time.monotonic() < deadline:
                                self.assertIsNone(child.poll(), log.read_text(encoding="utf-8", errors="replace"))
                                time.sleep(0.005)
                            self.assertTrue((root / name).is_dir(), "Missing actual writer handshake: " + name)
                        try:
                            wait_marker("ready")
                            receipt = root / "selected.receipt"
                            with opener(receipt) as held:
                                (root / "start").mkdir()
                                wait_marker("refused")
                                self.assertEqual(held.read(), b'{"sequence":1}')
                                if mode == "tamper":
                                    # Only controlled test setup waits for a brief native read guard.
                                    # No invalid result or semantic receipt is retried.
                                    deadline = time.monotonic() + 0.5
                                    while True:
                                        self.assertIsNone(child.poll(), "Writer ended before controlled mutation")
                                        try:
                                            (root / "selected.receipt.tmp").write_bytes(b"foreign-owned-by-test")
                                            break
                                        except PermissionError:
                                            if time.monotonic() >= deadline:
                                                raise
                                            time.sleep(0.001)
                                if mode == "persistent":
                                    child.wait(timeout=10)
                            if mode != "persistent":
                                child.wait(timeout=10)
                            text = log.read_text(encoding="utf-8", errors="replace")
                            self.assertEqual(child.returncode, 0, text)
                            self.assertRegex(text.strip(), r"^PASS: actual selected publication " + mode + r"; refused=[1-9][0-9]*$")
                            self.assertEqual(verifier._json(receipt), {"sequence": 2 if mode == "recover" else 1})
                            if mode == "recover":
                                self.assertFalse((root / "selected.receipt.tmp").exists())
                            else:
                                expected = b"foreign-owned-by-test" if mode == "tamper" else b'{"sequence":2}'
                                self.assertEqual((root / "selected.receipt.tmp").read_bytes(), expected)
                        finally:
                            if child.poll() is None:
                                child.kill(); child.wait(timeout=10)

    def test_failure_diagnostics_preserve_raw_bytes_and_reader_state_without_repolling(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = b'{"sequence":17,"state":"ready"}\n'
            for relative in (verifier.world_route.REPORT, verifier.selected_configs.RECEIPT):
                path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
            (root / verifier.scripts.RECEIPT).write_bytes(b"not-json")
            log = root / "jvm.log"; log.write_bytes(b"prefix" + b"z" * verifier.MAX_FAILURE_LOG_BYTES + b"tail")
            active = {"runId": "a" * 32, "profile": "b" * 32, "slot": 0, "session": "c" * 32,
                      "process": {"pid": 101, "birth": "123"}}
            reader = SimpleNamespace(sequence=17, generation=7, registry_generation=3, live=False,
                                     rejected=True, needs_baseline=False, last_advance=20)
            reader.read = mock.Mock(side_effect=AssertionError("Do not repoll failed evidence"))
            progress = SimpleNamespace(sequence=19, confirmed=True, needs_baseline=False, invalid=False)
            key = verifier.worlds._key(active)
            observer = SimpleNamespace(_bindings={key: SimpleNamespace(config_reader=reader)}, _progress={key: progress})
            prepared = {"root": root, "log": log, "slot": 0, "active": active, "phases": phases()[:4],
                        "_diagnosticObserver": observer}
            with mock.patch.object(verifier.time, "monotonic", return_value=28):
                result = verifier._failure_diagnostics([prepared])[0]
            self.assertEqual(result["scope"], "failure-only-owned-fixture-diagnostics")
            self.assertTrue(result["readers"]["configs"]["rejected"])
            self.assertEqual(result["readers"]["configs"]["lastAdvanceAgeSeconds"], 8)
            self.assertTrue(result["readers"]["world"]["confirmed"])
            self.assertEqual(base64.b64decode(result["receipts"]["configs"]["rawBase64"]), raw)
            self.assertEqual(result["receipts"]["configs"]["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(result["receipts"]["scripts"]["status"], "invalid-json")
            self.assertEqual(result["logTail"]["size"], verifier.MAX_FAILURE_LOG_BYTES)
            self.assertTrue(result["logTail"]["text"].endswith("tail"))
            reader.read.assert_not_called()
            self.assertTrue(reader.rejected)
            self.assertEqual(reader.sequence, 17)

    def test_unavailable_failure_diagnostics_never_replace_the_original_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result = verifier._failure_diagnostics([{"root": Path(directory), "slot": 0, "phases": []}])[0]
            self.assertEqual(result["readerError"], "KeyError")
            self.assertEqual(result["logError"], "KeyError")
            self.assertTrue(all(value["status"] == "unreadable" for value in result["receipts"].values()))

    def test_exact_live_phase_sequence_and_clean_final_result(self):
        for slot in (0, 1):
            value = result(slot)
            for index, phase in enumerate(value["phases"], 1):
                self.assertIs(verifier._phase(phase, index, slot, 12345, value["phases"][:index - 1]), phase)
            self.assertIs(verifier._result(value, slot, 12345, value["phases"]), value)

    def test_boolean_cannot_stand_in_for_checkpoint_integer(self):
        for name in ("schema", "index", "pid", "appliedGeneration", "supplierCalls", "successfulLoads"):
            with self.subTest(field=name):
                value = phases(pid=1)[0]
                value[name] = True
                with self.assertRaises(AssertionError):
                    verifier._phase(value, 1, 0, 1, [])

    def test_integer_cannot_stand_in_for_scope_boolean(self):
        for name, flag in verifier.JAVA_SCOPE.items():
            with self.subTest(field=name):
                value = phases()[0]
                value["scope"][name] = int(flag)
                with self.assertRaises(AssertionError):
                    verifier._phase(value, 1, 0, 12345, [])

    def test_scope_and_phase_fields_cannot_expand_gameplay_claim(self):
        for change in (lambda value: value["scope"].update(worldOpened=True),
                       lambda value: value["scope"].update(stockPluginDiscovery=True),
                       lambda value: value.update(gameplayPassed=True)):
            value = phases()[0]
            change(value)
            with self.assertRaises(AssertionError):
                verifier._phase(value, 1, 0, 12345, [])

    def test_mutation_and_revert_cannot_recover_without_new_manager(self):
        values = phases()
        for index in (3, 4):
            with self.subTest(phase=index):
                value = copy.deepcopy(values[index - 1])
                value["effectiveStatus"] = "observed"
                with self.assertRaises(AssertionError):
                    verifier._phase(value, index, 0, 12345, values[:index - 1])

    def test_closed_and_reopened_worlds_cannot_reuse_old_binding(self):
        values = phases()
        for index in (2, 6, 7):
            with self.subTest(phase=index):
                value = copy.deepcopy(values[index - 1])
                value["worldSessionId"] = "c" * 32 if index == 2 else "a" * 32
                with self.assertRaises(AssertionError):
                    verifier._phase(value, index, 0, 12345, values[:index - 1])

    def test_wrong_process_slot_and_missing_predecessor_fail(self):
        values = phases()
        for index, slot, pid, previous in ((1, 1, 12345, []), (1, 0, 12346, []), (2, 0, 12345, [])):
            with self.subTest(index=index, slot=slot, pid=pid):
                with self.assertRaises(AssertionError):
                    verifier._phase(values[index - 1], index, slot, pid, previous)

    def test_final_result_requires_exact_fields_and_typed_flags(self):
        for change in (lambda value: value.update(schema=True),
                       lambda value: value.update(officialNeoForgeAT=1),
                       lambda value: value.update(supportsControlledHeartbeatPause=1),
                       lambda value: value.pop("supportsControlledHeartbeatPause"),
                       lambda value: value.update(earlyCandidates=False),
                       lambda value: value.update(gameplayPassed=True)):
            value = result()
            change(value)
            with self.assertRaises(AssertionError):
                verifier._result(value, 0, 12345, phases())

    def test_final_result_cannot_replace_observed_phases_or_commands(self):
        for change in (lambda value: value["phases"][3].update(appliedGeneration=3),
                       lambda value: value["actualCompiledFunctions"][0].append("say EXTRA"),
                       lambda value: value.update(originalSupplierCalls=5)):
            value = result()
            change(value)
            with self.assertRaises(AssertionError):
                verifier._result(value, 0, 12345, phases())

    def test_final_result_rejects_disabled_or_missing_original_authority(self):
        for group, name, changed in (("world", "dynamicResourcesEnabled", False),
                                     ("world", "failedLoads", False),
                                     ("scripts", "authenticatedWorldCallbacks", 0),
                                     ("scripts", "selected", 2)):
            with self.subTest(group=group, field=name):
                value = result()
                value["diagnostics"][group][name] = changed
                with self.assertRaises(AssertionError):
                    verifier._result(value, 0, 12345, phases())

    def test_catalog_recomputes_actual_semantic_bytes_and_provider(self):
        for index in (1, 2, 5, 7):
            phase = phases()[index - 1]
            value, receipt = catalog(phase)
            self.assertIs(verifier._catalog_data(value, receipt, phase), value)

    def test_different_consumer_bytes_or_rebased_provider_are_rejected(self):
        phase = phases()[0]
        value, receipt = catalog(phase)
        with self.assertRaises(AssertionError):
            verifier._catalog_data(value, receipt, phases(1)[0])
        value["catalog"]["providers"][0]["digest"] = "c" * 64
        receipt["digest"] = hashlib.sha256(execution_revision._canonical(value["catalog"]) + b"\n").hexdigest()
        with self.assertRaises(AssertionError):
            verifier._catalog_data(value, receipt, phase)

    def test_missing_corrupt_or_unreferenced_carrier_is_rejected(self):
        phase = phases()[0]
        for change in (lambda value: value["containers"].clear(),
                       lambda value: value["containers"].update({phase["sourceSha256"]: base64.b64encode(b"CHANGED").decode("ascii")}),
                       lambda value: value["containers"].update({"b" * 64: ""})):
            value, receipt = catalog(phase)
            change(value)
            with self.assertRaises(AssertionError):
                verifier._catalog_data(value, receipt, phase)

    def test_ttl_recovery_records_exact_generation_change_and_unchanged_consumers(self):
        samples = heartbeat_samples()
        value = verifier._resume_evidence(*samples)
        self.assertIs(value["before"], samples[0])
        self.assertIs(value["after"], samples[2])
        self.assertEqual(value["before"]["composition"]["generations"]["scripts"], 7)
        self.assertEqual(value["after"]["composition"]["generations"]["scripts"], 9)

    def test_ttl_recovery_cannot_hide_world_resource_or_other_component_changes(self):
        for change in (lambda values: values[2].update(worldSessionId="f" * 32),
                       lambda values: values[2]["appliedResources"]["effectiveResources"].update(digest="f" * 64),
                       lambda values: values[2]["composition"]["generations"].update(sharedConfigs=7),
                       lambda values: values[2]["composition"].update(sequence=10),
                       lambda values: values[1].update(state="open")):
            values = heartbeat_samples()
            change(values)
            with self.assertRaises(AssertionError):
                verifier._resume_evidence(*values)

    def test_ttl_recovery_cannot_hide_script_content_or_generation_drift(self):
        for change in (lambda values: values[4]["scopes"]["server"].update(digest="f" * 64),
                       lambda values: values[4]["worldBinding"].update(resourceGeneration=2),
                       lambda values: values[2]["composition"]["generations"].update(scripts=True),
                       lambda values: values[2]["composition"].update(digest="a" * 64),
                       lambda values: values[4].update(generation=7)):
            values = heartbeat_samples()
            change(values)
            with self.assertRaises(AssertionError):
                verifier._resume_evidence(*values)


class M1CompositionCliTests(unittest.TestCase):
    @staticmethod
    def jdk(root, name):
        java = root / name / "bin" / ("java.exe" if os.name == "nt" else "java")
        java.parent.mkdir(parents=True)
        java.write_bytes(b"CLI executable selection fixture\n")
        java.chmod(0o755)
        return java

    def test_default_and_bare_java_select_path_executable_over_source_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            executable = self.jdk(root, "PATH JDK")
            project = root / "project"
            (project / "java").mkdir(parents=True)
            for arguments in ([], ["--java", "java"]):
                with self.subTest(arguments=arguments), chdir(project), \
                        mock.patch.dict(os.environ, {"PATH": str(executable.parent), "PATHEXT": ".EXE"}), \
                        mock.patch("sys.argv", ["verify_execution_m1_composition.py", *arguments]), \
                        mock.patch.object(verifier, "verify", return_value={"status": "passed", "checks": []}) as verify, \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(verifier.main(), 0)
                    selected = Path(verify.call_args.args[0]).resolve(strict=True)
                    self.assertEqual(selected, executable)
                    self.assertTrue(selected.is_file())
                    self.assertNotEqual(selected, project / "java")

    def test_explicit_jdk_path_is_preserved_when_path_has_another_java(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path_java = self.jdk(root, "PATH JDK")
            selected_java = self.jdk(root, "Selected JDK")
            with mock.patch.dict(os.environ, {"PATH": str(path_java.parent), "PATHEXT": ".EXE"}), \
                    mock.patch("sys.argv", ["verify_execution_m1_composition.py", "--java", str(selected_java)]), \
                    mock.patch.object(verifier, "verify", return_value={"status": "passed", "checks": []}) as verify, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(verifier.main(), 0)
                self.assertEqual(Path(verify.call_args.args[0]).resolve(strict=True), selected_java)

    def test_missing_jdk_fails_before_preparing_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "java").mkdir()
            errors = io.StringIO()
            with chdir(root), mock.patch.dict(os.environ, {"PATH": str(root), "PATHEXT": ".EXE"}), \
                    mock.patch("sys.argv", ["verify_execution_m1_composition.py"]), \
                    mock.patch.object(verifier, "verify") as verify, redirect_stderr(errors):
                with self.assertRaises(SystemExit) as raised:
                    verifier.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("A full JDK 21 is required", errors.getvalue())
                verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
