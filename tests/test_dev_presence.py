"""Optional, aggregated Development presence. No network required."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from launcher import online, product, sessions


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "d"*40)))
        self.enterContext(patch.object(online, "HOST", "dev.example.invalid"))

    def session(self):
        coordinator = sessions.SessionCoordinator(self.root)
        self.addCleanup(coordinator.close)
        return coordinator

    def test_windows_share_code_then_new_session_changes_it(self):
        first = self.session()
        second = self.session()
        one, two = online.Presence(first), online.Presence(second)
        key = one._membership()
        self.assertRegex(key, r"^[a-f0-9]{48}$")
        self.assertEqual(two._membership(), key)
        self.assertNotIn(first.session, key)
        first.close()
        self.assertEqual(two._membership(), key)
        second.close()
        self.assertNotEqual(online.Presence(self.session())._membership(), key)

    def test_missing_or_stale_global_count_never_shows_zero_or_local_number(self):
        client = online.Presence(self.session())
        self.assertEqual(client.snapshot(3), {"scope": "global", "count": None})
        client.data = time.monotonic(), 27
        self.assertEqual(client.snapshot(3), {"scope": "global", "count": 27})
        client.data = time.monotonic()-online.FRESH-1, 27
        self.assertIsNone(client.snapshot(3)["count"])
        with patch.object(online, "HOST", ""):
            client.start()
            self.assertIsNone(client.worker)
            self.assertEqual(client.snapshot(2), {"scope": "local", "count": 2})

    def test_stable_and_invalid_or_stale_responses_never_publish(self):
        key = "e"*48
        with patch.object(online.http.client, "HTTPSConnection") as connect, patch.object(online.tls, "context"):
            with patch.object(product, "_identity", product.make_identity("stable")):
                with self.assertRaises(ValueError):
                    online._send(key)
                connect.assert_not_called()
            con = connect.return_value
            response = con.getresponse.return_value
            response.status = 200
            for value in [True, -1, 0, 1.1, None, "2", 1000001]:
                response.read.return_value = json.dumps({"count": value}).encode()
                with self.assertRaises(ValueError):
                    online._send(key)
            response.read.return_value = b'{"count":2}'
            self.assertEqual(online._send(key), 2)
            self.assertEqual(con.request.call_args.args, ("POST", "/v1/online"))
            self.assertEqual(con.request.call_args.kwargs["body"], key.encode())
            response.status = 302
            with self.assertRaises(ValueError):
                online._send(key)

    def test_two_workers_leave_only_after_the_last_window(self):
        with patch.object(online, "_send", return_value=1) as send:
            a, b = self.session(), self.session()
            clients = [online.Presence(a), online.Presence(b)]
            for client in clients:
                self.addCleanup(client.close)
                client.start()
                for _ in range(200):
                    if client.data:
                        break
                    time.sleep(0.01)
                self.assertEqual(client.snapshot(2)["count"], 1)
            clients[0].close()
            a.close()
            clients[1].close()
            self.assertEqual(len(send.call_args_list), 3)
            self.assertEqual(len({call.args[0] for call in send.call_args_list}), 1)
            self.assertTrue(send.call_args.kwargs.get("leave"))
