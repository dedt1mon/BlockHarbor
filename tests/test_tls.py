"""Bundled CA roots fix clean-runtime HTTPS without weakening verification."""

import io
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

from launcher import e4steam, preparation, tls, transfers, updates


class TrustTests(unittest.TestCase):
    def test_default_context_retains_system_roots_and_adds_bundled_ca(self):
        verified = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.dict(os.environ, {}, clear=True), patch.object(tls.ssl, "create_default_context", return_value=verified) as default:
            context = tls.context()
        default.assert_called_once_with()
        self.assertIs(context, verified)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)

    def test_explicit_ca_configuration_is_not_expanded_with_public_roots(self):
        for environment in ({"SSL_CERT_FILE": "managed.pem"}, {"SSL_CERT_DIR": "managed-ca"},
                            {"SSL_CERT_FILE": "managed.pem", "SSL_CERT_DIR": "managed-ca"}):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True), \
                    patch.object(tls.ssl, "create_default_context") as default, patch.object(tls.certifi, "where") as bundled:
                self.assertIs(tls.context(), default.return_value)
                default.assert_called_once_with(cafile=environment.get("SSL_CERT_FILE"), capath=environment.get("SSL_CERT_DIR"))
                bundled.assert_not_called()

    def test_invalid_explicit_ca_file_fails_closed_without_exposing_its_path(self):
        secret_path = "proxy-account-private-folder/missing.pem"
        with patch.dict(os.environ, {"SSL_CERT_FILE": secret_path}, clear=True), patch.object(tls.certifi, "where") as bundled:
            with self.assertRaisesRegex(ValueError, "SSL_CERT_FILE") as failure:
                tls.context()
        self.assertNotIn(secret_path, str(failure.exception))
        bundled.assert_not_called()

    def test_missing_bundled_ca_is_not_silently_ignored(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(tls.certifi, "where", return_value="missing-blockharbor-ca.pem"):
            with self.assertRaises(OSError):
                tls.context()

    def test_catalogued_https_uses_shared_context_and_keeps_redirect_guard(self):
        verified = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        opener = Mock()
        with patch.object(transfers, "tls_context", return_value=verified), patch.object(transfers, "build_opener", return_value=opener) as build:
            result = transfers.open_https("https://github.com/example/repo", {"github.com"})
        self.assertIs(result, opener.open.return_value)
        redirect, https = build.call_args.args
        self.assertIsInstance(redirect, transfers.SafeRedirect)
        self.assertIs(https._context, verified)
        with self.assertRaises(ValueError):
            redirect.redirect_request(None, None, 302, "", {}, "http://github.com/example/repo")

    def test_game_preparation_uses_same_context_and_bounded_redirects(self):
        verified = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        opener = Mock()
        with patch.object(preparation, "tls_context", return_value=verified), patch.object(preparation, "build_opener", return_value=opener) as build:
            preparation.urlopen(preparation.Request("https://piston-data.mojang.com/test"), timeout=5)
        redirect, https = build.call_args.args
        self.assertIsInstance(redirect, preparation._NoRedirect)
        self.assertIs(https._context, verified)

    def test_steam_transport_uses_shared_verified_download_path(self):
        request = e4steam.Request("https://github.com/Kamilhik/e4steam/releases/download/v0.3.6/core.jar", headers={"Accept": "application/octet-stream"})
        with patch.object(e4steam, "open_https") as opened:
            self.assertIs(e4steam.urlopen(request, timeout=40), opened.return_value)
        self.assertEqual(opened.call_args.args, (request.full_url, e4steam._DOWNLOAD_HOSTS))
        self.assertEqual(opened.call_args.kwargs, {"headers": {"Accept": "application/octet-stream"}, "timeout": 40})

    def test_certificate_diagnostics_retain_the_failure_type(self):
        for code, expected in ((20, "сертификат"), (9, "дату и время"), (10, "дату и время"), (62, "другого адреса"), (64, "другого адреса")):
            error = ssl.SSLCertVerificationError("https://private:password@proxy.invalid/")
            error.verify_code = code
            with self.subTest(code=code):
                message = updates._friendly_error(URLError(error))
                self.assertIn(expected, message)
                self.assertNotIn("password", message)
                self.assertNotIn("Не удалось соединиться с GitHub", message)
        self.assertEqual(tls.certificate_message(URLError("connection refused")), "")


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL is required to create ephemeral TLS test certificates")
class LiveTrustTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        root = Path(cls.temporary.name)
        cls.certificate, key = root / "test.pem", root / "test.key"
        subprocess.run([shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                        "-out", str(cls.certificate), "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "8")
                self.end_headers()
                self.wfile.write(b"verified")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(cls.certificate, key)
        cls.server.socket = server_context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_server)

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def open(self, host, context):
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
        return opener.open(f"https://{host}:{self.server.server_port}/", timeout=3)

    def test_bundled_ca_recovers_empty_system_store_but_still_checks_hostname(self):
        empty_system_context = lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.dict(os.environ, {}, clear=True), patch.object(tls.ssl, "create_default_context", side_effect=empty_system_context), \
                patch.object(tls.certifi, "where", return_value=str(self.certificate)):
            context = tls.context()
        with self.open("localhost", context) as response:
            self.assertEqual(response.read(), b"verified")
        with self.assertRaises(URLError) as failure:
            self.open("127.0.0.1", context)
        self.assertIsInstance(failure.exception.reason, ssl.SSLCertVerificationError)

    def test_untrusted_server_stays_rejected(self):
        with patch.dict(os.environ, {}, clear=True):
            context = tls.context()
        with self.assertRaises(URLError) as failure:
            self.open("localhost", context)
        self.assertIsInstance(failure.exception.reason, ssl.SSLCertVerificationError)

    def test_explicit_ca_file_works_for_real_tls(self):
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(self.certificate)}, clear=True), patch.object(tls.certifi, "where") as bundled:
            context = tls.context()
        with self.open("localhost", context) as response:
            self.assertEqual(response.read(), b"verified")
        bundled.assert_not_called()

    def test_alternate_game_transport_respects_explicit_ca_directory(self):
        import requests
        root = Path(self.temporary.name)
        subject_hash = subprocess.check_output([shutil.which("openssl"), "x509", "-in", str(self.certificate), "-hash", "-noout"], text=True).strip()
        shutil.copyfile(self.certificate, root / (subject_hash + ".0"))
        body = io.BytesIO()
        with patch.dict(os.environ, {"SSL_CERT_DIR": str(root)}, clear=True), requests.Session() as session:
            session.trust_env = False
            preparation._receive_requests(f"https://localhost:{self.server.server_port}/", body, 100, session=session)
            self.assertEqual(session.verify, str(root))
        self.assertEqual(body.getvalue(), b"verified")
