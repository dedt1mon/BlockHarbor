import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from launcher import product, skin_identity, skin_network, skin_sync
from launcher.store import Store


class MemoryVault:
    def __init__(self):
        self.entries = {}

    def read(self, origin, name):
        return list(self.entries.get((origin, name), []))

    def remember(self, origin, name, key, *, preferred=False):
        keys = self.read(origin, name)
        self.entries[origin, name] = ([key] + [item for item in keys if item != key] if preferred
                                      else keys if key in keys else keys + [key])


class OwnerAPI:
    origin = skin_network.ORIGIN

    def __init__(self):
        self.owners = {}
        self.calls = []

    def request(self, method, name, token, pixels=None, model="classic"):
        self.calls.append((method, name, token))
        owner = self.owners.get(name.lower())
        if owner and owner != token:
            raise skin_network.SkinNetworkError(skin_network._CONFLICT, code="conflict")
        if method == "DELETE":
            self.owners.pop(name.lower(), None)
            return {"removed": True}
        self.owners[name.lower()] = token
        return {"username": name, "sha256": hashlib.sha256(pixels).hexdigest(), "model": model}


class SkinIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = Store(self.root / "data")
        self.vault = MemoryVault()
        self.enterContext(patch.object(skin_identity, "vault_for", return_value=self.vault))
        self.api = OwnerAPI()
        stream = io.BytesIO()
        Image.new("RGBA", (64, 64), (40, 72, 96, 255)).save(stream, format="PNG")
        self.png = stream.getvalue()

    def row(self, store=None, name="player", origin=skin_network.ORIGIN):
        with (store or self.store).connection() as db:
            return dict(db.execute("SELECT * FROM skin_network_identity WHERE origin=? AND profile=?",
                                   (origin, name)).fetchone())

    def backup(self):
        folder = self.store.root / "rollback"
        folder.mkdir(exist_ok=True)
        target = folder / "settings-before-2.6.27-aabbcc.sqlite3"
        with closing(sqlite3.connect(self.store.db)) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
        return target

    def test_startup_backs_up_legacy_key_offline_and_keeps_database_backward_compatible(self):
        legacy = "a" * 64
        skin_network.initialize_identity(self.store)
        with self.store.connection() as db:
            db.execute("INSERT INTO skin_network_identity(origin,profile,token,username) VALUES (?,?,?,?)",
                       (self.api.origin, "player", legacy, "Player"))
        with patch.object(skin_network.SkinAPI, "request", side_effect=AssertionError("startup must be offline")):
            skin_network.initialize_identity(self.store)
        row = self.row()
        self.assertEqual(row["token"], legacy)
        self.assertEqual(row["recovery_saved"], 1)
        self.assertEqual(self.vault.read(self.api.origin, "player"), [legacy])
        self.assertNotIn(legacy, json.dumps(skin_network.sharing_status(self.store, "Player")))

    def test_removed_database_recovers_same_owner_from_windows_vault(self):
        skin_network.synchronize(self.store, "Ded_Timon", self.png, api=self.api, now=1000)
        owner = self.api.owners["ded_timon"]
        shutil.rmtree(self.store.root)
        self.store = Store(self.store.root)
        skin_network.initialize_identity(self.store)
        result = skin_network.synchronize(self.store, "DED_TIMON", self.png, api=self.api, now=2000)
        self.assertTrue(result["shared"])
        self.assertEqual(self.api.calls[-1][2], owner)
        self.assertEqual(self.row(name="ded_timon")["token"], owner)
        state = skin_network.sharing_status(self.store, "Ded_Timon")
        self.assertEqual(state["state"], "shared")
        self.assertTrue(state["recoverySaved"])
        self.assertNotIn(owner, json.dumps(state))

    def test_surviving_old_sqlite_backup_restores_owner_after_new_key_conflict(self):
        with patch.object(skin_identity, "vault_for", return_value=None):
            skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        original = self.api.owners["player"]
        backup = self.backup()
        before = backup.read_bytes()
        with self.store.connection() as db:
            db.execute("UPDATE skin_network_identity SET token=?,username='',digest='',model=''", ("b" * 64,))
        result = skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=2000)
        self.assertTrue(result["shared"])
        self.assertEqual([call[2] for call in self.api.calls[-2:]], ["b" * 64, original])
        self.assertEqual(self.row()["token"], original)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual([item.name for item in backup.parent.iterdir()], [backup.name])

    def test_completed_wal_backup_recovers_owner_without_creating_or_changing_files(self):
        origin, owner = self.api.origin, "a" * 64
        self.api.owners["player"] = owner
        folder = self.store.root / "rollback"
        folder.mkdir()
        backup = folder / "settings-before-2.6.27-wal.sqlite3"
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("CREATE TABLE skin_network_identity(origin TEXT,profile TEXT,username TEXT,token TEXT)")
            db.execute("INSERT INTO skin_network_identity VALUES (?,?,?,?)", (origin, "player", "Player", owner))
            db.commit()
        before = backup.read_bytes()
        self.assertEqual(before[18:20], b"\x02\x02")  # Completed image retains its WAL format.
        self.assertEqual([path.name for path in folder.iterdir()], [backup.name])
        result = skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        self.assertTrue(result["shared"])
        self.assertEqual(self.api.calls[-1][2], owner)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual([path.name for path in folder.iterdir()], [backup.name])

    def test_backup_with_active_journal_is_not_treated_as_completed_snapshot(self):
        skin_network.initialize_identity(self.store)
        with self.store.connection() as db:
            db.execute("INSERT INTO skin_network_identity(origin,profile,token,username) VALUES (?,?,?,?)",
                       (self.api.origin, "player", "a" * 64, "Player"))
        backup = self.backup()
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = Path(str(backup) + suffix)
                sidecar.write_bytes(b"active-or-incomplete")
                before = {path.name: path.read_bytes() for path in backup.parent.iterdir()}
                self.assertEqual(skin_identity.recovery_keys(self.store, self.api.origin, "player"), [])
                self.assertEqual({path.name: path.read_bytes() for path in backup.parent.iterdir()}, before)
                sidecar.unlink()

    def test_missing_all_recovery_keys_never_overwrites_another_claim_or_blocks_local_skin(self):
        stranger = "e" * 64
        self.api.owners["player"] = stranger
        instance = self.root / "game"
        notices = []
        with (patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network, "SkinAPI", return_value=self.api)):
            result = skin_network.prepare_player(self.store, instance, "1.21.1", "neoforge", "Player", self.png,
                                                 notify=lambda *a, **k: notices.append(a))
        self.assertFalse(result["shared"])
        self.assertEqual(self.api.owners["player"], stranger)
        self.assertEqual(len(self.api.calls), 1)
        self.assertIn("Ник и локальный скин доступны для игры", result["warning"])
        config = json.loads((instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertEqual(config["loadlist"][0]["name"], "BlockHarbor player")
        self.assertEqual(config["loadlist"][1]["type"], "CustomSkinAPI")
        local = instance / "CustomSkinLoader/LauncherSkins/player/skin-Player.png"
        self.assertEqual(skin_sync._texture(local, "classic"), skin_sync._texture(self.png, "classic"))
        state = skin_network.sharing_status(self.store, "Player")
        self.assertEqual(state["state"], "conflict")
        self.assertTrue(state["canPlay"])
        self.assertNotIn(stranger, json.dumps(state))
        self.assertEqual(notices, [], "A shared-skin ownership conflict must not warn about a usable local profile")

    def test_conflicted_player_without_png_gets_own_local_placeholder_not_foreign_texture(self):
        self.api.owners["player"] = "f" * 64
        with self.assertRaises(skin_network.SkinNetworkError):
            skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        instance = self.root / "no-png"
        notices = []
        with patch.object(skin_network.aliases, "ensure_skin_support"):
            result = skin_network.prepare_player(self.store, instance, "1.21.1", "neoforge", "Player",
                                                 notify=lambda *a, **k: notices.append(a))
        self.assertFalse(result["shared"])
        self.assertTrue(result["conflict"])
        config = json.loads((instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertEqual(config["loadlist"][0]["skin"], "LauncherSkins/player/skin-{USERNAME}.png")
        self.assertEqual(config["loadlist"][1]["type"], "CustomSkinAPI")
        self.assertTrue((instance / "CustomSkinLoader/LauncherSkins/player/skin-Player.png").is_file())
        self.assertFalse((instance / "CustomSkinLoader/LauncherSkins/player/skin-Friend.png").exists())
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(notices, [])

    def test_failed_local_fallback_during_conflict_still_notifies_without_changing_owner(self):
        skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        stranger = "f" * 64
        self.api.owners["player"] = stranger
        notices = []
        with (patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network, "SkinAPI", return_value=self.api),
              patch.object(skin_network.skins, "install_local_skin", side_effect=OSError("read-only game directory"))):
            result = skin_network.prepare_player(self.store, self.root / "no-png", "1.21.1", "neoforge", "Player",
                                                 notify=lambda *a, **k: notices.append((a, k)))
        self.assertTrue(result["supported"])
        self.assertFalse(result["shared"])
        self.assertIn("Не удалось подготовить локальный вид персонажа", result["warning"])
        self.assertNotIn(skin_network._CONFLICT, result["warning"])
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][0], (result["warning"], "error"))
        self.assertTrue(notices[0][1]["event_key"].startswith("skin-network:"))
        self.assertEqual(self.api.owners["player"], stranger)
        self.assertEqual(self.api.calls[-1][:2], ("DELETE", "Player"))
        state = skin_network.sharing_status(self.store, "Player")
        self.assertEqual(state["state"], "conflict")
        self.assertTrue(state["canPlay"])

    def test_recovery_never_tries_keys_for_other_nickname_or_server(self):
        self.vault.remember(self.api.origin, "friend", "a" * 64)
        self.vault.remember("https://another.invalid", "player", "b" * 64)
        self.api.owners["player"] = "a" * 64
        with self.assertRaises(skin_network.SkinNetworkError):
            skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        self.assertEqual(len(self.api.calls), 1)
        self.assertNotIn(self.api.calls[0][2], ("a" * 64, "b" * 64))

    def test_missing_vault_is_recreated_from_database_without_changing_owner(self):
        skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        saved = self.row()["token"]
        self.vault.entries.clear()
        result = skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=2000)
        self.assertTrue(result["shared"])
        self.assertEqual(self.row()["token"], saved)
        self.assertEqual(len(self.api.calls), 2)
        self.assertEqual(self.vault.read(self.api.origin, "player"), [saved])
        self.assertEqual(skin_network.sharing_status(self.store, "Player")["state"], "shared")

    def test_invalid_stored_key_does_not_mint_replacement_or_publish(self):
        skin_network.initialize_identity(self.store)
        with self.store.connection() as db:
            db.execute("INSERT INTO skin_network_identity(origin,profile,token) VALUES (?,?,?)",
                       (self.api.origin, "player", "damaged-key"))
        with self.assertRaisesRegex(skin_network.SkinNetworkError, "сохранённые ключи не изменены"):
            skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        self.assertEqual(self.row()["token"], "damaged-key")
        self.assertEqual(self.api.calls, [])
        self.assertEqual(skin_network.sharing_status(self.store, "Player")["state"], "unavailable")

    def test_damaged_current_key_uses_only_the_verified_same_name_backup_even_with_warm_cache(self):
        skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        owner = self.api.owners["player"]
        with self.store.connection() as db:
            db.execute("UPDATE skin_network_identity SET token='damaged'")
        self.vault.remember(self.api.origin, "player", "a" * 64, preferred=True)
        with self.assertRaises(skin_network.SkinNetworkError):
            skin_network.synchronize(self.store, "Player", api=self.api, now=1001)
        self.assertEqual(self.row()["token"], "damaged")
        self.assertEqual(len(self.api.calls), 1)
        result = skin_network.synchronize(self.store, "PLAYER", self.png, api=self.api, now=1002)
        self.assertTrue(result["shared"])
        self.assertFalse(result["cached"])
        self.assertEqual([call[2] for call in self.api.calls], [owner, "a" * 64, owner])
        self.assertEqual(self.row()["token"], owner)

    def test_no_candidate_is_committed_after_failed_recovery(self):
        skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        with self.store.connection() as db:
            db.execute("UPDATE skin_network_identity SET token='damaged'")
        self.api.owners["player"] = "e" * 64
        with self.assertRaises(skin_network.SkinNetworkError):
            skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1001)
        self.assertEqual(self.row()["token"], "damaged")
        self.assertEqual(self.row()["last_status"], "conflict")
        self.assertEqual(self.api.owners["player"], "e" * 64)

    def test_failed_upload_then_reverting_skin_does_not_keep_obsolete_failure(self):
        skin_network.synchronize(self.store, "Player", self.png, "classic", api=self.api, now=1000)
        with patch.object(self.api, "request", side_effect=skin_network.SkinNetworkError("failed")):
            with self.assertRaises(skin_network.SkinNetworkError):
                skin_network.synchronize(self.store, "Player", self.png, "slim", api=self.api, now=1001)
        self.assertEqual(self.row()["last_status"], "unavailable")
        result = skin_network.synchronize(self.store, "Player", self.png, "classic", api=self.api, now=1002)
        self.assertFalse(result["cached"])
        self.assertEqual(self.row()["last_status"], "shared")
        self.assertEqual(self.row()["last_message"], "")

    def test_previous_false_diagnosis_does_not_survive_an_upgrade_or_suppress_a_fresh_retry(self):
        skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        owner = self.api.owners["player"]
        with self.store.connection() as db:
            db.execute("UPDATE skin_network_identity SET last_status='unavailable', last_message=?,"
                       "attempt_key='player:' || digest || ':' || model", (skin_network._OLD_REJECTION,))
        with patch.object(skin_network.SkinAPI, "request", side_effect=AssertionError("startup must be offline")):
            skin_network.initialize_identity(self.store)
        self.assertEqual(self.row()["last_message"], skin_network._UNAVAILABLE)
        self.assertEqual(self.row()["token"], owner)
        result = skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1001)
        self.assertTrue(result["shared"])
        self.assertFalse(result["cached"])
        self.assertEqual(self.row()["last_message"], "")
        self.assertEqual([call[2] for call in self.api.calls], [owner, owner])

    def test_credential_failure_retains_existing_legacy_owner_key(self):
        skin_network.initialize_identity(self.store)
        with self.store.connection() as db:
            db.execute("INSERT INTO skin_network_identity(origin,profile,token) VALUES (?,?,?)",
                       (self.api.origin, "player", "c" * 64))
        with patch.object(self.vault, "remember", side_effect=OSError("vault unavailable")):
            skin_network.initialize_identity(self.store)
        self.assertEqual(self.row()["token"], "c" * 64)
        self.assertEqual(self.row()["recovery_saved"], 0)

    def test_recovery_attempts_share_one_six_second_budget(self):
        clock = [100.0]
        seen = []

        class SlowConflicts(OwnerAPI):
            def request_before(inner, deadline, method, name, token, pixels=None, model="classic"):
                seen.append(deadline - clock[0])
                clock[0] += 3
                raise skin_network.SkinNetworkError(skin_network._CONFLICT, code="conflict")

        self.vault.remember(self.api.origin, "player", "a" * 64)
        self.vault.remember(self.api.origin, "player", "b" * 64)
        self.vault.remember(self.api.origin, "player", "c" * 64)
        with patch.object(skin_network.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(skin_network.SkinNetworkError, "вовремя"):
                skin_network.synchronize(self.store, "Player", self.png, api=SlowConflicts(), now=1000)
        self.assertEqual(seen, [6, 3])
        self.assertEqual(clock[0], 106)
        self.assertEqual(skin_network.sharing_status(self.store, "Player")["state"], "unavailable")

    def test_owner_at_end_of_retained_keys_is_not_permanently_skipped(self):
        keys = [str(number) * 64 for number in range(1, 9)]
        for key in keys:
            self.vault.remember(self.api.origin, "player", key)
        self.api.owners["player"] = keys[-1]
        result = skin_network.synchronize(self.store, "Player", self.png, api=self.api, now=1000)
        self.assertTrue(result["shared"])
        self.assertEqual([call[2] for call in self.api.calls], keys)
        self.assertEqual(self.row()["token"], keys[-1])
        self.assertEqual(self.vault.read(self.api.origin, "player")[0], keys[-1])

    def test_corrupt_or_redirected_backup_is_ignored(self):
        folder = self.store.root / "rollback"
        folder.mkdir()
        (folder / "settings-before-2.6.20-corrupt.sqlite3").write_bytes(b"not a database")
        outside = self.root / "outside.sqlite3"
        outside.write_bytes(b"must not be touched")
        redirected = folder / "settings-before-2.6.27-link.sqlite3"
        try:
            redirected.symlink_to(outside)
        except OSError:
            pass
        self.assertEqual(skin_identity.recovery_keys(self.store, self.api.origin, "player"), [])
        self.assertEqual(outside.read_bytes(), b"must not be touched")


@unittest.skipUnless(os.name == "nt", "Windows Credential Manager integration")
class WindowsSkinCredentialTests(unittest.TestCase):
    def test_same_name_in_two_product_vaults_never_shares_recovery_data(self):
        origin = "https://skin-isolation.invalid/" + uuid.uuid4().hex
        name = "bhci" + uuid.uuid4().hex[:12]
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"LOCALAPPDATA": temporary}):
            identities = [product.make_identity(channel, "1" * 40) for channel in ("development", "stable")]
            keys = [uuid.uuid4().hex + uuid.uuid4().hex for _ in identities]
            try:
                for identity, key in zip(identities, keys):
                    with patch.object(product, "_identity", identity):
                        store = Store(Path(temporary).resolve() / identity.profile.data_directory)
                        self.assertEqual(skin_identity.recovery_keys(store, origin, name), [])
                        self.assertEqual(skin_identity.store_key(store, origin, name, key), (key, True))
                for identity, key in zip(identities, keys):
                    with patch.object(product, "_identity", identity):
                        store = Store(Path(temporary).resolve() / identity.profile.data_directory)
                        self.assertEqual(skin_identity.recovery_keys(store, origin, name), [key])
            finally:
                for identity in identities:
                    with patch.object(product, "_identity", identity):
                        skin_identity.WindowsCredentials().delete(origin, name)

    def test_native_roundtrip_survives_database_removal_and_releases_test_credential(self):
        vault = skin_identity.WindowsCredentials()
        # Unique credential, never touch a real player's target or print a key.
        origin = "https://skin-credential-test.invalid/" + uuid.uuid4().hex
        name = "bhtest" + uuid.uuid4().hex[:9]
        self.addCleanup(vault.delete, origin, name)
        first, second = uuid.uuid4().hex + uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex
        self.assertEqual(vault.read(origin, name), [])
        vault.remember(origin, name, first)
        vault.remember(origin, name, second)
        self.assertEqual(vault.read(origin, name), [first, second])
        vault.remember(origin, name, second, preferred=True)
        with tempfile.TemporaryDirectory() as temporary:
            store = Store(Path(temporary) / "data")
            with patch.object(skin_identity, "vault_for", return_value=vault):
                saved, protected = skin_identity.store_key(store, origin, name, second)
                self.assertTrue(protected)
                self.assertEqual(saved, second)
                self.assertEqual(skin_identity.read_key(saved), second)
                shutil.rmtree(store.root)
                recreated = Store(store.root)
                self.assertEqual(skin_identity.recovery_keys(recreated, origin, name), [second, first])
        vault.delete(origin, name)
        self.assertEqual(vault.read(origin, name), [])


if __name__ == "__main__":
    unittest.main()
