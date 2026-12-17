"""No game or untrusted code is run. Real transfer/staging on a simulated Steam carrier."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from launcher import friend_join, friend_mods as fm, privacy, private_mods as pm, product, steam_lan_link
from tests import test_friend_mods as catalog, test_steam_mod_sync as transport
from tests.test_steam_lan_link import HOST, GUEST
from main import App


class Settings(unittest.TestCase):
    def test_default_autosave_reopen_and_revoke(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "1" * 40)))
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "BlockHarbor-Dev"
        app = App(root)
        self.addCleanup(app.close)
        self.assertFalse(privacy.private_mods_enabled(app.store))
        self.assertNotIn("online", app.ui_job_snapshot())
        self.assertFalse(hasattr(app, "presence"))
        for invalid in ("1", 1, 0, {}, None):
            with self.assertRaises(ValueError):
                app.action("settings", {"allowPrivateMods": invalid})
        first = {"settingsSession": "e" * 32, "settingsRevision": 1, "allowPrivateMods": True}
        result = app.action("settings", first)
        self.assertIs(result["settings"]["allowPrivateMods"], True)
        self.assertTrue(privacy.private_mods_enabled(app.store))
        other = App(root)
        self.addCleanup(other.close)
        self.assertTrue(privacy.private_mods_enabled(other.store))
        other.action("settings", {"memory": "auto"})
        self.assertTrue(privacy.private_mods_enabled(app.store))
        with patch.object(product, "_identity", product.make_identity("stable", "1" * 40)):
            self.assertFalse(privacy.private_mods_enabled(other.store))
            with self.assertRaises(ValueError):
                other.action("settings", {"allowPrivateMods": True})
            with self.assertRaises(ValueError):
                other.action("friendPreflight", {"code": "", "id": "a"*32})
        app.action("settings", {**first, "settingsRevision": 2, "allowPrivateMods": False})
        app.action("settings", first)
        self.assertFalse(privacy.private_mods_enabled(other.store))


class Transfer(unittest.TestCase):
    def setUp(self):
        self.lib = catalog.ModSyncTests()
        self.addCleanup(self.lib.doCleanups)
        self.lib.setUp()
        self.h = self.lib.instance
        self.g = self.lib.root / "guest"
        self.g.mkdir()
        self.lib.mods.mkdir()
        self.data = catalog.jar("mymod", title="x" * 34000)
        (self.lib.mods / "Автор + 2.jar").write_bytes(self.data)
        self.digest = catalog.sha(self.data)
        self.manifest = (self.digest,)
        self.offer = Mock(return_value=True)
        self.accept = Mock(return_value=True)
        self.enabled = True
        self.allowed = lambda: self.enabled

    def exchange(self, sending):
        ex = pm.Exchange(self.h if sending else self.g, "1.16.2", "fabric", self.allowed,
                         self.offer if sending else self.accept, GUEST if sending else HOST,
                         self.manifest, self.manifest, host=sending)
        self.addCleanup(ex.close)
        return ex

    def run_transfer(self, change=lambda p: p):
        h, g = self.exchange(True), self.exchange(False)
        def send(payload):
            self.assertLessEqual(len(payload), 16001)
            g.receive(change(payload))
            return True

        def answer(payload):
            h.receive(payload)
            return True

        deadline = time.monotonic() + 5
        while not (g.done and h.done):
            self.assertLess(time.monotonic(), deadline)
            h.step(send)
            g.step(answer)
            time.sleep(.002)
        return g

    def test_mixed_public_private_exact_recheck_and_rollback(self):
        official = self.lib.add("official")
        missing = (official, self.digest)
        unknown = []
        public = fm.resolve(missing, "1.16.2", "fabric", lambda: False, unknown=unknown)
        self.assertEqual(unknown, [self.digest])
        self.assertEqual([f.digest for f in public], [official])
        g = self.run_transfer()
        self.assertFalse(g.error)
        self.offer.assert_called_once()
        self.accept.assert_called_once()
        self.assertEqual(g.files[0].content, self.data)
        self.assertFalse((self.g / "mods").exists())
        plan = fm.prepare(self.g, "1.16.2", "fabric", missing, lambda s: None, lambda: False, private=g.files)
        self.addCleanup(plan.close)
        self.assertEqual(plan.commit(), 2)
        self.assertEqual((self.g / "mods/Автор + 2.jar").read_bytes(), self.data)
        plan.rollback()
        self.assertFalse((self.g / "mods").exists())

    def test_rejected_record_does_not_downgrade(self):
        digest = self.lib.add("rejected")
        self.lib.projects["rejected"]["status"] = "rejected"
        unknown = []
        with self.assertRaises(ValueError):
            fm.resolve((digest, self.digest), "1.16.2", "fabric", lambda: False, unknown=unknown)
        self.assertEqual(unknown, [])

    def test_changed_source_or_disabled_offer_never_discloses_file(self):
        (self.lib.mods / "Автор + 2.jar").rename(self.lib.mods / "Автор + 2.jar.disabled")
        self.assertTrue(self.run_transfer().error)
        self.offer.assert_not_called()
        self.accept.assert_not_called()

    def test_bad_name_traversal_size_corrupt_hash_and_unexpected_bytes(self):
        g = self.exchange(False)
        g.receive(b'Dboo')
        self.assertTrue(g.error)
        g = self.exchange(False)
        g.receive(b'L[["../mod.jar", 1]]')
        self.assertTrue(g.error)
        self.accept.assert_not_called()
        f = fm._File("ok.jar", self.digest, len(self.data), "", self.data)
        for bad in (replace(f, name="A\u202eb.jar"), replace(f, name="CON.jar"), replace(f, size=pm.MAX_TOTAL+1),
                    replace(f, name="bad.exe"), replace(f, url="file:///bad"), replace(f, digest=b"a"*64)):
            with self.assertRaises(ValueError):
                pm.validate([bad], require_content=True)
        result = self.run_transfer(lambda p: p if p[:1] != b"D" else p[:-1] + bytes([p[-1] ^ 1]))
        self.assertTrue(result.error)
        self.assertFalse(result.files)
        self.assertFalse((self.g / "mods").exists())

    def test_revocation_and_decline_on_either_end(self):
        self.offer.return_value = False
        self.assertTrue(self.run_transfer().error)
        self.accept.assert_not_called()
        self.offer.return_value = True
        self.accept.return_value = False
        self.assertTrue(self.run_transfer().error)
        self.accept.return_value = True
        def revoke(peer, files, sending):
            self.enabled = False
            return True
        self.accept.side_effect = revoke
        self.assertTrue(self.run_transfer().error)
        self.assertFalse((self.g / "mods").exists())

    def test_selection_required_then_only_approved_sha_reaches_restart(self):
        fixture = transport.ModHandshakeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        # Test old Forge 1.12 route including legacy descriptor in the mod.
        (self.lib.mods / "Автор + 2.jar").unlink()
        legacy = catalog.jar("custom", "legacy")
        (self.lib.mods / "custom.jar").write_bytes(legacy)
        restart, notify = Mock(), Mock()
        host = friend_join.FriendJoin(self.h, "1.12", "forge", {}, Mock(), notify,
                                      allowed=self.allowed, confirm=self.offer)
        guest = friend_join.FriendJoin(self.g, "1.12", "forge", {}, restart, notify,
                                       allowed=self.allowed, confirm=self.accept)
        for worker, link in [(host, fixture.host), (guest, fixture.guest)]:
            worker.scan.result(timeout=4)
            worker.attach(link)
            self.addCleanup(worker.disconnect)
        observer = SimpleNamespace(browsing=False, world=None, title=True, menu=fixture.menu,
                                   channel=SimpleNamespace(world=lambda: None, menu=lambda: fixture.menu))
        fixture.pump(discover=True)
        self.offer.assert_not_called()
        self.accept.assert_not_called()
        fixture.accept()
        fixture.pump()
        # A request with the wrong tunnel nonce cannot trigger a prompt.
        fixture.host._control(fixture.hp, steam_lan_link._PRIVATE + bytes(48) + b"?" + catalog.sha(legacy),
                              fixture.net.now)
        self.offer.assert_not_called()
        for _ in range(300):
            fixture.pump(1)
            guest.step(fixture.guest, observer, (), fixture.net.now)
            if restart.called or notify.called:
                break
            time.sleep(.005)
        notify.assert_not_called()
        restart.assert_called_once()
        ticket, mine, selected = restart.call_args.args
        self.assertTrue(selected())
        self.assertEqual(mine, ())
        self.assertEqual(ticket.private[0].content, legacy)
        self.assertEqual(ticket.required, {catalog.sha(legacy)})
        self.assertTrue(self.offer.call_args.args[2])
        self.assertFalse(self.accept.call_args.args[2])
        self.enabled = False
        self.assertFalse(selected())
        self.assertFalse((self.g / "mods").exists())
