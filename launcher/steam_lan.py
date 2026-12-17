"""Development Steam for releases without a matching e4steam file.

Use Minecraft's LAN browser and integrated server. Supported clients
report publication from their own game thread. Without a chat binding, use
the local JVM's announcement. Both routes require ownership of the actual listener.
"""
from __future__ import annotations

from functools import lru_cache
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import threading
import time

from . import e4steam, product, sessions
from .steam_bridge_endpoint import GameEndpoint
from .store import FALLBACK_VERSIONS

_GROUP = "224.0.2.60"
_BROWSER = 4445
_LAN = re.compile(rb"\[MOTD\].{0,1024}\[/MOTD\]\[AD\]([1-9][0-9]{0,4})\[/AD\]", re.DOTALL)
# Java 1.3.1–1.5.2 puts the full address in AD. From 1.6.1 onwards
# the receiving game adds the source IP itself and expects only a port.
_FULL_ADDRESS = frozenset({"1.3.1", "1.3.2", "1.4.2", "1.4.4", "1.4.5",
                           "1.4.6", "1.4.7", "1.5.1", "1.5.2"})
_OLD_LAN = re.compile(rb"\[MOTD\].{0,1024}\[/MOTD\]\[AD\]([0-9.:]{7,15}):([1-9][0-9]{0,4})\[/AD\]", re.DOTALL)
_LOADERS = frozenset({"vanilla", "fabric", "quilt", "forge", "neoforge"})
_RELEASES = frozenset(v for v in FALLBACK_VERSIONS if tuple(map(int, v.split("."))) >= (1, 3, 1))
_LEASE = 6.0


def _platform():
    from .steam_room_provider import _supported
    return _supported()


@lru_cache(maxsize=1)
def _published():
    entries = json.loads(Path(__file__).with_name("loader_catalog.json").read_bytes())["providers"]
    return {name: frozenset(row["versions"]) for name, row in entries.items()}


def eligible(version, loader):
    """A routing decision, not a two-machine acceptance record."""
    return (product.friends_paused() and isinstance(version, str) and isinstance(loader, str)
            and version in _RELEASES and loader in _LOADERS
            and not e4steam.support(version, loader) and _platform()
            and (loader == "vanilla" or version in _published()[loader]))


def quilt_bridge(version, loader):
    if version != "1.17" or loader != "quilt":
        return False
    from . import quilt_lan
    return quilt_lan.supported(version, loader) and _platform()


def _ports(data, family, pid):
    """Windows UDP_TABLE_OWNER_PID, with network-byte-order ports."""
    if family not in (2, 23) or len(data) < 4:
        raise ValueError("Invalid UDP table")
    stride = 12 if family == 2 else 28
    count = struct.unpack_from("<I", data)[0]
    if count > (len(data) - 4) // stride:
        raise ValueError("Truncated UDP table")
    own, others = set(), set()
    for index in range(count):
        offset = 4 + (index + 1) * stride - 8
        port = struct.unpack_from("!H", data, offset)[0]
        owner = struct.unpack_from("<I", data, offset + 4)[0]
        (own if owner == pid else others).add(port)
    return own, others


def _udp_ports(pid):
    import ctypes
    from ctypes import wintypes
    query = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedUdpTable
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                      wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    query.restype = wintypes.DWORD
    own, others = set(), set()
    for family in (2, 23):
        size = wintypes.DWORD(0)
        for _ in range(4):
            if size.value > 4 * 1024**2:
                raise ValueError("Oversized UDP table")
            buffer = ctypes.create_string_buffer(size.value) if size.value else None
            status = query(buffer, ctypes.byref(size), False, family, 1, 0)
            if status == 122:
                continue
            if status or buffer is None:
                raise OSError("UDP ownership is unavailable")
            found, other = _ports(buffer.raw, family, pid)
            own.update(found)
            others.update(other)
            break
        else:
            raise OSError("UDP table changed")
    # A guest can share 4445 with another LAN browser. For a host, ambiguous
    # source socket ownership is never accepted as evidence of publication.
    return own - others, _BROWSER in own


def _local(address):
    try:
        ip = ipaddress.IPv4Address(address)
        if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((address, 0))
        return True
    except (OSError, ValueError):
        return False


def _receiver():
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        receiver.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        receiver.bind(("", _BROWSER))
        receiver.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                            socket.inet_aton(_GROUP) + socket.inet_aton("0.0.0.0"))
        receiver.setblocking(False)
        return receiver
    except BaseException:
        receiver.close()
        raise


class _World:
    def __init__(self, endpoint, source, now):
        self.endpoint, self.port = endpoint, endpoint.port
        self.source, self.last_seen = source, now
        self.revoked = threading.Event()

    def valid(self):
        if (self.revoked.is_set() or time.monotonic() - self.last_seen > _LEASE
                or not self.endpoint.valid()):
            self.revoked.set()
            return False
        return not self.revoked.is_set()

    def close(self):
        self.revoked.set()


class _Discovery:
    def __init__(self, coordinator, run_id, identity, version=None, channel=None):
        self.coordinator, self.run_id, self.identity = coordinator, run_id, identity
        self.full_address = version in _FULL_ADDRESS
        self.receiver = self.world = None
        self.browsing = False
        self.private_browser = False
        self.channel = channel
        self.menu = None
        self.title = False
        self.attached = False

    def _forget(self):
        if self.world is not None:
            self.world.close()
            self.world = None

    def close(self):
        self._forget()
        self.menu = None
        self.title = self.browsing = False
        if self.receiver:
            self.receiver.close()
            self.receiver = None

    def update(self):
        if sessions.process_identity(self.identity["pid"]) != self.identity:
            raise ProcessLookupError("The game session ended")
        if self.channel is not None:
            # Once the client hook is running, never fall back to a stale
            # multicast packet after the user closes this world.
            if not self.attached and self.channel.ready():
                self.close()
                self.attached = True
            if self.attached:
                self._client_update()
                return
            # Before the chat binding is ready, a verified game announcement
            # can already authorize hosting. Never wait for a desktop prompt.
        ports, browsing = _udp_ports(self.identity["pid"])
        if browsing or not ports:
            # Never take UDP unicast packets away from the active LAN browser.
            self.close()
            self.browsing = browsing
            return
        self.browsing = False
        if self.world and (self.world.source not in ports or not self.world.valid()):
            self._forget()
        if self.receiver is None:
            self.receiver = _receiver()
        for _ in range(32):
            try:
                raw, (address, source) = self.receiver.recvfrom(2048)
            except BlockingIOError:
                break
            except OSError as exc:
                if getattr(exc, "winerror", 0) == 10040:  # oversized LAN packet
                    continue
                raise
            match = (_OLD_LAN if self.full_address else _LAN).fullmatch(raw)
            if (not match or source not in ports or raw.count(b"[AD]") != 1
                    or raw.count(b"[/MOTD]") != 1 or not _local(address)):
                continue
            # The AD address is never a destination. A bind-all marker, loopback
            # or the exact local UDP source may describe the same local server.
            # GameEndpoint must still prove JVM ownership of a loopback listener.
            if self.full_address and match[1] not in (
                    b"0.0.0.0", b"0:0:0:0:0:0:0:0", b"127.0.0.1", address.encode("ascii")):
                continue
            port = int(match[2 if self.full_address else 1])
            if not 1 <= port <= 65535:
                continue
            now = time.monotonic()
            if self.world is not None:
                if (source, port) == (self.world.source, self.world.port) and self.world.valid():
                    self.world.last_seen = now
                continue
            try:
                endpoint = GameEndpoint(self.coordinator, self.run_id, port)
            except ValueError:
                continue
            self.world = _World(endpoint, source, now)

    def _client_update(self):
        published = self.channel.world()
        self.menu = None
        self.browsing = self.title = False
        if not published:
            self._forget()
            self.title = self.channel.title()
            self.menu = self.channel.menu()
            if self.private_browser:
                # Only the title and the actual multiplayer screen publish a
                # menu nonce. The in-process 1.8 list needs no multicast socket.
                self.browsing = bool(self.menu and not self.title)
            elif not self.title:
                _, self.browsing = _udp_ports(self.identity["pid"])
            return
        port, nonce = published
        now = time.monotonic()
        if self.world is not None:
            if (self.world.port, self.world.source) == published and self.world.valid():
                self.world.last_seen = now
                return
            self._forget()
        endpoint = GameEndpoint(self.coordinator, self.run_id, port)
        self.world = _World(endpoint, nonce, now)


_REASONS = {
    "steam-client-not-running": ("Steam не ответил лаунчеру. Запусти оба приложения с одинаковыми правами.",
                                 "Steam did not respond. Run both apps with the same permissions."),
    "login-required": ("Steam ещё не подтвердил вход в сеть.", "Steam is not signed in online yet."),
    "helper-busy": ("Соединение Steam занято другим окном игры.", "Another game window is using Steam."),
    "helper-missing": ("Компонент Steam не найден. Переустанови Development.",
                       "Steam component missing. Reinstall Development."),
    "integrity-error": ("Не удалось подтвердить файлы или ответ компонента Steam.",
                        "Could not verify the Steam component or its response."),
    "initialization-failed": ("Не удалось подключить Steam API. Проверь, что оба приложения запущены с одинаковыми правами.",
                              "Could not initialize Steam. Run both apps with the same permissions."),
    "unsupported-platform": ("Компонент Steam требует Windows x64.", "Steam integration requires Windows x64."),
    "disconnected": ("Связь с компонентом Steam прервалась.", "Connection to the Steam component was lost."),
}


class _PlayPriority:
    """Idle menus yield the single Steam helper to a game using Multiplayer.

    The shared marker lives only as long as an active worker's handle. It
    grants no authority, takes no mutex ownership and cannot disconnect a
    running host or a connected guest.
    """
    _name = r"Local\BlockHarbor.Development.SteamLan.Active.480"
    _helper = r"Local\BlockHarbor.Development.SteamRoom.480"

    def __init__(self):
        self.kernel = self.handle = None
        self.next_poll = 0
        self.busy = False
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            try:
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
                kernel.CreateMutexW.restype = wintypes.HANDLE
                kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
                kernel.OpenMutexW.restype = wintypes.HANDLE
                kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel.CloseHandle.restype = wintypes.BOOL
                self.kernel = kernel
            except (AttributeError, OSError):
                pass  # The helper itself still enforces its single instance.

    def _exists(self, name):
        if self.kernel is None:
            return False
        handle = self.kernel.OpenMutexW(0x00100000, False, name)  # SYNCHRONIZE
        if not handle:
            return False
        self.kernel.CloseHandle(handle)
        return True

    def helper_busy(self):
        return self._exists(self._helper)

    def yield_idle(self, active, now):
        if self.kernel is None:
            return False
        if active:
            if not self.handle:
                self.handle = self.kernel.CreateMutexW(None, False, self._name)
            return False
        self.close()
        if now >= self.next_poll:
            self.next_poll = now + 0.5
            self.busy = self._exists(self._name)
        return self.busy

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
            self.next_poll = 0


class GameLan:
    """One optional background worker, scoped to the launcher's owned JVM."""
    def __init__(self, coordinator, run_id, version, identity, language, notify, *, channel=None, report=None,
                 sync=None, legacy_restart=None, legacy_resume=None):
        self.report = report
        self.sync = sync
        self.discovery = _Discovery(coordinator, run_id, identity, version, channel)
        self.version, self.language, self.notify = version, language, notify
        self.legacy = None
        if (channel is not None and version == "1.8" and sync is None and product.profile().development
                and (legacy_restart or legacy_resume
                     or isinstance(getattr(channel, "argument", None), str)
                     and channel.argument.endswith(("=1.8", "=1.8.9")))):
            from .steam_legacy18 import Legacy18
            self.discovery.private_browser = True
            self.legacy = Legacy18(self.discovery, notify, legacy_restart, legacy_resume)
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._run, name="bh-game-lan", daemon=True)

    def start(self):
        self.worker.start()
        return self

    def close(self, timeout=0):
        self.stop.set()
        if self.worker.ident is not None:
            self.worker.join(max(0, timeout))

    def _warn(self, reason, attempts, hosting, detail):
        if self.stop.is_set():
            return
        message = _REASONS[reason][0 if self.language == "ru" else 1]
        if self.report:
            try:
                self.report(reason, message, attempts, hosting, detail)
            except Exception:
                pass  # An unavailable history must not interrupt recovery.
        try:
            self.notify(message, "warning")
        except Exception:
            pass

    def _run(self):
        from .steam_lan_link import SteamLanLink
        from .lan_chat import Invites
        link = None
        observer = self.discovery
        channel = observer.channel
        # The Development mod handoff is optional. Other launchers continue to
        # expose tunnels solely as targets for explicit Steam invitations.
        sync = self.sync
        legacy = self.legacy
        flow = sync or legacy
        if flow:
            from .friend_world_title import Title
            title = Title()
        invitations = Invites(self.language, self.version)
        next_check = next_ui = retry = 0
        attempts = 0
        priority = _PlayPriority()
        warm_until = 0
        active_world = None
        previous_browser = False
        next_report = 0
        tried_background = False
        last_browser = float("-inf")
        guest_active = False
        try:
            while not self.stop.is_set():
                now = time.monotonic()
                if now >= next_check:
                    try:
                        observer.update()
                    except ProcessLookupError:
                        break
                    except (OSError, ValueError):
                        # Fail closed, even for a transient interface change.
                        observer.close()
                        observer.browsing = False
                    next_check = now + (0.5 if observer.world or observer.browsing or observer.attached else 1.0)
                world = observer.world
                # Opening the owned integrated server to LAN is the player's
                # action on every loader. No separate desktop consent window.
                if observer.browsing:
                    last_browser = now
                elif observer.title or world is not None:
                    last_browser = float("-inf")
                    guest_active = False
                host = world if world is not None and not world.revoked.is_set() else None
                if flow and not host and active_world is not None:
                    title.close()
                # Keep manual discovery independent from one explicitly accepted
                # Steam invitation, even while Minecraft changes screens.
                joining = link is not None and link.joining()
                browsing = observer.browsing or (link is not None and not observer.title and not joining
                                                 and (guest_active or now - last_browser < 15))
                # Keep the verified SDK session warm across title → world
                # loading. No world or discovery is exposed during this gap.
                if observer.title:
                    warm_until = now + 90
                active = host is not None or browsing or joining
                world_key = (host.port, host.source) if host else None
                if world_key != active_world or (observer.browsing and not previous_browser):
                    retry = attempts = 0  # an earlier menu failure must not delay Open to LAN
                    active_world = world_key
                previous_browser = observer.browsing
                warm = channel is not None and observer.attached and link is not None and now < warm_until
                requested = host is not None or (world is None and (observer.title or observer.menu or browsing or joining or warm))
                if priority.yield_idle(active, now):
                    requested = False
                if channel and not host:
                    channel.clear()
                if not requested:
                    if link is not None:
                        invitations.close()
                        if channel:
                            channel.cancel_join()
                        if flow:
                            flow.disconnect()
                            title.close()
                        link.close()
                        link = None
                    guest_active = False
                    retry = attempts = 0
                    last_browser = float("-inf")
                    self.stop.wait(0.2)
                    continue
                if link is None and now < retry:
                    self.stop.wait(0.2)
                    continue
                try:
                    if link is None:
                        if priority.helper_busy():
                            raise OSError("Another window owns the helper")
                        link = SteamLanLink(self.version)
                        link.skins = getattr(channel, "skins", None)
                        if flow:
                            flow.attach(link)
                        if not link.start():
                            raise OSError("Steam was not ready")
                        next_check = 0
                        continue  # recheck process, UDP socket and world after blocking startup
                    if flow and host and now >= next_ui:
                        link.title = title.read(observer)
                    entries = link.tick(host, listening=observer.menu or False, discover=browsing)
                    if legacy:
                        legacy.step(link, entries, now)
                    if sync:
                        sync.step(link, observer, entries, now)
                        if sync.transfer is not None:
                            # Play now owns the transfer's cancellation. The
                            # old JVM and its observer will go away during it.
                            sync.transfer.drain(link)
                            return
                    if channel and link.joining():
                        link.dispatch(channel)
                    elif channel and joining:
                        channel.cancel_join()
                    attempts = 0
                    guest_active = link.guest_connected()
                    if now >= next_ui:
                        next_ui = now + 0.15
                        try:
                            if channel:
                                channel.publish(host, self.language, True)
                            clicked = bool(channel and host and channel.clicked(host))
                            invitations.poll(link, host, clicked)
                        except (OSError, ValueError, RuntimeError):
                            invitations.close()  # Optional UI cannot tear down the transport.
                except (ValueError, OSError, RuntimeError):
                    invitations.close()
                    if channel:
                        channel.cancel_join()
                    reason = link.failure_reason() if link is not None else "helper-busy"
                    detail = link.failure_detail() if link is not None else ""
                    if reason not in _REASONS:
                        reason = "initialization-failed"
                    if link is not None:
                        if flow:
                            flow.disconnect()
                            title.close()
                        link.close()
                        link = None
                    attempts += 1
                    if not tried_background and reason in {
                            "steam-client-not-running", "initialization-failed"}:
                        # Same process/registry guard as launcher startup. No
                        # additional Steam instance or foreground activation.
                        from . import friends
                        tried_background = True
                        try:
                            friends.start_background()
                        except (OSError, ValueError, RuntimeError):
                            pass
                    failed = (attempts >= 5 or time.monotonic() - now >= 8
                              or reason in {"helper-missing", "unsupported-platform"})
                    if channel and host:
                        try:
                            if failed:
                                channel.publish(host, self.language, False, reason=reason)
                            else:
                                channel.clear()
                        except (OSError, ValueError):
                            pass
                    now = time.monotonic()
                    if failed and active and now >= next_report:
                        self._warn(reason, attempts, host is not None, detail)
                        next_report = now + 120
                    retry = now + (0.5, 1, 2, 4, 6, 10)[min(attempts - 1, 5)]
                    next_check = 0
                self.stop.wait(0.05 if not active else 0.01)
        finally:
            priority.close()
            if flow:
                flow.disconnect()
                title.close()
            invitations.close()
            if channel:
                channel.clear()
                channel.cancel_join()
            observer.close()
            if link is not None:
                link.close()


def attach(coordinator, run_id, profile, language, notify, *, channel=None, report=None, sync=None,
           legacy_restart=None, legacy_resume=None):
    version, loader = profile.get("version"), profile.get("loader")
    if not eligible(version, loader) and not (channel is not None and quilt_bridge(version, loader)):
        return None
    with coordinator.record_lock:
        row = coordinator.claims.get(run_id)
        if coordinator.closed or not row or row.get("stage") != "game":
            return None
        identity = dict(row.get("process") or {})
    if type(identity.get("pid")) is not int or identity.get("birth") in (None, "unknown", ""):
        return None
    options = {}
    if loader == "vanilla" and version == "1.8" and (legacy_restart or legacy_resume):
        options.update(legacy_restart=legacy_restart, legacy_resume=legacy_resume)
    return GameLan(coordinator, run_id, version, identity, language, notify,
                   channel=channel, report=report, sync=sync, **options).start()
