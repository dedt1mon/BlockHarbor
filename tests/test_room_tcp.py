"""Real local TCP over controlled authenticated carriers, never live Steam.

The tests exercise production byte forwarding and room transport credits.
Local echo is deliberately not described as a Minecraft game-entry result.
"""

from dataclasses import replace
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import room_tcp, room_transport, room_wire, steam_bridge
from launcher import room_exchange, room_tcp_service, sessions
from launcher.store import Store
from tests.test_room_tcp_service import _Observer
from tests.test_room_transport import Network
from tests.test_steam_bridge import wait_until
from tools.steam_bridge_smoke import EchoService, probe


HOST = "steam:76561198000000001"
GUEST = "steam:76561198000000002"
OTHER = "steam:76561198000000003"


class StreamTransportTests(unittest.TestCase):
    def pair(self):
        network = Network()
        host, guest = network.add(HOST), network.add(GUEST)
        peers = network.connect(HOST, GUEST)
        network.pump(3)
        self.addCleanup(network.close)
        return network, host, guest, peers

    def test_stream_credit_waits_for_exact_consumed_event(self):
        network, host, guest, (hp, _) = self.pair()
        host.send_stream(hp, b"game-bytes")
        network.pump(2)
        event = next(row for row in network.events[GUEST] if row.kind == "stream")
        self.assertEqual(event.payload, b"game-bytes")
        self.assertEqual(len(host._connections[hp.peer_id].stream_outgoing), 1)
        self.assertFalse(guest.ack_stream(replace(event)))
        self.assertEqual(len(host._connections[hp.peer_id].stream_outgoing), 1)
        self.assertTrue(guest.ack_stream(event))
        self.assertFalse(guest.ack_stream(event))
        self.assertEqual(len(host._connections[hp.peer_id].stream_outgoing), 0)
        self.assertEqual(guest._memory(), 0)

    def test_finite_stream_window_backpressures_without_consuming_sequence(self):
        network, host, guest, (hp, _) = self.pair()
        payload = b"x" * room_wire.MAX_STREAM
        sent = 0
        while True:
            try:
                host.send_stream(hp, payload)
                sent += 1
            except BufferError:
                break
        self.assertGreater(sent, 1)
        self.assertLessEqual(sent, room_transport.MAX_STREAM_PEER_FRAMES)
        state = host._connections[hp.peer_id]
        self.assertEqual(state.stream_outgoing_counter, sent)
        self.assertLessEqual(sum(len(item.raw) for item in state.stream_outgoing.values()),
                             room_transport.MAX_STREAM_PEER_BYTES)
        # Bulk/control delivery still has its own queue while game credit is full.
        host.send(hp, {"type": "rooms-request", "requestId": "1" * 32})
        network.pump(4)
        self.assertTrue(any(row.kind == "frame" for row in network.events[GUEST]))
        for event in network.events[GUEST]:
            if event.kind == "stream":
                guest.ack_stream(event)
        self.assertEqual(host.send_stream(hp, payload), sent + 1)

    def test_credit_digest_cannot_release_a_different_frame(self):
        network, host, guest, (hp, _) = self.pair()
        host.send_stream(hp, b"one")
        network.pump(1)
        event = next(row for row in network.events[GUEST] if row.kind == "stream")
        def corrupt(_peer, raw):
            decoded = room_wire.decode(raw)
            return (room_wire.encode({**decoded.header, "frameSha256": "0" * 64})
                    if decoded.header["type"] == "stream-ack" else raw)
        network.providers[GUEST].filter = corrupt
        guest.ack_stream(event)
        self.assertFalse(host.is_current(hp))

    def test_replay_and_out_of_order_frames_fail_the_exact_connection(self):
        for sequence in (1, 3):
            with self.subTest(sequence=sequence):
                network, host, guest, (hp, gp) = self.pair()
                host.send_stream(hp, b"one")
                raw = next(raw for _, raw in network.providers[HOST].sent
                           if room_wire.decode(raw).header["type"] == "stream")
                decoded = room_wire.decode(raw)
                guest.received(gp, room_wire.encode({**decoded.header, "sequence": sequence}, b"again"))
                self.assertFalse(guest.is_current(gp))
                network.close()

    def test_old_handle_and_old_event_cannot_credit_reconnected_peer(self):
        network, host, guest, (hp, gp) = self.pair()
        host.send_stream(hp, b"old")
        network.pump(1)
        event = next(row for row in network.events[GUEST] if row.kind == "stream")
        old_raw = next(raw for _, raw in network.providers[HOST].sent
                       if room_wire.decode(raw).header["type"] == "stream")
        host.disconnected(hp); guest.disconnected(gp)
        new_hp, new_gp = network.connect(HOST, GUEST)
        network.pump(3)
        self.assertFalse(guest.ack_stream(event))
        with self.assertRaises(room_transport.StalePeer):
            host.send_stream(replace(new_hp), b"copied")
        guest.received(gp, old_raw)
        self.assertTrue(guest.is_current(new_gp))
        host.send_stream(new_hp, b"new")
        self.assertEqual(host._connections[new_hp.peer_id].stream_outgoing_counter, 1)

    def test_game_lane_precedes_bulk_and_does_not_starve_it(self):
        network, host, guest, (hp, _) = self.pair()
        header = {"type": "offer", "requestId": "1" * 32, "roomId": "2" * 32,
                  "revision": 1, "offerId": "3" * 32, "snapshotId": "4" * 64}
        host.send(hp, header, b"file" * 40000)
        host.send_stream(hp, b"game")
        kinds = [room_wire.decode(raw).header["type"] for _, raw in network.providers[HOST].sent]
        self.assertLess(kinds.index("stream"), kinds.index("begin"))
        network.pump(20)
        self.assertEqual([row.payload for row in network.events[GUEST] if row.kind == "frame"], [b"file" * 40000])
        event = next(row for row in network.events[GUEST] if row.kind == "stream")
        guest.ack_stream(event)
        self.assertEqual(host._memory(), 0)

    def test_failed_provider_enqueue_retains_exact_frame_for_retry(self):
        network, host, guest, (hp, _) = self.pair()
        with patch.object(network.providers[HOST], "send", side_effect=BufferError("bounded carrier")):
            self.assertEqual(host.send_stream(hp, b"retry"), 1)
        state = host._connections[hp.peer_id]
        self.assertFalse(state.stream_outgoing[1].sent)
        raw = state.stream_outgoing[1].raw
        network.pump(2)
        self.assertIn((hp, raw), network.providers[HOST].sent)
        events = [row for row in network.events[GUEST] if row.kind == "stream"]
        self.assertEqual(len(events), 1)
        self.assertTrue(guest.ack_stream(events[0]))

    def test_unconsumed_stream_has_a_bounded_lifetime(self):
        network, host, _, (hp, _) = self.pair()
        host.send_stream(hp, b"never-consumed")
        network.now += room_transport.STREAM_SECONDS
        host.poll()
        self.assertFalse(host.is_current(hp))
        self.assertEqual(host._memory(), 0)

    def test_closed_codec_rejects_unbounded_streams_and_tcp_control_extensions(self):
        header = {"type": "stream", "epoch": "1" * 32, "peerEpoch": "2" * 32, "sequence": 1}
        self.assertEqual(room_wire.decode(room_wire.encode(header, b"data")).payload, b"data")
        self.assertEqual(room_wire.MAX_STREAM, steam_bridge.MAX_FRAME)
        for update, body in [({}, b""), ({}, b"x" * (room_wire.MAX_STREAM + 1)),
                             ({"sequence": True}, b"x"), ({"sequence": 0}, b"x"),
                             ({"sequence": 2**64}, b"x"), ({"port": 22}, b"x")]:
            with self.subTest(update=update, length=len(body)), self.assertRaises(room_wire.WireError):
                room_wire.encode({**header, **update}, body)
        for kind in ("tcp-request", "tcp-response"):
            for operation in ("list", "open", "check", "close"):
                control = {"type": kind, "requestId": "3" * 32, "operation": operation}
                self.assertEqual(room_wire.message(control, b"{}"), control)
                for update, body in [({}, b""), ({}, b"x" * (room_wire.MAX_TCP + 1)),
                                     ({"operation": "forward-anything"}, b"{}"), ({"port": 22}, b"{}")]:
                    with self.assertRaises(room_wire.WireError):
                        room_wire.message({**control, **update}, body)


class _TcpPair:
    def __init__(self):
        self.network = Network()
        self.host_transport = self.network.add(HOST)
        self.guest_transport = self.network.add(GUEST)
        self.hp, self.gp = self.network.connect(HOST, GUEST)
        self.network.pump(3)
        self.host = room_tcp.RoomTcp(self.host_transport)
        self.guest = room_tcp.RoomTcp(self.guest_transport)
        self.stop = threading.Event()
        self.errors = []
        self.frames = []
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def _pump(self):
        while not self.stop.wait(.002):
            try:
                for transport, service in ((self.host_transport, self.host), (self.guest_transport, self.guest)):
                    for event in transport.poll():
                        if event.kind in {"stream", "disconnected"}:
                            service.handle_event(event)
                        else:
                            self.frames.append(event)
            except BaseException as error:
                self.errors.append(error)
                return

    def close(self):
        self.stop.set()
        self.host.close(); self.guest.close()
        self.network.close()
        self.thread.join(2)


class RoomTcpTests(unittest.TestCase):
    def pair(self):
        pair = _TcpPair()
        self.addCleanup(pair.close)
        return pair

    def echo(self):
        echo = EchoService()
        self.addCleanup(echo.close)
        return echo

    def tunnel(self, pair, echo, *, world=lambda: True, permitted=lambda: True, guest_alive=lambda: True):
        host = pair.host.register_host(echo, alive=world)
        pair.host.allow_peer(host, pair.hp, alive=permitted)
        guest = pair.guest.register_guest(pair.gp, host.nonce, alive=guest_alive)
        return host, guest

    def test_real_tcp_megabyte_round_trip_and_half_close_with_concurrent_room_message(self):
        pair, echo = self.pair(), self.echo()
        host, guest = self.tunnel(pair, echo)
        self.assertEqual(guest.address[0], "127.0.0.1")
        pair.host_transport.send(pair.hp, {"type": "rooms-request", "requestId": "1" * 32})
        result = probe("127.0.0.1:" + str(guest.address[1]), 1024 * 1024)
        self.assertEqual(result["verifiedBytes"], 1024 * 1024)
        self.assertEqual(result["sha256"], hashlib.sha256(bytes(range(256)) * 4096).hexdigest())
        wait_until(lambda: host.snapshot()["streams"] == guest.snapshot()["streams"] == 0)
        wait_until(lambda: any(event.kind == "frame" for event in pair.frames))
        self.assertEqual(pair.errors, [])
        self.assertEqual(pair.network.providers[HOST].starts, 1)
        self.assertEqual(pair.network.providers[GUEST].starts, 1)
        self.tcp_evidence = {"verifiedBytes": result["verifiedBytes"], "sha256": result["sha256"],
                             "halfClose": "PASS", "concurrentRoomMessage": "PASS",
                             "localHost": guest.address[0], "provider": "authenticated-fixture"}

    def test_construction_and_cached_snapshot_do_not_initialize_another_provider(self):
        pair, echo = self.pair(), self.echo()
        before = tuple(provider.starts for provider in pair.network.providers.values())
        host = pair.host.register_host(echo, alive=lambda: True)
        for _ in range(10):
            self.assertEqual(host.snapshot()["role"], "host")
        self.assertEqual(tuple(provider.starts for provider in pair.network.providers.values()), before)

    def test_world_change_is_terminal_and_stale_frames_cannot_reopen_it(self):
        pair, echo = self.pair(), self.echo()
        current = [True]
        host, guest = self.tunnel(pair, echo, world=lambda: current[0])
        address = guest.address
        with socket.create_connection(address, timeout=3) as connection:
            connection.settimeout(3)
            connection.sendall(b"current-world")
            self.assertEqual(connection.recv(13), b"current-world")
            current[0] = False
            wait_until(lambda: host.snapshot()["closed"])
            self.assertEqual(connection.recv(1), b"")
        current[0] = True
        self.assertTrue(host.snapshot()["closed"])
        with self.assertRaises(ValueError):
            pair.host.allow_peer(host, pair.hp, alive=lambda: True)
        # EOF is visible before the echo worker's finally block removes its
        # already closed descriptor from the fixture's bookkeeping set.
        wait_until(lambda: not echo.connections)
        self.assertEqual(echo.connections, set())

    def test_revoked_permission_closes_only_its_admission_and_requires_new_nonce(self):
        pair, echo = self.pair(), self.echo()
        valid = [True]
        first, guest = self.tunnel(pair, echo, permitted=lambda: valid[0])
        second, other_guest = self.tunnel(pair, echo)
        valid[0] = False
        wait_until(lambda: not first._grants[int(GUEST[6:])].active)
        self.assertEqual(probe("127.0.0.1:" + str(other_guest.address[1]), 4096)["verifiedBytes"], 4096)
        valid[0] = True
        with self.assertRaises(ValueError):
            pair.host.allow_peer(first, pair.hp, alive=lambda: True)
        self.assertNotEqual(first.nonce, second.nonce)
        self.assertFalse(second.snapshot()["closed"])
        pair.guest.unregister(guest)

    def test_copied_peer_cannot_gain_authority_and_invalid_world_never_opens_port(self):
        pair, echo = self.pair(), self.echo()
        with self.assertRaises(ValueError):
            pair.host.register_host(echo, alive=lambda: False)
        host = pair.host.register_host(echo, alive=lambda: True)
        with self.assertRaises(ValueError):
            pair.host.allow_peer(host, replace(pair.hp), alive=lambda: True)
        with self.assertRaises(ValueError):
            pair.guest.register_guest(replace(pair.gp), host.nonce, alive=lambda: True)
        self.assertEqual(echo.connections, set())

    def test_unknown_nonce_is_discarded_without_touching_a_current_room(self):
        pair, echo = self.pair(), self.echo()
        host, guest = self.tunnel(pair, echo)
        pair.guest_transport.send_stream(pair.gp, steam_bridge.encode(steam_bridge.OPEN, b"z" * 32, 1, 0))
        wait_until(lambda: not pair.guest_transport._connections[HOST].stream_outgoing)
        self.assertFalse(host.snapshot()["closed"])
        self.assertEqual(probe("127.0.0.1:" + str(guest.address[1]), 8192)["verifiedBytes"], 8192)

    def test_guest_lifetime_and_transport_loss_close_loopback(self):
        pair, echo = self.pair(), self.echo()
        alive = [True]
        _host, guest = self.tunnel(pair, echo, guest_alive=lambda: alive[0])
        address = guest.address
        alive[0] = False
        wait_until(lambda: guest.snapshot()["closed"] and guest.address is None and guest._bridge._listener.fileno() == -1)
        with self.assertRaises(OSError):
            with socket.create_connection(address, timeout=.2):
                pass
        alive[0] = True
        self.assertIsNone(guest.address)
        _host2, guest2 = self.tunnel(pair, echo)
        pair.guest_transport.disconnected(pair.gp)
        wait_until(lambda: guest2.snapshot()["closed"])
        self.assertIsNone(guest2.address)

    def test_world_and_permission_are_rechecked_during_actual_connect(self):
        pair, echo = self.pair(), self.echo()
        valid = [True]
        host, _guest = self.tunnel(pair, echo, permitted=lambda: valid[0])
        valid[0] = False
        self.assertFalse(host._bridge._valid_endpoint())
        valid[0] = True
        pair.host_transport.disconnected(pair.hp)
        self.assertFalse(host._bridge._valid_endpoint())

    def test_peer_tunnel_limit_and_terminal_handle_registry(self):
        pair, echo = self.pair(), self.echo()
        handles = [self.tunnel(pair, echo) for _ in range(room_tcp.MAX_PEER_TUNNELS)]
        additional = pair.host.register_host(echo, alive=lambda: True)
        with self.assertRaises(ValueError):
            pair.host.allow_peer(additional, pair.hp, alive=lambda: True)
        self.assertTrue(pair.host.unregister(additional))
        self.assertFalse(pair.host.unregister(additional))
        self.assertTrue(additional.snapshot()["closed"])
        self.assertEqual(len(pair.host._handles), room_tcp.MAX_PEER_TUNNELS)
        for host, guest in handles:
            self.assertTrue(pair.host.unregister(host))
            pair.guest.unregister(guest)  # A remote terminal frame may win.
            self.assertTrue(guest.snapshot()["closed"])

    def test_shutdown_closes_owned_sockets_and_workers(self):
        pair, echo = self.pair(), self.echo()
        host, guest = self.tunnel(pair, echo)
        probe("127.0.0.1:" + str(guest.address[1]), 1024)
        workers = tuple(pair.host._workers.values()) + tuple(pair.guest._workers.values())
        pair.close()
        self.assertTrue(host.snapshot()["closed"])
        self.assertIsNone(guest.address)
        self.assertFalse(pair.host._watcher.is_alive())
        self.assertFalse(pair.guest._watcher.is_alive())
        self.assertTrue(all(not worker.thread.is_alive() for worker in workers))
        self.assertEqual(pair.errors, [])

    def test_concurrent_construction_cannot_escape_close_or_unregistration(self):
        for role in ("host", "guest"):
            for operation in ("close", "unregister"):
                with self.subTest(role=role, operation=operation):
                    pair, echo = self.pair(), self.echo()
                    service = pair.host if role == "host" else pair.guest
                    name = "HostBridge" if role == "host" else "GuestBridge"
                    original = getattr(steam_bridge, name)
                    entered, release = threading.Event(), threading.Event()
                    cores, errors = [], []
                    def delayed(*args, **kwargs):
                        core = original(*args, **kwargs)
                        cores.append(core)
                        entered.set()
                        if not release.wait(3):
                            core.close()
                            raise RuntimeError("Controlled constructor did not resume")
                        return core
                    def create():
                        try:
                            if role == "host":
                                service.register_host(echo, alive=lambda: True)
                            else:
                                service.register_guest(pair.gp, b"n" * 32, alive=lambda: True)
                        except BaseException as error:
                            errors.append(error)
                    with patch.object(steam_bridge, name, side_effect=delayed):
                        thread = threading.Thread(target=create)
                        thread.start()
                        self.assertTrue(entered.wait(2))
                        if operation == "close":
                            service.close()
                        else:
                            with service._lock:
                                handle = next(iter(service._handles.values()))
                            self.assertTrue(service.unregister(handle))
                        release.set()
                        thread.join(3)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(len(errors), 1)
                    self.assertIsInstance(errors[0], ValueError)
                    self.assertTrue(cores[0].snapshot()["closed"])
                    if role == "guest":
                        self.assertEqual(cores[0]._listener.fileno(), -1)
                    self.assertEqual(service._handles, {})
                    pair.close()

    def test_failed_socket_or_worker_construction_leaves_no_owned_listener_or_idle_thread(self):
        for fault in ("guest-bind", "guest-thread", "host-thread"):
            with self.subTest(fault=fault):
                pair, echo = self.pair(), self.echo()
                cores, started = [], []
                original = steam_bridge._Bridge._thread
                def launch(core, target, *args):
                    if core not in cores:
                        cores.append(core)
                    if (fault == "guest-thread" and target.__name__ == "_accept"
                            or fault == "host-thread" and target.__name__ == "_watch_endpoint"):
                        raise RuntimeError("Controlled secondary worker creation failure")
                    result = original(core, target, *args)
                    started.extend(core._threads)
                    return result
                bind = patch.object(socket.socket, "bind", side_effect=OSError("Controlled listen address failure")) if fault == "guest-bind" else nullcontext()
                with patch.object(steam_bridge._Bridge, "_thread", launch), bind, self.assertRaises((OSError, RuntimeError)):
                    if fault == "host-thread":
                        pair.host.register_host(echo, alive=lambda: True)
                    else:
                        pair.guest.register_guest(pair.gp, b"f" * 32, alive=lambda: True)
                self.assertEqual(len(cores), 1)
                self.assertTrue(cores[0].snapshot()["closed"])
                self.assertTrue(all(not worker.is_alive() for worker in started))
                if fault.startswith("guest"):
                    self.assertEqual(cores[0]._listener.fileno(), -1)
                self.assertEqual(pair.host._handles, {})
                self.assertEqual(pair.guest._handles, {})
                # A bounded construction refusal does not disable later use.
                host, guest = self.tunnel(pair, echo)
                self.assertEqual(probe("127.0.0.1:" + str(guest.address[1]), 1024)["verifiedBytes"], 1024)
                pair.close()


class RoomTcpExchangeTests(unittest.TestCase):
    def test_real_exchange_rpc_and_tcp_share_current_peer_and_revoke(self):
        """Production RPC/pump/tunnel; only the world observer/carrier are fixtures."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="bh-tcp-rpc-"))).resolve()
        echo = EchoService(); self.addCleanup(echo.close)
        from tests.test_room_transport import MemoryProvider
        hp, gp = MemoryProvider(HOST), MemoryProvider(GUEST)
        ht, gt = room_transport.RoomTransport(hp), room_transport.RoomTransport(gp)
        host_exchange = room_exchange.RoomExchange(Store(directory / "host"), ht, source_resolver=lambda *_: None)
        guest_exchange = room_exchange.RoomExchange(Store(directory / "guest"), gt, source_resolver=lambda *_: None)
        self.addCleanup(host_exchange.close); self.addCleanup(guest_exchange.close)
        identity = sessions.process_identity(os.getpid())
        host_run, guest_run, world = "1" * 32, "2" * 32, "3" * 32
        coordinator = SimpleNamespace(record_lock=threading.RLock(), closed=False,
            claims={host_run: {"stage": "game", "process": identity}})
        host = room_tcp_service.TcpRooms(host_exchange, coordinator, bridge_factory=_Observer, support=True)
        guest = room_tcp_service.TcpRooms(guest_exchange, SimpleNamespace(), bridge_factory=_Observer, support=True)
        self.addCleanup(host.close); self.addCleanup(guest.close)
        observed = host.register({"runId": host_run, "profileId": "4" * 32, "slot": 0}, "Controlled TCP world")
        guest.register({"runId": guest_run, "profileId": "5" * 32, "slot": 0}, "Controlled guest")
        host.attach(host_run, None, identity); guest.attach(guest_run, None, identity)
        observed.report.update(state="open", worldSessionId=world, port=echo.port)
        host.refresh(); guest.refresh()
        hh, gh = ht.authenticated(GUEST, "Controlled guest"), gt.authenticated(HOST, "Controlled host")
        hp.links[hh], gp.links[gh] = (gp, gh), (hp, hh)
        wait_until(lambda: host_exchange.current_peers() and guest_exchange.current_peers())
        guest_alias = host_exchange.current_peers()[0][0]
        host_alias = guest_exchange.current_peers()[0][0]
        host_id = host.grant(host_run, world, guest_alias)
        guest._refresh_peer(host_alias, gh)
        target = guest.cached_state()["rooms"][0]["id"]
        connected = guest.connect(target, guest_run)
        state = guest.cached_state()["connections"][0]
        self.assertEqual(state["id"], connected)
        self.assertEqual(probe(state["address"], 256 * 1024)["verifiedBytes"], 256 * 1024)
        self.assertNotIn("gameJoined", state)
        self.assertEqual(hp.starts, 1); self.assertEqual(gp.starts, 1)
        self.assertEqual(guest_exchange.tcp_request(gh, "check", {
            "roomId": "f" * 32, "worldSessionId": world, "permissionId": "e" * 32,
            "admissionId": "d" * 32}), {"status": "unavailable"})
        self.assertTrue(ht.is_current(hh)); self.assertTrue(gt.is_current(gh))
        handle = guest._connections[connected]["handle"]
        host.revoke(host_id, guest_alias)
        wait_until(lambda: handle.snapshot()["closed"])
        self.assertIsNone(handle.address)
        self.assertTrue(ht.is_current(hh)); self.assertTrue(gt.is_current(gh))


if __name__ == "__main__":
    unittest.main()
