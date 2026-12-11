"""Exact resource catalogs, private byte retention and partial-provider limits."""

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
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
        self.catalog = {"format": resources.FORMAT, "policy": resources.POLICY,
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
        with patch.object(resources.os, "name", "posix"), self.assertRaises((ValueError, OSError)):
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


if __name__ == "__main__":
    unittest.main()
