"""Native e4steam pregame jobs over two in-memory authenticated carriers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import (friend_mods, friend_preflight as preflight, lan_login,
                      lifecycle, private_mods, product, steam_lan, steam_lan_link)
from tests.test_friend_mods import jar, sha
from tests.test_room_transport import Network
from tests.test_steam_lan_link import HOST, GUEST, OTHER


class Routing(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "f" * 40)))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))

    def test_no_double_stack_and_all_released_modded_steam_targets_cover_one_route(self):
        count = {}
        for loader in ("forge", "fabric", "quilt", "neoforge"):
            rows = steam_lan._published()[loader] & steam_lan._RELEASES
            for version in rows:
                self.assertNotEqual(preflight.eligible(version, loader), steam_lan.eligible(version, loader),
                                    (loader, version))
            count[loader] = sum(preflight.eligible(v, loader) for v in rows)
        self.assertEqual(count, {"forge": 22, "fabric": 37, "quilt": 34, "neoforge": 22})
        for version in steam_lan._RELEASES:
            self.assertFalse(preflight.eligible(version, "vanilla"))
            self.assertTrue(steam_lan.eligible(version, "vanilla"))
        self.assertFalse(preflight.eligible("1.20-pre1", "fabric"))
        with patch.object(product, "_identity", product.make_identity("stable", "e" * 40)):
            self.assertFalse(preflight.eligible("1.20.1", "forge"))
        with patch.object(steam_lan, "_platform", return_value=False):
            self.assertFalse(preflight.eligible("1.20.1", "forge"))

    def test_pre_1_7_legacy_login_including_all_full_address_worlds(self):
        self.assertTrue(steam_lan._FULL_ADDRESS.issubset(lan_login._LEGACY))
        for version in steam_lan._RELEASES:
            legacy = tuple(map(int, version.split("."))) < (1, 7)
            gate = lan_login.LoginGate({"pid": 7}, version)
            self.assertEqual(gate._legacy, legacy, version)
            if legacy:
                data = (b"\x02\x31\0\x03" + "abc".encode("utf-16-be") + b"\0\x09"
                        + "127.0.0.1".encode("utf-16-be") + (44444).to_bytes(4, "big"))
                self.assertEqual(lan_login._intent(data, 44444, gate._legacy), "login")
                self.assertEqual(lan_login._intent(b"\xfe", 44444, gate._legacy), "status")

    def test_only_explicit_development_action_with_a_valid_code_or_host(self):
        app = Mock()
        app.store.profile.return_value = {"version": "1.20.1", "loader": "forge"}
        for code in [False, None, "..", "А" * 16, "a" * 17, "A-" * 16, " ", []]:
            with self.assertRaises(ValueError):
                preflight.start(app, {"id": "build", "code": code})
        with self.assertRaises(ValueError):
            preflight.start(app, {"id": "build", "code": "", "peer": OTHER})
        app.start_job.assert_not_called()
        for code in ("", "abcd-efgh-1234-5678", "ABCDEFGH12345678"):
            preflight.start(app, {"id": "build", "code": code})
            self.assertTrue(app.start_job.call_args.kwargs["cancellable"])
            self.assertEqual(app.start_job.call_args.kwargs["job_data"],
                             {"kind": "friend-preflight", "profileId": "build"})

    def test_busy_launcher_blocks_steam_start(self):
        app = Mock()
        app.store.profile.return_value = {"version": "1.20.1", "loader": "forge"}
        app.coordinator.snapshot.return_value = {"runningProfiles": ["other"]}
        with patch.object(steam_lan_link, "_carrier") as factory, self.assertRaises(ValueError):
            preflight._run(app, "id", "1.20.1", "forge", "", Mock())
        factory.assert_not_called()


class Paired(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a" * 40)))
        self.net = Network()
        self.addCleanup(self.net.close)
        self.h, self.g = self.create(HOST), self.create(GUEST)
        self.hp, self.gp = self.net.connect(HOST, GUEST)
        self.net.pump(5)
        self.version, self.loader = "1.20.1", "fabric"

    def create(self, name):
        link = self.net.add(name)
        self.net.providers[name].local_identity = lambda: name[6:]
        return link

    def test_no_pairing_with_wrong_build_code_or_relayed_steam_id(self):
        host = preflight._Pair(self.h, self.version, self.loader, "")
        for version, loader, code in (("1.20.2", self.loader, host.code),
                                      (self.version, "quilt", host.code),
                                      (self.version, self.loader, "0" * 16)):
            guest = preflight._Pair(self.g, version, loader, code)
            host._last_offer = 0
            host.poll()
            guest.poll()
            host.poll()
            self.assertIsNone(guest.peer)
            self.assertIsNone(host.peer)
        other = self.create(OTHER)
        hp, op = self.net.connect(HOST, OTHER)
        self.net.pump(5)
        guest = preflight._Pair(self.g, self.version, self.loader, host.code)
        guest._pair(self.gp, b"H" + host._tag(hp, b"H"))
        self.assertIsNone(guest.peer)
        host._last_offer = 0
        host.poll()
        guest.poll()
        host.poll()
        self.assertIs(host.peer, self.hp)
        self.assertIs(guest.peer, self.gp)
        self.assertEqual(host.session, guest.session)
        self.assertFalse(any(host.code.encode() in data for p in self.net.providers.values()
                             for _, data in p.sent))
        other.send_stream(op, preflight._PREFIX + b"D" + guest._proof(b"C", False) + b"C")
        self.g.send_stream(self.gp, preflight._PREFIX + b"D" + guest._proof(b"C", True) + b"C")
        self.g.send_stream(self.gp, preflight._PREFIX + b"D" + guest._proof(b"P", False) + b"C")
        self.assertEqual(host.poll(), [])
        self.g.close()
        with self.assertRaises(ValueError):
            host.poll()

    def test_expiry_and_cancel_before_sending_inventory(self):
        host = preflight._Pair(self.h, self.version, self.loader, "")
        with lifecycle.bind(lifecycle.CancellationScope()) as scope:
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                host.poll()
        host.deadline = 0
        with self.assertRaises(ValueError):
            host.poll()

    def test_malformed_duplicate_and_oversize_lists(self):
        for raw in (b"x", b"a" * 128, b"".join(i.to_bytes(64, "big") for i in range(241))):
            with self.assertRaises(ValueError):
                preflight._digests(raw, self.loader)

    def run_pair(self, *, enabled=True, accept=True, missing=True):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source, self.target = root / "source", root / "target"
        for folder in (self.source, self.target):
            (folder / "mods").mkdir(parents=True)
            (folder / "mods" / "common.jar").write_bytes(jar("common"))
        self.content = jar("homemade", description="a" * 44000)
        if missing:
            (self.source / "mods" / "mine.jar").write_bytes(self.content)

        def app(folder):
            settings = {"allowPrivateMods": "1" if enabled else "0"}
            return SimpleNamespace(
                coordinator=SimpleNamespace(snapshot=lambda: {"runningProfiles": []}),
                require_profile_idle=Mock(), closing=threading.Event(),
                store=SimpleNamespace(folder=lambda pid: folder, get=settings.get,
                                      profile=lambda pid: {"version": self.version, "loader": self.loader}))

        host_status, guest_status = Mock(), Mock()
        sent = threading.Event()
        codes = []

        def show(update):
            if update.get("friendCode"):
                codes.append(update["friendCode"])
                sent.set()

        host_status.progress.side_effect = show
        self.confirm = self.enterContext(patch.object(private_mods, "confirm", return_value=accept))
        self.api = self.enterContext(patch.object(friend_mods, "_metadata", return_value={}))
        self.enterContext(patch.object(steam_lan_link, "_carrier", side_effect=[self.h, self.g]))
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(preflight, "_WAIT", 5), \
                patch.object(preflight, "_TRANSFER", 7):
            host = pool.submit(preflight._run, app(self.source), "id", self.version, self.loader, "", host_status)
            self.assertTrue(sent.wait(2))
            guest = pool.submit(preflight._run, app(self.target), "id", self.version, self.loader,
                                preflight._parse(codes[0]), guest_status)
            self.host, self.guest = host, guest
        self.assertEqual(host_status.progress.call_args.args[0], {"friendCode": None})
        self.assertNotIn(codes[0], repr(host_status.call_args_list))
        self.progress = [x.args[0]["friendDownload"] for x in guest_status.progress.call_args_list
                         if x.args[0].get("friendDownload")]

    def test_missing_private_file_verified_then_installed_no_double_prompt(self):
        self.run_pair()
        self.assertIn("передан", self.host.result())
        self.assertIn("Моды установлены", self.guest.result())
        self.assertEqual(self.confirm.call_count, 2)
        self.assertEqual(self.progress[-1], {"done": len(self.content), "total": len(self.content)})
        self.assertEqual([call.args[0].peer_id for call in self.confirm.call_args_list], [GUEST, HOST])
        self.assertEqual([call.args[2] for call in self.confirm.call_args_list], [True, False])
        self.assertEqual(self.confirm.call_args.args[1][0].digest, sha(self.content))
        self.assertEqual((self.target / "mods" / "mine.jar").read_bytes(), self.content)
        self.assertEqual((self.source / "mods" / "mine.jar").read_bytes(), self.content)
        self.assertEqual(len(list((self.target / "mods").iterdir())), 2)

    def test_declined_private_exchange_does_not_install(self):
        self.run_pair(accept=False)
        self.assertEqual(self.confirm.call_count, 1)
        self.assertIsInstance(self.host.exception(), ValueError)
        self.assertIsInstance(self.guest.exception(), ValueError)
        self.assertFalse((self.target / "mods" / "mine.jar").exists())

    def test_opt_out_cannot_trigger_confirmation_or_installation(self):
        self.run_pair(enabled=False)
        self.confirm.assert_not_called()
        self.assertIsInstance(self.host.exception(), ValueError)
        self.assertIsInstance(self.guest.exception(), ValueError)
        self.assertFalse((self.target / "mods" / "mine.jar").exists())

    def test_matching_files_skip_catalog_and_transfer(self):
        self.run_pair(missing=False)
        self.assertIn("передан", self.host.result())
        self.assertIn("уже есть", self.guest.result())
        self.api.assert_not_called()
        self.confirm.assert_not_called()
