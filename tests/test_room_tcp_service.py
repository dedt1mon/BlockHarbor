"""TCP product policy with controlled observers/peers, not live game acceptance.

The byte transport is exercised with real sockets in test_room_tcp.py. These
tests isolate the product's run/world/permission leases and action boundaries.
"""

import copy
import secrets
import threading
import time
import unittest
from unittest.mock import patch

from launcher import room_tcp_service as product
from launcher.room_transport import PeerHandle


HOST_STEAM = "steam:76561198000000001"
GUEST_STEAM = "steam:76561198000000002"
HOST_ALIAS, GUEST_ALIAS = "a" * 32, "b" * 32
HOST_RUN, GUEST_RUN, WORLD = "1" * 32, "2" * 32, "3" * 32


class _Transport:
    def __init__(self):
        self.current = set()

    def is_current(self, peer):
        return peer in self.current


class _Exchange:
    def __init__(self):
        self.transport = _Transport()
        self.peers, self.routes = {}, {}
        self.requests = []
        self.refresh_calls = 0
        self.before_request = self.after_reply = None

    def set_tcp_handler(self, handler):
        self.handler = handler

    def set_stream_handler(self, handler):
        self.stream_handler = handler

    def _peer(self, alias):
        peer = self.peers.get(alias)
        if peer is None or not self.transport.is_current(peer):
            raise ValueError("controlled stale peer")
        return peer

    def current_peers(self):
        return tuple((alias, peer) for alias, peer in self.peers.items() if self.transport.is_current(peer))

    def refresh(self):
        self.refresh_calls += 1

    def tcp_request(self, peer, operation, value, *, timeout=3):
        if not self.transport.is_current(peer):
            raise ValueError("controlled stale request")
        self.requests.append((peer, operation, copy.deepcopy(value)))
        if self.before_request is not None:
            self.before_request(operation, value)
        remote, identity = self.routes[peer]
        result, final_check = remote.handler(identity, operation, copy.deepcopy(value))
        if self.after_reply is not None:
            self.after_reply(operation, result)
        if not self.transport.is_current(peer) or not remote.transport.is_current(identity):
            raise ValueError("controlled changed connection")
        return copy.deepcopy(result if final_check() is True else {"status": "unavailable"})


class _Observer:
    def __init__(self, info):
        self.info = dict(info)
        self.report = {"runId": info["runId"], "state": "menu", "worldSessionId": None, "port": None}
        self.attached = self.closed = False
        self.reads = 0

    def attach(self, process, identity):
        self.attached = True

    def read(self):
        if self.closed or not self.attached:
            raise ValueError("controlled ended observer")
        self.reads += 1
        return dict(self.report)

    def close(self):
        self.closed = True


class _Endpoint:
    def __init__(self, coordinator, run_id, port):
        self.coordinator, self.run_id, self.port = coordinator, run_id, port
        self.checks = 0
        if not self.valid():
            raise ValueError("controlled unowned listener")

    def valid(self):
        self.checks += 1
        return self.coordinator.get((self.run_id, self.port), False)


class _Tunnel:
    def __init__(self, role, alive, nonce=None, port=31000):
        self.role, self.alive = role, alive
        self.nonce = nonce or secrets.token_bytes(32)
        self.closed, self.streams = False, 0
        self._address = ("127.0.0.1", port) if role == "guest" else None

    @property
    def address(self):
        return None if self.closed else self._address

    def snapshot(self):
        return {"closed": self.closed, "streams": self.streams, "peers": int(self.streams > 0), "reason": "controlled"}


class _Tunnels:
    def __init__(self):
        self.handles = []
        self.closed = False

    def handle_event(self, event):
        pass

    def register_host(self, endpoint, *, alive):
        if self.closed or not alive() or not endpoint.valid():
            raise ValueError("controlled invalid endpoint")
        handle = _Tunnel("host", alive)
        self.handles.append(handle)
        return handle

    def allow_peer(self, handle, peer, *, alive):
        if handle.closed or not handle.alive() or not alive():
            raise ValueError("controlled revoked permission")

    def register_guest(self, peer, nonce, *, alive):
        if self.closed or not alive():
            raise ValueError("controlled invalid guest")
        handle = _Tunnel("guest", alive, nonce, 31000 + len(self.handles))
        self.handles.append(handle)
        return handle

    def unregister(self, handle):
        handle.closed = True

    def close(self):
        self.closed = True
        for handle in self.handles:
            handle.closed = True


def _pulse(service):
    """Run one actual monitor iteration without sleeping or background races."""
    class Once:
        calls = 0

        def wait(self, timeout):
            self.calls += 1
            return self.calls > 1

        def is_set(self):
            return False
    with patch.object(service, "_stop", Once()):
        service._monitor()


class TcpRoomServiceTests(unittest.TestCase):
    def service(self, *, support=True):
        exchange, coordinator, tunnels = _Exchange(), {}, _Tunnels()
        service = product.TcpRooms(exchange, coordinator, bridge_factory=_Observer,
                                   endpoint_factory=_Endpoint, tunnels=tunnels, support=support)
        # Manual pulses cover the production monitor. Each action remains the
        # actual product method; only external runtime dependencies are fake.
        service._activate = lambda: None
        self.addCleanup(service.close)
        return service

    def pair(self):
        host, guest = self.service(), self.service()
        hp = PeerHandle(GUEST_STEAM, "Guest", "1" * 32)
        gp = PeerHandle(HOST_STEAM, "Host", "2" * 32)
        host.exchange.peers[GUEST_ALIAS], guest.exchange.peers[HOST_ALIAS] = hp, gp
        host.exchange.transport.current.add(hp); guest.exchange.transport.current.add(gp)
        host.exchange.routes[hp], guest.exchange.routes[gp] = (guest.exchange, gp), (host.exchange, hp)
        hb = self.owned_run(host, HOST_RUN, "ready", WORLD, 25565)
        gb = self.owned_run(guest, GUEST_RUN, "menu")
        return host, guest, hp, gp, hb, gb

    def owned_run(self, service, run_id, state, world=None, port=None):
        observer = service.register({"runId": run_id, "profileId": "f" * 32, "slot": 0}, "Controlled instance")
        observer.report.update(state=state, worldSessionId=world, port=port)
        service.attach(run_id, object(), {"pid": 10, "birth": "controlled"})
        if port is not None:
            service.coordinator[(run_id, port)] = True
        service._read_run(run_id)
        return observer

    def open(self, host, guest, gp):
        host_id = host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        target_id = guest.cached_state()["rooms"][0]["id"]
        connection_id = guest.connect(target_id, GUEST_RUN)
        return host_id, target_id, connection_id

    def test_registration_failure_closes_only_the_new_observer_and_removes_its_row(self):
        cases = (("invalid-slot", {"slot": True}, "New", product.MAX_RUNS),
                 ("invalid-label", {}, "New\n", product.MAX_RUNS),
                 ("duplicate-run", {"runId": HOST_RUN}, "New", product.MAX_RUNS),
                 ("run-budget", {}, "New", 1),
                 ("activation-failed", {}, "New", product.MAX_RUNS))
        for name, changed, label, limit in cases:
            with self.subTest(case=name):
                service = self.service()
                existing = self.owned_run(service, HOST_RUN, "menu")
                created = []
                def factory(info):
                    observer = _Observer(info)
                    created.append(observer)
                    return observer
                service._bridge_factory = factory
                if name == "activation-failed":
                    def unavailable():
                        raise RuntimeError("controlled monitor startup failure")
                    service._activate = unavailable
                info = {"runId": GUEST_RUN, "profileId": "f" * 32, "slot": 0, **changed}
                with patch.object(product, "MAX_RUNS", limit), self.assertRaises((ValueError, RuntimeError)):
                    service.register(info, label)
                self.assertEqual(len(created), 1)
                self.assertTrue(created[0].closed)
                self.assertFalse(existing.closed)
                self.assertEqual(set(service._runs), {HOST_RUN})
                self.assertIs(service._runs[HOST_RUN]["bridge"], existing)

    def test_reading_state_never_initializes_steam_or_rechecks_files(self):
        host, guest, _, gp, hb, _ = self.pair()
        host_id, _, _ = self.open(host, guest, gp)
        endpoint = host._hosts[host_id]["socketEndpoint"]
        with patch.object(hb, "read", side_effect=AssertionError("observer I/O")), \
                patch.object(endpoint, "valid", side_effect=AssertionError("OS listener scan")), \
                patch.object(host.exchange, "tcp_request", side_effect=AssertionError("network")):
            value = host.cached_state()
            for _ in range(20):
                self.assertTrue(host._permit_alive(host._hosts[host_id], next(iter(host._hosts[host_id]["permits"].values()))))
        self.assertTrue(value["runs"][0]["canHost"])
        self.assertEqual(host.exchange.refresh_calls, 0)
        value["hosts"][0]["peers"].clear()
        self.assertEqual(len(host.cached_state()["hosts"][0]["peers"]), 1)

    def test_only_explicit_refresh_initializes_the_existing_carrier(self):
        service = self.service()
        self.assertEqual(service.exchange.refresh_calls, 0)
        service.cached_state()
        self.assertEqual(service.exchange.refresh_calls, 0)
        service.refresh()
        self.assertEqual(service.exchange.refresh_calls, 1)
        self.assertEqual(len(service._workers), 4)
        service.close()
        self.assertTrue(all(not worker.is_alive() for worker in service._workers))

    def test_permission_is_separate_from_discovery_and_cannot_be_copied(self):
        host, guest, hp, gp, _, _ = self.pair()
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertEqual(guest.cached_state()["rooms"], [])
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertEqual(len(guest.cached_state()["rooms"]), 1)
        copied = PeerHandle(hp.peer_id, hp.display_name, hp.epoch)
        reply, check = host._control(copied, "list", {"recipe": product.RECIPE})
        self.assertEqual(reply, {"status": "unavailable"})
        self.assertTrue(check())
        public = str(host.cached_state()) + str(guest.cached_state())
        self.assertNotIn("nonce", public)
        self.assertNotIn("permissionId", public)
        self.assertNotIn("25565", public)
        self.assertNotIn(HOST_STEAM, public)

    def test_host_requires_current_open_world_and_its_owned_listener(self):
        host, _, _, _, observer, _ = self.pair()
        for changes in ({"state": "menu"}, {"worldSessionId": "4" * 32}, {"port": None}, {"port": True}):
            with self.subTest(changes=changes):
                observer.report = {"runId": HOST_RUN, "state": "ready", "worldSessionId": WORLD, "port": 25565, **changes}
                with self.assertRaises(ValueError):
                    host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        observer.report.update(state="ready", worldSessionId=WORLD, port=25565)
        host.coordinator[(HOST_RUN, 25565)] = False
        with self.assertRaises(ValueError):
            host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        self.assertEqual(host.cached_state()["hosts"], [])

    def test_manual_connection_exposes_only_loopback_and_no_game_login_claim(self):
        host, guest, _, gp, _, _ = self.pair()
        _, _, connection_id = self.open(host, guest, gp)
        row = guest.cached_state()["connections"][0]
        self.assertEqual(row["id"], connection_id)
        self.assertRegex(row["address"], r"^127\.0\.0\.1:[0-9]+$")
        self.assertEqual(row["phase"], "waiting-game")
        self.assertEqual(guest.cached_state()["identityPolicy"], product.POLICY)
        self.assertEqual(guest.cached_state()["liveGameAcceptance"], "NOT_RUN")
        self.assertNotIn("gameJoined", row)
        guest._connections[connection_id]["handle"].streams = 1
        _pulse(guest)
        self.assertEqual(guest.cached_state()["connections"][0]["phase"], "tcp-connected")

    def test_response_cannot_switch_world_permission_identity_or_local_destination(self):
        for key, value in (("worldSessionId", "4" * 32), ("permissionId", "5" * 32), ("identityPolicy", "offline-uuid"),
                           ("recipe", "any-version"), ("hostPort", 22), ("nonce", "a" * 63)):
            with self.subTest(field=key):
                host, guest, _, gp, _, _ = self.pair()
                host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
                guest._refresh_peer(HOST_ALIAS, gp)
                target = guest.cached_state()["rooms"][0]["id"]
                guest.exchange.after_reply = lambda operation, result: result.update({key: value}) if operation == "open" else None
                with self.assertRaises(ValueError):
                    guest.connect(target, GUEST_RUN)
                self.assertEqual(guest.tunnels.handles, [])

    def test_new_world_reusing_the_same_port_retires_original_permission(self):
        host, guest, _, gp, observer, _ = self.pair()
        host_id, old_target, connection_id = self.open(host, guest, gp)
        old_handle = host.tunnels.handles[0]
        observer.report["worldSessionId"] = "4" * 32
        _pulse(host)
        self.assertTrue(old_handle.closed)
        self.assertEqual(host.cached_state()["hosts"], [])
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertEqual(guest.cached_state()["connections"][0]["phase"], "closed")
        with self.assertRaises(ValueError):
            guest.connect(old_target, GUEST_RUN)
        next_host = host.grant(HOST_RUN, "4" * 32, GUEST_ALIAS)
        self.assertNotEqual(next_host, host_id)
        guest._refresh_peer(HOST_ALIAS, gp)
        new_target = guest.cached_state()["rooms"][0]["id"]
        self.assertNotEqual(new_target, old_target)
        new_connection = guest.connect(new_target, GUEST_RUN)
        self.assertNotEqual(new_connection, connection_id)
        self.assertNotEqual(host.tunnels.handles[-1].nonce, old_handle.nonce)

    def test_revoke_closes_one_admission_and_regrant_uses_fresh_authority(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, old_target, _ = self.open(host, guest, gp)
        original = host._hosts[host_id]["permits"][hp]
        old_permission, old_handle = original["id"], original["admission"]["handle"]
        extra_peer = PeerHandle("steam:76561198000000003", "Third", "8" * 32)
        host.exchange.peers["c" * 32] = extra_peer; host.exchange.transport.current.add(extra_peer)
        host.grant(HOST_RUN, WORLD, "c" * 32)
        extra_permit = host._hosts[host_id]["permits"][extra_peer]
        reply, check = host._control(extra_peer, "open", {"roomId": host_id, "worldSessionId": WORLD,
            "permissionId": extra_permit["id"], "attemptId": "9" * 32})
        self.assertTrue(check()); self.assertEqual(reply["status"], "ready")
        other_handle = extra_permit["admission"]["handle"]
        host.revoke(host_id, GUEST_ALIAS)
        self.assertTrue(old_handle.closed)
        self.assertFalse(other_handle.closed)
        self.assertTrue(other_handle.alive())
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        self.assertNotEqual(host._hosts[host_id]["permits"][hp]["id"], old_permission)
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertNotEqual(guest.cached_state()["rooms"][0]["id"], old_target)

    def test_expired_admission_cannot_be_revived_by_check_or_replayed_open(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, _, connection_id = self.open(host, guest, gp)
        permit = host._hosts[host_id]["permits"][hp]
        admission = permit["admission"]
        admission["checked"] = time.monotonic() - product.FRESH_SECONDS - 1
        expired = admission["checked"]
        binding = guest._connections[connection_id]["binding"]
        for operation, request in (("check", binding), ("open", {"roomId": host_id, "worldSessionId": WORLD,
            "permissionId": permit["id"], "attemptId": admission["attemptId"]})):
            reply, check = host._control(hp, operation, request)
            self.assertEqual(reply, {"status": "unavailable"})
            self.assertTrue(check())
            self.assertEqual(admission["checked"], expired)
        _pulse(host)
        self.assertTrue(admission["handle"].closed)
        self.assertIsNone(permit["admission"])
        reply, check = host._control(hp, "open", {"roomId": host_id, "worldSessionId": WORLD,
            "permissionId": permit["id"], "attemptId": admission["attemptId"]})
        self.assertEqual(reply, {"status": "unavailable"})
        self.assertTrue(check())
        self.assertIsNone(permit["admission"])

    def test_monitor_cannot_retire_a_replacement_admission_after_checking_the_old_one(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, _, _ = self.open(host, guest, gp)
        permit = host._hosts[host_id]["permits"][hp]
        old = permit["admission"]
        old["checked"] = time.monotonic() - product.FRESH_SECONDS - 1
        original_alive, replaced = host._admission_alive, []
        def during_old_check(selected_host, selected_permit, admission):
            if admission is old and not replaced:
                replaced.append(True)
                reply, check = host._control(hp, "open", {"roomId": host_id, "worldSessionId": WORLD,
                    "permissionId": permit["id"], "attemptId": "4" * 32})
                self.assertEqual(reply["status"], "ready")
                self.assertTrue(check())
                return False
            return original_alive(selected_host, selected_permit, admission)
        with patch.object(host, "_admission_alive", side_effect=during_old_check):
            _pulse(host)
        current = permit["admission"]
        self.assertEqual(replaced, [True])
        self.assertIsNot(current, old)
        self.assertTrue(old["handle"].closed)
        self.assertFalse(current["handle"].closed)
        self.assertTrue(host._admission_alive(host._hosts[host_id], permit, current))

    def test_monitor_cannot_revoke_a_new_permission_after_checking_the_old_one(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, _, _ = self.open(host, guest, gp)
        old = host._hosts[host_id]["permits"][hp]
        old_handle = old["admission"]["handle"]
        original_alive, replaced = host._permit_alive, []
        def during_old_check(selected_host, permit):
            if permit is old and not replaced:
                replaced.append(True)
                host.revoke(host_id, GUEST_ALIAS)
                host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
                fresh = host._hosts[host_id]["permits"][hp]
                reply, check = host._control(hp, "open", {"roomId": host_id, "worldSessionId": WORLD,
                    "permissionId": fresh["id"], "attemptId": "4" * 32})
                self.assertEqual(reply["status"], "ready")
                self.assertTrue(check())
                return False
            return original_alive(selected_host, permit)
        with patch.object(host, "_permit_alive", side_effect=during_old_check):
            _pulse(host)
        current = host._hosts[host_id]["permits"][hp]
        self.assertEqual(replaced, [True])
        self.assertIsNot(current, old)
        self.assertNotEqual(current["id"], old["id"])
        self.assertTrue(old_handle.closed)
        self.assertFalse(current["admission"]["handle"].closed)
        self.assertTrue(host._permit_alive(host._hosts[host_id], current))

    def test_closed_host_tunnel_cannot_renew_admission_and_requires_a_fresh_open(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, target_id, connection_id = self.open(host, guest, gp)
        permit = host._hosts[host_id]["permits"][hp]
        admission = permit["admission"]
        old_handle, checked = admission["handle"], admission["checked"]
        old_handle.closed = True
        reply, check = host._control(hp, "check", guest._connections[connection_id]["binding"])
        self.assertEqual(reply, {"status": "unavailable"})
        self.assertTrue(check())
        self.assertEqual(admission["checked"], checked)
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertFalse(guest._connections[connection_id]["active"])
        self.assertTrue(guest._connections[connection_id]["handle"].closed)
        _pulse(host)
        self.assertIsNone(permit["admission"])
        new_connection = guest.connect(target_id, GUEST_RUN)
        self.assertNotEqual(new_connection, connection_id)
        self.assertNotEqual(permit["admission"]["handle"].nonce, old_handle.nonce)

    def test_revocation_at_final_send_boundary_returns_no_usable_grant(self):
        host, guest, _, gp, _, _ = self.pair()
        host_id = host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        target = guest.cached_state()["rooms"][0]["id"]
        guest.exchange.after_reply = lambda operation, result: host.revoke(host_id, GUEST_ALIAS) if operation == "open" else None
        with self.assertRaises(ValueError):
            guest.connect(target, GUEST_RUN)
        self.assertTrue(all(handle.closed for handle in host.tunnels.handles))
        self.assertEqual(guest.tunnels.handles, [])

    def test_guest_world_change_during_remote_open_cannot_open_loopback(self):
        host, guest, _, gp, _, observer = self.pair()
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        target = guest.cached_state()["rooms"][0]["id"]
        guest.exchange.after_reply = lambda operation, result: observer.report.update(state="ready", worldSessionId="5" * 32, port=25570) if operation == "open" else None
        with self.assertRaises(ValueError):
            guest.connect(target, GUEST_RUN)
        self.assertEqual(guest.tunnels.handles, [])

    def test_same_steam_id_in_a_new_epoch_does_not_reuse_permission(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_id, _, _ = self.open(host, guest, gp)
        old_handle = host.tunnels.handles[0]
        host.exchange.transport.current.remove(hp)
        replacement = PeerHandle(hp.peer_id, hp.display_name, "e" * 32)
        host.exchange.transport.current.add(replacement)
        host.exchange.peers[GUEST_ALIAS] = replacement
        _pulse(host)
        self.assertTrue(old_handle.closed)
        reply, _ = host._control(replacement, "list", {"recipe": product.RECIPE})
        self.assertEqual(reply["rooms"], [])
        self.assertFalse(host._hosts[host_id]["permits"])

    def test_listener_is_rechecked_at_open_even_with_fresh_cached_world(self):
        host, guest, _, gp, _, _ = self.pair()
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        target = guest.cached_state()["rooms"][0]["id"]
        host.coordinator[(HOST_RUN, 25565)] = False
        with self.assertRaises(ValueError):
            guest.connect(target, GUEST_RUN)
        self.assertEqual(guest.tunnels.handles, [])
        self.assertEqual(host.tunnels.handles, [])

    def test_stale_target_never_starts_remote_admission(self):
        host, guest, _, gp, _, _ = self.pair()
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest._refresh_peer(HOST_ALIAS, gp)
        target = next(iter(guest._targets.values()))
        target["observed"] = time.monotonic() - product.FRESH_SECONDS - 1
        before = len(guest.exchange.requests)
        with self.assertRaises(ValueError):
            guest.connect(target["id"], GUEST_RUN)
        self.assertEqual(len(guest.exchange.requests), before)

    def test_discovery_churn_reclaims_targets_without_reusing_retired_ui_identity(self):
        host, guest, _, gp, _, _ = self.pair()
        seen = set()
        for _ in range(product.MAX_TARGETS + 3):
            host_id = host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
            guest._refresh_peer(HOST_ALIAS, gp)
            self.assertEqual(len(guest._targets), 1)
            current = guest.cached_state()["rooms"][0]["id"]
            self.assertNotIn(current, seen)
            seen.add(current)
            host.revoke(host_id, GUEST_ALIAS)
        self.assertGreater(len(seen), product.MAX_TARGETS)
        stale = next(identifier for identifier in seen if identifier != current)
        with self.assertRaises(ValueError):
            guest.connect(stale, GUEST_RUN)
        self.assertEqual(guest.tunnels.handles, [])

    def test_target_budget_does_not_drop_a_live_connection_or_adopt_an_extra_target(self):
        host, guest, _, gp, _, _ = self.pair()
        host_id, old_target, connection_id = self.open(host, guest, gp)
        connection = guest._connections[connection_id]
        host.revoke(host_id, GUEST_ALIAS)
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        # Keep the former target until its connection is closed; never grow
        # the target table just because discovery arrives before that cleanup.
        with patch.object(product, "MAX_TARGETS", 1), self.assertRaises(ValueError):
            guest._refresh_peer(HOST_ALIAS, gp)
        self.assertEqual(set(guest._targets), {old_target})
        self.assertIs(guest._targets[old_target], connection["target"])
        self.assertFalse(connection["target"]["active"])
        self.assertTrue(connection["active"])
        _pulse(guest)
        self.assertFalse(connection["active"])
        self.assertTrue(connection["handle"].closed)
        self.assertEqual(guest._targets, {})
        guest._refresh_peer(HOST_ALIAS, gp)
        self.assertEqual(len(guest._targets), 1)
        self.assertNotIn(old_target, guest._targets)

    def test_closed_low_level_tunnel_does_not_trap_the_run_in_an_active_operation(self):
        host, guest, _, gp, _, _ = self.pair()
        _, target, connection_id = self.open(host, guest, gp)
        old_handle = guest._connections[connection_id]["handle"]
        old_handle.closed = True
        _pulse(guest)
        row = guest.cached_state()["connections"][0]
        self.assertEqual(row["phase"], "closed")
        self.assertIsNone(row["address"])
        self.assertNotEqual(guest.connect(target, GUEST_RUN), connection_id)

    def test_process_end_revokes_only_its_world_and_closes_observer(self):
        host, guest, _, gp, observer, _ = self.pair()
        self.open(host, guest, gp)
        another = self.owned_run(host, "6" * 32, "menu")
        host.process_ended(HOST_RUN)
        self.assertTrue(observer.closed)
        self.assertFalse(another.closed)
        self.assertTrue(host.tunnels.handles[0].closed)
        self.assertEqual(host.cached_state()["hosts"], [])
        self.assertEqual([row["runId"] for row in host.cached_state()["runs"]], ["6" * 32])

    def test_waiting_observer_does_not_mean_main_menu_or_ready_to_join(self):
        service = self.service()
        observer = self.owned_run(service, GUEST_RUN, "waiting-game")
        self.assertEqual(service.cached_state()["runs"][0]["state"], "waiting")
        self.assertFalse(service.cached_state()["runs"][0]["canJoin"])
        observer.report.update(state="open-lan-required", worldSessionId=WORLD, port=None)
        service._read_run(GUEST_RUN)
        self.assertFalse(service.cached_state()["runs"][0]["canHost"])
        self.assertFalse(service.cached_state()["runs"][0]["canJoin"])

    def test_unsupported_product_rejects_actions_without_starting_network(self):
        service = self.service(support=False)
        for callback in (service.refresh, lambda: service.grant(HOST_RUN, WORLD, GUEST_ALIAS),
                         lambda: service.connect("9" * 32, GUEST_RUN)):
            with self.assertRaises(ValueError):
                callback()
        self.assertEqual(service.exchange.refresh_calls, 0)
        self.assertEqual(service.exchange.requests, [])

    def test_opposite_open_requests_do_not_hold_each_others_host_control_lock(self):
        host, guest, hp, gp, _, _ = self.pair()
        host_guest = "6" * 32
        guest_host, guest_world = "7" * 32, "8" * 32
        self.owned_run(host, host_guest, "menu")
        self.owned_run(guest, guest_host, "ready", guest_world, 25566)
        host.grant(HOST_RUN, WORLD, GUEST_ALIAS)
        guest.grant(guest_host, guest_world, HOST_ALIAS)
        host._refresh_peer(GUEST_ALIAS, hp); guest._refresh_peer(HOST_ALIAS, gp)
        targets = [host.cached_state()["rooms"][0]["id"], guest.cached_state()["rooms"][0]["id"]]
        barrier = threading.Barrier(2)
        def together(operation, value):
            if operation == "open":
                barrier.wait(timeout=2)
        host.exchange.before_request = guest.exchange.before_request = together
        results, errors = [], []
        def connect(service, target, run):
            try:
                results.append(service.connect(target, run))
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=connect, args=arguments, daemon=True) for arguments in
                   ((host, targets[0], host_guest), (guest, targets[1], GUEST_RUN))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3)
        self.assertFalse(any(thread.is_alive() for thread in threads), "Opposite opens deadlocked")
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)


if __name__ == "__main__":
    unittest.main()
