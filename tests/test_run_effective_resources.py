"""Exact resource catalogs, private byte retention and partial-provider limits."""

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from launcher import execution_revision as revisions, run_effective_resources as resources


class Budget:
    def __init__(self, maximum=1024**2):
        self.remaining = maximum

    def take(self, count):
        if count > self.remaining:
            raise ValueError("budget")
        self.remaining -= count


class EffectiveResourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary).resolve()
        self.bytes = b"say accepted\n"
        self.digest = hashlib.sha256(self.bytes).hexdigest()
        self.member = {"provider": 0, "sha256": self.digest, "size": len(self.bytes)}
        self.catalog = {"format": resources.LEGACY_FORMAT, "policy": resources.POLICY,
                        "providers": [{"kind": "copied-zip", "digest": "a" * 64}],
                        "resources": [{"key": "example:function/start.mcfunction", "stack": [dict(self.member)],
                                       "winner": dict(self.member)}]}
        self.expected = {"status": "observed", "digest": "b" * 64, "resourceCount": 1,
                         "stackCount": 1, "providerCount": 1, "unknownProviders": 0}

    def write(self, *, canonical=True):
        raw = revisions._canonical(self.catalog) + b"\n" if canonical else json.dumps(self.catalog, indent=2).encode()
        self.expected["digest"] = hashlib.sha256(raw).hexdigest()
        directory = self.root / "resources" / "catalogs"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (self.expected["digest"] + ".json")).write_bytes(raw)
        blobs = self.root / "resources" / "blobs"
        blobs.mkdir(exist_ok=True)
        (blobs / self.digest).write_bytes(self.bytes)

    def test_real_blob_read_accepts_exact_catalog_and_deduplicates_stack_winner(self):
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.assertEqual(len(binding.files), 2)
        with patch.object(resources.route, "_bytes", side_effect=AssertionError("warm poll must not hash content")):
            self.assertIs(resources.read(self.root, self.expected, Budget(), binding), binding)

    def test_winner_and_ordered_stack_both_affect_catalog_identity(self):
        initial = revisions._canonical(self.catalog)
        self.catalog["resources"][0]["stack"].append({**self.member, "sha256": "d" * 64})
        self.expected["stackCount"] = 2
        self.assertEqual(set(resources.validate(self.catalog, self.expected)), {self.digest, "d" * 64})
        self.assertNotEqual(revisions._canonical(self.catalog), initial)
        forward = revisions._canonical(self.catalog)
        self.catalog["resources"][0]["stack"].reverse()
        self.assertNotEqual(revisions._canonical(self.catalog), forward)

    def test_unknown_provider_has_no_fallback_resource_claim(self):
        self.catalog["providers"].append({"kind": "unknown", "digest": None})
        self.catalog["resources"] = []
        self.expected.update(status="partial", resourceCount=0, stackCount=0, providerCount=2, unknownProviders=1)
        self.assertEqual(resources.validate(self.catalog, self.expected), {})
        public, evidence = resources.project(self.expected, revision_id="a" * 64, snapshot_id="b" * 64,
                                             world_session_id="c" * 32, generation=2)
        self.assertEqual(public["status"], "partial")
        self.assertEqual(evidence.unknown_count, 1)
        self.catalog["resources"] = [{"key": "x:y", "stack": [self.member], "winner": self.member}]
        self.expected.update(resourceCount=1, stackCount=1)
        self.assertEqual(resources.signature(self.expected), ("invalid",))

    def test_public_digest_binds_world_and_generation_private_digest_is_stable(self):
        first, evidence = resources.project(self.expected, revision_id="a" * 64, snapshot_id="b" * 64,
                                            world_session_id="c" * 32, generation=2)
        other, same = resources.project(self.expected, revision_id="d" * 64, snapshot_id="b" * 64,
                                        world_session_id="e" * 32, generation=3)
        self.assertNotEqual(first["digest"], other["digest"])
        self.assertEqual(evidence.digest, same.digest)
        self.assertNotEqual(first["digest"], evidence.digest)

    def test_corrupted_or_missing_blob_prevents_positive_receipt(self):
        for corruption in ("changed", "missing"):
            with self.subTest(corruption=corruption):
                self.write()
                blob = self.root / "resources" / "blobs" / self.digest
                if corruption == "changed":
                    blob.write_bytes(b"x" * len(self.bytes))
                else:
                    blob.unlink()
                with self.assertRaises((ValueError, OSError)):
                    resources.read(self.root, self.expected, Budget())

    def test_post_validation_mutation_invalidates_fallback_fixture_platform(self):
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        (self.root / "resources" / "blobs" / self.digest).write_bytes(b"changed")
        with patch.object(resources, "os", SimpleNamespace(name="posix")), self.assertRaises((ValueError, OSError)):
            binding.check()

    def test_catalog_replacement_or_parent_alias_never_reuses_cache(self):
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        path = self.root / "resources" / "catalogs" / (self.expected["digest"] + ".json")
        raw = path.read_bytes()
        path.unlink()
        path.write_bytes(raw)
        with self.assertRaises(ValueError):
            binding.check()

    def test_noncanonical_json_refused_even_when_outer_hash_matches(self):
        self.write(canonical=False)
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_budget_failure_does_not_return_partially_verified_cache(self):
        self.write()
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget(2))
        self.assertIsInstance(resources.read(self.root, self.expected, Budget()), resources.Catalog)

    def test_boolean_counts_future_fields_or_wrong_unavailable_shape_refused(self):
        cases = [{**self.expected, "resourceCount": True}, {**self.expected, "unknown": 0},
                 {**self.expected, "status": "observed", "unknownProviders": 1},
                 {**self.expected, "providerCount": resources.MAX_PROVIDERS + 1},
                 {**resources.unavailable(), "digest": "a" * 64}]
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(resources.signature(value), ("invalid",))

    def test_path_like_values_cannot_select_files_outside_hash_cas(self):
        for value in ("../secret", "/etc/passwd", "A" * 64):
            candidate = {**self.expected, "digest": value}
            self.assertEqual(resources.signature(candidate), ("invalid",))
            with self.assertRaises(ValueError):
                resources.read(self.root, candidate, Budget())

    def test_duplicate_unsorted_resource_keys_unknown_provider_or_bad_size_refused(self):
        cases = []
        value = copy.deepcopy(self.catalog)
        value["resources"].append(copy.deepcopy(value["resources"][0]))
        cases.append((value, {**self.expected, "resourceCount": 2, "stackCount": 2}))
        for changes in ({"provider": True}, {"provider": 1}, {"size": -1}, {"size": resources.MAX_BLOB + 1}, {"extra": 1}):
            value = copy.deepcopy(self.catalog)
            value["resources"][0]["winner"].update(changes)
            cases.append((value, self.expected))
        for value, expected in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                resources.validate(value, expected)

    def test_same_blob_cannot_claim_two_different_sizes(self):
        self.catalog["resources"][0]["winner"]["size"] += 1
        with self.assertRaises(ValueError):
            resources.validate(self.catalog, self.expected)

    def test_captured_kubejs_requires_the_packed_catalog_version(self):
        for kind in ("captured-kubejs", "verified-kubejs"):
            self.catalog["providers"][0]["kind"] = kind
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                resources.validate(self.catalog, self.expected)

    def test_hardlinked_blob_refused(self):
        self.write()
        blob = self.root / "resources" / "blobs" / self.digest
        os.link(blob, self.root / "alias")
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_blob_symlink_refused(self):
        self.write()
        blob = self.root / "resources" / "blobs" / self.digest
        target = self.root / "actual"
        target.write_bytes(self.bytes)
        blob.unlink()
        try:
            blob.symlink_to(target)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())


class PackedEffectiveResourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary).resolve()
        self.configure((b"first resource\n", b"second resource\n"))

    def configure(self, contents, *, carrier=None, offsets=None):
        carrier = b"".join(contents) if carrier is None else carrier
        self.carrier = hashlib.sha256(carrier).hexdigest()
        self.carriers = {self.carrier: carrier}
        rows, blobs, offset = [], {}, 0
        for index, content in enumerate(contents):
            digest = hashlib.sha256(content).hexdigest()
            member = {"provider": 0, "sha256": digest, "size": len(content)}
            rows.append({"key": "owned:function/resource_%03d.mcfunction" % index,
                         "stack": [member], "winner": member.copy()})
            blobs[digest] = {"sha256": digest, "size": len(content), "containerSha256": self.carrier,
                             "offset": offset if offsets is None else offsets[index]}
            offset += len(content)
        self.catalog = {"format": resources.FORMAT, "policy": resources.POLICY,
                        "providers": [{"kind": "copied-directory", "digest": "a" * 64}],
                        "resources": rows,
                        "containers": [{"sha256": self.carrier, "size": len(carrier)}],
                        "blobs": [blobs[key] for key in sorted(blobs)]}
        self.expected = {"status": "observed", "digest": "b" * 64, "resourceCount": len(rows),
                         "stackCount": len(rows), "providerCount": 1, "unknownProviders": 0}

    def write(self):
        base = self.root / "resources"
        (base / "catalogs").mkdir(parents=True, exist_ok=True)
        (base / "containers").mkdir(exist_ok=True)
        raw = revisions._canonical(self.catalog) + b"\n"
        self.expected["digest"] = hashlib.sha256(raw).hexdigest()
        (base / "catalogs" / (self.expected["digest"] + ".json")).write_bytes(raw)
        for digest, content in self.carriers.items():
            (base / "containers" / (digest + ".bin")).write_bytes(content)

    def carrier_path(self):
        return self.root / "resources" / "containers" / (self.carrier + ".bin")

    def test_multiple_logical_resources_read_one_carrier_and_warm_poll_reuses_it(self):
        self.write()
        with patch.object(resources.route, "_bytes", wraps=resources.route._bytes) as reader:
            binding = resources.read(self.root, self.expected, Budget())
            self.assertEqual(reader.call_count, 2)
        self.assertEqual(len(resources.validate(self.catalog, self.expected)), 2)
        self.assertEqual(len(binding.files), 2)
        self.assertEqual(binding.files[1][0], self.carrier_path())
        with patch.object(resources.route, "_bytes", side_effect=AssertionError("warm poll must not hash")):
            self.assertIs(resources.read(self.root, self.expected, Budget(), binding), binding)

    def test_captured_kubejs_requires_the_same_verified_immutable_storage(self):
        self.catalog["providers"][0]["kind"] = "captured-kubejs"
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.assertEqual(len(resources.validate(self.catalog, self.expected)), 2)
        self.carrier_path().write_bytes(b"x" * len(self.carriers[self.carrier]))
        with patch.object(resources, "os", SimpleNamespace(name="posix")), self.assertRaises((ValueError, OSError)):
            resources.read(self.root, self.expected, Budget(), binding)

    def test_verified_kubejs_constant_empty_control_still_requires_verified_storage(self):
        self.configure((b"", b"ordinary captured bytes\n"))
        self.catalog["providers"][0]["kind"] = "verified-kubejs"
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.assertEqual(len(resources.validate(self.catalog, self.expected)), 2)
        self.carrier_path().write_bytes(b"x" * len(self.carriers[self.carrier]))
        with patch.object(resources, "os", SimpleNamespace(name="posix")), self.assertRaises((ValueError, OSError)):
            resources.read(self.root, self.expected, Budget(), binding)

    def test_captured_kubejs_does_not_allow_unbound_or_extended_provider_claims(self):
        for kind in ("captured-kubejs", "verified-kubejs"):
            self.catalog["providers"][0]["kind"] = kind
            for changes in ({"digest": None}, {"digest": "A" * 64}, {"digest": True},
                            {"kind": kind + "-future"}, {"captureEpoch": 1}, {"path": "private/source"}):
                candidate = copy.deepcopy(self.catalog)
                candidate["providers"][0].update(changes)
                with self.subTest(kind=kind, changes=changes), self.assertRaises(ValueError):
                    resources.validate(candidate, self.expected)

    def test_empty_resource_and_empty_carrier_are_valid(self):
        self.configure((b"",))
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.assertEqual(len(binding.files), 2)
        self.assertEqual(resources.validate(self.catalog, self.expected), {self.carrier: 0})

    def test_overlapping_segmentation_and_gaps_are_verified_independently(self):
        self.configure((b"a", b"b", b"ab"), carrier=b"older:ab:unreferenced", offsets=(6, 7, 6))
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.assertEqual(len(binding.files), 2)
        self.assertEqual(sum(resources.validate(self.catalog, self.expected).values()), 4)

    def test_correct_container_hash_cannot_mask_wrong_slice_offset(self):
        self.catalog["blobs"][0]["offset"] = 1
        self.write()
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_correct_container_hash_cannot_mask_wrong_logical_hash(self):
        original = self.catalog["resources"][0]["winner"]["sha256"]
        wrong = "f" * 64
        for row in self.catalog["resources"]:
            for member in [*row["stack"], row["winner"]]:
                if member["sha256"] == original:
                    member["sha256"] = wrong
        for row in self.catalog["blobs"]:
            if row["sha256"] == original:
                row["sha256"] = wrong
        self.catalog["blobs"].sort(key=lambda row: row["sha256"])
        self.write()
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_missing_corrupted_or_truncated_carrier_refused(self):
        for mutation in (None, b"x" * len(self.carriers[self.carrier]), b"short"):
            with self.subTest(mutation=mutation):
                self.write()
                if mutation is None:
                    self.carrier_path().unlink()
                else:
                    self.carrier_path().write_bytes(mutation)
                with self.assertRaises((ValueError, OSError)):
                    resources.read(self.root, self.expected, Budget())

    def test_storage_inventory_is_exact_and_strictly_sorted(self):
        cases = []
        for field in ("containers", "blobs"):
            value = copy.deepcopy(self.catalog)
            value[field].append(copy.deepcopy(value[field][0]))
            cases.append(value)
            value = copy.deepcopy(self.catalog)
            value[field] = []
            cases.append(value)
        value = copy.deepcopy(self.catalog)
        value["blobs"].reverse()
        cases.append(value)
        value = copy.deepcopy(self.catalog)
        value["containers"].append({"sha256": "f" * 64, "size": 1})
        value["containers"].sort(key=lambda row: row["sha256"])
        cases.append(value)
        value = copy.deepcopy(self.catalog)
        value["blobs"][0]["sha256"] = "0" * 64
        cases.append(value)
        for index, value in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(ValueError):
                resources.validate(value, self.expected)

    def test_storage_paths_sizes_offsets_and_future_fields_refused(self):
        cases = []
        for changes in ({"offset": True}, {"offset": -1}, {"offset": resources.MAX_CONTAINER + 1},
                        {"offset": self.catalog["containers"][0]["size"]}, {"size": True},
                        {"size": -1}, {"size": resources.MAX_BLOB + 1}, {"extra": 1},
                        {"containerSha256": "../other"}, {"containerSha256": "f" * 64}):
            value = copy.deepcopy(self.catalog)
            value["blobs"][0].update(changes)
            cases.append(value)
        for changes in ({"size": True}, {"size": -1}, {"size": resources.MAX_CONTAINER + 1},
                        {"sha256": "../other"}, {"extra": 1}):
            value = copy.deepcopy(self.catalog)
            value["containers"][0].update(changes)
            cases.append(value)
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                resources.validate(value, self.expected)

    def test_independent_logical_and_physical_total_limits(self):
        self.configure((b"a", b"b", b"ab"), carrier=b"ab", offsets=(0, 1, 0))
        with patch.object(resources, "MAX_BYTES", 3), self.assertRaises(ValueError):
            resources.validate(self.catalog, self.expected)
        self.configure((b"a",), carrier=b"a___", offsets=(0,))
        with patch.object(resources, "MAX_BYTES", 3), self.assertRaises(ValueError):
            resources.validate(self.catalog, self.expected)

    def test_partial_catalog_requires_no_logical_or_physical_resource_claim(self):
        self.catalog["providers"].append({"kind": "unknown", "digest": None})
        self.catalog["resources"] = []
        self.expected.update(status="partial", resourceCount=0, stackCount=0, providerCount=2, unknownProviders=1)
        with self.assertRaises(ValueError):
            resources.validate(self.catalog, self.expected)
        self.catalog.update(blobs=[], containers=[])
        self.write()
        self.assertEqual(len(resources.read(self.root, self.expected, Budget()).files), 1)

    def test_budget_defer_does_not_yield_partial_cache(self):
        self.write()
        raw_size = len(revisions._canonical(self.catalog)) + 1
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget(raw_size))
        self.assertIsInstance(resources.read(self.root, self.expected, Budget()), resources.Catalog)

    def test_cached_carrier_mutation_invalidates_fixture_platform(self):
        self.write()
        binding = resources.read(self.root, self.expected, Budget())
        self.carrier_path().write_bytes(b"changed")
        with patch.object(resources, "os", SimpleNamespace(name="posix")), self.assertRaises((ValueError, OSError)):
            binding.check()

    def test_hardlinked_container_refused(self):
        self.write()
        os.link(self.carrier_path(), self.root / "alias")
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_symlinked_container_parent_refused(self):
        self.write()
        original = self.root / "resources" / "containers"
        moved = self.root / "actual-containers"
        original.rename(moved)
        try:
            original.symlink_to(moved, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(ValueError):
            resources.read(self.root, self.expected, Budget())

    def test_storage_fields_are_not_accepted_under_legacy_version(self):
        self.catalog["format"] = resources.LEGACY_FORMAT
        with self.assertRaises(ValueError):
            resources.validate(self.catalog, self.expected)


if __name__ == "__main__":
    unittest.main()
