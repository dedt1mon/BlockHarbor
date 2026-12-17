"""Bounded manifests use one or two ordered, authenticated Steam frames."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import unittest
from unittest.mock import Mock, patch

from launcher import friend_mods, friend_preflight, private_mods, room_wire, steam_lan_link as lan
from tests import test_friend_preflight as native, test_steam_mod_sync as steam
from tests.test_steam_lan_link import HOST


def hashes(count):
    return tuple(hashlib.sha512(str(index).encode()).digest() for index in range(count))


class Framing(unittest.TestCase):
    def test_old_lists_unchanged_and_all_new_sizes_fit_both_lanes(self):
        for single in (b"+", b"M"):
            for size in (0, 1, 239, 240, *range(241, 281)):
                values = hashes(size)
                frames = lan.manifest_frames(values, "fabric", single)
                if size <= 240:
                    self.assertEqual(frames, ((single, b"".join(values)),))
                else:
                    self.assertEqual(len(frames), 2)
                reader = lan.ManifestReader(single)
                for i, (kind, body) in enumerate(frames):
                    self.assertLessEqual(len(lan._REPLY) + 48 + len(kind) + len(body), room_wire.MAX_STREAM)
                    result = reader.feed(kind, body, "fabric")
                    self.assertEqual(result, values if i == len(frames) - 1 else None)
        with self.assertRaises(ValueError):
            lan.manifest_frames(hashes(281), "fabric")

    def test_incomplete_oversize_out_of_order_and_mixed_parts_never_form_a_manifest(self):
        first, last = lan.manifest_frames(hashes(280), "fabric")
        different = lan.manifest_frames(hashes(279) + (bytes(64),), "fabric")[1]
        self.assertNotEqual(last, different)
        for packet in (last, (b"+", b"".join(hashes(241))), (b"[", first[1][:-1]),
                       (b"[", (281).to_bytes(2, "big") + first[1][2:])):
            with self.assertRaises(ValueError):
                lan.ManifestReader().feed(*packet, "fabric")
        with self.assertRaises(ValueError):
            lan.ManifestReader().feed(*first, "vanilla")
        for packet in (first, different, (b"+", b""), (b"]", last[1][64:]), (b"]", last[1]+bytes(64))):
            reader = lan.ManifestReader()
            self.assertIsNone(reader.feed(*first, "fabric"))
            with self.assertRaises(ValueError):
                reader.feed(*packet, "fabric")

    def test_duplicates_across_parts_fail_even_with_valid_checksum(self):
        data = b"".join(hashes(240) + hashes(1))
        head = (241).to_bytes(2, "big") + hashlib.sha256(data).digest() + data[:-64]
        reader = lan.ManifestReader()
        self.assertIsNone(reader.feed(b"[", head, "quilt"))
        with self.assertRaises(ValueError):
            reader.feed(b"]", data[-64:], "quilt")


class GameManifest(unittest.TestCase):
    def setUp(self):
        self.lan = fixture = steam.ModHandshakeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.manifest = hashes(280)
        fixture.host.inventory.return_value = self.manifest

    def test_busy_second_part_retries_without_resending_first_or_approving_early(self):
        fx = self.lan
        original = fx.net.transports[HOST].send_stream

        def busy(peer, raw):
            if raw.startswith(lan._REPLY) and raw[len(lan._REPLY)+48:][:1] == b"]":
                raise BufferError()
            return original(peer, raw)

        with patch.object(fx.net.transports[HOST], "send_stream", side_effect=busy):
            fx.accept()
            fx.pump(30, step=.08)
            self.assertIsNone(fx.guest.pending())
            self.assertFalse(fx.guest.dispatch(fx.channel))
            self.assertFalse(fx.host._leases[fx.hp].answered)
            self.assertEqual(len(fx.host._leases[fx.hp].replies), 1)
            self.assertTrue(fx.guest._join.reader.head)
            tag = fx.guest._join.tunnel.nonce + bytes(16)
            tail = lan.manifest_frames(self.manifest, "forge")[1]
            fx.guest._control(fx.gp, lan._REPLY + tag + b"".join(tail), fx.net.now)
            self.assertIsNone(fx.guest.pending())
        fx.pump()
        self.assertEqual(fx.guest.pending().hashes, self.manifest)
        fx.host.inventory.assert_called_once()
        sent = [room_wire.decode(raw).payload for peer, raw in fx.net.providers[HOST].sent]
        self.assertEqual([f[len(lan._REPLY)+48:][:1] for f in sent if f.startswith(lan._REPLY)],
                         [b"[", b"]"])
        self.assertLessEqual(max(map(len, sent)), room_wire.MAX_STREAM)
        pending = fx.guest.pending()
        fx.restarted(pending)
        self.assertEqual(fx.guest.pending().hashes, self.manifest)
        self.assertTrue(fx.guest.approve(fx.guest.pending()))
        self.assertTrue(fx.guest.dispatch(fx.channel))

    def test_request_bound_to_original_manifest_expires_and_cannot_be_replayed(self):
        fx = self.lan
        fx.host.private_factory = Mock()
        pending = fx.clicked()
        tag = fx.guest._join.tunnel.nonce + fx.guest._join.challenge
        changed = bytes(64)
        fx.host.inventory.return_value = self.manifest[1:] + (changed,)
        fx.host._private(fx.hp, tag + b"?" + changed, fx.net.now)
        fx.host._private(fx.hp, tag + b"?" + pending.hashes[0], fx.net.now + 11)
        fx.host.private_factory.assert_not_called()
        fx.guest.abort()
        fx.accept()
        fx.pump(15, step=.2)
        pending = fx.guest.pending()
        self.assertIsNotNone(pending)
        tag = fx.guest._join.tunnel.nonce + fx.guest._join.challenge
        fx.host._private(fx.hp, tag + b"?" + pending.hashes[0], fx.net.now + lan._INSTALL_SECONDS + 1)
        fx.host.private_factory.assert_not_called()

    def test_private_twenty_exact_and_only_private_jobs_extend_transfer_and_resume_windows(self):
        fx = self.lan
        pending = fx.clicked()
        original = pending._expires
        guest = Mock(done=False, error="")
        host = Mock(done=False, error="")
        fx.guest.private_factory = Mock(return_value=guest)
        fx.host.private_factory = Mock(return_value=host)
        self.assertLessEqual(fx.guest._join.deadline, fx.net.now + lan._INSTALL_SECONDS)
        for invalid in (self.manifest[:21], (), (bytes(64),), self.manifest[:1] * 2):
            with self.assertRaises(ValueError):
                fx.guest.request_private(pending, invalid)
        fx.guest.private_factory.assert_not_called()
        needed = self.manifest[:20]
        self.assertIs(fx.guest.request_private(pending, needed), guest)
        self.assertEqual(fx.guest._join.deadline, fx.net.now + private_mods.TRANSFER_SECONDS)
        fx.pump(340, step=2)
        self.assertGreater(fx.net.now, original)
        self.assertIs(fx.guest.pending(), pending)
        fx.host.private_factory.assert_called_once_with(fx.hp, self.manifest, needed, host=True)
        with self.assertRaises(ValueError):
            fx.guest.request_private(pending, needed)
        guest.done = host.done = True
        fx.pump(1)
        self.assertEqual(fx.guest._join.deadline, fx.net.now + lan._INSTALL_SECONDS)
        self.assertEqual(pending._expires, fx.net.now + lan._RESUME_SECONDS)
        tag = fx.guest._join.tunnel.nonce + fx.guest._join.challenge
        fx.host._private(fx.hp, tag + b"?" + needed[0], fx.net.now)
        fx.host.private_factory.assert_called_once()


class NativeManifest(unittest.TestCase):
    def test_real_pair_retries_partial_manifest_before_checking_exact_difference(self):
        fx = native.Paired()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        a, b = hashes(280), hashes(240)
        host = friend_preflight._Pair(fx.h, fx.version, fx.loader, "")
        guest = friend_preflight._Pair(fx.g, fx.version, fx.loader, host.code)
        original = fx.h.send_stream
        blocked = []

        def send(peer, body):
            if body[len(friend_preflight._PREFIX)+17:][:1] == b"]" and not blocked:
                blocked.append(body)
                raise BufferError()
            return original(peer, body)

        def run(pair, mine):
            return friend_preflight._exchange(Mock(), pair, None, fx.version, fx.loader, mine, Mock())

        # Fail boundedly if the state machines do not make progress.
        with patch.object(friend_preflight, "_WAIT", 5), patch.object(friend_preflight, "_TRANSFER", 5), \
                patch.object(fx.h, "send_stream", side_effect=send), \
                patch.object(friend_mods, "resolve", return_value=()) as catalog, ThreadPoolExecutor(2) as pool:
            server, client = pool.submit(run, host, a), pool.submit(run, guest, b)
            self.assertEqual(server.result(timeout=9), (None, None))
            self.assertEqual(client.result(timeout=9), (a, None))
        self.assertEqual(len(blocked), 1)
        catalog.assert_called_once()
        self.assertEqual(catalog.call_args.args[0], tuple(sorted(a[240:])))
        packets = [room_wire.decode(raw).payload for _, raw in fx.net.providers[HOST].sent]
        self.assertEqual(sum(p == blocked[0] for p in packets), 1)
        self.assertLessEqual(max(map(len, packets)), room_wire.MAX_STREAM)
