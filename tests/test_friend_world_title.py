"""A LAN name is accepted only for an active, local, JVM-owned announcement."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import friend_world_title as titles


class TitleTests(unittest.TestCase):
    def setUp(self):
        self.clock = 1.0
        self.identity = {"pid": 77, "birth": "stamp"}
        self.socket = Mock()
        self.source = ("192.168.1.20", 35552)
        self.world = SimpleNamespace(port=45567, source="3" * 32, valid=lambda: True, revoked=threading.Event())
        self.observer = SimpleNamespace(identity=self.identity, world=self.world, full_address=False)
        self.title = titles.Title()
        self.addCleanup(self.title.close)
        self.enterContext(patch.object(titles.time, "monotonic", side_effect=lambda: self.clock))
        self.enterContext(patch.object(titles.steam_lan, "_receiver", return_value=self.socket))
        self.enterContext(patch.object(titles.steam_lan, "_udp_ports", return_value=({35552}, False)))
        self.enterContext(patch.object(titles.steam_lan, "_local", side_effect=lambda a: a == self.source[0]))
        self.identity_of = self.enterContext(patch.object(titles.sessions, "process_identity", return_value=self.identity))

    def test_unowned_malformed_and_other_world_packets_are_ignored(self):
        good = "[MOTD]Мир у реки[/MOTD][AD]45567[/AD]".encode()
        self.socket.recvfrom.side_effect = [
            (good, ("192.168.1.21", 35552)), (good, ("192.168.1.20", 35551)),
            (good.replace(b"45567", b"45568"), self.source),
            (good.replace(b"[MOTD]", b"[MOTD][AD]"), self.source),
            (b"[MOTD]\xff[/MOTD][AD]45567[/AD]", self.source), BlockingIOError(),
            (good, self.source)]
        self.assertEqual(self.title.read(self.observer), "")
        self.assertEqual(self.title.read(self.observer), "")  # bounded poll frequency
        self.clock += 1
        self.assertEqual(self.title.read(self.observer), "Мир у реки")
        self.socket.close.assert_called_once()
        self.assertEqual(self.title.read(self.observer), "Мир у реки")
        self.world.revoked.set()
        self.assertEqual(self.title.read(self.observer), "")

    def test_same_pid_new_process_or_expired_world_has_no_title(self):
        self.socket.recvfrom.side_effect = [(b"[MOTD]Test[/MOTD][AD]45567[/AD]", self.source),
                                            BlockingIOError()] * 2
        self.identity_of.return_value = dict(self.identity, birth="new")
        self.assertEqual(self.title.read(self.observer), "")
        self.clock += 1
        self.identity_of.return_value = self.identity
        self.world.valid = lambda: False
        self.assertEqual(self.title.read(self.observer), "")
        self.clock += 12
        self.assertEqual(self.title.read(self.observer), "")
        self.socket.close.assert_called_once()

    def test_legacy_announcement_must_match_the_known_sender_and_local_interface(self):
        self.world.source = 35552
        self.observer.full_address = True
        self.socket.recvfrom.side_effect = [
            (b"[MOTD]Other[/MOTD][AD]10.0.1.1:45567[/AD]", self.source),
            (b"[MOTD]Wrong[/MOTD][AD]0.0.0.0:45567[/AD]", ("192.168.1.20", 35553)),
            (b"[MOTD]Owned[/MOTD][AD]0.0.0.0:45567[/AD]", self.source)]
        self.assertEqual(self.title.read(self.observer), "Owned")
        self.observer.world = None
        self.assertEqual(self.title.read(self.observer), "")


if __name__ == "__main__":
    unittest.main()
