"""Room lifecycle and bounded send credit stay tied to exact peer frames."""
import io
import queue
import struct
import threading
import time
import unittest
from types import SimpleNamespace

from launcher.steam_bridge import DATA, GuestBridge, HostBridge, ProtocolError, decode, encode
from launcher.steam_bridge_session import DevelopmentSession, ID, MAX_PEER_IN_FLIGHT


class SteamBridgeLifecycleReviewTests(unittest.TestCase):
    def session(self, bridge, state):
        # The SDK helper is outside these tests. Exercise the real coordinator
        # dispatcher and real TCP bridge using authenticated-identity fixtures.
        self.addCleanup(bridge.close)
        session = object.__new__(DevelopmentSession)
        session._lock = threading.RLock()
        session._credit = threading.Condition(session._lock)
        session._in_flight, session._pending_frames = {}, {}
        session._closed = threading.Event()
        session._bridge, session._state = bridge, state
        session._lobby, session._pending = 900, {}
        commands, events = [], []
        session._command = lambda kind, data=b"": commands.append((kind, data))
        session._event = lambda kind, **fields: events.append((kind, fields))
        return session, commands, events

    def guest(self):
        return GuestBridge(202, bytes(32), lambda *_: None)

    def host(self):
        bridge = HostBridge(1, lambda: True, lambda *_: None)
        bridge.allow_peer(202)
        bridge.allow_peer(204)
        return bridge

    def test_foreign_peer_event_cannot_close_a_guest_room(self):
        bridge = self.guest()
        session, commands, _ = self.session(bridge, "joined")
        session._dispatch(136, 0, ID.pack(404))
        self.assertIs(session._bridge, bridge)
        self.assertEqual(session._state, "joined")
        self.assertFalse(bridge.snapshot()["closed"])
        self.assertGreaterEqual(bridge._listener.fileno(), 0)
        self.assertEqual(commands, [])
        # The same event from the actual host still tears down the local port.
        session._dispatch(136, 0, ID.pack(202))
        self.assertTrue(bridge.snapshot()["closed"])
        self.assertEqual(session._state, "closing")
        self.assertEqual(commands, [(6, b"")])

    def sender(self):
        bridge = self.host()
        bridge._reserve(202, 1)
        bridge._reserve(204, 1)
        session, commands, events = self.session(bridge, "hosting")
        enqueued = []
        session._enqueue = lambda kind, request, payload=b"": enqueued.append((kind, request, payload))
        return session, enqueued, commands, events

    def frame(self, session, sequence, payload=b"payload", stream=1):
        return encode(DATA, session._bridge.nonce, stream, sequence, payload)

    def ack(self, session, peer, frame, size=None):
        _, nonce, stream, sequence, _ = decode(frame)
        payload = ID.pack(peer) + nonce + struct.pack("!III", stream, sequence, len(frame) if size is None else size)
        session._dispatch(137, 0, payload)

    def fill_credit(self, session, peer=202):
        frames = [self.frame(session, number, b"x" * 16000) for number in range(5)]
        for frame in frames[:4]:
            session._send(peer, frame)
        self.assertLessEqual(sum(len(frame) for frame in frames[:4]), MAX_PEER_IN_FLIGHT)
        self.assertGreater(sum(len(frame) for frame in frames), MAX_PEER_IN_FLIGHT)
        return frames

    def blocked_sender(self, session, peer, frame):
        waiting, finished, errors = threading.Event(), threading.Event(), []
        original_wait = session._credit.wait
        def observed_wait(timeout=None):
            waiting.set()
            return original_wait(timeout)
        session._credit.wait = observed_wait
        def send():
            try:
                session._send(peer, frame)
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()
        thread = threading.Thread(target=send, daemon=True)
        self.addCleanup(lambda: thread.join(1))
        self.addCleanup(session.close_room)
        thread.start()
        self.assertTrue(waiting.wait(1), "Sender did not wait for bounded peer credit")
        self.assertFalse(finished.is_set())
        return finished, errors

    def test_credit_is_bounded_per_peer_and_another_peer_can_continue(self):
        session, enqueued, _, _ = self.sender()
        frames = self.fill_credit(session)
        finished, errors = self.blocked_sender(session, 202, frames[4])
        key = (202, session._bridge.nonce)
        self.assertEqual(session._in_flight[key], sum(map(len, frames[:4])))
        self.assertEqual(len(enqueued), 4)
        other = self.frame(session, 0, b"other peer")
        session._send(204, other)
        self.ack(session, 204, other)
        self.assertFalse(finished.is_set(), "Another peer's credit released this sender")
        self.assertEqual(session._in_flight[key], sum(map(len, frames[:4])))
        self.ack(session, 202, frames[0])
        self.assertTrue(finished.wait(1))
        self.assertEqual(errors, [])
        self.assertEqual(len(enqueued), 6)
        self.assertLessEqual(session._in_flight[key], MAX_PEER_IN_FLIGHT)

    def test_ack_matches_exact_frame_and_duplicates_cannot_free_other_credit(self):
        session, _, _, _ = self.sender()
        frames = [self.frame(session, number, b"x" * (10 + number)) for number in range(3)]
        for frame in frames:
            session._send(202, frame)
        key = (202, session._bridge.nonce)
        before = session._in_flight[key]
        self.ack(session, 204, frames[0])
        self.assertEqual(session._in_flight[key], before)
        self.ack(session, 202, frames[0])
        remaining = before - len(frames[0])
        self.ack(session, 202, frames[0])
        self.assertEqual(session._in_flight[key], remaining)
        unknown = self.frame(session, 99)
        self.ack(session, 202, unknown)
        self.assertEqual(session._in_flight[key], remaining)
        # The size is valid for the wire and smaller than total outstanding
        # credit, but it does not belong to this exact frame.
        with self.assertRaises(ProtocolError):
            self.ack(session, 202, frames[1], size=len(frames[1]) + 1)
        self.assertEqual(session._in_flight[key], remaining)
        self.ack(session, 202, frames[1])
        self.ack(session, 202, frames[2])
        self.assertEqual(session._in_flight.get(key, 0), 0)
        self.assertEqual(session._pending_frames, {})

    def test_old_room_ack_cannot_release_new_room_credit_for_the_same_peer(self):
        session, _, _, _ = self.sender()
        old = self.frame(session, 0)
        session._send(202, old)
        session.close_room()
        next_bridge = self.host()
        self.addCleanup(next_bridge.close)
        next_bridge._reserve(202, 1)
        session._bridge, session._state = next_bridge, "hosting"
        current = self.frame(session, 0)
        session._send(202, current)
        key = (202, next_bridge.nonce)
        self.ack(session, 202, old)
        self.assertEqual(session._in_flight[key], len(current))
        self.assertEqual(len(session._pending_frames), 1)
        self.ack(session, 202, current)
        self.assertEqual(session._in_flight.get(key, 0), 0)

    def test_close_revoke_and_peer_failure_cancel_credit_waiters_promptly(self):
        for mode in ("revoke", "peer-event", "malformed-peer", "close-room", "close-session"):
            with self.subTest(mode=mode):
                session, enqueued, commands, _ = self.sender()
                frames = self.fill_credit(session)
                finished, errors = self.blocked_sender(session, 202, frames[4])
                if mode == "revoke":
                    session.revoke(202)
                elif mode == "peer-event":
                    session._dispatch(136, 0, ID.pack(202))
                elif mode == "malformed-peer":
                    session._dispatch(133, 0, ID.pack(202) + b"x" * 48)
                elif mode == "close-room":
                    session.close_room()
                else:
                    # A completed fake process lets the real shutdown logic
                    # run without starting an SDK helper.
                    session._ready = threading.Event()
                    session._outgoing = queue.Queue(maxsize=64)
                    session._process = SimpleNamespace(poll=lambda: 0, stdin=io.BytesIO(), stdout=io.BytesIO())
                    session._reader = session._writer = session._timer = threading.current_thread()
                    session.close()
                self.assertTrue(finished.wait(1), "Cancellation left a sender waiting for credit")
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], RuntimeError)
                self.assertEqual(len(enqueued), 4, "Cancelled frame reached the helper")
                self.assertEqual(session._in_flight, {})
                self.assertEqual(session._pending_frames, {})
                if mode in ("revoke", "malformed-peer"):
                    self.assertIn((8, ID.pack(202)), commands)

    def test_old_ack_after_reinvite_in_same_room_cannot_credit_a_new_stream(self):
        session, _, _, _ = self.sender()
        old = self.frame(session, 0)
        session._send(202, old)
        session.revoke(202)
        session._bridge.allow_peer(202)
        session._bridge._reserve(202, 2)
        current = self.frame(session, 0, stream=2)
        session._send(202, current)
        key = (202, session._bridge.nonce)
        self.ack(session, 202, old)
        self.assertEqual(session._in_flight[key], len(current))
        self.assertEqual(len(session._pending_frames), 1)
        self.ack(session, 202, current)
        self.assertEqual(session._in_flight.get(key, 0), 0)

    def test_failed_enqueue_rolls_back_only_its_own_frame_credit(self):
        session, _, _, _ = self.sender()
        first, failed = self.frame(session, 0), self.frame(session, 1)
        session._send(202, first)
        def fail_enqueue(*_):
            raise BufferError("Fixture queue is full")
        session._enqueue = fail_enqueue
        with self.assertRaises(BufferError):
            session._send(202, failed)
        self.assertEqual(session._in_flight[(202, session._bridge.nonce)], len(first))
        self.assertEqual(len(session._pending_frames), 1)
        self.ack(session, 202, failed)
        self.assertEqual(session._in_flight[(202, session._bridge.nonce)], len(first))
        self.ack(session, 202, first)
        self.assertEqual(session._pending_frames, {})

    def test_cancelled_revoke_reply_cannot_affect_a_new_room_with_the_same_peer(self):
        bridge = self.host()
        session, commands, _ = self.session(bridge, "hosting")
        # Request 17 was removed by close_room before a later room was created.
        session._dispatch(136, 17, ID.pack(202))
        self.assertEqual(set(bridge._grants), {202, 204})
        self.assertEqual(session._state, "hosting")
        self.assertEqual(commands, [])

    def test_peer_close_reply_cannot_be_misread_as_a_different_command_reply(self):
        bridge = self.host()
        session, _, _ = self.session(bridge, "hosting")
        session._pending[17] = (1, time.monotonic() + 15)  # Friends request.
        with self.assertRaises(ProtocolError):
            session._dispatch(136, 17, ID.pack(202))
        self.assertEqual(set(bridge._grants), {202, 204})

    def test_current_revoke_reply_only_removes_the_named_peer(self):
        bridge = self.host()
        session, commands, _ = self.session(bridge, "hosting")
        session._pending[17] = (8, time.monotonic() + 15)
        session._dispatch(136, 17, ID.pack(202))
        self.assertEqual(set(bridge._grants), {204})
        self.assertNotIn(17, session._pending)
        self.assertFalse(bridge.snapshot()["closed"])
        self.assertEqual(commands, [])


if __name__ == "__main__":
    unittest.main()
