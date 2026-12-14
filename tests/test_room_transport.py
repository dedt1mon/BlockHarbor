"""Real coordinator invariants over a private authenticated-identity fixture.

This carrier is in-memory and makes no Steam authentication/network claim.
The separate pipe fixture is used by the two-process acceptance verifier.
"""

import hashlib
import threading
import unittest

from launcher import room_transport as transport, room_wire as wire


class MemoryProvider:
    def __init__(self, name):
        self.name = name
        self.receiver = None
        self.links = {}
        self.sent = []
        self.filter = None
        self.starts = 0

    def capability(self):
        return {"available": True, "provider": "authenticated-fixture",
                "reason": None, "liveSteam": "NOT_RUN"}

    def start(self, receiver):
        self.starts += 1
        self.receiver = receiver

    def send(self, peer, raw):
        if peer not in self.links:
            raise transport.StalePeer("Fixture peer was closed")
        target, handle = self.links[peer]
        transmitted = self.filter(peer, raw) if self.filter else raw
        self.sent.append((peer, raw))
        if transmitted is not None:
            target.receiver.received(handle, transmitted)

    def close_peer(self, peer):
        link = self.links.pop(peer, None)
        if link is not None:
            target, handle = link
            target.links.pop(handle, None)
            target.receiver.disconnected(handle, "closed")

    def close(self):
        for peer in tuple(self.links):
            self.close_peer(peer)


class Network:
    def __init__(self):
        self.now = 10.0
        self.providers = {}
        self.transports = {}
        self.events = {}

    def add(self, name):
        provider = self.providers[name] = MemoryProvider(name)
        link = self.transports[name] = transport.RoomTransport(provider, clock=lambda: self.now)
        self.events[name] = []
        link.start()
        return link

    def connect(self, left, right):
        a, b = self.providers[left], self.providers[right]
        ah = a.receiver.authenticated(right, "Fixture " + right)
        bh = b.receiver.authenticated(left, "Fixture " + left)
        a.links[ah], b.links[bh] = (b, bh), (a, ah)
        return ah, bh

    def pump(self, count=1):
        for _ in range(count):
            for name, link in self.transports.items():
                self.events[name].extend(link.poll())

    def settle(self):
        for _ in range(500):
            self.pump()
            if all(not state.outgoing and not state.control for link in self.transports.values()
                   for state in link._connections.values()):
                return
        raise AssertionError("Controlled message did not settle within the deterministic poll bound")

    def close(self):
        for link in self.transports.values():
            link.close()


class RoomTransportTests(unittest.TestCase):
    def network(self, *, extra=False):
        network = Network()
        network.add("host")
        network.add("guest")
        handles = network.connect("host", "guest")
        if extra:
            network.add("other")
            network.connect("host", "other")
        self.addCleanup(network.close)
        return network, handles

    def ready(self, *, extra=False):
        network, handles = self.network(extra=extra)
        network.pump(3)
        self.assertTrue(network.transports["host"].is_current(handles[0]))
        self.assertTrue(network.transports["guest"].is_current(handles[1]))
        return network, handles

    def logical(self, kind="rooms-request", **fields):
        return {"type": kind, "requestId": "1" * 32, **fields}

    def offer(self):
        return self.logical("offer", roomId="2" * 32, revision=1,
                            offerId="3" * 32, snapshotId="4" * 64)

    def frames(self, network, name):
        return [event for event in network.events[name] if event.kind == "frame"]

    def test_production_factory_is_closed_and_construction_never_starts_provider(self):
        link = transport.create_transport()
        self.addCleanup(link.close)
        self.assertEqual(link.capability(), transport.unavailable())
        self.assertFalse(link.start())
        self.assertEqual(link.peers(), ())
        self.assertEqual(link.poll(), ())
        with self.assertRaises(TypeError):
            transport.create_transport(MemoryProvider("cannot-inject-through-factory"))
        provider = MemoryProvider("controlled")
        controlled = transport.RoomTransport(provider)
        self.addCleanup(controlled.close)
        self.assertEqual(provider.starts, 0)
        self.assertEqual(controlled.peers(), ())
        controlled.poll()
        self.assertEqual(provider.starts, 0)
        controlled.start()
        controlled.start()
        self.assertEqual(provider.starts, 1)

    def test_unconfirmed_capability_cannot_promote_a_provider(self):
        for value in [
            {"available": True, "provider": "steam", "reason": None, "liveSteam": "PASS"},
            {"available": True, "provider": "unavailable", "reason": None, "liveSteam": "NOT_RUN"},
            {**transport.unavailable(), "available": 0},
            {**transport.unavailable(), "path": "helper.exe"},
        ]:
            provider = MemoryProvider("controlled")
            provider.capability = lambda: value
            with self.subTest(value=value), self.assertRaises(transport.TransportError):
                transport.RoomTransport(provider)

    def test_no_peer_authority_before_mutual_fresh_epoch_handshake(self):
        network, (host_peer, guest_peer) = self.network()
        self.assertFalse(network.transports["host"].is_current(host_peer))
        self.assertEqual(network.transports["host"].peers(), ())
        with self.assertRaises(transport.StalePeer):
            network.transports["host"].send(host_peer, self.logical())
        network.pump(3)
        self.assertNotEqual(host_peer.epoch, guest_peer.epoch)
        for name in ("host", "guest"):
            self.assertEqual([event.kind for event in network.events[name]], ["connected"])
            self.assertEqual(network.transports[name].capability()["liveSteam"], "NOT_RUN")

    def test_binary_object_and_maximum_offer_are_reassembled_only_as_exact_bytes(self):
        network, (peer, _) = self.ready()
        sender = network.transports["host"]
        binary = bytes(range(256)) * (wire.MAX_OBJECT_CHUNK // 256)
        object_header = self.logical("object-data", roomId="2" * 32, revision=1,
                                     offerId="3" * 32, objectId=hashlib.sha256(binary).hexdigest(),
                                     offset=0, length=len(binary))
        sender.send(peer, object_header, binary)
        offer_header = self.offer()
        offer = b"x" * wire.MAX_OFFER
        sender.send(peer, offer_header, offer)
        offer_header["revision"] = 999  # The accepted header has an owned copy.
        network.settle()
        received = self.frames(network, "guest")
        self.assertEqual([event.payload for event in received], [binary, offer])
        self.assertEqual(received[1].header["revision"], 1)
        self.assertEqual(received[0].peer.peer_id, "host")
        packets = [wire.decode(raw) for _, raw in network.providers["host"].sent]
        chunks = [packet for packet in packets if packet.header["type"] == "chunk"]
        self.assertGreater(len(chunks), 80)
        self.assertTrue(all(0 < len(packet.payload) <= wire.MAX_CHUNK for packet in chunks))
        self.assertEqual(sender._memory(), 0)
        self.assertEqual(network.transports["guest"]._memory(), 0)

    def test_received_event_cannot_supply_or_change_authenticated_peer(self):
        network, (peer, _) = self.ready()
        sender = network.transports["host"]
        for key in ("peerId", "authenticated", "epoch", "path", "url"):
            with self.assertRaises(wire.WireError):
                sender.send(peer, {**self.logical(), key: "other"})
        sender.send(peer, self.logical())
        network.settle()
        self.assertEqual(self.frames(network, "guest")[0].peer.peer_id, "host")

    def test_digest_failure_never_delivers_partial_or_corrupted_body(self):
        network, (peer, _) = self.ready()
        changed = []

        def corrupt(_, raw):
            frame = wire.decode(raw)
            if frame.header["type"] == "chunk" and not changed:
                changed.append(True)
                body = bytes([frame.payload[0] ^ 1]) + frame.payload[1:]
                return wire.encode(frame.header, body)
            return raw

        network.providers["host"].filter = corrupt
        network.transports["host"].send(peer, self.offer(), b"a" * 100)
        network.pump(8)
        self.assertEqual(changed, [True])
        self.assertEqual(self.frames(network, "guest"), [])
        self.assertEqual(network.transports["guest"].peers(), ())
        self.assertTrue(any(event.kind == "disconnected" and event.reason == "invalid"
                            for event in network.events["guest"]))

    def test_stale_callback_and_copied_handle_cannot_touch_reconnected_peer(self):
        network, old = self.ready()
        host, guest = network.transports["host"], network.transports["guest"]
        copied = transport.PeerHandle(old[0].peer_id, old[0].display_name, old[0].epoch)
        self.assertFalse(host.is_current(copied))
        with self.assertRaises(transport.StalePeer):
            host.send(copied, self.logical())
        host.disconnected(old[0])
        guest.disconnected(old[1])
        new = network.connect("host", "guest")
        network.pump(3)
        self.assertNotEqual(old[0].epoch, new[0].epoch)
        host.received(old[0], b"malformed old callback")
        host.disconnected(old[0], "invalid")
        self.assertTrue(host.is_current(new[0]))
        host.send(new[0], self.logical())
        network.settle()
        self.assertEqual(len(self.frames(network, "guest")), 1)

    def test_old_wire_epoch_on_new_connection_fails_closed(self):
        network, old = self.ready()
        host, guest = network.transports["host"], network.transports["guest"]
        host.send(old[0], self.logical())
        network.settle()
        old_begin = next(raw for _, raw in network.providers["host"].sent
                         if wire.decode(raw).header["type"] == "begin")
        host.disconnected(old[0])
        guest.disconnected(old[1])
        new = network.connect("host", "guest")
        network.pump(3)
        guest.received(new[1], old_begin)
        self.assertFalse(guest.is_current(new[1]))
        self.assertEqual(len(self.frames(network, "guest")), 1)

    def test_wrong_ack_cannot_release_another_frame_or_finish_a_message(self):
        network, (peer, _) = self.ready()

        def wrong_ack(_, raw):
            frame = wire.decode(raw)
            if frame.header["type"] == "ack":
                return wire.encode({**frame.header, "frameSha256": "0" * 64})
            return raw

        network.providers["guest"].filter = wrong_ack
        network.transports["host"].send(peer, self.offer(), b"a" * 100)
        network.pump(5)
        self.assertFalse(network.transports["host"].is_current(peer))
        chunks = [wire.decode(raw) for _, raw in network.providers["host"].sent
                  if wire.decode(raw).header["type"] == "chunk"]
        self.assertEqual(chunks, [])
        self.assertEqual(self.frames(network, "guest"), [])

    def test_duplicate_completed_ack_cannot_credit_a_new_pending_message(self):
        network, (peer, _) = self.ready()
        host = network.transports["host"]
        host.send(peer, self.logical())
        network.settle()
        old_ack = next(raw for _, raw in network.providers["guest"].sent
                       if wire.decode(raw).header["type"] == "ack")
        network.providers["guest"].filter = lambda _, raw: None
        identity = host.send(peer, self.offer(), b"new message")
        network.pump(1)
        host.received(peer, old_ack)
        state = host._connections[peer.peer_id]
        self.assertIn(identity, state.outgoing)
        self.assertEqual(state.outgoing[identity].sequence, 0)
        self.assertTrue(host.is_current(peer))

    def test_cancellation_between_ack_and_next_chunk_discards_partial_message(self):
        network, (peer, _) = self.ready()
        host, guest = network.transports["host"], network.transports["guest"]
        identity = host.send(peer, self.offer(), b"x" * (wire.MAX_CHUNK * 3))
        network.pump(2)
        self.assertTrue(guest._connections["host"].incoming)
        self.assertEqual(self.frames(network, "guest"), [])
        self.assertTrue(host.cancel(peer, identity))
        network.pump(3)
        self.assertFalse(guest._connections["host"].incoming)
        self.assertEqual(self.frames(network, "guest"), [])
        self.assertFalse(host.cancel(peer, identity))
        self.assertTrue(host.is_current(peer))
        host.send(peer, self.logical())
        network.settle()
        self.assertEqual(len(self.frames(network, "guest")), 1)

    def test_disconnect_purges_undelivered_frame_and_immediately_revokes_handle(self):
        network, (host_peer, guest_peer) = self.ready()
        host, guest = network.transports["host"], network.transports["guest"]
        host.send(host_peer, self.logical())
        host.poll()  # The guest has received bytes, but has not polled its event.
        guest.disconnected(guest_peer, "closed")
        self.assertFalse(guest.is_current(guest_peer))
        events = guest.poll()
        self.assertEqual([event.kind for event in events], ["disconnected"])
        self.assertEqual(guest._memory(), 0)

    def test_malformed_peer_is_isolated_from_another_current_peer(self):
        network, (peer, guest_peer) = self.ready(extra=True)
        host = network.transports["host"]
        other = next(handle for handle in host.peers() if handle.peer_id == "other")
        host.received(peer, b"invalid packet")
        self.assertFalse(host.is_current(peer))
        self.assertTrue(host.is_current(other))
        host.send(other, self.logical())
        network.settle()
        self.assertEqual(len(self.frames(network, "other")), 1)
        self.assertFalse(network.transports["guest"].is_current(guest_peer))

    def test_bounded_provider_backpressure_does_not_starve_another_peer(self):
        network, (peer, _) = self.ready(extra=True)
        host = network.transports["host"]
        other = next(handle for handle in host.peers() if handle.peer_id == "other")

        def pressure(handle, raw):
            if handle is peer:
                raise BufferError("fixture saturation")
            return raw

        network.providers["host"].filter = pressure
        host.send(peer, self.logical())
        host.send(other, self.logical())
        network.pump(4)
        self.assertEqual(len(self.frames(network, "other")), 1)
        self.assertEqual(self.frames(network, "guest"), [])
        self.assertTrue(host.is_current(peer))

    def test_concurrent_poll_cannot_send_the_same_handshake_frame_twice(self):
        network, (peer, _) = self.network()
        entered, release = threading.Event(), threading.Event()
        original = network.providers["host"].send
        calls = []

        def held_send(handle, raw):
            calls.append(raw)
            entered.set()
            if not release.wait(2):
                raise TimeoutError("Test did not release its controlled provider")
            original(handle, raw)

        network.providers["host"].send = held_send
        worker = threading.Thread(target=network.transports["host"].poll)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            network.transports["host"].poll()
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        network.providers["host"].send = original
        network.pump(3)
        self.assertTrue(network.transports["host"].is_current(peer))

    def test_timeouts_are_finite_without_promoting_missing_acks_or_handshakes(self):
        network, handles = self.network()
        network.now += transport.HANDSHAKE_SECONDS
        network.pump()
        self.assertFalse(network.transports["host"].is_current(handles[0]))
        self.assertEqual(network.transports["host"].peers(), ())

        ready, (peer, _) = self.ready()
        host = ready.transports["host"]
        ready.providers["guest"].filter = lambda _, raw: None
        host.send(peer, self.offer(), b"waiting")
        ready.pump(2)
        ready.now += transport.MESSAGE_SECONDS
        ready.pump()
        self.assertFalse(host.is_current(peer))
        self.assertEqual(self.frames(ready, "guest"), [])

    def test_queue_budget_is_released_by_cancel_and_integer_poll_bound_is_strict(self):
        network, (peer, _) = self.ready()
        host = network.transports["host"]
        body = b"x" * wire.MAX_OFFER
        identifiers = [host.send(peer, self.offer(), body) for _ in range(3)]
        with self.assertRaises(BufferError):
            host.send(peer, self.offer(), body)
        self.assertLessEqual(host._memory(), transport.MAX_BUFFERED_BYTES)
        self.assertTrue(host.cancel(peer, identifiers[0]))
        host.send(peer, self.offer(), body)
        for count in (True, 0, transport.MAX_EVENTS + 1, 1.0):
            with self.assertRaises(transport.TransportError):
                host.poll(count)

    def test_repeated_begin_and_noncanonical_short_chunk_are_refused(self):
        for replay in (True, False):
            with self.subTest(replay=replay):
                network, (peer, guest_peer) = self.ready()
                host, guest = network.transports["host"], network.transports["guest"]
                host.send(peer, self.offer(), b"x" * (wire.MAX_CHUNK + 1))
                network.pump(1)
                begin = next(raw for _, raw in network.providers["host"].sent
                             if wire.decode(raw).header["type"] == "begin")
                if replay:
                    guest.received(guest_peer, begin)
                else:
                    frame = wire.decode(begin)
                    bad = {k: frame.header[k] for k in ("epoch", "peerEpoch", "messageId")}
                    guest.received(guest_peer, wire.encode({**bad, "type": "chunk", "sequence": 1,
                                                           "offset": 0}, b"x"))
                self.assertFalse(guest.is_current(guest_peer))
                self.assertEqual(self.frames(network, "guest"), [])

    def test_full_object_range_count_plus_room_polls_has_no_lifetime_4096_limit(self):
        network, (peer, guest_peer) = self.ready()
        host, guest = network.transports["host"], network.transports["guest"]
        ranges = wire.MAX_OBJECT // wire.MAX_OBJECT_CHUNK
        count = ranges + 16  # One full 512 MiB recipe plus room/offer traffic.
        for index in range(count):
            header = self.logical("object-request", roomId="2" * 32, revision=1,
                                  offerId="3" * 32, objectId="4" * 64,
                                  offset=(index % ranges) * wire.MAX_OBJECT_CHUNK,
                                  length=wire.MAX_OBJECT_CHUNK)
            host.send(peer, header)
            network.settle()
        self.assertGreater(count, 4096)
        self.assertEqual(len(self.frames(network, "guest")), count)
        self.assertTrue(host.is_current(peer))
        self.assertTrue(guest.is_current(guest_peer))
        self.assertEqual(host._connections["guest"].outgoing_counter, count)
        self.assertEqual(guest._connections["host"].incoming_counter, count)
        self.assertEqual(host._memory(), 0)
        self.assertEqual(guest._memory(), 0)
        self.assertEqual(host._connections["guest"].outgoing, {})
        self.assertEqual(guest._connections["host"].incoming, {})
        first = next(raw for _, raw in network.providers["host"].sent
                     if wire.decode(raw).header["type"] == "begin")
        guest.received(guest_peer, first)
        self.assertFalse(guest.is_current(guest_peer))

    def test_unsent_cancel_gaps_and_counter_overflow_never_reopen_old_ids(self):
        network, (peer, _) = self.ready()
        host = network.transports["host"]
        cancelled = host.send(peer, self.logical())
        self.assertTrue(host.cancel(peer, cancelled))
        sent = host.send(peer, self.logical())
        self.assertEqual(int(sent[16:], 16), 2)
        network.settle()
        self.assertEqual(len(self.frames(network, "guest")), 1)
        # Exercise the finite integer edge without billions of fixture packets.
        host._connections["guest"].outgoing_counter = transport.MAX_COUNTER - 1
        final = host.send(peer, self.logical())
        self.assertEqual(final[16:], "f" * 16)
        network.settle()
        self.assertEqual(len(self.frames(network, "guest")), 2)
        with self.assertRaises(transport.StalePeer):
            host.send(peer, self.logical())
        self.assertFalse(host.is_current(peer))

    def test_cancel_only_affects_remote_sending_direction_even_with_colliding_ids(self):
        network = Network()
        host, guest = network.add("host"), network.add("guest")
        # Force an adversarial direction-prefix collision in this private
        # fixture. The authenticated handles still belong to different sides.
        guest._epoch_seed = host._epoch_seed
        peer, guest_peer = network.connect("host", "guest")
        self.addCleanup(network.close)
        network.pump(3)
        body = b"x" * (wire.MAX_CHUNK * 3)
        outgoing = host.send(peer, self.offer(), body)
        incoming = guest.send(guest_peer, self.offer(), body)
        self.assertEqual(outgoing, incoming)
        network.pump(1)
        self.assertTrue(guest.cancel(guest_peer, incoming))
        network.pump(1)
        self.assertIn(outgoing, host._connections["guest"].outgoing)
        self.assertNotIn(incoming, host._connections["guest"].incoming)
        network.settle()
        self.assertEqual(self.frames(network, "host"), [])
        self.assertEqual([event.payload for event in self.frames(network, "guest")], [body])


if __name__ == "__main__":
    unittest.main()
