"""Authenticated friend entry, no native Steam or real game required."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from launcher import room_connect
from tools.fixtures.room_join import Fixture


class FriendConnectTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(self, Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.f.grant()
        room = self.f.guest.cached_state()["rooms"][0]
        self.params = dict(peerId=room["peerId"], roomId=room["id"], revision=room["revision"])

    def result(self, **params):
        job = self.f.call("roomExchangeConnect", **dict(self.params, **params))
        self.f.wait(lambda: not self.f.guest_app.job_snapshot()["busy"])
        value = self.f.guest_app.ui_job_snapshot()
        self.assertEqual(value["id"], job["job"])
        return value

    def test_existing_profile_reused_and_joined_with_no_second_consent(self):
        f = self.f
        before = f.guest_app.store.all()
        value = self.result()
        self.assertTrue(value["ok"], value["message"])
        data = value["friendConnect"]
        self.assertEqual(data["profileId"], f.guest_files.pid)
        self.assertEqual(data["operationId"], f.operation)
        self.assertEqual(data.pop("roomId"), self.params["roomId"])
        ack = f.call("roomJoinStart", **data)
        f.wait(lambda: f.joined_row(ack["itemId"])["phase"] == "connecting")
        self.assertEqual(f.guest_app.store.all(), before)

    def test_missing_mod_prompts_only_once_then_installs_in_isolation(self):
        f = self.f
        # The fixture has two matching mod files and immutable cached data.
        for folder in (f.guest_files.source, f.guest_files.folder):
            (folder/"mods/selected.jar").unlink()
        first = self.result()
        self.assertTrue(first["ok"], first["message"])
        prompt = first["friendConnect"]
        self.assertEqual(prompt["files"], ["mods/selected.jar"])
        self.assertFalse(f.launches)
        self.assertFalse(self.result(approvalId="e"*32)["ok"])
        prompt = self.result()["friendConnect"]
        # The fixture uses a controlled launcher receipt instead of provisioning
        # the full Minecraft runtime. Check that the input copy is real.
        with patch("launcher.run_preparation.SnapshotPreparation.prepare") as prepare:
            def fixture_receipt(pid, *_args, **_kwargs):
                from launcher import game
                target = f.guest_app.store.folder(pid)
                (target/game.STAMP).write_bytes((f.guest_files.folder/game.STAMP).read_bytes())
            prepare.side_effect = fixture_receipt
            value = self.result(approvalId=prompt["approvalId"])
        self.assertTrue(value["ok"], value["message"])
        folder = f.guest_app.store.folder(value["friendConnect"]["profileId"])
        self.assertEqual((folder/"mods/selected.jar").read_bytes(),
                         (f.host_files.folder/"mods/selected.jar").read_bytes())
        self.assertFalse((f.guest_files.folder/"mods/selected.jar").exists())
        self.assertFalse(self.result(approvalId=prompt["approvalId"])["ok"])

    def test_malformed_and_foreign_rooms_are_rejected(self):
        with self.assertRaises(HTTPError):
            self.f.call("roomExchangeConnect", **self.params, allowExecutable=True)
        with self.assertRaises(HTTPError):
            self.f.call("roomExchangeConnect", **self.params, auth=False)
        self.assertFalse(self.result(roomId="f"*32)["ok"])
        self.assertFalse(self.f.launches)


class FirstContactTests(unittest.TestCase):
    def test_explicit_play_gets_native_identity_without_publishing_a_world(self):
        joins = Mock(capability={"supported": True})
        transport = joins.exchange.transport
        transport.capability.return_value = {"provider": "steam-native-480"}
        transport.local_identity.side_effect = [None, "76561198000000001"]
        self.assertEqual(room_connect.host_identity(joins), "76561198000000001")
        transport.start.assert_called_once_with()
        joins.exchange.grant.assert_not_called()
        joins.grant.assert_not_called()
        transport.local_identity.side_effect = [None]
        transport.start.side_effect = ValueError()
        self.assertIsNone(room_connect.host_identity(joins))

    def test_first_offer_and_hash_bound_transfer_refuse_unapproved_remote_content(self):
        from tests import test_room_exchange as controlled
        service = controlled.RoomExchangeTests("test_actual_authenticated_offer_receive_and_offline_ready_handoff")
        self.addCleanup(service.doCleanups)
        service.setUp()
        service.connect()
        joins = Mock(capability={"supported": True})
        options = {"runId": "1" * 32, "snapshotId": service.source.snapshot_id,
                   "peerId": service.host.cached_state()["peers"][0]["id"]}
        invitation = room_connect.invite(service.host, joins, options)
        joins.grant.assert_called_once_with(invitation, 1)
        room = service.wait(lambda: next(iter(service.guest.cached_state()["rooms"]), None))
        params = dict(roomId=room["id"], peerId=room["peerId"], revision=room["revision"])
        offer = room_connect._offer(service.guest, params)
        self.assertEqual(offer["snapshotId"], options["snapshotId"])
        target = service.guest.accept(offer["id"], 1, allow_executable=True, allow_catalog=False)
        with self.assertRaises(ValueError):
            service.guest.receive(target, external_hashes=frozenset())
        self.assertEqual(service.host._grants[invitation]["sent"], 0)
        files = service.source.manifest["files"]
        challenge = room_connect._authorize(service.guest, offer, files, None)
        self.assertEqual(challenge["files"], ["mods/owned.jar"])
        self.assertIsNone(room_connect._authorize(service.guest, offer, files, challenge["approvalId"]))
        hashes = frozenset(entry["sha256"] for entry in files)
        service.guest.receive(target, external_hashes=hashes)
        self.assertEqual(service.guest.resolve_received_target(target, 1), service.source.manifest)
        self.assertGreater(service.host._grants[invitation]["sent"], 0)
