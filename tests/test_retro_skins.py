"""Retro E4Steam does not use the launcher's ordinary LAN tunnel."""
import sqlite3
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
from types import SimpleNamespace

from launcher import e4steam, lan_skins, retro_skins as retro, skin_network, skins, vanilla_skin
from tests import test_lan_skins


class RetroAppearanceTests(unittest.TestCase):
    def setUp(self):
        self.pair = test_lan_skins.Appearance()
        self.addCleanup(self.pair.doCleanups)
        self.pair.setUp()

    def exchange(self, version, name, image, model, loader="forge"):
        pair = self.pair
        base = pair.root / name
        run = base / ".blockharbor-natives" / ("launch-" + loader + "-" + version.replace(".", "_"))
        run.mkdir(parents=True)
        if not vanilla_skin.supported(version, loader):
            if image:
                skins.install_local_skin(image, base, name, model)
            skin_network.configure_receiver(base, name, has_skin=image is not None)
        selected = vanilla_skin.capture(image, model) if image else None
        with patch.object(e4steam, "_verified", return_value=True):
            exchange = retro.prepare(base / "cache", base, run, version, loader, name, selected)
        self.assertTrue(exchange.argument.endswith("bh-retro.jar=retro"))
        self.assertEqual((run / "bh-retro.jar").read_bytes(), vanilla_skin._AGENT.read_bytes())
        return exchange

    @staticmethod
    def ticket():
        return UUID(bytes=uuid4().bytes, version=3).hex + "-" + uuid4().hex

    def transfer(self, exchange, frame):
        suffix = self.ticket()
        request = exchange.mail / ("ask-" + suffix)
        incoming = exchange.mail / ("in-" + suffix)
        request.touch()
        incoming.write_bytes(frame)
        exchange.poll()
        self.assertFalse(request.exists() or incoming.exists())
        return exchange.mail / ("out-" + suffix), UUID(hex=suffix[:32])

    def test_all_pinned_retro_loaders_receive_with_registry_unavailable(self):
        found = set()
        for branch in e4steam._CATALOG["branches"]:
            if branch.get("family") != "retro":
                continue
            loader, version = branch["loaders"][0], branch["versions"][0]
            found.add((loader, version))
            with self.subTest(version=version, loader=loader):
                a = self.exchange(version, "Alpha", self.pair.a, "classic", loader)
                b = self.exchange(version, "Beta", self.pair.b, "slim", loader)
                for local, peer, name, model, expected in (
                    (a, b, "Beta", "slim", self.pair.b), (b, a, "Alpha", "classic", self.pair.a)
                ):
                    local.allow_exchange = lambda: True
                    output, peer_id = self.transfer(local, peer.receiver.outgoing)
                    self.assertEqual(output.read_bytes(), local.receiver.outgoing)
                    receiver = local.receiver
                    self.assertEqual(receiver.players, {name.lower(): peer_id})
                    if version == "1.7.10":
                        binding = receiver.run / ("bh-retro-" + str(peer_id) + ".name")
                        self.assertEqual(binding.read_text(), name)
                        entry = receiver.run / ("bh-peer-" + str(lan_skins._offline(name)) + ".skin")
                        self.assertTrue(entry.read_text().startswith("classic:"))
                    else:
                        path = receiver.csl / model / ("skin-" + name + ".png")
                        self.assertEqual(path.read_bytes(), expected)
                        receiver.cleanup()
                        self.assertFalse(path.exists())
        self.assertTrue({("forge", "1.12.2"), ("forge", "1.16.5"), ("fabric", "1.16.5")} <= found)

    def test_sharing_is_rechecked_before_every_transfer_in_both_directions(self):
        a = self.exchange("1.12.2", "Alpha", self.pair.a, "classic")
        b = self.exchange("1.12.2", "Beta", self.pair.b, "slim")
        pending = a.mail / ("ask-" + self.ticket())
        pending.touch()
        a.poll()  # Until the launcher attaches this game, no permission exists.
        self.assertEqual(list(a.mail.iterdir()), [pending])
        a.allow_exchange = lambda: False
        a.poll()
        self.assertFalse(list(a.mail.iterdir()))
        for allow in (lambda: False, Mock(side_effect=sqlite3.OperationalError("busy"))):
            a.allow_exchange = allow
            for prefix in ("in", "ask"):
                path = a.mail / (prefix + "-" + self.ticket())
                path.write_bytes(b.receiver.outgoing if prefix == "in" else b"")
                a.poll()
                self.assertFalse(list(a.mail.iterdir()))
                self.assertFalse(a.receiver.players)

    def test_missing_or_replaced_core_does_not_load_the_addon(self):
        base = self.pair.root
        run = base / ".blockharbor-natives" / "launch-test"
        run.mkdir(parents=True)
        (base / "mods").mkdir()
        for version, loader in (("1.12.2", "forge"), ("1.16.5", "fabric"), ("1.12", "vanilla"),
                                ("1.21.1", "neoforge"), ("1.16.2", "forge")):
            self.assertIsNone(retro.prepare(base, base, run, version, loader, "Alpha", None))
        (base / "mods" / e4steam._plan("1.12.2", "forge")[0].filename).write_bytes(b"wrong jar")
        self.assertIsNone(retro.prepare(base, base, run, "1.12.2", "forge", "Alpha", None))
        self.assertFalse(list(run.iterdir()))

    def test_isolated_fabric_checks_the_captured_mod_not_the_live_folder(self):
        base = self.pair.root
        run = base / ".blockharbor-natives" / "launch-fabric"
        run.mkdir(parents=True)
        revision = SimpleNamespace(mod_inputs=True, directory=base / "private")
        with patch.object(e4steam, "_verified", return_value=False) as check:
            self.assertIsNone(retro.prepare(base, base, run, "1.16.5", "fabric", "Alpha", None, revision=revision))
        self.assertEqual(check.call_args.args[0].parent, revision.directory / "inputs" / "m")

    def test_invalid_frames_do_not_create_a_profile(self):
        a = self.exchange("1.12.2", "Alpha", None, "classic")
        a.allow_exchange = lambda: True
        for frame in (b"/bad".ljust(16, b"\0") + b"-", b"x" * 16402,
                      b"Beta".ljust(16, b"\0") + b"Q" + bytes(lan_skins.CANVAS)):
            path = a.mail / ("in-" + self.ticket())
            path.write_bytes(frame)
            a.poll()
            self.assertFalse(a.receiver.players)
            self.assertFalse(a.receiver.csl.exists())
            self.assertFalse(path.exists())
