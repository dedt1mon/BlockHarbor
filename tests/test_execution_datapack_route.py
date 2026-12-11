"""One actual revision/capture/lease, with explicitly non-executable provider pins.

Genuine Paxi/Minecraft bytecode and Windows deny-write/delete handles are tested
by the mandatory JVM consumer smoke; these tests exercise launcher ownership.
"""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_config_route as configs_route, execution_configs
from launcher import execution_datapack_route as route, execution_lifecycle as leases
from launcher import execution_mods, execution_neoforge as neo, execution_revision as revisions
from launcher import run_manifest, run_snapshots
from test_execution_neoforge import LOADER_JSON, jar
import test_execution_mod_revision as mod_tests
from test_run_datapack_integration import pack_bytes
from test_execution_configs import SEED


PAXI_PATH = "config/paxi/datapacks/selected.zip"
ROOT_PATH = "datapacks/root.zip"


def pin(raw):
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "sha512": hashlib.sha512(raw).hexdigest()}


class DatapackRouteTests(unittest.TestCase):
    fixture = mod_tests.ExecutionModRevisionTests.fixture
    begin = mod_tests.ExecutionModRevisionTests.begin
    command = mod_tests.ExecutionModRevisionTests.command
    prepare = mod_tests.ExecutionModRevisionTests.prepare
    assert_rollback = mod_tests.ExecutionModRevisionTests.assert_rollback

    def setUp(self):
        mod_tests.ExecutionModRevisionTests.setUp(self)
        for target in ("socket.create_connection", "socket.socket.connect"):
            self.enterContext(patch(target, side_effect=AssertionError("No network in route unit fixtures")))
        for symbol, name in (("PAXI", "OwnedPaxi.jar"), ("YUNG", "OwnedYung.jar")):
            raw = jar(("non-executable provider fixture " + symbol).encode())
            (self.instance / "mods" / name).write_bytes(raw)
            self.enterContext(patch.object(route, symbol, pin(raw)))
        for source, symbol in ((route.SECURE, "SECURE_SHA256"), (route.MODLAUNCHER, "MODLAUNCHER_SHA256")):
            path = self.cache / source
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(jar(b"explicit non-executable modlauncher fixture"))
                metadata = self.cache / LOADER_JSON
                value = json.loads(metadata.read_text())
                value["libraries"].append({"name": "cpw.mods:modlauncher:11.0.5",
                    "downloads": {"artifact": {"path": source.removeprefix("libraries/")}}})
                metadata.write_text(json.dumps(value), encoding="utf-8")
            self.enterContext(patch.object(route, symbol, hashlib.sha256((self.cache / source).read_bytes()).hexdigest()))
        self.enterContext(patch.object(route, "_owned_agent", return_value=b"owned non-executable agent fixture"))
        self.selected = (PAXI_PATH, ROOT_PATH)
        self.raw_selected = ()
        for name in self.selected:
            path = self.instance / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(pack_bytes(name))
        self.original = (self.instance / PAXI_PATH).read_bytes()

    def capture(self):
        self.capture_calls += 1
        self.assertTrue(list((self.lease.directory / "inputs/j").rglob("*.jar")))
        captured = run_manifest.capture(self.root, self.instance, dict(neo.RUNTIME),
            shared_paths=self.raw_selected, datapack_paths=self.selected,
            configuration=execution_configs.select(self.instance, dict(neo.RUNTIME)))
        self.capability = execution_mods.select(self.root, captured, run_id=self.run,
            profile_id=self.profile, slot=0, instance=self.instance, runtime=dict(neo.RUNTIME))
        return self.capability

    def next_run(self):
        self.run = secrets.token_hex(16)
        self.lease = self.begin(self.run)

    def order_input(self, raw=b'{"loadOrder":["selected.zip"]}\n', *, selected=True):
        path = self.instance / route.ORDER_SOURCE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        self.raw_selected = (route.ORDER_SOURCE,) if selected else ()
        return path

    def assert_supplier_only(self, revision):
        inputs = revision.directory / "inputs"
        self.assertTrue(revision.datapack_inputs)
        self.assertEqual(revision.manifest["datapackInputs"]["policy"], route.POLICY)
        self.assertNotIn("orderInput", revision.manifest["datapackInputs"])
        self.assertTrue((inputs / route.CONFIG).read_bytes().startswith((route.FORMAT + "\n").encode("ascii")))
        self.assertIn("=v1:", revision.command[1])
        self.assertFalse((inputs / route.ORDER_INPUT).exists())
        revision.verify()

    def test_selected_order_has_exact_retained_bytes_bound_descriptor_and_v2_option(self):
        original = b' \r\n{\r\n  "lo\\u0061dOrder" : [ "selected.zip" ]\r\n}\t\n'
        source = self.order_input(original)
        revision = self.prepare()
        inputs = revision.directory / "inputs"
        info = revision.manifest["datapackInputs"]
        self.assertEqual(info["policy"], route.ORDER_POLICY)
        self.assertEqual(info["orderInput"], {"path": route.ORDER_INPUT, "sourcePath": route.ORDER_SOURCE,
                                             "scope": "selected-input-only", **pin(original)})
        self.assertEqual((info["runId"], info["profileId"], info["slot"], info["snapshotId"]),
                         (self.run, self.profile, 0, self.capability.snapshot_id))
        self.assertEqual((info["runtimeConsumption"], info["discovery"], info["order"]),
                         ("unconfirmed", "outside-revision", "outside-revision"))
        config = (inputs / route.CONFIG).read_bytes()
        self.assertTrue(config.startswith((route.ORDER_FORMAT + "\n").encode("ascii")))
        self.assertTrue(config.endswith(("order=" + str(len(original)) + "|" + pin(original)["sha256"] + "\n").encode("ascii")))
        self.assertEqual(revision.command[1], "-javaagent:" + str(inputs / route.AGENT) + "=v2:"
                         + base64.b64encode(str(inputs / route.CONFIG).encode("utf-8")).decode("ascii"))
        row = next(row for row in revision.manifest["files"] if row["path"] == route.ORDER_INPUT)
        self.assertEqual(row, {"path": route.ORDER_INPUT, "sourcePath": route.ORDER_SOURCE,
                               "kind": "selected-paxi-order-input", **pin(original)})
        private = inputs / route.ORDER_INPUT
        entry = next(row for row in self.capability.manifest["files"] if row["path"] == route.ORDER_SOURCE)
        self.assertEqual(private.read_bytes(), original)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(private.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(private.stat(), source.stat()))
        self.assertFalse(os.path.samestat(private.stat(), run_manifest.verified_object(self.root, entry).stat()))
        self.assertNotIn(str(self.root), json.dumps(revision.manifest))
        self.assertFalse(revision.manifest["coverage"]["complete"])
        self.assertFalse(revision.manifest["shareable"])
        self.assertEqual(revision.manifest["compatibility"], "unconfirmed")
        self.assertEqual(revision.manifest["coverage"]["world"], "outside-revision")
        revision.verify()

    def test_unselected_order_file_grants_no_order_authority(self):
        source = self.order_input(selected=False)
        original = source.read_bytes()
        revision = self.prepare()
        self.assert_supplier_only(revision)
        self.assertEqual(source.read_bytes(), original)
        self.assertNotIn(route.ORDER_SOURCE, [row["path"] for row in self.capability.manifest["files"]])

    def test_selected_order_cannot_grant_authority_to_root_or_legacy_raw_zip(self):
        self.order_input()
        for selected, raw in (((ROOT_PATH,), (route.ORDER_SOURCE,)),
                              ((), (route.ORDER_SOURCE, PAXI_PATH))):
            with self.subTest(selected=selected, raw=raw):
                self.selected, self.raw_selected = selected, raw
                revision = self.prepare()
                self.assertFalse(revision.datapack_inputs)
                self.assertNotIn("datapackInputs", revision.manifest)
                self.assertFalse((revision.directory / "inputs" / route.ORDER_INPUT).exists())
                self.next_run()

    def test_empty_and_subset_order_lists_preserve_selected_unicode_names(self):
        paths = ("config/paxi/datapacks/Я.zip", "config/paxi/datapacks/🌍.zip", PAXI_PATH)
        self.selected = paths
        for name in paths:
            (self.instance / name).write_bytes(pack_bytes(name))
        for names, ascii_only in (([], False), (["Я.zip", "selected.zip"], False), (["🌍.zip", "Я.zip"], True)):
            with self.subTest(names=names):
                original = (json.dumps({"loadOrder": names}, ensure_ascii=ascii_only, indent=2) + "\r\n").encode("utf-8")
                self.order_input(original)
                revision = self.prepare()
                self.assertEqual((revision.directory / "inputs" / route.ORDER_INPUT).read_bytes(), original)
                self.assertEqual(revision.manifest["datapackInputs"]["policy"], route.ORDER_POLICY)
                revision.verify()
                self.next_run()

    def test_unsupported_order_json_keeps_supplier_and_author_bytes(self):
        samples = (b'', b'{', b'[]', b'null', b'{"loadOrder":null}', b'{"loadOrder":"selected.zip"}',
                   b'{"loadOrder":[false]}', b'{"loadOrder":[{}]}',
                   b'{"loadOrder":["selected.zip","selected.zip"]}',
                   b'{"loadOrder":["unselected.zip"]}', b'{"loadOrder":["root.zip"]}',
                   b'{"loadOrder":["config/paxi/datapacks/selected.zip"]}',
                   b'{"loadOrder":[],"unknown":true}', b'{"loadOrder":[],"loadOrder":[]}',
                   b'{"loadOrder":[NaN]}', b'{"loadOrder":["\\ud800.zip"]}',
                   b'{"loadOrder":["selected.zip",]}', b'{"loadOrder":[]} trailing',
                   b'\xef\xbb\xbf{"loadOrder":[]}', b'{"loadOrder":["\xff"]}',
                   b'{"loadOrder":' + b'[' * 1200 + b']' * 1200 + b'}')
        for original in samples:
            with self.subTest(sample=original[:60]):
                source = self.order_input(original)
                revision = self.prepare()
                self.assert_supplier_only(revision)
                self.assertEqual(source.read_bytes(), original)
                self.next_run()

    def test_order_input_byte_limit_qualifies_without_rewriting(self):
        prefix = b'{"loadOrder":["selected.zip"]}'
        for size in (route.MAX_ORDER_BYTES, route.MAX_ORDER_BYTES + 1):
            with self.subTest(size=size):
                original = prefix + b' ' * (size - len(prefix))
                source = self.order_input(original)
                revision = self.prepare()
                if size == route.MAX_ORDER_BYTES:
                    self.assertEqual((revision.directory / "inputs" / route.ORDER_INPUT).read_bytes(), original)
                    self.assertEqual(revision.manifest["datapackInputs"]["orderInput"]["size"], size)
                    revision.verify()
                else:
                    self.assert_supplier_only(revision)
                self.assertEqual(source.read_bytes(), original)
                self.next_run()

    def test_source_order_deletion_keeps_private_bytes_but_blocks_prelaunch_recheck(self):
        source = self.order_input()
        original = source.read_bytes()
        revision = self.prepare()
        source.unlink()
        revision.verify()
        self.assertEqual((revision.directory / "inputs" / route.ORDER_INPUT).read_bytes(), original)
        with self.assertRaises((OSError, ValueError)):
            revision.recheck_mod_sources()

    def test_private_order_mutation_or_removal_fails_sealed_revision_check(self):
        self.order_input()
        for remove in (False, True):
            with self.subTest(remove=remove):
                revision = self.prepare()
                private = revision.directory / "inputs" / route.ORDER_INPUT
                if remove:
                    private.unlink()
                else:
                    private.write_bytes(b' ' * private.stat().st_size)
                with self.assertRaises((OSError, ValueError)):
                    revision.verify()
                self.next_run()

    def test_selected_bounded_order_corruption_cannot_fallback_even_for_unsupported_json(self):
        for raw in (b'{"loadOrder":["selected.zip"]}\n', b'{"loadOrder":false}\n'):
            with self.subTest(raw=raw):
                self.order_input(raw)
                def capture():
                    result = self.capture()
                    entry = next(row for row in result.manifest["files"] if row["path"] == route.ORDER_SOURCE)
                    run_manifest.verified_object(self.root, entry).write_bytes(b'!' * entry["size"])
                    return result
                with self.assertRaises(ValueError):
                    self.prepare(capture=capture)
                self.assert_rollback()
                # Each next capture must get a clean CAS generation.
                shutil.rmtree(self.root / "run-snapshots")
                self.next_run()

    def test_order_cas_change_after_qualification_fails_during_verified_copy(self):
        self.order_input()
        original_copy = run_manifest.copy_verified_object
        def copying(root, entry, destination, **kwargs):
            if entry["path"] == route.ORDER_SOURCE:
                run_manifest.verified_object(self.root, entry).write_bytes(b'!' * entry["size"])
            return original_copy(root, entry, destination, **kwargs)
        with patch.object(run_manifest, "copy_verified_object", side_effect=copying), self.assertRaises(ValueError):
            self.prepare()
        self.assert_rollback()

    def test_order_source_change_during_copy_rolls_back_whole_revision(self):
        source = self.order_input()
        original_copy = run_manifest.copy_verified_object
        def copying(root, entry, destination, **kwargs):
            result = original_copy(root, entry, destination, **kwargs)
            if entry["path"] == route.ORDER_SOURCE:
                source.write_bytes(b'{"loadOrder":[]}\n')
            return result
        with patch.object(run_manifest, "copy_verified_object", side_effect=copying), self.assertRaises(ValueError):
            self.prepare()
        self.assert_rollback()

    def test_order_file_and_all_bytes_count_towards_aggregate_revision_budget(self):
        self.order_input()
        first = self.prepare()
        count = len(first.manifest["files"])
        total = sum(row["size"] for row in first.manifest["files"])
        self.assertEqual(first._datapack_plan.file_count, 4)
        for key, maximum in (("MAX_FILES", count - 1), ("MAX_TOTAL", total - 1)):
            with self.subTest(key=key):
                self.next_run()
                with patch.object(revisions, key, maximum), self.assertRaises(ValueError):
                    self.prepare()
                self.assert_rollback()

    def test_unsupported_windows_order_path_preserves_existing_supplier_route(self):
        self.order_input()
        previous = revisions._windows_file
        for target in (route.ORDER_INPUT, route.ORDER_SOURCE):
            with self.subTest(target=target):
                def reject(path):
                    if Path(path).as_posix().endswith("/" + target):
                        raise revisions.UnsupportedExecutionRevision("windows-path-length")
                    previous(path)
                with patch.object(revisions, "_windows_file", side_effect=reject):
                    revision = self.prepare()
                self.assert_supplier_only(revision)
                self.next_run()

    def test_two_runs_keep_distinct_order_copies_and_existing_pending_lease_retention(self):
        self.order_input()
        first = self.prepare()
        self.lease.arm_suspended(first, runtime_image=True, mod_inputs=True)
        self.next_run()
        second = self.prepare()
        a = first.directory / "inputs" / route.ORDER_INPUT
        b = second.directory / "inputs" / route.ORDER_INPUT
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertFalse(os.path.samestat(a.stat(), b.stat()))
        self.assertNotEqual(first.revision_id, second.revision_id)
        self.lease.arm_suspended(second, runtime_image=True, mod_inputs=True)
        with patch.object(leases, "process_identity") as probe:
            self.assertEqual(leases.prune(self.root), 0)
            probe.assert_not_called()
        self.assertTrue(a.exists())
        self.assertTrue(b.exists())
        self.assertEqual(leases._read(second.directory)["handoff"], leases.MODS_RUNTIME_SUSPENDED_HANDOFF)

    def test_selected_paxi_zip_has_independent_retained_bytes_and_bound_descriptor(self):
        revision = self.prepare()
        self.assertTrue(revision.datapack_inputs)
        self.assertEqual(self.capture_calls, 1)
        info, inputs = revision.manifest["datapackInputs"], revision.directory / "inputs"
        self.assertEqual(info["policy"], route.POLICY)
        self.assertEqual((info["runId"], info["profileId"], info["slot"], info["snapshotId"]),
                         (self.run, self.profile, 0, self.capability.snapshot_id))
        self.assertEqual(info["files"], ["p/0000.zip"])
        self.assertEqual(info["runtimeConsumption"], "unconfirmed")
        self.assertEqual(info["discovery"], "outside-revision")
        self.assertEqual(info["order"], "outside-revision")
        private, source = inputs / "p/0000.zip", self.instance / PAXI_PATH
        self.assertEqual(private.read_bytes(), self.original)
        self.assertFalse(os.path.samestat(private.stat(), source.stat()))
        entry = next(row for row in self.capability.manifest["files"] if row["path"] == PAXI_PATH)
        self.assertEqual(entry["kind"], "config")
        self.assertFalse(os.path.samestat(private.stat(), run_manifest.verified_object(self.root, entry).stat()))
        self.assertEqual(private.stat().st_nlink, 1)
        rows = {row["path"]: row for row in revision.manifest["files"]}
        self.assertEqual(rows["p/0000.zip"]["sourcePath"], PAXI_PATH)
        self.assertEqual(rows["p/0000.zip"]["kind"], "selected-paxi-zip")
        config = (inputs / route.CONFIG).read_bytes()
        lines = config.decode("ascii").splitlines()
        self.assertEqual(lines[:5], [route.FORMAT, "run=" + self.run, "profile=" + self.profile,
                                    "slot=0", "snapshot=" + self.capability.snapshot_id])
        self.assertEqual(base64.b64decode(lines[5].split("=", 1)[1]).decode(), str(self.instance))
        self.assertEqual(lines[10], "count=1")
        self.assertEqual(base64.b64decode(lines[11].split("=", 1)[1].split("|")[0]).decode(), PAXI_PATH)
        self.assertNotIn(str(self.root), json.dumps(revision.manifest))
        self.assertTrue(revision.command[1].startswith("-javaagent:" + str(inputs / route.AGENT) + "=v1:"))
        self.assertEqual(base64.b64decode(revision.command[1].split("=v1:", 1)[1]).decode(), str(inputs / route.CONFIG))
        revision.verify()

    def test_root_zip_and_legacy_raw_config_do_not_create_supplier_authority(self):
        for selected, raw in (((ROOT_PATH,), ()), ((), (PAXI_PATH,)), ((), ())):
            with self.subTest(selected=selected, raw=raw):
                self.selected, self.raw_selected = selected, raw
                revision = self.prepare()
                self.assertFalse(revision.datapack_inputs)
                self.assertNotIn("datapackInputs", revision.manifest)
                self.assertFalse((revision.directory / "inputs/p").exists())
                self.next_run()

    def test_unselected_neighbor_and_root_zip_are_not_mapped(self):
        neighbor = self.instance / "config/paxi/datapacks/unselected.zip"
        neighbor.write_bytes(pack_bytes("unselected"))
        revision = self.prepare()
        mapped = [row["sourcePath"] for row in revision.manifest["files"] if row["kind"] == "selected-paxi-zip"]
        self.assertEqual(mapped, [PAXI_PATH])
        self.assertEqual(revision.manifest["scope"], "independent-classpath-java-and-mods")
        self.assertFalse(revision.manifest["coverage"]["complete"])
        self.assertFalse(revision.manifest["shareable"])
        self.assertEqual(revision.manifest["compatibility"], "unconfirmed")
        self.assertEqual(revision.manifest["coverage"]["world"], "outside-revision")

    def test_unreviewed_or_missing_provider_preserves_existing_launch_scope(self):
        for name in ("OwnedPaxi.jar", "OwnedYung.jar"):
            path = self.instance / "mods" / name
            before = path.read_bytes()
            for value in (jar(b"different provider"), None):
                with self.subTest(name=name, missing=value is None):
                    if value is None: path.unlink()
                    else: path.write_bytes(value)
                    revision = self.prepare()
                    self.assertTrue(revision.mod_inputs)
                    self.assertFalse(revision.datapack_inputs)
                    self.next_run()
            path.write_bytes(before)

    def test_duplicate_provider_is_ambiguous(self):
        (self.instance / "mods/duplicate.jar").write_bytes((self.instance / "mods/OwnedPaxi.jar").read_bytes())
        self.assertFalse(self.prepare().datapack_inputs)

    def test_unknown_secure_loader_cannot_activate_route(self):
        for symbol in ("SECURE_SHA256", "MODLAUNCHER_SHA256"):
            with self.subTest(symbol=symbol), patch.object(route, symbol, "0" * 64):
                self.assertFalse(self.prepare().datapack_inputs)
            self.next_run()

    def test_original_deletion_does_not_change_retained_bytes_but_blocks_prelaunch_recheck(self):
        revision = self.prepare()
        (self.instance / PAXI_PATH).unlink()
        revision.verify()
        self.assertEqual((revision.directory / "inputs/p/0000.zip").read_bytes(), self.original)
        with self.assertRaises((OSError, ValueError)): revision.recheck_mod_sources()

    def test_private_zip_mutation_fails_sealed_revision_check(self):
        revision = self.prepare()
        (revision.directory / "inputs/p/0000.zip").write_bytes(pack_bytes("changed"))
        with self.assertRaises(ValueError): revision.verify()

    def test_cas_corruption_is_mandatory_failure_after_selection(self):
        def capture():
            result = self.capture()
            entry = next(row for row in result.manifest["files"] if row["path"] == PAXI_PATH)
            run_manifest.verified_object(self.root, entry).write_bytes(pack_bytes("corrupt CAS"))
            return result
        with self.assertRaises(ValueError): self.prepare(capture=capture)
        self.assert_rollback()

    def test_source_change_during_copy_rolls_back_route(self):
        original_copy = run_manifest.copy_verified_object
        def copying(root, entry, destination, **kwargs):
            result = original_copy(root, entry, destination, **kwargs)
            if entry["path"] == PAXI_PATH:
                (self.instance / PAXI_PATH).write_bytes(pack_bytes("changed during copy"))
            return result
        with patch.object(run_manifest, "copy_verified_object", side_effect=copying), self.assertRaises(ValueError):
            self.prepare()
        self.assert_rollback()

    def test_changed_agent_fails_without_fallback(self):
        with patch.object(route, "_owned_agent", side_effect=ValueError("corrupt owned agent")):
            with self.assertRaisesRegex(ValueError, "corrupt owned agent"): self.prepare()
        self.assert_rollback()

    def test_every_datapack_file_and_byte_counts_towards_revision_budget(self):
        first = self.prepare()
        count = len(first.manifest["files"])
        total = sum(row["size"] for row in first.manifest["files"])
        for key, value in (("MAX_FILES", count - 1), ("MAX_TOTAL", total - 1)):
            self.next_run()
            with self.subTest(key=key), patch.object(revisions, key, value), self.assertRaises(ValueError):
                self.prepare()
            self.assert_rollback()

    def test_two_run_descriptors_and_copies_remain_distinct(self):
        first = self.prepare()
        self.next_run()
        second = self.prepare()
        a, b = first.directory / "inputs/p/0000.zip", second.directory / "inputs/p/0000.zip"
        self.assertFalse(os.path.samestat(a.stat(), b.stat()))
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertNotEqual(first.revision_id, second.revision_id)
        self.assertNotEqual((first.directory / "inputs" / route.CONFIG).read_bytes(),
                            (second.directory / "inputs" / route.CONFIG).read_bytes())
        self.assertEqual(first.manifest["datapackInputs"]["snapshotId"], second.manifest["datapackInputs"]["snapshotId"])

    def test_config_projection_and_zip_route_share_one_aggregate_budget(self):
        actual = self.root / "instances" / self.profile
        actual.parent.mkdir()
        self.instance.rename(actual)
        self.instance = actual
        self.prepared.instance = actual
        (self.instance / execution_configs.CONFIG_PATH).write_bytes(SEED)
        classes = {name: b"owned non-executable config fixture:" + name.encode() for name in configs_route.CLASSES}
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, raw in classes.items(): archive.writestr(name, raw)
        (self.cache / configs_route.CONSUMER).write_bytes(output.getvalue())
        with patch.object(configs_route, "CLASSES", {name: hashlib.sha256(raw).hexdigest() for name, raw in classes.items()}), \
                patch.object(configs_route, "_owned_agent", return_value=(b"owned config fixture", "bundled/execution/blockharbor-config-route.jar")):
            first = self.prepare()
            self.assertTrue(first.config_inputs)
            self.assertTrue(first.datapack_inputs)
            self.assertEqual(len([arg for arg in first.command if arg.startswith("-javaagent:")]), 3)
            maximum = sum(row["size"] for row in first.manifest["files"]) - 1
            self.next_run()
            with patch.object(revisions, "MAX_TOTAL", maximum), self.assertRaises(ValueError):
                self.prepare()
            self.assert_rollback()

    def test_ordered_mapping_preserves_original_basename_in_source(self):
        paths = ("config/paxi/datapacks/Я.zip", "config/paxi/datapacks/A.zip", PAXI_PATH)
        for name in paths:
            (self.instance / name).write_bytes(pack_bytes(name))
        self.selected = paths
        revision = self.prepare()
        rows = [row for row in revision.manifest["files"] if row["kind"] == "selected-paxi-zip"]
        self.assertEqual([row["sourcePath"] for row in rows], sorted(paths))
        self.assertEqual([row["path"] for row in rows], ["p/0000.zip", "p/0001.zip", "p/0002.zip"])

    def test_foreign_capability_cannot_opt_in(self):
        with self.assertRaises(ValueError):
            route.plan(SimpleNamespace(manifest={}), self.lease.directory / "inputs", ("java",), [])

    def test_lease_binding_rejects_another_run(self):
        def capture():
            result = self.capture()
            object.__setattr__(result, "run_id", "e" * 32)
            return result
        with self.assertRaises(ValueError): self.prepare(capture=capture)
        self.assert_rollback()

    def test_copied_owner_journal_cannot_authorize_another_data_root_or_inputs_name(self):
        revision = self.prepare()
        foreign = self.root / "foreign" / leases.DIRECTORY / revision.directory.name
        shutil.copytree(revision.directory, foreign)
        wrong_name = revision.directory / "foreign-inputs"
        shutil.copytree(revision.directory / "inputs", wrong_name)
        for inputs in (foreign / "inputs", wrong_name):
            with self.subTest(inputs=inputs.name), self.assertRaises(ValueError):
                route.plan(self.capability, inputs, revision.command, revision.manifest["files"])

    def test_windows_path_qualification_precedes_route_activation(self):
        previous = revisions._windows_file
        def reject(path):
            if str(path).endswith("p/0000.zip") or str(path).endswith("p\\0000.zip"):
                raise revisions.UnsupportedExecutionRevision("windows-path-length")
            previous(path)
        with patch.object(revisions, "_windows_file", side_effect=reject):
            revision = self.prepare()
        self.assertFalse(revision.datapack_inputs)

    def test_read_only_inputs_use_existing_process_lease_retention(self):
        revision = self.prepare()
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True)
        with patch.object(leases, "process_identity") as probe:
            self.assertEqual(leases.prune(self.root), 0)
            probe.assert_not_called()
        self.assertTrue((revision.directory / "inputs/p/0000.zip").exists())
        self.assertEqual(leases._read(revision.directory)["handoff"], leases.MODS_RUNTIME_SUSPENDED_HANDOFF)

    def test_private_preparation_does_not_widen_public_execution_scope(self):
        self.prepare()
        public = {"status": "isolated", "scope": "classpath-java-mods", "revisionId": "f" * 64,
                  "fileCount": 40, "byteCount": 1000}
        self.assertEqual(run_snapshots._execution(public), public)
        self.assertEqual(run_snapshots._execution({**public, "datapackInputs": "consumed"}),
                         {"status": "unconfirmed"})


if __name__ == "__main__":
    unittest.main()
