"""Full-sized test on a simulated Steam carrier. Never load or execute a JAR."""
from collections import deque
from contextlib import closing
from io import BytesIO
import os
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from launcher import friend_join, friend_mods, private_mods
from tests import test_friend_mods as catalog, test_steam_mod_sync as transport


def fixture(mid, size=0):
    result = catalog.jar(mid, "legacy")
    if not size:
        return result

    def pad(length):
        buf = BytesIO(result)
        with ZipFile(buf, "a") as jar:
            jar.writestr("assets/size-test.bin", bytes(length))
        return buf.getvalue()

    return pad(size - len(pad(0)))


class FullExchange(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("BH_MAX_PRIVATE") == "1", "requires 1 GiB temporary storage")
    def test_280_mods_40_missing_20_private_200_mib(self):
        fx = transport.ModHandshakeTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        for provider in fx.net.providers.values():
            provider.sent = deque(maxlen=8)  # avoid logging a full copy of the 200 MiB body
        lib = catalog.ModSyncTests()
        self.addCleanup(lib.doCleanups)
        lib.setUp()
        lib.loader, lib.version = "forge", "1.12"
        host, guest = lib.instance, lib.root / "guest"
        lib.mods.mkdir()
        (guest / "mods").mkdir(parents=True)
        for i in range(240):
            mid = f"existing{i}"
            data = fixture(mid)
            for folder in (host, guest):
                (folder / "mods" / (mid + ".jar")).write_bytes(data)
        for i in range(20):
            mid = f"publicmod{i}"
            data = fixture(mid)
            lib.add(mid, data=data)
            (lib.mods / (mid + ".jar")).write_bytes(data)
            path = lib.mods / f"private{i}.jar"
            path.write_bytes(fixture(f"localmod{i}", 10 * 1024**2))
            self.assertEqual(path.stat().st_size, 10 * 1024**2)
        notify, restart = Mock(), Mock()
        for folder, link in ((host, fx.host), (guest, fx.guest)):
            worker = friend_join.FriendJoin(folder, "1.12", "forge", {}, restart, notify, allowed=lambda: True)
            self.addCleanup(worker.disconnect)
            worker.scan.result(timeout=60)
            worker.attach(link)
        observer = SimpleNamespace(browsing=False, world=None, title=True, menu=fx.menu,
                                   channel=SimpleNamespace(world=lambda: None, menu=lambda: fx.menu))
        fx.accept()
        deadline = time.monotonic() + 90
        while not (restart.called or notify.called):
            self.assertLess(time.monotonic(), deadline)
            fx.pump(1, step=.01)
            worker.step(fx.guest, observer, (), fx.net.now)
            if not worker.exchange or not worker.exchange.received:
                time.sleep(.002)
        notify.assert_not_called()
        restart.assert_called_once()
        ticket, original, current = restart.call_args.args
        self.addCleanup(private_mods.release, ticket.private)
        self.assertTrue(current())
        self.assertEqual((len(original), len(ticket.required), len(ticket.private)), (240, 280, 20))
        self.assertEqual(sum(file.size for file in ticket.private), 200 * 1024**2)
        with closing(friend_mods.prepare(guest, "1.12", "forge", ticket.selection.hashes,
                                         lambda _: None, lambda: False, private=ticket.private)) as plan:
            self.assertEqual(plan.commit(), 40)
            self.assertEqual(friend_mods.inventory(guest, "1.12", "forge"), ticket.selection.hashes)
            plan.rollback()
            self.assertEqual(friend_mods.inventory(guest, "1.12", "forge"), original)
        self.assertFalse(list(guest.glob(".bh-join-*")))
