"""M5 authority, per-window choices and bounded room relay without a live game."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zlib

from PIL import Image, PngImagePlugin

from launcher import room_appearance, room_appearance_adapter, room_appearance_cache, room_appearance_protocol as protocol
from launcher import room_join_adapter, room_wire, skin_network, skins
from launcher import room_exchange
from launcher import execution_world_route as paths
from launcher.sessions import WindowStore
from tools.fixtures.room_appearance import Fixture, png, player
from tools.fixtures.room_join import HOST_STEAM, GUEST_STEAM
from tools.fixtures.room_join import SUPPORT


def java_style_png():
    """A different safe encoder: filter zero, bounded RGBA rows, no metadata."""
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data) & 0xffffffff)
    rows = b"".join(b"\0" + bytes((5, 70, 160, 255)) * 64 for _ in range(64))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", 64, 64, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b"")


class AppearanceProtocolTests(unittest.TestCase):
    def exchange(self):
        from tests.test_room_transport import Network
        network = Network()
        host, guest = network.add("host"), network.add("guest")
        host_peer, guest_peer = network.connect("host", "guest")
        network.settle()
        self.addCleanup(network.close)
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        exchange = room_exchange.RoomExchange(WindowStore(root), host, source_resolver=lambda *_: None)
        self.addCleanup(exchange.close)
        return network, exchange, host_peer, guest_peer

    def test_real_transport_chunked_completion_can_follow_later_empty_request(self):
        network, exchange, host_peer, guest_peer = self.exchange()
        packet = protocol.pack({"format": protocol.PACKET_FORMAT, "operation": "sync"})
        header = {"type": "appearance-request", "requestId": f"{1:032x}", "roomId": "2" * 32, "revision": 1,
                  "offerId": "3" * 32, "snapshotId": "4" * 64, "joinId": "5" * 32, "permissionId": "6" * 32,
                  "admissionId": "7" * 32, "worldSessionId": "8" * 32, "operation": "sync"}
        sender = network.transports["guest"]
        sender.send(guest_peer, header, packet)
        sender.send(guest_peer, {"type": "rooms-request", "requestId": f"{2:032x}"})
        network.settle()
        frames = [event for event in network.events["host"] if event.kind == "frame"]
        self.assertEqual([int(event.header["requestId"], 16) for event in frames], [2, 1])
        with patch.object(exchange, "_submit"):
            for event in frames:
                exchange._frame(event.peer, dict(event.header), event.payload)
            self.assertEqual(exchange._seen[host_peer], 2)
            self.assertEqual(exchange._seen_bits[host_peer], 3)
            self.assertEqual(exchange._appearance_queue.qsize(), 1)
            with self.assertRaises(ValueError):
                exchange._frame(frames[1].peer, dict(frames[1].header), frames[1].payload)
        self.assertTrue(exchange.transport.is_current(host_peer))

    def test_replay_window_zero_duplicate_floor_huge_jump_and_reconnect_are_bounded(self):
        network, exchange, host_peer, _guest_peer = self.exchange()
        def receive(sequence, peer=host_peer):
            exchange._frame(peer, {"type": "rooms-request", "requestId": f"{sequence:032x}"}, b"")
        with patch.object(exchange, "_submit"):
            with self.assertRaises(ValueError):
                receive(0)
            for sequence in (10, 12, 11):
                receive(sequence)
            with self.assertRaises(ValueError):
                receive(11)
            width = room_exchange.REQUEST_REPLAY_WINDOW
            receive(12 + width)
            receive(13)  # The inclusive oldest slot is unseen and remains valid.
            with self.assertRaises(ValueError):
                receive(10)
            maximum = 2**128 - 1
            receive(maximum)
            self.assertEqual(exchange._seen_bits[host_peer], 1)
            receive(maximum - width + 1)
            self.assertEqual(exchange._seen_bits[host_peer].bit_length(), width)
            for stale in (maximum - width, maximum - width + 1, maximum):
                with self.assertRaises(ValueError):
                    receive(stale)
            with self.assertRaises(ValueError):
                exchange._frame(host_peer, {"type": "rooms-request", "requestId": True}, b"")
            network.providers["host"].close_peer(host_peer)
            exchange.transport.disconnected(host_peer, "closed")
            exchange._invalidate_peer(host_peer)
            self.assertNotIn(host_peer, exchange._seen)
            self.assertNotIn(host_peer, exchange._seen_bits)
            new_peer, _remote = network.connect("host", "guest")
            network.settle()
            self.assertIsNot(new_peer, host_peer)
            receive(1, new_peer)
            self.assertEqual(exchange._seen_bits, {new_peer: 1})

    def test_java_and_python_pixel_png_encodings_keep_their_exact_digest(self):
        raw = java_style_png()
        self.assertNotEqual(raw, skins.normalized_skin(raw))
        self.assertEqual(room_appearance_cache.pixel_png(raw, "classic"), raw)
        normalized = room_appearance_cache.normalized(raw, "classic")
        self.assertEqual(room_appearance_cache.pixel_png(normalized, "classic"), normalized)

    def test_ancillary_metadata_animation_legacy_and_oversized_payloads_are_refused(self):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("private", "never share this metadata")
        stream = io.BytesIO()
        Image.new("RGBA", (64, 64)).save(stream, "PNG", pnginfo=metadata)
        for raw in (stream.getvalue(), png((10, 20, 30, 255)) + b"tail", b"x" * (protocol.MAX_PNG + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                room_appearance_cache.pixel_png(raw, "classic")
        legacy = io.BytesIO()
        Image.new("RGBA", (64, 32)).save(legacy, "PNG")
        with self.assertRaises(ValueError):
            room_appearance_cache.pixel_png(legacy.getvalue(), "classic")
        expanded = room_appearance_cache.normalized(legacy.getvalue(), "classic")
        self.assertEqual(skins.validate_skin(expanded), (64, 64))

    def test_idat_zlib_tail_and_bad_crc_are_not_pixel_data(self):
        raw = java_style_png()
        offset = 8 + 12 + 13
        length = struct.unpack("!I", raw[offset:offset + 4])[0]
        data = raw[offset + 8:offset + 8 + length] + b"private bytes after zlib EOF"
        altered = (raw[:offset] + struct.pack("!I", len(data)) + b"IDAT" + data
                   + struct.pack("!I", zlib.crc32(b"IDAT" + data) & 0xffffffff) + raw[offset + 12 + length:])
        for invalid in (altered, raw[:-1] + bytes([raw[-1] ^ 1])):
            with self.assertRaises(ValueError):
                room_appearance_cache.pixel_png(invalid, "classic")

    def test_binary_packet_bounds_and_strict_duplicate_json(self):
        raw = protocol.pack({"format": protocol.PACKET_FORMAT, "operation": "sync"})
        metadata, body = protocol.unpack(raw)
        self.assertEqual(protocol.validate_request("sync", metadata, body)["operation"], "sync")
        for invalid in (b"", b"\xff" * 5, struct.pack("!I", 13) + b'{"a":1,"a":2}', raw + b"x" * (protocol.MAX_PNG + 1)):
            with self.assertRaises(ValueError):
                protocol.unpack(invalid)

    def test_publish_accepts_only_own_choice_without_claimed_uuid_or_paths(self):
        raw = png((1, 2, 3, 255))
        metadata = {"format": protocol.PACKET_FORMAT, "operation": "publish", "sessionId": "1" * 32,
            "eventId": "2" * 32, "revision": 1, "source": "game", "sharing": "room",
            "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw), "model": "classic"}
        protocol.validate_request("publish", metadata, raw)
        for extra in ({"uuid": player(HOST_STEAM)["uuid"]}, {"path": "../../secret.png"}, {"url": "https://example.com/skin.png"}):
            with self.assertRaises(ValueError):
                protocol.validate_request("publish", metadata | extra, raw)
        with self.assertRaises(ValueError):
            protocol.validate_request("publish", metadata | {"sharing": "local"}, raw)

    def test_room_clear_cannot_forward_slim_but_slim_local_withdrawal_is_valid(self):
        clear = {"format": protocol.PACKET_FORMAT, "operation": "publish", "sessionId": "1" * 32,
                 "eventId": "2" * 32, "revision": 1, "source": "game", "sharing": "room",
                 "sha256": None, "size": 0, "model": "slim"}
        with self.assertRaises(ValueError):
            protocol.validate_request("publish", clear)
        protocol.validate_request("publish", clear | {"sharing": "local"})
        protocol.validate_request("publish", clear | {"model": "classic"})
        manifest = {"format": protocol.MANIFEST_FORMAT, "epoch": "a" * 32, "revision": 1,
                    "hostRunId": "b" * 32, "hostSession": "c" * 32, "worldSessionId": "d" * 32,
                    "members": [{"id": "e" * 32, **player(HOST_STEAM), "sessionId": "f" * 32,
                        "revision": 1, "source": "game", "sha256": None, "size": 0, "model": "slim"}]}
        with self.assertRaises(ValueError):
            protocol.validate_manifest(manifest)

    def test_wire_v4_preserves_exact_appearance_scope_and_body_limits(self):
        header = {"type": "appearance-request", "requestId": "1" * 32, "roomId": "2" * 32, "revision": 1,
                  "offerId": "3" * 32, "snapshotId": "4" * 64, "joinId": "5" * 32, "permissionId": "6" * 32,
                  "admissionId": "7" * 32, "worldSessionId": "8" * 32, "operation": "sync"}
        raw = protocol.pack({"format": protocol.PACKET_FORMAT, "operation": "sync"})
        self.assertEqual(room_wire.VERSION, 4)
        self.assertEqual(room_wire.message(header, raw), header)
        for changed in (header | {"operation": "inspect"}, header | {"peerId": "9" * 32}, header | {"worldSessionId": "../"}):
            with self.assertRaises(ValueError):
                room_wire.message(changed, raw)
        with self.assertRaises(ValueError):
            room_wire.message(header, b"x" * (room_wire.MAX_APPEARANCE + 1))

    def test_ipc_roster_clear_and_duplicate_uuid_are_explicit(self):
        value = {"format": protocol.COMMAND_FORMAT, "runId": "1" * 32, "profileId": "2" * 32, "slot": 0,
            "snapshotId": "3" * 64, "nonce": "4" * 64, "sessionId": "5" * 32, "sequence": 1, "local": None,
            "roster": {"revision": 1, "scope": None, "players": []}}
        room_appearance_adapter.validate_command(value)
        entry = {"uuid": player(HOST_STEAM)["uuid"], "sha256": None, "size": 0, "model": "classic", "revision": 1}
        value["roster"]["players"] = [entry]
        with self.assertRaises(ValueError):
            room_appearance_adapter.validate_command(value)
        value["roster"]["scope"] = {"hostRunId": "a" * 32, "hostSession": "b" * 32, "worldSessionId": "c" * 32}
        value["roster"]["players"] = [entry, copy.deepcopy(entry)]
        with self.assertRaises(ValueError):
            room_appearance_adapter.validate_command(value)

    def test_private_cache_scopes_purge_old_room_and_reject_unsafe_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            cache = room_appearance_cache.AppearanceCache(root)
            raw = png((1, 2, 3, 255))
            digest = hashlib.sha256(raw).hexdigest()
            cache.scope("a" * 32)
            cache.receive("a" * 32, digest, raw, "classic")
            self.assertTrue(cache.has_received("a" * 32, digest, len(raw)))
            cache.scope("b" * 32)
            self.assertFalse(cache.has_received("b" * 32, digest, len(raw)))
            with self.assertRaises(ValueError):
                cache.receive("a" * 32, digest, raw, "classic")
            target = root / "received" / (digest + ".png")
            external = root / "outside.png"
            external.write_bytes(raw)
            try:
                target.symlink_to(external)
            except (OSError, NotImplementedError):
                # Ordinary Windows CI need not have CreateSymbolicLink
                # privilege. Exercise its available hardlink guard instead;
                # this case never silently skips the actual unsafe-link read.
                os.link(external, target)
            with self.assertRaises(ValueError):
                cache.receive("b" * 32, digest, raw, "classic")
            self.assertEqual(external.read_bytes(), raw)

    def test_failed_write_cleans_only_owned_temp_and_remains_retryable(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = room_appearance_cache.AppearanceCache(Path(temporary).resolve())
            raw = png((1, 2, 3, 255))
            with patch.object(room_appearance_cache.os, "fsync", side_effect=OSError("Controlled full disk")):
                with self.assertRaises(OSError):
                    cache.put_pixels(raw, "classic")
            self.assertEqual(list((cache.directory / "blobs").iterdir()), [])
            digest, actual = cache.put_pixels(raw, "classic")
            self.assertEqual(cache.read_local(digest), actual)

    def test_replaced_parent_never_deletes_foreign_same_named_temporary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            cache = room_appearance_cache.AppearanceCache(root)
            original = cache._check
            checks, foreign = 0, None
            def replace_parent(name):
                nonlocal checks, foreign
                checks += 1
                if checks == 2:
                    (root / "blobs").rename(root / "original-blobs")
                    (root / "blobs").mkdir()
                    name = next((root / "original-blobs").iterdir()).name
                    foreign = root / "blobs" / name
                    foreign.write_bytes(b"Unrelated replacement file")
                    name = "blobs"
                original(name)
            with patch.object(cache, "_check", side_effect=replace_parent), self.assertRaises(ValueError):
                cache.put_pixels(png((1, 2, 3, 255)), "classic")
            self.assertEqual(foreign.read_bytes(), b"Unrelated replacement file")

    def test_command_cleanup_preserves_foreign_replacement_and_failed_write_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            directory = parent / "appearance"
            directory.mkdir()
            descriptor = directory / "descriptor.json"
            descriptor.write_bytes(b"{}")
            bridge = room_appearance_adapter.AppearanceBridge.__new__(room_appearance_adapter.AppearanceBridge)
            bridge.directory, bridge.descriptor = directory, descriptor
            bridge.plan = SimpleNamespace(descriptor_sha256=hashlib.sha256(b"{}").hexdigest())
            bridge._parents = paths._parents(descriptor)
            bridge._lock, bridge._closed, bridge._failed = threading.RLock(), False, None
            bridge._submitted = bridge._local_revision = bridge._roster_revision = 0
            bridge.identity = {"runId": "1" * 32, "profileId": "2" * 32, "slot": 0,
                               "snapshotId": "3" * 64, "nonce": "4" * 64, "sessionId": "5" * 32}
            with patch.object(room_appearance_adapter.os, "fsync", side_effect=OSError("Controlled full disk")), self.assertRaises(OSError):
                bridge.command(before_spawn=True)
            self.assertEqual([path.name for path in directory.iterdir()], ["descriptor.json"])
            original, checks, foreign = bridge._check, 0, None
            def replace_parent():
                nonlocal checks, foreign
                checks += 1
                if checks == 2:
                    directory.rename(parent / "old-appearance")
                    directory.mkdir()
                    descriptor.write_bytes(b"{}")
                    name = next((parent / "old-appearance").glob("command-*.tmp")).name
                    foreign = directory / name
                    foreign.write_bytes(b"Foreign command marker")
                original()
            with patch.object(bridge, "_check", side_effect=replace_parent), self.assertRaises(ValueError):
                bridge.command(before_spawn=True)
            self.assertEqual(foreign.read_bytes(), b"Foreign command marker")


class AppearancePrimaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = WindowStore(self.root)
        joins = SimpleNamespace(exchange=SimpleNamespace(set_appearance_handler=lambda _handler: None), capability=SUPPORT)
        self.service = room_appearance.RoomAppearance(self.store, joins)

    def test_legacy_primary_64_and_32_are_migrated_without_changing_privacy_or_file(self):
        for height in (64, 32):
            with self.subTest(height=height):
                self.store.set_many({"skinDigest": "", "model": "classic", "skinSharingEnabled": "0"})
                stream = io.BytesIO()
                Image.new("RGBA", (64, height), (100, 110, 120, 255)).save(stream, "PNG")
                legacy = self.root / "skin.png"
                legacy.write_bytes(stream.getvalue())
                captured = self.service.capture_primary()
                self.assertEqual(skins.validate_skin(captured["png"]), (64, 64))
                self.assertEqual(captured["sha256"], self.store.get("skinDigest"))
                self.assertEqual(legacy.read_bytes(), stream.getvalue())
                self.assertEqual(self.store.get("skinSharingEnabled"), "0")
                self.assertEqual(self.store.get("model"), "classic")

    def test_concurrent_main_edit_wins_over_legacy_migration(self):
        legacy, newer = png((1, 2, 3, 255)), png((4, 5, 6, 255))
        (self.root / "skin.png").write_bytes(legacy)
        newer_digest = skins.save_texture(self.root, newer)
        original = skins.save_texture
        def newer_edit(root, pixels):
            result = original(root, pixels)
            self.store.set_many({"skinDigest": newer_digest, "model": "slim", "skinSharingEnabled": "0"})
            return result
        with patch.object(skins, "save_texture", side_effect=newer_edit):
            captured = self.service.capture_primary()
        self.assertEqual(captured["sha256"], newer_digest)
        self.assertEqual(captured["model"], "slim")
        self.assertEqual(self.store.get("skinSharingEnabled"), "0")

    def test_privacy_flag_is_part_of_primary_revision_and_empty_slim_is_clear_classic(self):
        self.store.set_many({"model": "slim", "skinSharingEnabled": "0"})
        before = self.service._main()
        empty = self.service.capture_primary()
        self.assertIsNone(empty["sha256"])
        self.assertEqual(empty["model"], "classic")
        self.store.set("skinSharingEnabled", "1")
        self.assertNotEqual(self.service._main()["revision"], before["revision"])

    def test_repeated_privacy_or_model_edit_cannot_turn_legacy_png_into_clear(self):
        legacy = png((1, 2, 3, 255))
        (self.root / "skin.png").write_bytes(legacy)
        original = skins.save_texture
        for setting, values in (("skinSharingEnabled", ("0", "1")), ("model", ("classic", "slim"))):
            with self.subTest(setting=setting):
                self.store.set_many({"skinDigest": "", "model": "classic", "skinSharingEnabled": "0"})
                changes = []
                def newer_edit(root, pixels):
                    result = original(root, pixels)
                    self.store.set(setting, values[1] if self.store.get(setting) == values[0] else values[0])
                    changes.append(setting)
                    return result
                with patch.object(skins, "save_texture", side_effect=newer_edit), self.assertRaises(ValueError):
                    self.service.capture_primary()
                self.assertEqual(len(changes), 2)
                self.assertEqual(self.store.get("skinDigest"), "")
                self.assertEqual((self.root / "skin.png").read_bytes(), legacy)


class AppearanceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.fixture = Fixture(self, self.directory)

    def session(self, *, host=False, run_id=None):
        rows = self.fixture.appearance(host=host)["sessions"]
        return next(row for row in rows if run_id is None or row["runId"] == run_id)

    def test_profile_selection_follows_own_player_and_never_grants_room_sharing(self):
        fixture = self.fixture
        fixture.joined()
        fixture.wait(lambda: self.session()["canSelect"])
        old = self.session()
        fixture.ga.apply_player_skin("AnotherPlayer")
        self.assertEqual(self.session()["revision"], old["revision"])
        digest = skins.save_texture(fixture.guest_app.store.root, png((10, 30, 60, 255)))
        fixture.guest_app.store.set_many({"skinDigest": digest, "model": "slim"})
        fixture.guest_app.apply_player_skin()
        fixture.wait(lambda: self.session()["digest"] == digest)
        self.assertEqual(self.session()["sharing"], "local")
        self.assertEqual(self.session()["model"], "slim")
        self.assertEqual(self.session()["revision"], old["revision"] + 1)
        self.assertNotIn("playerName", self.session())

    def test_initial_snapshot_is_private_and_default_local_sends_no_png(self):
        fixture = self.fixture
        before = fixture.ga._main()
        identifier, child = fixture.joined()
        fixture.wait(lambda: any(room["published"] for room in fixture.ha._rooms.values()))
        for room in fixture.ha._rooms.values():
            for item in room["published"].values():
                self.assertEqual(item["metadata"]["sharing"], "local")
                self.assertIsNone(item["metadata"]["sha256"])
                self.assertEqual(item["metadata"]["size"], 0)
        row = self.session()
        self.assertEqual(row["sharing"], "local")
        self.assertEqual(fixture.ga._main(), before)
        self.assertNotEqual(fixture.ga._runs[row["runId"]]["bridge"].info["nonce"], child.info["nonce"])
        self.assertEqual(fixture.gj.appearance_guest(row["runId"]).game_profile, player(GUEST_STEAM))
        self.assertEqual(fixture.hj.appearance_hosts("a" * 32)[0].join_id, identifier)

    def test_reordered_request_still_requires_current_m4_permission_after_revoke(self):
        fixture = self.fixture
        _identifier, _child = fixture.joined()
        guest = self.session()
        membership = fixture.gj.appearance_guest(guest["runId"])
        host_member = fixture.hj.appearance_hosts("a" * 32)[0]
        context = membership.context
        with fixture.guest._lock:
            earlier = fixture.guest._next_request_id(context.peer)
            later = fixture.guest._next_request_id(context.peer)
        entered, denied = threading.Event(), threading.Event()
        original = fixture.host._appearance_handler
        def observed(current, header, payload):
            if header["requestId"] == earlier:
                entered.set()
            try:
                return original(current, header, payload)
            except ValueError:
                if header["requestId"] == earlier:
                    denied.set()
                raise
        with patch.object(fixture.host, "_appearance_handler", side_effect=observed):
            fixture.host._frame(host_member.context.peer, {"type": "rooms-request", "requestId": later}, b"")
            fixture.hj.revoke(fixture.offer, 1)
            header = {"type": "appearance-request", "requestId": earlier, "roomId": context.entry["remoteRoomId"],
                "revision": context.entry["revision"], "offerId": context.entry["remoteOfferId"], "snapshotId": context.snapshot_id,
                "joinId": membership.join_id, "permissionId": membership.permission_id, "admissionId": membership.admission_id,
                "worldSessionId": membership.world_session_id, "operation": "sync"}
            fixture.host._frame(host_member.context.peer, header, protocol.pack({"format": protocol.PACKET_FORMAT, "operation": "sync"}))
            fixture.wait(lambda: entered.is_set() and denied.is_set())
        self.assertFalse(fixture.hj._permissions[fixture.offer]["active"])
        self.assertNotIn(host_member.context.peer, fixture.host._blocked)
        self.assertTrue(fixture.ht.is_current(host_member.context.peer))

    def test_current_manifest_fetches_only_missing_png_and_game_event_has_no_echo(self):
        fixture = self.fixture
        _identifier, child = fixture.joined()
        with patch.object(fixture.guest, "appearance_request", wraps=fixture.guest.appearance_request) as requests:
            fixture.share(host=True)
            fixture.share()
            fixture.wait(lambda: len(fixture.ga._runs[self.session()["runId"]]["roster"]["players"]) == 1)
            first = sum(call.args[1] == "blob" for call in requests.call_args_list)
            self.assertEqual(first, 1)
            before_network = fixture.ga._runs[self.session()["runId"]]["lastNetwork"]
            fixture.wait(lambda: fixture.ga._runs[self.session()["runId"]]["lastNetwork"] > before_network)
            self.assertEqual(sum(call.args[1] == "blob" for call in requests.call_args_list), first)
            primary = fixture.ga._main()
            fixture.wait(lambda: self.session()["appliedRevision"] == self.session()["revision"])
            raw = java_style_png()
            with patch.object(skin_network, "synchronize") as public_api:
                child.event("skin", png=raw, model="slim")
                selected = fixture.wait(lambda: (value if (value := self.session())["source"] == "game" else None))
                self.assertEqual(selected["digest"], hashlib.sha256(raw).hexdigest())
                fixture.wait(lambda: fixture.ha._runs["a" * 32]["roster"]["players"] and
                    fixture.ha._runs["a" * 32]["roster"]["players"][0]["sha256"] == selected["digest"])
                old_revision = selected["revision"]
                bridge = fixture.ga._runs[selected["runId"]]["bridge"]
                sequence = bridge.read()["sequence"]
                fixture.wait(lambda: bridge.read()["sequence"] >= sequence + 5)
                self.assertEqual(self.session()["revision"], old_revision)
                public_api.assert_not_called()
            self.assertEqual(fixture.ga._main(), primary)
            fixture.share(sharing="local")
            fixture.wait(lambda: not fixture.ha._runs["a" * 32]["roster"]["players"])
            self.assertEqual(self.session()["model"], "slim")
            self.assertNotEqual(fixture.ha.cached_state()["sessions"][0]["phase"], "unavailable")

    def test_second_window_independence_and_explicit_primary_cas(self):
        fixture = self.fixture
        _identifier, child = fixture.joined()
        second_run, second_child = fixture.local_window()
        first = self.session()
        second = self.session(run_id=second_run)
        self.assertEqual(first["profileId"], second["profileId"])
        self.assertNotEqual(first["appearanceSessionId"], second["appearanceSessionId"])
        fixture.wait(lambda: self.session()["appliedRevision"] == self.session()["revision"])
        old_main = fixture.ga._main()
        child.event("skin", png=java_style_png(), model="slim")
        first = fixture.wait(lambda: (row if (row := self.session())["source"] == "game" else None))
        self.assertEqual(self.session(run_id=second_run)["digest"], second["digest"])
        result = fixture.call("roomAppearanceMakeMain", runId=first["runId"], appearanceSessionId=first["appearanceSessionId"],
                              expectedRevision=first["revision"], expectedMainRevision=old_main["revision"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["roomAppearance"]["main"]["digest"], first["digest"])
        self.assertEqual(fixture.guest_app.store.get("skinDigest"), first["digest"])
        self.assertEqual(fixture.guest_app.store.get("model"), first["model"])
        self.assertEqual(fixture.guest_app.skin_path(), fixture.guest_app.store.root / "skins" / (first["digest"] + ".png"))
        app_state = fixture.guest_app.state()
        self.assertEqual(app_state["model"], first["model"])
        self.assertEqual(app_state["roomAppearance"]["main"]["digest"], first["digest"])
        self.assertEqual(self.session(run_id=second_run)["digest"], second["digest"])
        with self.assertRaises(HTTPError):
            fixture.call("roomAppearanceMakeMain", runId=first["runId"], appearanceSessionId=first["appearanceSessionId"],
                         expectedRevision=first["revision"], expectedMainRevision=old_main["revision"])
        self.assertEqual(fixture.ga._runs[second_run]["bridge"].read()["localPlayer"], player(GUEST_STEAM))
        self.assertEqual(fixture.guest_app.store.get("nickname"), "Fixture")

    def test_privacy_change_invalidates_reviewed_promotion_and_event_io_retries(self):
        fixture = self.fixture
        _identifier, child = fixture.joined()
        fixture.wait(lambda: self.session()["appliedRevision"] == self.session()["revision"])
        before = fixture.ga._main()
        row = self.session()
        cache = fixture.ga._runs[row["runId"]]["bridge"].cache
        original, calls = cache.read_event, 0
        def transient(event):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError("Controlled transient reader denial")
            return original(event)
        with patch.object(cache, "read_event", side_effect=transient), patch.object(skin_network, "synchronize") as public_api:
            child.event("skin", png=java_style_png())
            selected = fixture.wait(lambda: (current if (current := self.session())["source"] == "game" else None))
            self.assertGreaterEqual(calls, 2)
            fixture.guest_app.store.set("skinSharingEnabled", "0")
            with self.assertRaises(HTTPError):
                fixture.call("roomAppearanceMakeMain", runId=selected["runId"], appearanceSessionId=selected["appearanceSessionId"],
                             expectedRevision=selected["revision"], expectedMainRevision=before["revision"])
            public_api.assert_not_called()
        self.assertEqual(fixture.ga._main()["digest"], before["digest"])
        self.assertEqual(self.session()["digest"], selected["digest"])

    def test_corrupt_nonce_is_terminal_and_does_not_restore_after_reversion(self):
        fixture = self.fixture
        _identifier, child = fixture.joined()
        row = self.session()
        bridge = fixture.ga._runs[row["runId"]]["bridge"]
        nonce = bridge.info["nonce"]
        child.event("faultAppearance", fields={"nonce": "0" * 64})
        fixture.wait(lambda: bridge._failed is not None)
        child.event("faultAppearance", fields={"nonce": nonce})
        with self.assertRaises(room_join_adapter.AdapterUnavailable):
            bridge.read()
        self.assertFalse(self.session()["canSelect"])

    def test_stale_game_event_and_wrong_window_mutation_cannot_overwrite(self):
        fixture = self.fixture
        _identifier, child = fixture.joined()
        first = self.session()
        fixture.share()
        newer = self.session()
        child.event("skin", png=java_style_png(), baseRevision=first["revision"])
        fixture.wait(lambda: fixture.ga._runs[newer["runId"]]["lastEvent"] > 0)
        self.assertEqual(self.session()["revision"], newer["revision"])
        self.assertEqual(self.session()["digest"], newer["digest"])
        with self.assertRaises(HTTPError):
            fixture.call("roomAppearanceSharing", runId=newer["runId"], appearanceSessionId="0" * 32,
                         expectedRevision=newer["revision"], sharing="local")

    def test_revoke_after_blob_read_refuses_delivery_and_clears_render_roster(self):
        fixture = self.fixture
        _identifier, _child = fixture.joined()
        fixture.share(host=True)
        fixture.share()
        guest = self.session()
        fixture.wait(lambda: fixture.ga._runs[guest["runId"]]["roster"]["players"])
        fixture.wait(lambda: fixture.ha._runs["a" * 32]["roster"]["players"])
        membership = fixture.gj.appearance_guest(guest["runId"])
        cache = fixture.ha._runs["a" * 32]["bridge"].cache
        original = cache.read_local
        entered = threading.Event()
        diagnostics = []
        original_handler = fixture.host._appearance_handler
        def observed_handler(context, header, payload):
            try:
                return original_handler(context, header, payload)
            except (OSError, ValueError) as error:
                diagnostics.append((header["operation"], type(error).__name__,
                    [(frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)[-4:]]))
                raise
        def revoke_after_read(digest):
            pixels = original(digest)
            entered.set()
            fixture.hj.revoke(fixture.offer, 1)
            return pixels
        # Fence only automatic M5 scheduling after its current publication has
        # completed. Otherwise a pending publication can rotate the manifest
        # and refuse this request before the intended read/revoke boundary.
        # The actual HTTP/App/M3/M4/PNG handlers and all authority checks run.
        with patch.object(fixture.ga, "_submit", return_value=None), \
                patch.object(fixture.host, "_appearance_handler", side_effect=observed_handler):
            fixture.wait(lambda: not fixture.ga._queued)
            answer, _ = fixture.guest.appearance_request(membership, "sync", {"format": protocol.PACKET_FORMAT, "operation": "sync"})
            manifest = answer["manifest"]
            entry = next(item for item in manifest["members"] if item["uuid"] == player(HOST_STEAM)["uuid"])
            with patch.object(cache, "read_local", side_effect=revoke_after_read):
                try:
                    result, body = fixture.guest.appearance_request(membership, "blob", {"format": protocol.PACKET_FORMAT,
                        "operation": "blob", "epoch": manifest["epoch"], "revision": manifest["revision"],
                        "memberId": entry["id"], "sha256": entry["sha256"]})
                except ValueError as error:
                    diagnostics.append(("guest-guard", type(error).__name__,
                        [(frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)[-4:]]))
                else:
                    self.assertEqual(result["state"], "unavailable")
                    self.assertEqual(body, b"")
            self.assertTrue(entered.is_set(), "The request must reach the owned PNG read before revocation: " + repr(diagnostics))
            self.assertFalse(fixture.hj._permissions[fixture.offer]["active"])
        fixture.wait(lambda: not fixture.ga._runs[guest["runId"]]["roster"]["players"])
        self.assertEqual(fixture.hj.appearance_hosts("a" * 32), [])
        # The controlled guest does not synthesize a socket disconnect. Its
        # independent real M4 check must observe the revoked host permission;
        # roster cleanup alone is not evidence that this receipt has advanced.
        fixture.wait(lambda: not fixture.joined_row(_identifier)["gameJoined"])
        with self.assertRaises(ValueError):
            membership.check()

    def test_star_relay_has_no_guest_link_and_revokes_only_one_admission(self):
        fixture = self.fixture
        _identifier, _child = fixture.joined()
        third = fixture.add_guest()
        fixture.share()
        row = third.service.cached_state()["sessions"][0]
        third.service.sharing(row["runId"], row["appearanceSessionId"], row["revision"], "room")
        try:
            fixture.wait(lambda: len(fixture.ha._runs["a" * 32]["roster"]["players"]) == 2)
        except AssertionError:
            self.fail("Star relay did not converge: " + repr({"host": fixture.ha.cached_state()["sessions"],
                "guest": fixture.ga.cached_state()["sessions"], "third": third.service.cached_state()["sessions"],
                "joined": [len(fixture.hj.appearance_hosts("a" * 32)), fixture.gj.cached_state()["joins"], third.joins.cached_state()["joins"]],
                "publishedCounts": [len(room["published"]) for room in fixture.ha._rooms.values()]}))
        fixture.wait(lambda: third.service._runs[row["runId"]]["roster"]["players"])
        first_run = self.session()["runId"]
        fixture.wait(lambda: fixture.ga._runs[first_run]["roster"]["players"])
        self.assertEqual(len(fixture.gp.links), 1)
        self.assertEqual(len(third.provider.links), 1)
        self.assertNotEqual(fixture.host._grants[fixture.offer]["roomId"], fixture.host._grants[third.offer]["roomId"])
        fixture.hj.revoke(fixture.offer, 1)
        fixture.wait(lambda: not third.service._runs[row["runId"]]["roster"]["players"])
        self.assertTrue(third.joins.appearance_guest(row["runId"]).check())
        self.assertEqual(len(fixture.hj.appearance_hosts("a" * 32)), 1)

    def test_http_shape_and_private_fields_are_not_exposed(self):
        fixture = self.fixture
        fixture.joined()
        state = fixture.appearance()
        encoded = json.dumps(state)
        for forbidden in ("nonce", "quickSkin", "expectedSteamId", "permissionId", "admissionId", str(self.directory), GUEST_STEAM):
            self.assertNotIn(forbidden, encoded)
        with self.assertRaises(HTTPError):
            fixture.call("roomAppearanceRefresh", runId="a" * 32)
        with self.assertRaises(HTTPError):
            fixture.call(path="/api/room-appearance?runId=bad")
        with self.assertRaises(HTTPError):
            fixture.call(path="/api/room-appearance", auth=False)


if __name__ == "__main__":
    unittest.main()
