"""Real exchange, codec and receive storage over a controlled memory carrier."""

import copy
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from launcher import lifecycle, room_content, room_exchange, room_transport, run_manifest
from launcher.store import Store
from tests.test_room_transport import MemoryProvider
from tests.test_run_manifest import RUNTIME, archive


class Source:
    def __init__(self, captured):
        self.snapshot_id = captured.snapshot_id
        self._manifest = captured.manifest
        self.binding = ("controlled-source", 1)
        self.composition = {"status": "partial", "components": {name: "not-required" if name == "scripts" else "unavailable"
                            for name in ("execution", "sharedConfigs", "scripts", "serverConfig", "worldResources")}}
        self.active, self.checks = True, 0

    @property
    def manifest(self):
        return copy.deepcopy(self._manifest)

    def check(self):
        self.checks += 1
        if not self.active:
            raise ValueError("Controlled source lost")


class RoomExchangeTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host_store = Store(self.directory / "host")
        self.guest_store = Store(self.directory / "guest")
        folder = self.host_store.root / "source"
        (folder / "mods").mkdir(parents=True)
        self.body = archive({"id": "owned", "version": "1"}, data=b"D" * (room_content.MAX_CHUNK + 31))
        (folder / "mods/owned.jar").write_bytes(self.body)
        captured = run_manifest.capture(self.host_store.root, folder, RUNTIME)
        self.source = Source(captured)
        self.hp, self.gp = MemoryProvider("actual-provider-host"), MemoryProvider("actual-provider-guest")
        self.ht, self.gt = room_transport.RoomTransport(self.hp), room_transport.RoomTransport(self.gp)
        self.host = room_exchange.RoomExchange(self.host_store, self.ht, source_resolver=lambda _run, _snapshot: self.source)
        self.guest = room_exchange.RoomExchange(self.guest_store, self.gt, source_resolver=lambda *_: (_ for _ in ()).throw(ValueError("No source")))
        self.addCleanup(self.host.close)
        self.addCleanup(self.guest.close)

    def wait(self, condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(.01)
        self.fail("Controlled exchange did not reach its bounded condition")

    def connect(self):
        self.host.refresh()
        self.guest.refresh()
        hh = self.ht.authenticated("actual-provider-guest", "Guest fixture")
        gh = self.gt.authenticated("actual-provider-host", "Host fixture")
        self.hp.links[hh], self.gp.links[gh] = (self.gp, gh), (self.hp, hh)
        self.wait(lambda: self.host.cached_state()["peers"] and self.guest.cached_state()["peers"])
        return hh, gh

    def offer(self):
        self.connect()
        preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
        peer = self.host.cached_state()["peers"][0]["id"]
        grant = self.host.grant(preview["previewId"], 1, peer,
                                content_ids=[entry["contentId"] for entry in preview["files"]])
        room = self.wait(lambda: next(iter(self.guest.cached_state()["rooms"]), None))
        self.guest.fetch_offer(room["peerId"], room["id"], room["revision"])
        offer = self.wait(lambda: next(iter(self.guest.cached_state()["offers"]), None))
        return grant, offer

    def test_construction_and_cached_state_do_not_start_provider_or_observe_source(self):
        self.assertEqual(self.host.cached_state()["rooms"], [])
        self.assertEqual(self.hp.starts, 0)
        self.assertEqual(self.source.checks, 0)
        value = self.host.cached_state()
        value["capability"]["provider"] = "mutated"
        self.assertEqual(self.host.cached_state()["capability"]["provider"], "authenticated-fixture")

    def test_actual_authenticated_offer_receive_and_offline_ready_handoff(self):
        _grant, offer = self.offer()
        self.assertNotIn("actual-provider", json.dumps(self.guest.cached_state()))
        self.assertRegex(offer["peerId"], r"^[a-f0-9]{32}$")
        with self.assertRaises(ValueError):
            self.guest.accept(offer["id"], 1, allow_executable=False, allow_catalog=False)
        target = self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)
        self.guest.receive(target)
        self.assertEqual(self.guest.resolve_received_target(target, 1), self.source.manifest)
        self.guest.close()
        offline = room_exchange.RoomExchange(self.guest_store, room_transport.create_transport(), source_resolver=lambda *_: None)
        self.addCleanup(offline.close)
        state = offline.cached_state()
        self.assertFalse(state["capability"]["available"])
        self.assertEqual(state["receives"][0]["peerId"], offer["peerId"])
        self.assertTrue(state["receives"][0]["canPrepare"])
        self.assertFalse(state["receives"][0]["roomAvailable"])
        self.assertEqual(offline.resolve_received_target(target, 1), self.source.manifest)

    def test_source_loss_reversion_and_explicit_revoke_never_revive_old_grant(self):
        grant, offer = self.offer()
        self.source.active = False
        with self.assertRaises(ValueError):
            self.host._check_grant(self.host._grants[grant], force=True)
        self.source.active = True
        with self.assertRaises(ValueError):
            self.host._check_grant(self.host._grants[grant], force=True)
        self.wait(lambda: self.guest.cached_state()["offers"][0]["status"] == "unavailable")
        with self.assertRaises(ValueError):
            self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)

    def test_lost_native_capability_retires_authority_and_preserves_verified_recipe(self):
        _grant, offer = self.offer()
        target = self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)
        self.guest.receive(target)
        old = self.gt.peers()[0]
        lost = {"available": False, "provider": "steam-native-480", "reason": "disconnected", "liveSteam": "NOT_RUN"}
        with patch.object(self.gp, "capability", return_value=lost):
            state = self.guest.cached_state()
            self.assertEqual(state["capability"], lost)
            self.assertFalse(any(row["available"] for row in state["peers"]))
            self.assertFalse(any(row["status"] == "available" for row in state["rooms"]))
            self.assertFalse(any(row["roomAvailable"] for row in state["receives"]))
            self.wait(lambda: old.peer_id not in self.guest._peers)
            self.assertNotIn(old, self.guest._seen)
            self.assertNotIn(old, self.guest._seen_bits)
            self.assertNotIn(old, self.guest._sent_requests)
            self.assertNotIn(old, self.guest._blocked)
            self.assertEqual(self.guest.resolve_received_target(target, 1), self.source.manifest)
            with self.assertRaises(ValueError):
                self.guest._frame(old, {"type": "rooms-request", "requestId": "f" * 32}, b"")
            self.assertNotIn(old, self.guest._seen)
            self.assertNotIn(old, self.guest._seen_bits)
        with self.assertRaises(ValueError):
            self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)

    def test_public_and_wire_validation_rejects_false_ready_wrong_consent_and_extra_fields(self):
        state = self.host.cached_state()
        state["capability"]["available"] = 1
        with self.assertRaises(ValueError):
            room_exchange.validate_public_state(state)
        preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
        preview["revision"] = True
        with self.assertRaises(ValueError):
            room_exchange.validate_preview(preview)
        with self.assertRaises(ValueError):
            room_exchange._decode(b'{"value":1,"value":2}', 1024)

    def test_first_wrong_peer_response_never_satisfies_waiter(self):
        hh, gh = self.connect()
        expected = {"type": "object-request", "requestId": "1" * 32, "roomId": "2" * 32,
                    "revision": 1, "offerId": "3" * 32, "objectId": "4" * 64, "offset": 0, "length": 1}
        pending = room_exchange._Pending(gh, expected, time.monotonic())
        self.guest._pending[(gh, expected["requestId"])] = pending
        self.guest._response(hh, dict(expected, type="object-data"), b"x")
        self.assertFalse(pending.event.is_set())
        self.assertIsNone(pending.response)

    def test_two_peers_same_request_counter_keep_independent_pending_authority(self):
        peers = [room_transport.PeerHandle(name, name, digit * 32) for name, digit in (("peer-a", "a"), ("peer-b", "b"))]
        request = {"type": "rooms-request", "requestId": "0" * 31 + "1"}
        with patch.object(self.ht, "is_current", return_value=True), patch.object(self.ht, "send"):
            for peer in peers:
                self.host._request(peer, request, wait=False)
            self.assertEqual(len(self.host._pending), 2)
            first = self.host._pending[(peers[0], request["requestId"])]
            second = self.host._pending[(peers[1], request["requestId"])]
            self.host._response(peers[0], dict(request, type="rooms"), b"[]")
            self.assertTrue(first.event.is_set())
            self.assertFalse(second.event.is_set())
            self.assertEqual(list(self.host._pending), [(peers[1], request["requestId"])])

    def test_request_counter_and_enqueue_are_one_serial_order_under_two_threads(self):
        peer = room_transport.PeerHandle("trusted", "Trusted", "a" * 32)
        entered, release = threading.Event(), threading.Event()
        sent, errors = [], []
        def send(_peer, header, payload=b""):
            if not sent:
                entered.set()
                if not release.wait(2):
                    raise ValueError("Test send was not released")
            sent.append(header["requestId"])
        def request():
            try:
                self.host._request(peer, {"type": "rooms-request", "requestId": "0" * 32}, wait=False)
            except BaseException as error:
                errors.append(error)
        with patch.object(self.ht, "is_current", return_value=True), patch.object(self.ht, "send", send):
            first = threading.Thread(target=request)
            second = threading.Thread(target=request)
            first.start()
            self.assertTrue(entered.wait(1))
            second.start()
            release.set()
            first.join(2)
            second.join(2)
        self.assertEqual(errors, [])
        self.assertEqual(sent, [f"{1:032x}", f"{2:032x}"])

    def test_interruption_after_response_before_append_can_reread_permitted_range(self):
        _grant, offer = self.offer()
        target = self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)
        actual = self.guest._request_object
        fired = False
        def interrupted(*arguments):
            nonlocal fired
            data = actual(*arguments)
            if not fired:
                fired = True
                raise OSError("Lost response before durable local intent")
            return data
        with patch.object(self.guest, "_request_object", interrupted), self.assertRaises(OSError):
            self.guest.receive(target)
        self.guest.resume(target)
        self.assertEqual(self.guest.resolve_received_target(target, 1), self.source.manifest)

    def test_remote_room_id_collision_is_local_peer_isolated(self):
        one = room_transport.PeerHandle("first", "First", "a" * 32)
        two = room_transport.PeerHandle("second", "Second", "b" * 32)
        rows = [{"roomId": "1" * 32, "revision": 1, "label": "Same remote name", "fileCount": 0,
                 "byteCount": 0, "composition": self.source.composition}]
        self.guest._rooms_response(one, rows)
        self.guest._rooms_response(two, rows)
        rooms = list(self.guest._rooms.values())
        self.assertEqual(len(rooms), 2)
        self.assertNotEqual(rooms[0]["id"], rooms[1]["id"])
        self.guest._invalidate_peer(one)
        self.assertFalse(rooms[0]["active"])
        self.assertTrue(rooms[1]["active"])

    def test_descriptor_only_grant_cannot_serve_unselected_object(self):
        peer, _ = self.connect()
        preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
        public_peer = self.host.cached_state()["peers"][0]["id"]
        identifier = self.host.grant(preview["previewId"], 1, public_peer, content_ids=[])
        grant = self.host._grants[identifier]
        request = {"type": "object-request", "requestId": "1" * 32, "roomId": grant["roomId"],
                   "revision": 1, "offerId": identifier, "objectId": preview["files"][0]["contentId"], "offset": 0, "length": 1}
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("No permission, no bytes")), patch.object(self.ht, "send") as send:
            self.host._send_object(peer, request)
        self.assertEqual(send.call_args.args[1]["type"], "object-refused")
        self.assertEqual(len(send.call_args.args), 2)
        self.assertNotIn(peer, self.host._blocked)

    def test_queued_request_for_revoked_room_does_not_invalidate_other_rooms(self):
        peer, _ = self.connect()
        public_peer = self.host.cached_state()["peers"][0]["id"]
        grants = []
        for _ in range(2):
            preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
            identifier = self.host.grant(preview["previewId"], 1, public_peer, content_ids=[])
            grants.append(self.host._grants[identifier])
        self.host.revoke(grants[0]["id"], 1)
        self.host._send_offer(peer, {"type": "offer-request", "requestId": "1" * 32,
                                    "roomId": grants[0]["roomId"], "revision": 1})
        self.assertNotIn(peer, self.host._blocked)
        self.assertTrue(grants[1]["active"])

    def test_semantic_replay_high_water_is_constant_and_passes_old_4096_bound(self):
        peer, _ = self.connect()
        with self.host._lock, patch.object(self.host, "_submit"):
            initial = self.host._seen.get(peer, 0)
            for number in range(initial + 1, initial + 4200):
                self.host._frame(peer, {"type": "rooms-request", "requestId": f"{number:032x}"}, b"")
            self.assertEqual(self.host._seen, {peer: initial + 4199})
            self.assertLessEqual(self.host._seen_bits[peer].bit_length(), room_exchange.REQUEST_REPLAY_WINDOW)
            with self.assertRaises(ValueError):
                self.host._frame(peer, {"type": "rooms-request", "requestId": f"{initial + 4096:032x}"}, b"")

    def test_shared_source_periodic_validation_is_once_for_all_grants(self):
        self.connect()
        preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
        public = self.host.cached_state()["peers"][0]["id"]
        one = self.host.grant(preview["previewId"], 1, public, content_ids=[])
        other_preview = self.host.preview_host("1" * 32, self.source.snapshot_id)
        two = self.host.grant(other_preview["previewId"], 1, public, content_ids=[])
        source_state = self.host._grants[one]["sourceState"]
        source_state["checked"] = time.monotonic() - 2
        before = self.source.checks
        self.host._check_grant(self.host._grants[one])
        self.host._check_grant(self.host._grants[two])
        self.assertEqual(self.source.checks - before, 1)

    def test_slow_object_read_leaves_control_pump_live_and_close_cancels_owned_io(self):
        _grant, offer = self.offer()
        target = self.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)
        entered, stopped = threading.Event(), threading.Event()
        original = run_manifest._read_file
        host_objects = self.host_store.root / "run-snapshots" / "objects"

        def blocked(path, **kwargs):
            if host_objects in Path(path).parents and kwargs.get("output") is not None:
                entered.set()
                try:
                    while True:
                        lifecycle.wait(.01)
                finally:
                    stopped.set()
            return original(path, **kwargs)

        errors = []
        def receive():
            try:
                self.guest.receive(target)
            except ValueError as error:
                errors.append(type(error).__name__)

        with patch.object(run_manifest, "_read_file", blocked):
            worker = threading.Thread(target=receive)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                old = self.guest._rooms[next(iter(self.guest._rooms))]["seen"]
                self.guest.refresh()
                self.wait(lambda: self.guest._rooms[next(iter(self.guest._rooms))]["seen"] > old)
                self.assertTrue(self.guest.cached_state()["receives"][0]["roomAvailable"])
                self.host.close()
                self.assertTrue(stopped.wait(1))
                self.assertTrue(all(not thread.is_alive() for thread in self.host._workers))
            finally:
                self.guest.close()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
