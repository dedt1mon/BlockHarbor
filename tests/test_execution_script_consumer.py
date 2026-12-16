"""Keep consumer workspaces independent and negative proofs strictly required."""

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_java, execution_revision
from tools import smoke_execution_runtime as runtime
from tools import verify_execution_script_consumer as consumer


class ScriptConsumerNegativeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def prepared(self, name):
        root = self.root / name
        root.mkdir()
        return {"root": root, "result": root / "result.json"}

    def invoke(self, prepared, case="wrong-module", *, exit_code=17, proof=None,
               provider=False, result=False, log="owned child cause\n", timeout=False):
        # This unit boundary models only the subprocess outcome. The genuine
        # JVM gate remains responsible for authenticating the actual refusal.
        def finish(command, **kwargs):
            self.assertEqual(kwargs["timeout"], 45)
            self.assertEqual(kwargs["cwd"], prepared["root"])
            self.assertEqual(kwargs["stderr"], consumer.subprocess.STDOUT)
            kwargs["stdout"].buffer.write(log.encode("utf-8"))
            if provider:
                (prepared["root"] / "consumer-provider-attempt").write_bytes(b"reached")
            if proof is not None:
                (prepared["root"] / "negative-proof.json").write_bytes(proof)
            if result:
                prepared["result"].write_bytes(b'{"status":"passed"}')
            if timeout:
                raise consumer.subprocess.TimeoutExpired(command, 45)
            return consumer.subprocess.CompletedProcess(command, exit_code)

        failure, value = None, None
        command = ["owned-java", "-javaagent:owned-script-fixture", "owned-main"]
        with patch.object(consumer, "_command", return_value=command) as make_command, \
                patch.object(consumer.subprocess, "run", side_effect=finish) as run:
            try:
                value = consumer._negative("owned-java", self.root, prepared, self.root / "classes",
                                           self.root / "report.json", case, duplicate=case == "duplicate-agent")
            except AssertionError as error:
                failure = error
        return value, failure, make_command, run

    def diagnostics(self, failure):
        self.assertIsInstance(failure, AssertionError)
        return json.loads(str(failure).split("\nnegativeDiagnostic=", 1)[1])

    def test_stale_output_is_refused_before_launch_and_preserved(self):
        markers = {"result.json": "resultPresent", "script-route.receipt.json": "receiptPresent",
                   "negative-proof.json": "proofPresent", "consumer-provider-attempt": "consumerReached",
                   "script-route.receipt.json.tmp": "temporaryReceiptPresent"}
        for index, (name, field) in enumerate(markers.items()):
            with self.subTest(marker=name):
                prepared = self.prepared("stale-" + str(index))
                path = prepared["root"] / name
                raw = b'{"originRejected":true}' if name == "negative-proof.json" else b"prior child output"
                path.write_bytes(raw)
                value, failure, make_command, run = self.invoke(prepared, proof=b'{"originRejected":true}')
                self.assertIsNone(value)
                self.assertIn("stale output", str(failure))
                diagnostic = self.diagnostics(failure)
                self.assertTrue(diagnostic["before"][field])
                self.assertEqual(diagnostic["after"], diagnostic["before"])
                self.assertFalse(diagnostic["launchAttempted"])
                self.assertFalse(diagnostic["logCaptured"])
                self.assertIsNone(diagnostic["exitCode"])
                self.assertEqual(path.read_bytes(), raw)
                make_command.assert_not_called()
                run.assert_not_called()

    def test_dangling_stale_proof_is_refused_without_following_or_deleting_it(self):
        prepared = self.prepared("dangling")
        proof = prepared["root"] / "negative-proof.json"
        try:
            proof.symlink_to(prepared["root"] / "missing-target")
        except (OSError, NotImplementedError):
            self.skipTest("This platform cannot create a test symlink")
        self.assertFalse(proof.exists())
        value, failure, make_command, run = self.invoke(prepared)
        self.assertIsNone(value)
        self.assertTrue(self.diagnostics(failure)["before"]["proofPresent"])
        self.assertTrue(proof.is_symlink())
        make_command.assert_not_called()
        run.assert_not_called()

    def test_arbitrary_nonzero_without_origin_proof_reports_child_cause_and_fails(self):
        prepared = self.prepared("missing-proof")
        child_log = "controlled bootstrap refusal before provider\n"
        value, failure, _command, run = self.invoke(prepared, log=child_log)
        self.assertIsNone(value)
        diagnostic = self.diagnostics(failure)
        self.assertEqual(diagnostic["case"], "wrong-module")
        self.assertEqual(diagnostic["exitCode"], 17)
        self.assertFalse(diagnostic["after"]["consumerReached"])
        self.assertFalse(diagnostic["after"]["proofPresent"])
        self.assertEqual(diagnostic["logTail"], child_log)
        self.assertEqual(diagnostic["logSize"], len(child_log.encode()))
        self.assertEqual(diagnostic["logSha256"], hashlib.sha256(child_log.encode()).hexdigest())
        self.assertIn("FileNotFoundError", str(failure))
        self.assertIn("controlled bootstrap refusal", str(failure))
        run.assert_called_once()

    def test_malformed_inexact_or_nonboolean_origin_proof_cannot_pass(self):
        invalid = (b"{", b"null", b"[]", b'{"originRejected":false}',
                   b'{"originRejected":1}', b'{"originRejected":true,"extra":true}')
        for case in ("foreign-provider", "wrong-module"):
            for index, raw in enumerate(invalid):
                with self.subTest(case=case, proof=raw):
                    prepared = self.prepared(case + "-invalid-" + str(index))
                    value, failure, _command, run = self.invoke(prepared, case, proof=raw, provider=True)
                    self.assertIsNone(value)
                    diagnostic = self.diagnostics(failure)
                    self.assertTrue(diagnostic["after"]["consumerReached"])
                    self.assertTrue(diagnostic["after"]["proofPresent"])
                    self.assertEqual(diagnostic["exitCode"], 17)
                    self.assertEqual(diagnostic["logTail"], "owned child cause\n")
                    self.assertEqual((prepared["root"] / "negative-proof.json").read_bytes(), raw)
                    run.assert_called_once()

    def test_exact_origin_proof_preserves_the_successful_refusal_dto(self):
        for case in ("foreign-provider", "wrong-module"):
            with self.subTest(case=case):
                prepared = self.prepared(case + "-exact")
                value, failure, make_command, run = self.invoke(prepared, case,
                    proof=b'{"originRejected":true}\n', provider=True)
                self.assertIsNone(failure)
                self.assertEqual(value, {"case": case, "refused": True, "exitCode": 17})
                self.assertEqual(make_command.call_args.args[-1], case)
                run.assert_called_once()

    def test_success_or_consumer_reach_cannot_be_relabelled_as_refusal(self):
        scenarios = (("wrong-module", {"exit_code": 0, "proof": b'{"originRejected":true}'}),
                     ("wrong-module", {"result": True, "proof": b'{"originRejected":true}'}),
                     ("corrupt-private", {"provider": True}),
                     ("duplicate-agent", {"provider": True}))
        for index, (case, kwargs) in enumerate(scenarios):
            with self.subTest(case=case, outcome=index):
                prepared = self.prepared("accepted-" + str(index))
                value, failure, _command, run = self.invoke(prepared, case, **kwargs)
                self.assertIsNone(value)
                diagnostic = self.diagnostics(failure)
                self.assertTrue(diagnostic["launchAttempted"])
                self.assertEqual(diagnostic["logTail"], "owned child cause\n")
                run.assert_called_once()

    def test_failure_tail_is_bounded_and_hash_covers_the_complete_child_log(self):
        child_log = "prefix-outside-tail\n" + "x" * 20000 + "\nexact child failure near end\n"
        prepared = self.prepared("bounded-log")
        value, failure, _command, run = self.invoke(prepared, log=child_log)
        self.assertIsNone(value)
        diagnostic = self.diagnostics(failure)
        self.assertEqual(diagnostic["logSize"], len(child_log.encode()))
        self.assertEqual(diagnostic["logSha256"], hashlib.sha256(child_log.encode()).hexdigest())
        self.assertEqual(diagnostic["logTailBytes"], 16384)
        self.assertEqual(diagnostic["logTail"], child_log[-16384:])
        self.assertNotIn("prefix-outside-tail", str(failure))
        self.assertIn("exact child failure near end", str(failure))
        run.assert_called_once()

    def test_timeout_remains_one_failed_attempt_with_diagnostics(self):
        prepared = self.prepared("timeout")
        value, failure, _command, run = self.invoke(prepared, timeout=True, log="child before deadline\n")
        self.assertIsNone(value)
        diagnostic = self.diagnostics(failure)
        self.assertIsNone(diagnostic["exitCode"])
        self.assertIn("TimeoutExpired", str(failure))
        self.assertEqual(diagnostic["logTail"], "child before deadline\n")
        run.assert_called_once()

    def test_each_negative_owns_a_pristine_lease_and_preserves_earlier_remnants(self):
        work, instance = self.root / "work", self.root / "instance"
        work.mkdir()
        instance.mkdir()
        pin = self.root / "owned-copy-input"
        pin.write_bytes(b"owned inert input for filesystem orchestration")
        names = set(consumer.common.BOOT) | set(consumer.common.LAYER) | {
            consumer.common.MODLAUNCHER, consumer.common.UNIVERSAL, consumer.common.SRG,
            consumer.common.EXTRA, consumer.common.PATCHED}
        upstream = {"paths": {name: pin for name in names}}
        engines = {consumer.KUBEJS["filename"]: pin, consumer.RHINO["filename"]: pin}
        cases = ("corrupt-private", "foreign-provider", "wrong-module", "duplicate-agent")
        seen = []
        markers = ("result.json", "script-route.receipt.json", "negative-proof.json",
                   "consumer-provider-attempt", "script-route.receipt.json.tmp")

        def negative(java, global_work, prepared, classes, output, case, *, duplicate):
            self.assertEqual(java, "unused-java")
            self.assertEqual(global_work, work)
            self.assertEqual(classes, work / "shared-classes")
            self.assertEqual(output, self.root / "report.json")
            self.assertEqual(case, cases[len(seen)])
            self.assertEqual(duplicate, case == "duplicate-agent")
            self.assertEqual(prepared["root"].parent.parent, work / ("n" + str(len(seen))))
            self.assertTrue(all(not os.path.lexists(prepared["root"] / name) for name in markers))
            for old_case, old in seen:
                for name in markers:
                    self.assertEqual((old["root"] / name).read_bytes(), old_case.encode())
            config = prepared["config"].read_text("ascii").splitlines()
            self.assertEqual(config[1], "run=" + "d" * 32)
            self.assertEqual(config[3], "slot=2")
            actual_sha = hashlib.sha256(prepared["private"].read_bytes()).hexdigest()
            declared_sha = config[-1].split("|")[-1]
            if case == "corrupt-private":
                self.assertNotEqual(actual_sha, declared_sha)
                self.assertEqual(prepared["private"].read_bytes(), b"var corrupt = true;")
            else:
                self.assertEqual(actual_sha, declared_sha)
            foreign = prepared["root"] / "foreign-KubeJS.jar"
            self.assertEqual(foreign.exists(), case == "foreign-provider")
            if foreign.exists():
                self.assertEqual(foreign.read_bytes(), pin.read_bytes())
            for name in markers:
                (prepared["root"] / name).write_bytes(case.encode())
            seen.append((case, prepared))
            return {"case": case, "refused": True, "exitCode": 17}

        with patch.object(consumer, "_negative", side_effect=negative) as attempt:
            result = consumer._negative_cases("unused-java", work, upstream, engines, pin, instance,
                                              work / "shared-classes", self.root / "report.json")
        self.assertEqual(result, [{"case": case, "refused": True, "exitCode": 17} for case in cases])
        self.assertEqual(attempt.call_count, 4)
        self.assertEqual(len({prepared["root"] for _case, prepared in seen}), 4)
        for case, prepared in seen:
            for name in markers:
                self.assertEqual((prepared["root"] / name).read_bytes(), case.encode())

    def test_all_negative_destinations_fit_the_existing_windows_utf16_path_policy(self):
        work, instance = self.root / "w", self.root / "instance"
        work.mkdir()
        instance.mkdir()
        pin = self.root / "owned-copy-input"
        pin.write_bytes(b"owned inert input for path-policy verification")
        names = set(consumer.common.BOOT) | set(consumer.common.LAYER) | {
            consumer.common.MODLAUNCHER, consumer.common.UNIVERSAL, consumer.common.SRG,
            consumer.common.EXTRA, consumer.common.PATCHED}
        upstream = {"paths": {name: pin for name in names}}
        engines = {consumer.KUBEJS["filename"]: pin, consumer.RHINO["filename"]: pin}
        prepared_cases = []

        def negative(java, global_work, prepared, classes, output, case, *, duplicate):
            prepared_cases.append((case, prepared))
            return {"case": case, "refused": True, "exitCode": 17}

        with patch.object(consumer, "_negative", side_effect=negative):
            consumer._negative_cases("unused-java", work, upstream, engines, pin, instance,
                                     work / "shared-classes", self.root / "report.json")
        self.assertEqual(len(prepared_cases), 4)
        # The actual fixture creates every destination using the pinned layout.
        # Only the pure production path policy is evaluated as Windows here;
        # this does not impersonate native Windows filesystem or JVM evidence.
        windows_root = PureWindowsPath(r"C:\Users\runneradmin\AppData\Local\Temp\bhs-4oa92b90\w")
        units = lambda value: len(str(value).encode("utf-16-le", "surrogatepass")) // 2
        self.assertEqual(units(windows_root), 54)
        mapped = []
        with patch.object(execution_revision, "_WINDOWS", True):
            for index, (case, prepared) in enumerate(prepared_cases):
                files = [path for path in prepared["root"].rglob("*") if path.is_file()]
                for library in (consumer.common.UNIVERSAL, consumer.common.SRG,
                                consumer.common.EXTRA, consumer.common.PATCHED):
                    self.assertIn(prepared["inputs"] / "l" / library, files)
                old_rejections = set()
                for path in files:
                    relative = path.relative_to(work)
                    self.assertEqual(relative.parts[0], "n" + str(index))
                    current = windows_root.joinpath(*relative.parts)
                    old = windows_root.joinpath("negative-" + case, *relative.parts[1:])
                    execution_revision._windows_file(current)
                    mapped.append(current)
                    self.assertLess(units(current), 260)
                    self.assertTrue(all(units(parent) < 248 for parent in current.parents))
                    try:
                        execution_revision._windows_file(old)
                    except execution_revision.UnsupportedExecutionRevision as error:
                        self.assertEqual(error.reason, "windows-path-length")
                        old_rejections.add(path)
                    if case == "corrupt-private" and path == prepared["inputs"] / "l" / consumer.common.SRG:
                        self.assertEqual((units(old), units(current)), (275, 253))
                    if case == "corrupt-private" and path == prepared["inputs"] / "l" / consumer.common.EXTRA:
                        self.assertEqual((units(old), units(current)), (277, 255))
                self.assertIn(prepared["inputs"] / "l" / consumer.common.SRG, old_rejections)
                self.assertIn(prepared["inputs"] / "l" / consumer.common.EXTRA, old_rejections)
            self.assertEqual(max(map(units, mapped)), 255)
            self.assertLessEqual(max(units(parent) for path in mapped for parent in path.parents), 215)
            longest = max(mapped, key=units)
            unicode_root = PureWindowsPath(str(windows_root) + "\U0001f680" * 3)
            unicode_path = unicode_root.joinpath(*longest.relative_to(windows_root).parts)
            self.assertLess(len(str(unicode_path)), 260)
            self.assertEqual(units(unicode_path), 261)
            with self.assertRaises(execution_revision.UnsupportedExecutionRevision) as rejected:
                execution_revision._windows_file(unicode_path)
            self.assertEqual(rejected.exception.reason, "windows-path-length")


class ScriptConsumerWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_sequential_windows_consumers_preserve_prior_runtime_and_clean_owned_images(self):
        # Use the actual strict managed-image builder with tiny, verified cached
        # bytes. A prior gate's shared image must neither be reused nor removed.
        parent = self.root / "TEMP"
        parent.mkdir()
        artifacts = self.root / "runtime-artifacts"
        artifacts.mkdir()
        raw = b"owned non-executable runtime fixture"
        sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        sha256 = hashlib.sha256(raw).hexdigest()
        (artifacts / sha256).write_bytes(raw)
        catalog = {"root": "runtime/java-runtime-delta/windows-x64/java-runtime-delta", "version": "owned-fixture",
                   "platform": "windows-x64", "manifest": "owned-fixture", "executable": "bin/java.exe",
                   "directories": ["bin"], "files": [{"path": "bin/java.exe", "size": len(raw),
                     "sha1": sha1, "sha256": sha256,
                     "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/java.exe"}]}
        previous = runtime._managed_image(parent / "runtime-cache", artifacts, catalog)
        marker = previous / "earlier-consumer.txt"
        marker.write_bytes(b"preserve earlier consumer")
        engine = self.root / "owned-engine.jar"
        with zipfile.ZipFile(engine, "w") as archive:
            archive.writestr("META-INF/jarjar/metadata.json", json.dumps({"jars": []}))
        agent = self.root / "owned-agent.jar"
        agent.write_bytes(b"owned non-executable agent fixture")
        metadata = {"sha256": hashlib.sha256(agent.read_bytes()).hexdigest()}
        metadata_path = self.root / "owned-agent.json"
        metadata_path.write_text(json.dumps(metadata), encoding="ascii")
        original_temporary = tempfile.TemporaryDirectory
        original_runtime = consumer.common.native._runtime
        containers, images = [], []

        def temporary(*args, **kwargs):
            kwargs["dir"] = parent
            value = original_temporary(*args, **kwargs)
            containers.append(Path(value.name).resolve())
            return value

        def build(_java, output):
            output.write_bytes(agent.read_bytes())
            return dict(metadata)

        def prepare(java, work, cache, supplied):
            executable, _details = original_runtime(java, work, cache, supplied)
            image = Path(executable).parent.parent
            self.assertEqual(work, containers[-1] / "w")
            self.assertEqual(image, containers[-1] / "runtime-cache" / catalog["root"])
            self.assertEqual(Path(executable).read_bytes(), raw)
            images.append(image)
            raise RuntimeError("stop after owned runtime preparation")

        upstream = {name: [] for name in ("upstream", "processed", "classes", "installer")}
        with patch.object(consumer.tempfile, "TemporaryDirectory", side_effect=temporary), \
                patch.object(consumer.sys, "platform", "win32"), \
                patch.object(execution_java, "catalog", return_value=catalog), \
                patch.object(consumer.common, "_upstream", return_value=upstream), \
                patch.object(consumer.common, "_download", return_value=engine), \
                patch.object(consumer.builder, "build", side_effect=build), \
                patch.object(consumer.builder, "ARTIFACT", agent), \
                patch.object(consumer.builder, "METADATA", metadata_path), \
                patch.object(consumer.common.native, "_runtime", side_effect=prepare):
            for index in range(2):
                report_path = self.root / f"report-{index}.json"
                with self.assertRaisesRegex(RuntimeError, "stop after owned runtime preparation"):
                    consumer.verify("unused-compiler", report_path, self.root / "unused-inputs",
                                    runtime_artifact_cache=artifacts)
                self.assertEqual(marker.read_bytes(), b"preserve earlier consumer")
                self.assertFalse(containers[-1].exists())
                report = json.loads(report_path.read_bytes())
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["error"], "RuntimeError: stop after owned runtime preparation")
        self.assertEqual(len(images), 2)
        self.assertNotEqual(images[0], images[1])
        self.assertFalse(any(image.exists() for image in images))
        self.assertEqual((previous / "bin/java.exe").read_bytes(), raw)
        self.assertEqual((artifacts / sha256).read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
