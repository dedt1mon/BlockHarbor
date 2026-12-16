"""Profile edits stay ordered and durable without blocking Minecraft jobs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image, PngImagePlugin

from launcher import lifecycle, skins
from launcher.store import Store
from main import App, Handler, Server


def png(color=(20, 80, 140, 255), *, size=(64, 64), large=False):
    output = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    if large:
        metadata.add_text("description", "x" * 96000)
    Image.new("RGBA", size, color).save(output, "PNG", pnginfo=metadata)
    return output.getvalue()


class ProfileAutosaveFixture:
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.session = "01234567-89ab-4cde-8fab-0123456789ab"
        self.schedule_patch = patch.object(self.app.profile_autosave, "_schedule_sync")
        self.schedule = self.schedule_patch.start()
        self.addCleanup(self.schedule_patch.stop)

    def save(self, revision, uploaded=None, **values):
        return self.app.save_appearance({"skinDestination": "profile",
                                        "profileSession": self.session,
                                        "profileRevision": revision, **values}, uploaded)


class ProfileAutosaveTests(ProfileAutosaveFixture, unittest.TestCase):
    def test_restart_after_upgrade_keeps_two_independent_players_in_one_build(self):
        pid = self.app.store.create("Общая сборка", "1.21.1", "vanilla")
        self.save(1, png(), nickname="First", model="slim")
        self.app.experience._save_skin({"name": "First skin"})
        first_skin = self.app.experience.state()["wardrobe"][0]
        peer = App(self.root)
        self.addCleanup(peer.close)
        self.assertEqual(peer.experience.state()["wardrobe"], [])
        with patch.object(peer.profile_autosave, "_schedule_sync"):
            peer.save_appearance({"skinDestination": "profile", "nickname": "Second", "model": "classic"},
                                 png((1, 2, 3, 255)))
        peer.experience._save_skin({"name": "Second skin"})
        with self.assertRaises(ValueError):
            peer.action("experienceDeleteSkin", {"skin": first_skin["id"]})
        with self.assertRaises(ValueError):
            peer.action("experienceUseSkin", {"skin": first_skin["id"]})
        second_skin = peer.experience.state()["wardrobe"][0]
        self.assertNotEqual(second_skin["digest"], first_skin["digest"])
        self.app.close()
        peer.close()
        for expected_name, skin in (("First", first_skin), ("Second", second_skin)):
            reopened = App(self.root)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.store.get("nickname"), expected_name)
            self.assertEqual(reopened.store.get("model"), skin["model"])
            self.assertEqual(reopened.store.get("skinDigest"), skin["digest"])
            self.assertEqual(reopened.experience.state()["wardrobe"], [skin])
            self.assertEqual([row["id"] for row in reopened.store.all()], [pid])
            self.assertFalse(any(k.startswith("launcherPlayer:") for k in reopened.store.settings()))

    def test_newest_revision_and_duplicate_retry_do_not_restore_old_fields(self):
        result = self.save(2, nickname="  NewPlayer  ", model="slim")
        self.assertEqual(result["profile"], {"nickname": "NewPlayer", "model": "slim", "skin": False})
        self.assertEqual(result["profileRevision"], 2)
        self.assertNotIn("job", result)
        for revision in (1, 2):
            receipt = self.save(revision, nickname="OldPlayer", model="classic")
            self.assertTrue(receipt["ignored"])
            self.assertEqual(receipt["profileRevision"], 2)
            self.assertEqual(receipt["profile"], result["profile"])
        self.assertEqual(self.app.store.get("nickname"), "NewPlayer")

    def test_invalid_patch_is_atomic_and_does_not_consume_revision(self):
        self.save(1, png(), nickname="KeptPlayer", realName="KnownPlayer", model="classic")
        previous = self.app.skin_path()
        saved = self.app.store.settings()
        invalid = [
            ({"nickname": "!", "model": "slim"}, png((90, 30, 100, 255))),
            ({"nickname": "OtherPlayer", "model": "slim"}, b"not a PNG"),
            ({"nickname": "OtherPlayer", "model": "unknown"}, png()),
            ({"nickname": "OtherPlayer", "realName": 12}, None),
            ({"nickname": "OtherPlayer", "realName": "bad name"}, None),
            ({"nickname": None}, None),
        ]
        for values, uploaded in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.save(2, uploaded, **values)
            self.assertEqual(self.app.store.settings(), saved)
            self.assertEqual(self.app.skin_path(), previous)
            self.assertTrue(previous.is_file())
            self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)
        self.assertEqual(self.save(2, nickname="Accepted")["profileRevision"], 2)

    def test_failed_texture_or_database_write_keeps_old_skin_and_retry_available(self):
        self.save(1, png(), nickname="KeptPlayer", model="classic")
        previous, pixels = self.app.skin_path(), self.app.skin_path().read_bytes()
        for target in ("texture", "database"):
            context = (patch("launcher.profile_autosave.skins.save_texture", side_effect=OSError("Disk full"))
                       if target == "texture" else patch.object(self.app.store, "set_many", side_effect=OSError("Disk full")))
            with self.subTest(target=target), context, self.assertRaisesRegex(OSError, "Disk full"):
                self.save(2, png((200, 50, 10, 255)), nickname="OtherPlayer", model="slim")
            self.assertEqual(self.app.skin_path(), previous)
            self.assertEqual(previous.read_bytes(), pixels)
            self.assertEqual(self.app.store.get("nickname"), "KeptPlayer")
            self.assertEqual(self.app.store.get("model"), "classic")
            self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)
        self.assertTrue(self.save(2, png((200, 50, 10, 255)), model="slim")["ok"])
        self.assertNotEqual(self.app.skin_path(), previous)
        self.assertTrue(previous.is_file())

    def test_partial_skin_and_model_edits_do_not_need_or_rewrite_nickname(self):
        self.app.store.set_many({"nickname": "KeptPlayer", "realName": "RealPlayer"})
        with patch.object(self.app, "requested_nickname", side_effect=AssertionError("No nickname in patch")):
            result = self.save(1, png(), model="slim")
            self.assertEqual(result["profile"], {"model": "slim", "skin": True})
            self.save(2, model="classic")
            self.save(3, realName="")
        self.assertEqual(self.app.store.get("nickname"), "KeptPlayer")
        self.assertEqual(self.app.store.get("realName"), "")
        self.assertEqual(self.app.store.get("model"), "classic")

    def test_model_only_change_validates_existing_legacy_png_before_committing(self):
        self.save(1, png(size=(64, 32)), model="classic")
        previous = self.app.skin_path()
        with self.assertRaisesRegex(ValueError, "64×32"):
            self.save(2, model="slim")
        self.assertEqual(self.app.skin_path(), previous)
        self.assertEqual(self.app.store.get("model"), "classic")
        self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)

    def test_overlapping_commits_keep_the_newest_edit_in_both_arrival_orders(self):
        original = self.app.store.set_many
        for leading, following in ((1, 2), (4, 3)):
            entered, release = threading.Event(), threading.Event()

            def delayed(values):
                if values.get("nickname") == f"Player{leading}":
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError("Blocked test commit was not released")
                return original(values)

            with self.subTest(order=(leading, following)), \
                    patch.object(self.app.store, "set_many", side_effect=delayed), \
                    ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.save, leading, nickname=f"Player{leading}")
                try:
                    self.assertTrue(entered.wait(3))
                    second = pool.submit(self.save, following, nickname=f"Player{following}")
                finally:
                    release.set()
                self.assertTrue(first.result(timeout=5)["ok"])
                receipt = second.result(timeout=5)
                self.assertEqual(receipt.get("ignored", False), following < leading)
            self.assertEqual(self.app.store.get("nickname"), f"Player{max(leading, following)}")

    def test_other_window_profile_fields_and_private_settings_are_not_overwritten(self):
        self.app.store.set_many({"nickname": "FirstPlayer", "realName": "FirstReal", "model": "classic",
                                 "mode": "direct", "clientId": "first-client", "skinSharingEnabled": "0"})
        self.app.account = account = {"name": "OfficialPlayer"}
        generation = self.app.auth_generation
        other = App(self.root)
        self.addCleanup(other.close)
        with patch.object(other.profile_autosave, "_schedule_sync"):
            other.save_appearance({"skinDestination": "profile", "nickname": "SecondPlayer",
                                   "realName": "SecondReal", "model": "slim"}, png())
        latest_digest = other.store.get("skinDigest")
        self.app.job.update({"busy": True, "id": "ongoing-download"})
        with other.coordinator.operation(), \
                patch.object(self.app.coordinator, "operation", side_effect=AssertionError("Game-files lock")), \
                patch.object(self.app, "start_job", side_effect=AssertionError("Global foreground job")), \
                patch("main.skins.change_name") as change_name, patch("main.skins.upload_skin") as upload_skin:
            result = self.save(1, nickname="EditedFirst", skinSharingEnabled=True, id="unused", fabric="1")
        self.assertEqual(result["profile"], {"nickname": "EditedFirst"})
        persisted = Store(self.root)
        self.assertEqual(persisted.get("nickname"), "EditedFirst")
        self.assertEqual(persisted.get("realName"), "FirstReal")
        self.assertEqual(persisted.get("skinDigest"), "")
        self.assertEqual(persisted.get("model"), "classic")
        self.assertEqual(other.store.get("realName"), "SecondReal")
        self.assertEqual(other.store.get("skinDigest"), latest_digest)
        self.assertEqual(other.store.get("model"), "slim")
        self.assertEqual(persisted.get("skinSharingEnabled"), "0")
        self.assertEqual(persisted.get("clientId"), "first-client")
        self.assertEqual(self.app.store.get("realName"), "FirstReal")
        self.assertEqual(other.store.get("nickname"), "SecondPlayer")
        self.assertIs(self.app.account, account)
        self.assertEqual(self.app.auth_generation, generation)
        self.assertEqual(self.app.player_name(), "OfficialPlayer")
        self.assertTrue(self.app.job["busy"])
        self.assertEqual(self.app.job["id"], "ongoing-download")
        change_name.assert_not_called()
        upload_skin.assert_not_called()

    def test_model_patch_uses_its_own_png_after_peer_commits_a_legacy_png(self):
        self.save(1, png(), nickname="FirstPlayer", model="classic")
        original_skin = self.app.skin_path()
        other = App(self.root)
        self.addCleanup(other.close)
        self.enterContext(patch.object(other.profile_autosave, "_schedule_sync"))
        entered, release, model_started = threading.Event(), threading.Event(), threading.Event()
        original_write = other.store.set_many

        def delayed_texture_commit(values):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Other window commit was not released")
            return original_write(values)

        def save_model():
            model_started.set()
            return self.save(2, model="slim")

        with patch.object(other.store, "set_many", side_effect=delayed_texture_commit), \
                ThreadPoolExecutor(max_workers=2) as pool:
            texture = pool.submit(other.save_appearance,
                                  {"skinDestination": "profile", "model": "classic"}, png(size=(64, 32)))
            try:
                self.assertTrue(entered.wait(3))
                model = pool.submit(save_model)
                self.assertTrue(model_started.wait(2))
            finally:
                release.set()
            self.assertTrue(texture.result(timeout=3)["ok"])
            self.assertTrue(model.result(timeout=3)["ok"])
        persisted = Store(self.root)
        self.assertEqual(persisted.get("model"), "slim")
        self.assertEqual(persisted.get("skinDigest"), original_skin.stem)
        self.assertEqual(self.app.skin_path(), original_skin)
        self.assertEqual(self.app.store.get("model"), "slim")
        self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 2)
        self.assertEqual(other.store.get("model"), "classic")
        skins.appearance_skin(other.skin_path(), other.store.get("model"))

    def test_model_patch_revalidates_a_wardrobe_write_that_does_not_use_registry(self):
        self.save(1, png(), model="classic")
        other = App(self.root)
        self.addCleanup(other.close)
        legacy = skins.appearance_skin(png(size=(64, 32)), "classic")
        legacy_digest = skins.save_texture(self.root, legacy)
        started, finished = threading.Event(), threading.Event()

        def save_model():
            started.set()
            try:
                return self.save(2, model="slim")
            finally:
                finished.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            # The existing wardrobe/explicit Java flows atomically publish a
            # complete pair through SQLite, outside the autosave registry.
            with other.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                db.executemany("REPLACE INTO settings VALUES (?, ?)",
                               {"skinDigest": legacy_digest, "model": "classic"}.items())
                saving = pool.submit(save_model)
                self.assertTrue(started.wait(2))
                self.assertFalse(finished.wait(0.1))
            with self.assertRaisesRegex(ValueError, "64×32"):
                saving.result(timeout=3)
        persisted = Store(self.root)
        self.assertEqual(persisted.get("skinDigest"), legacy_digest)
        self.assertEqual(persisted.get("model"), "classic")
        self.assertEqual(self.app.store.get("model"), "classic")
        self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)

    def test_model_transaction_failure_does_not_acknowledge_or_replace_local_profile(self):
        self.save(1, png(), nickname="KeptPlayer", model="classic")
        original = self.app.store.connection

        @contextmanager
        def fail_commit():
            with original() as db:
                yield db
                raise OSError("Model commit failed")

        with patch.object(self.app.store, "connection", side_effect=fail_commit), \
                self.assertRaisesRegex(OSError, "Model commit failed"):
            self.save(2, nickname="NotCommitted", model="slim")
        self.assertEqual(self.app.store.get("nickname"), "KeptPlayer")
        self.assertEqual(self.app.store.get("model"), "classic")
        self.assertEqual(Store(self.root).get("model"), "classic")
        self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)
        self.assertEqual(self.save(2, model="slim")["profileRevision"], 2)

    def test_ordering_metadata_is_bounded_and_cannot_route_an_explicit_skin_install(self):
        before = self.app.store.settings()
        invalid = [(None, 1), ("bad", 1), ("a" * 33, 1), (self.session, True), (self.session, 0),
                   (self.session, -1), (self.session, 2**53), (self.session, 1.5), (self.session, "1")]
        for session, revision in invalid:
            with self.subTest(session=session, revision=revision), self.assertRaises(ValueError):
                self.app.save_appearance({"skinDestination": "profile", "profileSession": session,
                                          "profileRevision": revision, "nickname": "NewPlayer"}, None)
        with self.assertRaises(ValueError):
            self.app.save_appearance({"skinDestination": "java", "profileSession": self.session,
                                     "profileRevision": 1, "model": "classic"}, png())
        self.assertEqual(self.app.store.settings(), before)
        self.assertFalse(self.app.profile_autosave.sessions)

    def test_active_sessions_are_not_evicted_and_expired_sessions_are_pruned(self):
        with patch("launcher.profile_autosave.SESSION_LIMIT", 2), \
                patch("launcher.profile_autosave.time.monotonic", return_value=100):
            self.save(1, nickname="FirstPlayer")
            self.save(1, nickname="SecondPlayer", profileSession="b" * 32)
            with self.assertRaises(ValueError):
                self.save(1, nickname="ThirdPlayer", profileSession="c" * 32)
            self.assertEqual(len(self.app.profile_autosave.sessions), 2)
        with patch("launcher.profile_autosave.time.monotonic", return_value=4000):
            self.save(1, nickname="ThirdPlayer", profileSession="c" * 32)
        self.assertEqual(set(self.app.profile_autosave.sessions), {"c" * 32})

    def test_update_handoff_uninstall_and_close_still_reject_new_commits(self):
        with self.app.coordinator.update_guard(), self.assertRaisesRegex(ValueError, "обновление"):
            self.save(1, nickname="NotSaved")
        self.app.uninstall_pending = True
        with self.assertRaises(ValueError):
            self.save(1, nickname="NotSaved")
        self.app.uninstall_pending = False
        with patch.object(self.app.updates, "pending", {"stage": "preparing"}), self.assertRaises(ValueError):
            self.save(1, nickname="NotSaved")
        self.app.scope.cancel()
        with self.assertRaises(lifecycle.OperationCancelled):
            self.save(1, nickname="NotSaved")
        self.assertFalse(self.app.profile_autosave.sessions)
        self.assertNotEqual(self.app.store.get("nickname"), "NotSaved")

    def test_updater_handoff_waits_for_an_inflight_profile_commit(self):
        committing, release_commit = threading.Event(), threading.Event()
        update_attempted, updating, release_update = threading.Event(), threading.Event(), threading.Event()
        original = self.app.store.set_many

        def delayed(values):
            committing.set()
            if not release_commit.wait(5):
                raise AssertionError("Profile commit was not released")
            return original(values)

        def update():
            update_attempted.set()
            with self.app.coordinator.update_guard():
                updating.set()
                if not release_update.wait(5):
                    raise AssertionError("Update guard was not released")

        with patch.object(self.app.store, "set_many", side_effect=delayed), \
                ThreadPoolExecutor(max_workers=2) as pool:
            saving = pool.submit(self.save, 1, nickname="Committed")
            try:
                self.assertTrue(committing.wait(3))
                handoff = pool.submit(update)
                self.assertTrue(update_attempted.wait(2))
                self.assertFalse(updating.wait(0.1))
                release_commit.set()
                self.assertTrue(saving.result(timeout=3)["ok"])
                self.assertTrue(updating.wait(3))
                with self.assertRaises(ValueError):
                    self.save(2, nickname="Rejected")
            finally:
                release_commit.set()
                release_update.set()
            handoff.result(timeout=3)
        self.assertEqual(self.app.store.get("nickname"), "Committed")

    def test_close_during_commit_finishes_one_atomic_patch_and_rejects_later_work(self):
        committing, release = threading.Event(), threading.Event()
        original = self.app.store.set_many

        def delayed(values):
            committing.set()
            if not release.wait(5):
                raise AssertionError("Commit was not released")
            return original(values)

        with patch.object(self.app.store, "set_many", side_effect=delayed), \
                ThreadPoolExecutor(max_workers=1) as pool:
            saving = pool.submit(self.save, 1, png(), nickname="LastPlayer", model="slim")
            try:
                self.assertTrue(committing.wait(3))
                self.app.scope.cancel()
            finally:
                release.set()
            self.assertTrue(saving.result(timeout=3)["ok"])
        persisted = Store(self.root)
        self.assertEqual(persisted.get("nickname"), "LastPlayer")
        self.assertEqual(persisted.get("model"), "slim")
        self.assertEqual(persisted.get("skinDigest"), self.app.skin_path().stem)
        self.assertTrue(self.app.skin_path().is_file())
        with self.assertRaises(lifecycle.OperationCancelled):
            self.save(2, nickname="AfterClose")

    def test_wardrobe_sync_failure_cannot_fail_or_undo_an_acknowledged_local_save(self):
        self.schedule_patch.stop()
        called = threading.Event()

        def fail_sync():
            called.set()
            raise OSError("Unavailable build folder")

        with patch.object(self.app.experience, "sync_game_wardrobes", side_effect=fail_sync):
            result = self.save(1, png(), nickname="SavedPlayer", model="slim")
            self.assertTrue(result["ok"])
            worker = self.app.profile_autosave.sync_worker
            self.assertTrue(called.wait(3))
            if worker:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.assertEqual(self.app.store.get("nickname"), "SavedPlayer")
        self.assertTrue(self.app.skin_path().is_file())
        self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 1)
        self.assertTrue(self.save(1, nickname="OldPlayer")["ignored"])

    def test_adding_to_wardrobe_defers_sync_without_changing_active_room_skin(self):
        self.save(1, png(), model="slim")
        self.schedule_patch.stop()
        entered, release = threading.Event(), threading.Event()
        def blocked():
            entered.set()
            release.wait(5)
        with patch.object(self.app.experience, "sync_game_wardrobes", side_effect=blocked), \
                patch.object(self.app, "apply_player_skin") as apply, ThreadPoolExecutor(max_workers=1) as pool:
            try:
                result = pool.submit(self.app.feature_action, "experienceSaveSkin", {"name": "Первый"}).result(2)
                self.assertTrue(result["ok"])
                self.assertTrue(entered.wait(2))
                second = pool.submit(self.app.feature_action, "experienceSaveSkin", {"name": "Второй"}).result(2)
                self.assertTrue(second["ok"])
            finally:
                release.set()
            worker = self.app.profile_autosave.sync_worker
            if worker:
                worker.join(3)
            apply.assert_not_called()
        self.assertEqual(len(self.app.experience.state()["wardrobe"]), 2)

    def test_edit_during_pending_wardrobe_sync_commits_immediately_and_resyncs_latest(self):
        self.schedule_patch.stop()
        entered, release, repeated = threading.Event(), threading.Event(), threading.Event()
        seen = []

        def slow_sync():
            seen.append(self.app.store.get("model"))
            if len(seen) == 1:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Sync was not released")
            else:
                repeated.set()

        self.app.job.update({"busy": True, "id": "foreground-download"})
        with patch.object(self.app.experience, "sync_game_wardrobes", side_effect=slow_sync), \
                ThreadPoolExecutor(max_workers=1) as pool:
            self.save(1, png(), model="slim")
            try:
                self.assertTrue(entered.wait(3))
                receipt = pool.submit(self.save, 2, model="classic").result(timeout=2)
                self.assertEqual(receipt["profile"]["model"], "classic")
                self.assertEqual(self.app.profile_autosave.sessions[self.session][0], 2)
            finally:
                release.set()
            self.assertTrue(repeated.wait(3))
            worker = self.app.profile_autosave.sync_worker
            if worker:
                worker.join(3)
        self.assertEqual(seen, ["slim", "classic"])
        self.assertEqual(self.app.job["id"], "foreground-download")
        self.assertTrue(self.app.job["busy"])


class ProfileAutosaveHTTPTests(ProfileAutosaveFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def close_server():
            self.server.shutdown()
            self.server.server_close()
            thread.join(3)

        self.addCleanup(close_server)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def post_profile(self, revision, body=b"", **params):
        query = urlencode({"skinDestination": "profile", "profileSession": self.session,
                           "profileRevision": revision, **params})
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request("POST", "/api/profile?" + query, body=body,
                               headers={"Authorization": "Bearer " + self.app.token,
                                        "Origin": self.origin, "Content-Type": "application/octet-stream"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def read(self, path, **params):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request("GET", path + "?" + urlencode(params),
                               headers={"Authorization": "Bearer " + self.app.token, "Origin": self.origin})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200, result)
            return result
        finally:
            connection.close()

    def test_lost_profile_receipt_checks_revision_and_actual_persisted_player(self):
        self.post_profile(1, png(), model="slim")
        def confirm(revision):
            return self.read("/api/profile-receipt", profileSession=self.session, profileRevision=revision)
        self.assertEqual(confirm(1)["profile"], {"model": "slim", "skin": True})
        self.assertFalse(confirm(2)["ok"])
        self.app.store.set("model", "classic")
        self.assertFalse(confirm(1)["ok"])
        self.post_profile(2, png(), model="classic")
        self.assertFalse(confirm(1)["ok"])
        self.app.skin_path().unlink()
        self.assertFalse(confirm(2)["ok"])

    def test_lost_wardrobe_receipt_scoped_to_player_and_durable_preview(self):
        self.save(1, png(), model="slim")
        params = {"saveId": "c" * 32, "name": "Мой скин"}
        self.app.job.update({"busy": True, "id": "game"})
        with patch.object(self.app.experience, "sync_game_wardrobes", side_effect=AssertionError("inline sync")):
            result = self.app.feature_action("experienceSaveSkin", params)
            self.assertTrue(result["ok"])
            self.assertEqual(result["saveId"], params["saveId"])
            self.assertEqual(self.app.feature_action("experienceSaveSkin", params), result)
            with self.assertRaises(ValueError):
                self.app.feature_action("experienceSaveSkin", {**params, "name": "Не тот"})
        self.assertEqual(len(self.app.experience.state()["wardrobe"]), 1)
        self.assertTrue(self.app.store.get("wardrobePreview:" + params["saveId"]))
        confirm = {"saveId": params["saveId"]}
        recovered = self.read("/api/feature", action="experienceSkinReceipt", **confirm)
        self.assertEqual(recovered, {"ok": True, **params})
        peer = App(self.root)
        self.addCleanup(peer.close)
        self.assertFalse(peer.feature_action("experienceSkinReceipt", confirm, read=True)["ok"])
        with self.assertRaises(ValueError):
            peer.feature_action("experienceSaveSkin", params, read=True)
        self.app.skin_path().unlink()
        self.assertFalse(self.read("/api/feature", action="experienceSkinReceipt", **confirm)["ok"])

    def test_http_profile_patch_bypasses_long_files_job_and_preserves_other_fields(self):
        self.app.job.update({"busy": True, "id": "download"})
        with self.app.lock, self.app.coordinator.operation():
            status, result = self.post_profile(1, nickname="HttpPlayer")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["profile"], {"nickname": "HttpPlayer"})
        self.assertEqual(result["profileRevision"], 1)
        self.assertEqual(self.app.job["id"], "download")
        self.assertTrue(self.app.job["busy"])

    def test_http_large_png_and_invalid_revision_use_real_authenticated_route(self):
        body = png(large=True)
        self.assertGreater(len(body), 65536)
        status, result = self.post_profile(2, body, model="slim")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["profile"], {"model": "slim", "skin": True})
        self.assertEqual(self.app.skin_path().read_bytes(), skins.appearance_skin(body, "slim"))
        status, stale = self.post_profile(1, nickname="StalePlayer")
        self.assertEqual(status, 200, stale)
        self.assertTrue(stale["ignored"])
        for revision in ("0", "01", "1.0", "-1", str(2**53)):
            with self.subTest(revision=revision):
                status, result = self.post_profile(revision, nickname="NotSaved")
                self.assertEqual(status, 400, result)
        self.assertNotEqual(self.app.store.get("nickname"), "NotSaved")


if __name__ == "__main__":
    unittest.main()
