"""Game-only integrations on the packaged stable Windows identity."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import product, privacy, skin_network, steam_lan, steam_room_provider
from launcher.store import Store
from tests import test_lan_skins


class StableConsentTests(unittest.TestCase):
    def setUp(self):
        self.pair = test_lan_skins.Appearance()
        self.addCleanup(self.pair.doCleanups)
        self.pair.setUp()
        self.enterContext(patch.object(product, "_identity", product.make_identity("stable", "d" * 40)))
        self.enterContext(patch.object(product, "sys", SimpleNamespace(platform="win32", maxsize=2**63 - 1)))
        self.enterContext(patch.object(product, "platform", SimpleNamespace(machine=lambda: "AMD64")))
        self.enterContext(patch.object(steam_room_provider, "_supported", return_value=True))
        self.store = Store(self.pair.root / "profile")
        self.assertTrue(steam_lan.eligible("1.16.2", "vanilla"))
        self.assertTrue(steam_lan.eligible("1.12", "forge"))
        self.assertFalse(product.room_features_enabled())
        self.assertFalse(privacy.fixed_shared_skins())

    def players(self):
        p = self.pair
        a = p.player("Alpha", p.a, "classic")
        b = p.player("Beta", p.b, "slim")
        a.allow_exchange = lambda: privacy.skin_sharing_enabled(self.store)
        b.allow_exchange = lambda: True
        return a, b

    def test_opt_out_after_preparation_suppresses_exchange_but_keeps_join(self):
        a, b = self.players()
        self.store.set("skinSharingEnabled", "0")
        self.pair.accept(a, b)
        self.assertEqual((a.players, b.players), ({}, {}))
        self.assertFalse(self.pair.host._leases[self.pair.hp].skin_sent)

    def test_missing_profile_read_never_grants_consent(self):
        a, b = self.players()
        b.allow_exchange = Mock(side_effect=sqlite3.OperationalError("unavailable"))
        self.pair.accept(a, b)
        self.assertEqual((a.players, b.players), ({}, {}))
        self.assertFalse(self.pair.guest._leases[self.pair.gp].skin_sent)

    def test_enabled_sends_both_ways(self):
        a, b = self.players()
        self.pair.accept(a, b)
        self.assertEqual(a.players, {"beta": test_lan_skins.GUEST})
        self.assertEqual(b.players, {"alpha": test_lan_skins.HOST})

    def test_opt_out_keeps_own_skin_without_preparing_registry_or_csl_handoff(self):
        self.store.set("skinSharingEnabled", "0")
        with (patch.object(skin_network.aliases, "ensure_skin_support"),
              patch.object(skin_network, "synchronize") as publish):
            for release, loader in (("1.16.2", "vanilla"), ("1.12", "forge")):
                result = skin_network.prepare_player(self.store, self.pair.root, release, loader, "Alpha", self.pair.a)
                self.assertTrue(result["disabled"])
                self.assertFalse(result["shared"])
                self.assertNotIn("lan_skin", result)
                if loader == "vanilla":
                    self.assertTrue(result["vanilla"].pixels)
            publish.assert_not_called()
