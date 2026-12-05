"""Executable hashes must precede cache reuse, installation and Java execution."""

import hashlib
import io
import json
import lzma
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import minecraft_launcher_lib as mc

from launcher import artifact_hashes, game, lifecycle, preparation


def jar(content=b"fixture"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("fixture/Main.class", content)
    return stream.getvalue()


class ExecutableHashTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.path = self.cache / "libraries/org/example/fixture/1/fixture-1.jar"
        self.url = "https://maven.fabricmc.net/org/example/fixture/1/fixture-1.jar"
        self.payload = jar()
        self.sha1 = hashlib.sha1(self.payload).hexdigest()
        self.sha256 = hashlib.sha256(self.payload).hexdigest()
        self.messages = []
        self.progress = preparation.Progress(self.messages.append)
        self.addCleanup(self.progress.close)
        self.enterContext(patch.object(lifecycle, "wait"))

    def downloader(self):
        result = preparation.Download(self.progress, cache=self.cache)
        self.addCleanup(result.close)
        return result

    def receive(self, url, output, *_args, **_kwargs):
        if url.endswith(".sha256"):
            output.write(self.sha256.encode())
        elif url.endswith(".sha1"):
            output.write(self.sha1.encode())
        else:
            output.write(self.payload)
        return {}, url

    def test_sha256_metadata_is_checked_before_replacing_existing_executable(self):
        self.path.parent.mkdir(parents=True)
        previous = jar(b"keep previous")
        self.path.write_bytes(previous)
        with (patch.object(preparation, "_receive", side_effect=self.receive) as receive,
              self.assertRaises(preparation.DownloadError)):
            self.downloader()(self.url, self.path, sha256="0" * 64)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url] * preparation.ATTEMPTS)
        self.assertFalse(list(self.cache.rglob(".blockharbor-download-*")))
        with patch.object(preparation, "_receive", side_effect=self.receive):
            self.assertTrue(self.downloader()(self.url, self.path, sha256=self.sha256))
        self.assertEqual(self.path.read_bytes(), self.payload)

    def test_valid_jar_without_expected_hash_is_not_a_cache_hit(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.payload)
        with (patch.object(preparation, "_receive", side_effect=TimeoutError) as receive,
              self.assertRaises(preparation.DownloadError)):
            self.downloader()(self.url, self.path)
        self.assertTrue(receive.called)
        self.assertTrue(all(call.args[0].endswith(".sha256") for call in receive.call_args_list))
        self.assertFalse(preparation._valid(self.path))
        self.assertEqual(self.path.read_bytes(), self.payload)

    def test_sidecar_receipt_preserves_offline_verification_and_detects_changed_bytes(self):
        with patch.object(preparation, "_receive", side_effect=self.receive) as receive:
            self.downloader()(self.url, self.path)
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url + ".sha256", self.url])
        receipt = next((self.cache / "artifact-checksums").glob("*.json"))
        data = json.loads(receipt.read_bytes())
        self.assertEqual(data["digest"], self.sha256)
        self.assertEqual(data["source"], self.url + ".sha256")
        with patch.object(preparation, "_receive", side_effect=AssertionError("offline verified cache")):
            self.assertFalse(self.downloader()(self.url, self.path))
        self.path.write_bytes(jar(b"different valid JAR"))
        with patch.object(preparation, "_receive", side_effect=self.receive) as receive:
            self.assertTrue(self.downloader()(self.url, self.path))
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url])
        self.assertEqual(self.path.read_bytes(), self.payload)

    def test_only_absent_sha256_sidecar_may_fall_back_to_exact_sha1(self):
        def old_repository(url, output, *args, **kwargs):
            if url.endswith(".sha256"):
                raise HTTPError(url, 404, "missing SHA-256", {}, None)
            if url.endswith(".sha1"):
                output.write((self.sha1.upper() + "  fixture-1.jar\n").encode())
                return {}, url
            return self.receive(url, output, *args, **kwargs)

        with patch.object(preparation, "_receive", side_effect=old_repository) as receive:
            self.downloader()(self.url, self.path)
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url + ".sha256", self.url + ".sha1", self.url])

    def test_bad_sidecars_do_not_download_or_authorize_executables(self):
        for raw in (b"", b"<html>temporary failure</html>", b"g" * 64,
                    (self.sha256 + "  other.jar").encode(),
                    (self.sha256 + "\n" + self.sha256).encode()):
            with self.subTest(raw=raw):
                def reply(url, output, *_args, **_kwargs):
                    output.write(raw)
                    return {}, url
                with (patch.object(preparation, "_receive", side_effect=reply) as receive,
                      self.assertRaises(preparation.DownloadError)):
                    self.downloader()(self.url, self.path)
                self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url + ".sha256"])
                self.assertFalse(self.path.exists())
                self.assertEqual(artifact_hashes.cached(self.cache, self.url), {})

    def test_redirected_or_foreign_receipt_never_becomes_checksum_authority(self):
        def redirected(url, output, *_args, **_kwargs):
            output.write(self.sha256.encode())
            return {}, "https://repo.maven.apache.org/maven2/other.jar.sha256"

        with (patch.object(preparation, "_receive", side_effect=redirected),
              self.assertRaises(preparation.DownloadError)):
            self.downloader()(self.url, self.path)
        artifact_hashes.remember(self.cache, self.url, "sha256", self.sha256)
        receipt = next((self.cache / "artifact-checksums").glob("*.json"))
        data = json.loads(receipt.read_bytes())
        for key in ("source", "url"):
            with self.subTest(key=key):
                receipt.write_text(json.dumps({**data, key: data[key].replace("fixture", "other")}))
                self.assertEqual(artifact_hashes.cached(self.cache, self.url), {})
                with (patch.object(preparation, "_receive", side_effect=TimeoutError),
                      self.assertRaises(preparation.DownloadError)):
                    self.downloader()(self.url, self.path)
        self.assertFalse(self.path.exists())

    def test_untrusted_source_and_invalid_metadata_fail_before_network(self):
        for kwargs, url in (({}, self.url.replace("maven.fabricmc.net", "arbitrary.example")),
                            ({"sha1": ""}, self.url), ({"sha256": "bad"}, self.url)):
            with self.subTest(url=url, kwargs=kwargs):
                with (patch.object(preparation, "_receive") as receive,
                      self.assertRaises((ValueError, preparation.DownloadError))):
                    self.downloader()(url, self.path, **kwargs)
                receive.assert_not_called()

    def test_plain_metadata_and_non_executable_archives_keep_their_existing_contract(self):
        for name, contents in (("manifest.json", b'{"files":[]}'), ("data.zip", jar(b"data"))):
            with self.subTest(name=name):
                path = self.root / name
                def response(url, output, *_args, **_kwargs):
                    output.write(contents)
                    return {}, url
                with patch.object(preparation, "_receive", side_effect=response):
                    self.assertTrue(self.downloader()("https://example.invalid/" + name, path))
                self.assertEqual(path.read_bytes(), contents)

    def test_original_library_installer_checks_maven_sha256_before_its_unchecked_first_pass(self):
        entries = [{"name": "org.example:fixture:1", "url": "https://maven.fabricmc.net/",
                    "sha256": self.sha256}]
        with (patch.object(preparation, "_receive", side_effect=self.receive) as receive,
              preparation.environment(self.progress, cache=self.cache)):
            mc.install.install_libraries("fixture", entries, str(self.cache), {})
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url])
        self.assertEqual(self.path.read_bytes(), self.payload)
        # Forge imports the function by value, so its alias must be covered too.
        from minecraft_launcher_lib.mod_loader import _forge
        for function in (lambda: mc.install.install_libraries, lambda: _forge.install_libraries):
            with (patch.object(preparation, "_receive", side_effect=TimeoutError),
                  preparation.environment(self.progress, cache=self.cache),
                  self.assertRaises(preparation.DownloadError)):
                function()("fixture", [{**entries[0], "sha256": None}], str(self.cache), {})

    def test_classifier_only_library_does_not_request_an_undeclared_plain_jar(self):
        target = self.path.with_name("fixture-1-natives-linux.jar")
        address = self.url.replace("fixture-1.jar", target.name)
        entry = {"name": "org.example:fixture:1", "natives": {"linux": "natives-linux"},
                 "downloads": {"classifiers": {"natives-linux": {
                     "url": address, "path": target.relative_to(self.cache / "libraries").as_posix(),
                     "sha1": self.sha1, "size": len(self.payload)}}}}
        with (patch("platform.system", return_value="Linux"),
              patch.object(preparation, "_receive", side_effect=self.receive) as receive,
              preparation.environment(self.progress, cache=self.cache)):
            mc.install.install_libraries("fixture", [entry], str(self.cache), {})
        self.assertEqual([call.args[0] for call in receive.call_args_list], [address])
        self.assertFalse(self.path.exists())
        self.assertEqual(target.read_bytes(), self.payload)

    def test_local_forge_output_has_no_network_sidecar_requirement(self):
        entries = [{"name": "org.example:fixture:1", "url": ""}]
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.payload)
        with (patch.object(preparation, "_receive", side_effect=AssertionError("local processor output")),
              preparation.environment(self.progress, cache=self.cache)):
            mc.install.install_libraries("fixture", entries, str(self.cache), {})
        self.assertEqual(self.path.read_bytes(), self.payload)

    def test_neoforge_provider_never_runs_java_when_checksum_authority_is_unavailable(self):
        from minecraft_launcher_lib.mod_loader._neoforge import Neoforge

        with (patch.object(preparation, "_installer_checksum", side_effect=preparation.DownloadError("checksum unavailable")),
              patch.object(preparation, "_receive") as receive,
              patch.object(lifecycle, "run") as execute,
              preparation.environment(self.progress, cache=self.cache),
              self.assertRaisesRegex(preparation.DownloadError, "контрольная сумма")):
            Neoforge().install("1.21.1", str(self.cache), {}, "java", "21.1.999")
        receive.assert_not_called()
        execute.assert_not_called()
        self.assertFalse(list(self.cache.rglob("installer.jar")))

    def test_game_repair_requires_expected_checksum_even_for_an_existing_valid_zip(self):
        installed = "fabric-loader-fixture"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.payload)
        game._atomic_json(game._manifest_path(self.cache, installed), {"libraries": [
            {"name": "org.example:fixture:1", "url": "https://maven.fabricmc.net/"}]})
        with (patch.object(preparation, "_receive", side_effect=TimeoutError),
              self.assertRaises(preparation.DownloadError)):
            game._repair_loader_files(self.cache, installed, self.messages.append)
        self.assertEqual(self.path.read_bytes(), self.payload)
        with patch.object(preparation, "_receive", side_effect=self.receive) as receive:
            game._repair_loader_files(self.cache, installed, self.messages.append)
        self.assertEqual([call.args[0] for call in receive.call_args_list], [self.url + ".sha256"])
        with patch.object(preparation, "_receive", side_effect=AssertionError("verified offline repair")):
            game._repair_loader_files(self.cache, installed, self.messages.append)

    def runtime_metadata(self, digest, *, compressed=False):
        platform_url = "https://runtime.example.invalid/manifest"
        binary_url = "https://runtime.example.invalid/objects/fixture"
        download = {"raw": {"url": binary_url, "sha1": digest}}
        if compressed:
            download["lzma"] = {"url": binary_url + "-lzma"}
        catalog = {"linux": {"fixture-runtime": [
            {"manifest": {"url": platform_url}, "version": {"name": "fixture-version"}}]}}
        platform = {"files": {"lib/jspawnhelper": {
            "type": "file", "executable": True, "downloads": download}}}

        def response(url, **_kwargs):
            return SimpleNamespace(json=lambda: platform if url == platform_url else catalog)

        return response, binary_url

    def test_runtime_helpers_require_vendor_checksum_before_cache_reuse_chmod_and_inventory(self):
        target = self.cache / "runtime/fixture-runtime/linux/fixture-runtime/lib/jspawnhelper"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"unverified existing runtime helper")
        inventory = target.parents[2] / "fixture-runtime.sha1"
        for digest in (None, "", "g" * 40):
            with self.subTest(digest=digest):
                response, _ = self.runtime_metadata(digest)
                with (patch.object(preparation, "metadata_response", side_effect=response),
                      patch.object(mc.runtime, "_get_jvm_platform_string", return_value="linux"),
                      patch.object(preparation, "_receive") as receive,
                      patch.object(lifecycle, "run") as chmod,
                      preparation.environment(self.progress, cache=self.cache),
                      self.assertRaises((ValueError, preparation.DownloadError))):
                    mc.runtime.install_jvm_runtime("fixture-runtime", self.cache, max_workers=1)
                receive.assert_not_called()
                chmod.assert_not_called()
                self.assertFalse(inventory.exists())
                self.assertEqual(target.read_bytes(), b"unverified existing runtime helper")

    def test_runtime_lzma_verifies_plain_vendor_digest_for_extensionless_executables(self):
        payload = b"verified runtime helper bytes"
        expected = hashlib.sha1(payload).hexdigest()
        response, binary_url = self.runtime_metadata(expected, compressed=True)
        target = self.cache / "runtime/fixture-runtime/linux/fixture-runtime/lib/jspawnhelper"

        def receive(url, output, *_args, **_kwargs):
            self.assertEqual(url, binary_url + "-lzma")
            output.write(lzma.compress(payload))
            return {}, url

        with (patch.object(preparation, "metadata_response", side_effect=response),
              patch.object(mc.runtime, "_get_jvm_platform_string", return_value="linux"),
              patch.object(preparation, "_receive", side_effect=receive),
              patch.object(lifecycle, "run") as chmod,
              preparation.environment(self.progress, cache=self.cache)):
            mc.runtime.install_jvm_runtime("fixture-runtime", self.cache, max_workers=1)
        self.assertEqual(target.read_bytes(), payload)
        self.assertIn(expected, (target.parents[2] / "fixture-runtime.sha1").read_text())
        chmod.assert_called_once()


if __name__ == "__main__":
    unittest.main()
