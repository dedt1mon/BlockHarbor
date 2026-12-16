"""Per-window skin exchange over two real RoomTransport ends with a controlled carrier."""
from pathlib import Path
import tempfile
import json
import unittest
import threading
import struct
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from launcher import lan_skins as look, skin_network, skins, steam_lan_link as lan, vanilla_skin, product, game
from launcher.steam_invites import SteamInvites
from tests.test_room_transport import Network

HOST = 'steam:76561198000000001'
GUEST = 'steam:76561198000000002'


class Appearance(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "1"*40)))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.a = skins._encode_png(Image.new("RGBA", (64, 64), (10, 20, 35, 255)))
        self.b = skins._encode_png(Image.new("RGBA", (64, 64), (192, 110, 35, 255)))
        self.net = Network()
        self.addCleanup(self.net.close)
        self.version = "1.16.2"

    def player(self, name, image, model, loader="vanilla", runname="launch-one"):
        instance = self.root / name
        run = instance / ".blockharbor-natives" / runname
        run.mkdir(parents=True)
        if not vanilla_skin.supported(self.version, loader):
            if image:
                skins.install_local_skin(image, instance, name, model)
            skin_network.configure_receiver(instance, name, has_skin=image is not None)
        selected = vanilla_skin.capture(image, model) if image else None
        return look.prepare(instance / "cache", instance, run, self.version, loader, name, selected)

    def accept(self, a, b):
        def link(name, appearance):
            instance = lan.SteamLanLink(self.version, self.net.add(name), clock=lambda: self.net.now)
            instance.skins = appearance
            self.addCleanup(instance.close)
            self.assertTrue(instance.start())
            return instance
        self.host = link(HOST, a)
        self.guest = link(GUEST, b)
        self.hp,self.gp = self.net.connect(HOST, GUEST)
        self.world = SimpleNamespace(port=45233, valid=lambda: True)
        self.invitation = SteamInvites(threading.RLock(), int(GUEST[6:]), None, clock=lambda: self.net.now)
        self.net.providers[GUEST].invite_api = lambda: self.invitation
        self.channel = Mock()
        self.drive(4)
        self.assertFalse(self.guest._leases)
        self.invitation.receive(138, 0, struct.pack("!Q", int(HOST[6:])) + self.version.encode())
        self.drive(22)
        self.assertEqual(self.channel.join.call_count, 1)
        self.assertEqual(self.channel.join.call_args.args[1], self.guest._leases[self.gp].tunnel.address[1])

    def drive(self, n):
        for _ in range(n):
            self.host.tick(self.world)
            self.guest.tick(None, listening='a'*32, discover=False)
            self.guest.dispatch(self.channel)
            self.net.now += 0.035

    def test_vanilla_mutual_before_join(self):
        a = self.player("Alpha", self.a, "classic")
        b = self.player("Beta", self.b, "slim")
        self.accept(a,b)
        for side, name, expected, model in ((a,"Beta",self.b,"slim"),(b,"Alpha",self.a,"classic")):
            ref = side.run / ("bh-peer-" + str(look._offline(name)) + ".skin")
            self.assertEqual(look._offline(name).hex,game._java_offline_uuid(name))
            self.assertTrue(ref.is_file())
            self.assertEqual(ref.read_text(),model+":"+vanilla_skin._cache_texture(side.cache,self.version,expected))
            self.assertEqual(len(list((side.cache/"assets/skins").glob("*/*"))),1)
        self.drive(90)
        self.assertEqual(1,self.channel.join.call_count)
        self.assertEqual(len(a.players),1)

    def test_112_forge_both_arm_models_same_as_local_receiver(self):
        self.version = "1.12"
        a = self.player("Alpha", self.a, "classic", "forge")
        b = self.player("Beta", self.b, "slim", "forge")
        self.accept(a,b)
        for side,name,model,png in ((a,"Beta","slim",self.b),(b,"Alpha","classic",self.a)):
            csl = side.run.parent.parent/"CustomSkinLoader"
            config = json.loads((csl/"CustomSkinLoader.json").read_bytes())
            self.assertEqual(config["loadlist"][0]["name"],"BlockHarbor "+side.owner.lower())
            self.assertEqual((side.csl / model / ("skin-" + name + ".png")).read_bytes(),png)
            sites = config["loadlist"][1:3]
            self.assertEqual([s["model"] for s in sites],["default","slim"])
            self.assertTrue(any((csl / s["skin"].replace("{USERNAME}",name)).is_file() for s in sites))
            self.assertTrue(any(s.get('root') == skin_network.ROOT for s in config["loadlist"]))
            side.cleanup()
            self.assertFalse(side.csl.exists())
            self.assertTrue((csl/"LauncherSkins").is_dir())

    def test_no_previous_csl_skin_after_reset_or_receiver_failure(self):
        from launcher.store import Store
        self.version = "1.12"
        store = Store(self.root / "test-store")
        instance = self.root / "Alpha"
        instance.mkdir()
        with (patch.object(skin_network.aliases, "ensure_skin_support") as ensure,
              patch.object(skin_network, "synchronize", side_effect=OSError("registry down"))):
            first = skin_network.prepare_player(store, instance, "1.12", "forge", "Alpha", self.a, "slim")
            self.assertEqual(first["lan_skin"], vanilla_skin.capture(self.a, "slim"))
            ensure.side_effect = OSError("missing loader")
            reset = skin_network.prepare_player(store, instance, "1.12", "forge", "Alpha", None)
            self.assertNotIn("lan_skin", reset)
        run = instance / ".blockharbor-natives/launch-two"
        run.mkdir(parents=True)
        self.assertTrue(list((instance / "CustomSkinLoader/LauncherSkins").rglob("skin-*.png")))
        peer = look.prepare(instance / "cache", instance, run, "1.12", "forge", "Alpha", reset.get("lan_skin"))
        self.assertEqual(peer.outgoing, b"Alpha".ljust(16, b"\x00") + b"-")
        other = self.player("Beta", self.b, "slim", "forge")
        self.accept(peer, other)
        self.assertFalse(other.players)
        self.assertEqual(peer.players, {"beta": GUEST})

    def test_unselected_still_receives(self):
        a = self.player("Alpha", None, "classic")
        b = self.player("Beta", self.b, "slim")
        self.accept(a,b)
        self.assertEqual(a.players,{"beta":GUEST})
        self.assertFalse(b.players)

    def test_classic_era_receives_crop(self):
        self.version = '1.5.2'
        a = self.player("Alpha", self.a, "classic","forge")
        b = self.player("Beta", self.b, "slim")
        self.accept(a,b)
        for side in (a,b):
            png, = side.run.glob("bh-peer-*.png")
            self.assertEqual(skins._load_skin(png).size,(64,32))

    def test_both_busy_queues_retry_before_legacy_client_caches_the_profile(self):
        a = self.player("Alpha", self.a, "classic")
        b = self.player("Beta", self.b, "slim")
        counts = {}
        original = lan.SteamLanLink._send

        def busy_once(link, peer, raw):
            if raw.startswith(lan._SKIN):
                counts[link] = counts.get(link, 0) + 1
                if counts[link] == 1:
                    return False
            return original(link, peer, raw)

        with patch.object(lan.SteamLanLink, "_send", busy_once):
            self.accept(a, b)
            self.drive(60)
        self.assertEqual(counts, {self.host: 2, self.guest: 2})
        self.assertEqual(a.players, {"beta": GUEST})
        self.assertEqual(b.players, {"alpha": HOST})
        self.assertEqual(self.channel.join.call_count, 1)

    def test_older_peer_never_blocks_connection(self):
        a=self.player("Alpha",self.a,"classic")
        self.accept(None,a)
        self.assertFalse(a.players)

    def test_malformed_unknown_and_replayed_frames_no_effect(self):
        a=self.player("Alpha",self.a,"classic")
        b=self.player("Beta",self.b,"slim")
        for value in [b"",b.outgoing[:-1],b.outgoing+b"0", b'../'+b.outgoing[3:], a.outgoing, b.outgoing[:16]+b'Q'+b.outgoing[17:]]:
            self.assertFalse(a.receive(GUEST,value))
        self.assertFalse(list(a.run.iterdir()))
        self.accept(a,b)
        before=list(a.run.glob("*.skin"))
        original=before[0].read_bytes()
        replacement=self.player("Alias",self.a,"classic").outgoing
        nonce=self.host._leases[self.hp].tunnel.nonce
        for tag in (b'0'*16, nonce[:16]):
            self.net.transports[GUEST].send_stream(self.gp,lan._SKIN+tag+replacement)
            self.drive(3)
        self.assertEqual(list(a.run.glob("*.skin")),before)
        self.assertEqual(before[0].read_bytes(),original)
        self.assertFalse(a.receive('other',b.outgoing))
        self.assertEqual(len(a.players),1)

    def test_source_order_and_per_run_folder_do_not_accumulate(self):
        self.version='1.12'
        a=self.player("Alpha",self.a,"classic","forge")
        b=self.player("Alpha",self.b,"slim","forge","launch-two")
        self.assertNotEqual(a.csl,b.csl)
        config=json.loads((b.run.parent.parent/'CustomSkinLoader/CustomSkinLoader.json').read_bytes())
        self.assertEqual(len([s for s in config["loadlist"] if look._owned(s)]),2)
        self.assertFalse(any("launch-one" in s.get("skin","") for s in config["loadlist"]))

    def test_texture_failure_does_not_prevent_join(self):
        a=self.player("Alpha",self.a,"classic")
        b=self.player("Beta",self.b,"slim")
        with patch.object(a,"receive",side_effect=OSError("disk full")):
            self.accept(a,b)
        self.assertEqual(self.channel.join.call_count,1)

    def test_release_coverage_and_direct_channel_preparation(self):
        from launcher import aliases, steam_lan as sl, e4steam, store
        from unittest.mock import patch
        seen = set()
        for loader in sl._LOADERS:
            for version in store.FALLBACK_VERSIONS:
                if loader != 'vanilla' and version not in sl._published()[loader]:
                    continue
                with self.subTest(version=version,loader=loader):
                    seen.add((version,loader))
                    self.assertTrue(vanilla_skin.supported(version,loader) or aliases.skin_release(version,loader))
                    with patch.object(sl,"_platform",return_value=True):
                        direct = sl.eligible(version,loader)
                    if not direct:
                        if version in sl._RELEASES:
                            self.assertTrue(e4steam.support(version,loader))
                        continue
                    self.version=version
                    active = self.player("Alpha",self.a,"slim",loader,"launch-"+loader+"-"+version.replace(".","_"))
                    self.assertEqual(len(active.outgoing),16401)
                    other = look.PeerSkins("Reed",version,vanilla_skin.capture(self.b,"classic"),active.cache,active.run)
                    self.assertTrue(active.receive("Reed-id",other.outgoing))
                    if active.csl:
                        self.assertTrue((active.csl/"classic/skin-Reed.png").exists())
                        active.cleanup()
                    else:
                        self.assertEqual(len(list(active.run.glob("*.skin"))),1)
        self.assertGreaterEqual(len(seen),282)

    def test_reconnect_changes_model_and_cleanup_respects_unrelated_png(self):
        self.version = "1.12"
        a = self.player("Alpha", self.a, "classic", "forge")
        b = self.player("Beta", self.b, "classic", "forge")
        self.assertTrue(a.receive(GUEST,b.outgoing))
        old = a.csl / "classic/skin-Beta.png"
        unrelated = a.csl / "classic/skin-Other.png"
        unrelated.write_bytes(self.a)
        self.assertTrue(old.is_file())
        self.assertTrue(a.receive(GUEST,b.outgoing[:16]+b"S"+b.outgoing[17:]))
        new = a.csl / "slim/skin-Beta.png"
        self.assertFalse(old.exists())
        self.assertTrue(new.is_file())
        self.assertTrue(a.receive(GUEST,b.outgoing[:16]+b"-"))
        self.assertFalse(new.exists())
        self.assertTrue(a.receive(GUEST,b.outgoing))
        a.cleanup()
        self.assertFalse(old.exists())
        self.assertEqual(unrelated.read_bytes(),self.a)
