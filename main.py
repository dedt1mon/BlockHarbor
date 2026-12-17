"""BlockHarbor desktop launcher. Its UI is served exclusively on loopback."""

from __future__ import annotations

import argparse
import hmac
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from launcher import (
    aliases,
    build_archive,
    build_queue,
    builtin_mods,
    cards,
    catalog_batch,
    catalog_search,
    catalog_sources,
    compatibility,
    distances,
    e4steam,
    features,
    file_exports,
    friends,
    game_runs,
    lifecycle,
    localization,
    loader_catalog,
    modrinth,
    platforms,
    privacy,
    product,
    preparation,
    profile_autosave,
    room_bridge,
    skin_sync,
    skin_network,
    skins,
    steam_network,
    steam_lan,
    staging,
    system_messages,
    uninstall,
    version_ids,
)
from launcher.memory import automatic_heap
from launcher.sessions import SessionBusy, SessionCoordinator, StartupCancelled, WindowStore
from launcher.store import (
    FALLBACK_VERSIONS,
    KINDS,
    MAX_ADDON,
    Store,
    input_profile,
    require_idle_files,
)
from launcher.window import DesktopWindow
from launcher.version import VERSION
from launcher.build_care import BuildCare
from launcher import build_errors, missing_mods
from launcher.diagnostics import SessionMetrics, analyze, report_text
from launcher import run_composition_diagnostics
from launcher.experience import Experience
from launcher.performance_profiles import PerformanceProfiles
from launcher.play_activity import PlayActivity
from launcher.transfers import TransferManager
from launcher.updates import UpdateService, version_key
from launcher.pack_hub import PackHub
from launcher.community_catalog import CommunityCatalog, CatalogError as CommunityCatalogError
from launcher.shared_builds import SharedBuilds
from launcher.run_snapshots import RunSnapshots
from launcher.run_world_observation import WorldObservations

HERE = Path(__file__).resolve().parent
STATIC = {
    "/": "index.html",
    "/i18n-core.js": "i18n-core.js",
    "/i18n-extra.js": "i18n-extra.js",
    "/i18n.js": "i18n.js",
    "/app.js": "app.js",
    "/room-capabilities.js": "room-capabilities.js",
    "/room-tcp.js": "room-tcp.js",
    "/friend-connect.js": "friend-connect.js",
    "/room-tcp.css": "room-tcp.css",
    "/catalog.js": "catalog.js",
    "/batch-install.js": "batch-install.js",
    "/compatibility.js": "compatibility.js",
    "/selection.js": "selection.js",
    "/selection.css": "selection.css",
    "/build-title.js": "build-title.js",
    "/catalog-filters.js": "catalog-filters.js",
    "/style.css": "style.css",
    "/island.js": "island.js",
    "/seasons.js": "seasons.js",
    "/harbor-art.js": "harbor-art.js",
    "/seasons.css": "seasons.css",
    "/window.js": "window.js",
    "/desktop.js": "desktop.js",
    "/desktop.css": "desktop.css",
    "/icon.png": "icon.png",
    "/icon.svg": "icon.svg",
    "/experience.js": "experience.js",
    "/appearance.js": "appearance.js",
    "/settings-autosave.js": "settings-autosave.js",
    "/profile-autosave.js": "profile-autosave.js",
    "/rtl.css": "rtl.css",
    "/experience.css": "experience.css",
    "/build-care.js": "build-care.js",
    "/build-care.css": "build-care.css",
    "/updates.js": "updates.js",
    "/updates.css": "updates.css",
    "/download-progress.js": "download-progress.js",
    "/download-arrival.js": "download-arrival.js",
    "/play-activity.js": "play-activity.js",
    "/play-activity.css": "play-activity.css",
    "/download-progress.css": "download-progress.css",
    "/pack-hub.js": "pack-hub.js",
    "/pack-hub.css": "pack-hub.css",
    "/catalog-ux.css": "catalog-ux.css",
    "/build-import.js": "build-import.js",
    "/build-import.css": "build-import.css",
    "/datapacks.js": "datapacks.js",
    "/datapacks.css": "datapacks.css",
}
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def default_root():
    return platforms.data_root()


def launcher_html(payload, opening_appearance=None):
    """Render packaged product identity before the browser's title handshake."""
    if not product.profile().development:
        return payload
    text = payload.decode("utf-8")
    if opening_appearance is not None:
        # Provide the same resolved color inputs as /api/state on first paint,
        # without a second settings query, inline CSS or inline scripts.
        prefs = Experience.resolve_preferences(opening_appearance)
        palette = {k: prefs[k] for k in ("theme", "accent", "themeColor", "surfaceColor",
                   "textColor", "accentColor", "season", "detailColors", "scale") if k in prefs}
        encoded = escape(json.dumps(palette, separators=(",", ":")), quote=True)
        text = text.replace('<html lang="ru">', '<html lang="ru" data-opening-palette="' + encoded + '">')
    name = escape(product.profile().display_name)
    text = text.replace("<body>", '<body data-build-profile="development">')
    text = text.replace("<title>BlockHarbor</title>", "<title>" + name + "</title>")
    text = text.replace('<span class="window-name">BlockHarbor</span>',
                        '<span class="window-name">' + name + '</span>')
    # Keep the native window identity, but keep the navigation free of branding.
    text = text.replace("<head>", '<head><meta name="blockharbor-build" content="' +
                        escape(product.build_id()) + '">')
    return text.encode("utf-8")


ROOM_EXCHANGE_ACTIONS = frozenset({
    "roomExchangeRefresh", "roomExchangePreviewHost", "roomExchangeGrant", "roomExchangeRevoke",
    "roomExchangeGetOffer", "roomExchangeAccept", "roomExchangeReceive", "roomExchangeResume",
    "roomExchangeCancel", "roomExchangeSearch", "roomExchangePrepare",
    "roomExchangeConnect", "roomExchangeInvite",
})
ROOM_JOIN_ACTIONS = frozenset({"roomJoinRefresh", "roomJoinGrant", "roomJoinRevoke", "roomJoinStart", "roomJoinCancel"})
ROOM_APPEARANCE_ACTIONS = frozenset({"roomAppearanceRefresh", "roomAppearanceSelect", "roomAppearanceSharing", "roomAppearanceMakeMain"})
ROOM_TCP_ACTIONS = frozenset({"roomTcpRefresh", "roomTcpGrant", "roomTcpRevoke", "roomTcpClose", "roomTcpConnect", "roomTcpDisconnect"})


class StarterAlreadyPrepared(Exception):
    """Another window committed the same deferred request."""


def _steam_start_enabled(settings):
    # Preserve explicit stable choices on upgrade. Default to a quiet start
    # only on the packaged 3.0.0 Windows release or Development.
    default = "1" if product.game_features_enabled() else "0"
    return product.profile().development or settings.get("steamAutoStart", default) == "1"


class App:
    def __init__(self, root):
        # Share one canonical data root with every owner. A relative path or
        # Windows 8.3 alias must not look like a redirected build later on.
        root = platforms.validate_data_root(root)
        self.scope = lifecycle.CancellationScope()
        self.closing = self.scope.event
        self.lifecycle_lock = threading.RLock()
        self.closed = threading.Event()
        self.cleanup_started = False
        self.cleanup_thread = None
        self.close_reason = None
        self.uninstall_pending = False
        # A fresh bootstrap passes this only to its own Python child. Consuming
        # it here prevents a later window from replaying an inherited result.
        self.bootstrap_prepared = os.environ.pop("BLOCKHARBOR_BOOTSTRAP_PREPARED", "") == "1"
        self.workers = set()
        self.timers = set()
        self.page = ""
        self.page_close = None
        self.shutdown = None
        self.coordinator = SessionCoordinator(root)
        try:
            self._initialize(root)
            # Opening another window must remain possible during long downloads.
            # Defer filesystem recovery until the current owner releases its lock.
            try:
                with self.coordinator.operation():
                    pass
            except SessionBusy:
                pass
        except BaseException:
            self.close()
            raise

    def _initialize(self, root):
        # Optional provider credentials belong only to this launcher process,
        # never to Minecraft/Java or any other child. Keep the keyless startup
        # path free of provider imports and credential storage work.
        if "BLOCKHARBOR_CURSEFORGE_API_KEY" in os.environ:
            from launcher import curseforge
            curseforge.capture_environment_key()
        fresh_data = not (Path(root) / "settings.sqlite3").exists()
        coordinator = getattr(self, "coordinator", None)
        self.store = WindowStore(root, recover=False, player_slot=coordinator.slot if coordinator else 1)
        privacy.consume_installer_preferences(self.store)
        localization.consume_installer_preferences(self.store)
        skin_network.initialize_identity(self.store)
        if fresh_data:
            self.store.set("starterPending", "1")
        self.window = DesktopWindow(root, namespace="window-" + str(self.coordinator.slot))
        if product.profile().development and sys.platform == "win32":
            self.window.appearance_source = lambda: self.store.opening_appearance
        # Versions before 1.1 used Microsoft Launcher for the default mode.
        if self.store.get("mode") in ("official", "alias"):
            self.store.set("mode", "local")
        self.downloads = build_archive.Downloads()
        self.token = secrets.token_urlsafe(32)
        self.account = None
        self.auth_generation = 0
        self.lock = threading.RLock()
        self.settings_save_lock = threading.RLock()
        self.settings_save_sessions = {}
        self.profile_autosave = profile_autosave.ProfileAutosave(self)
        self.local_imports = missing_mods.LocalImports()
        self.catalog_lock = threading.Lock()
        self.catalog_search = catalog_search.SearchService(self.scope)
        self.jobs_lock = threading.Lock()
        self.selection_lock = threading.RLock()
        self.builds = build_queue.BuildQueue(self.later, self._publish_build)
        self.job = {"id": "", "busy": False, "message": "", "ok": True}
        self.catalog_scope = None
        self.last_seen = time.monotonic()
        self.child = None
        self.games = {}
        self.launch_runs = {}  # Run identity -> logical build, isolated folder and slot.
        # Local execution still owns the per-process files, recovery and capture
        # used by simultaneous players. Expose them to rooms only when enabled.
        self.execution_snapshots = RunSnapshots(root) if product.local_execution_enabled() else None
        self.run_snapshots = self.execution_snapshots if product.room_features_enabled() else None
        self.world_observations = WorldObservations(root) if self.run_snapshots is not None else None
        self.run_candidate_search = None  # One window-local completed search; never a browser-supplied manifest.
        self.room_candidate_search = None  # A separate authority for an accepted remote target.
        self.room_exchange = None
        self.room_join = None
        self.room_appearance = None
        self.room_tcp = None
        self.room_exchange_lock = threading.RLock()
        self.snapshot_copies = None
        self.snapshot_preparation = None
        self.guest_preparations = None
        if self.execution_snapshots is not None:
            from launcher import execution_lifecycle
            self.coordinator.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
        if self.run_snapshots is not None:
            from launcher.run_copy_recovery import SnapshotCopies
            from launcher.run_preparation import SnapshotPreparation
            from launcher.run_guest_preparation import GuestPreparations
            self.snapshot_copies = SnapshotCopies(self.store, busy=self._snapshot_preparation_busy)
            self.snapshot_preparation = SnapshotPreparation(self.store)
            self.guest_preparations = GuestPreparations(self.store)
        self.game_started_at = {}
        self.process_lock = threading.Lock()
        self.game_exit = None
        self.playing_id = ""
        self.playing_name = ""
        self.prism_launches = {}
        self.prism_games = {}
        self.prism_waiting = {}
        self.parked_for_game = False
        self.pending_world_backups = set()
        self.pending_execution_recovery = False
        self._execution_recovery_seen = frozenset()
        self._next_execution_recovery_check = 0.0
        self.shutdown = None
        self.experience = Experience(self.store, running=self.profile_running, coordinator=self.coordinator,
                                     on_skin_choice=self.apply_player_skin)
        self.play_activity = PlayActivity(self.store)
        self.transfers = TransferManager(self.store.root, namespace=self.coordinator.namespace)
        self.care = BuildCare(self.store, self.transfers, on_clone=self._clone_details, owner=self.coordinator.owner, recover=False)
        self.metrics = SessionMetrics(self.store)
        self.performance = PerformanceProfiles(self.store, self.care.before_change, self.metrics)
        self.packs = PackHub(self.store, self.transfers)
        self.community = CommunityCatalog(self.store, transfers=self.transfers)
        self.sharing = SharedBuilds(self.store, self.transfers, self.care.before_change, self.profile_running,
                                   commit_changes=self.care._transaction)
        self.updates = UpdateService(self.store, self.transfers, VERSION, can_install=self._can_update, request_shutdown=self._shutdown_for_update,
                                     namespace=self.coordinator.namespace, install_guard=self.coordinator.update_guard, handoff_metadata=self.coordinator.handoff,
                                     cancel_handoff=self.coordinator.cancel_update,
                                     managed_update=platforms.external_updates()
                                     if product.profile().development or platforms.flatpak() or sys.platform == "darwin" else None)
        self.features = (self.care, self.experience, self.performance, self.packs, self.sharing, self.community, self.updates)
        self.initial_recovery = False
        self.coordinator.recover = self._recover_shared_state

    def initialize_first_run(self):
        """Create metadata immediately; prepare built-in mods after the window opens."""
        with self.coordinator.operation(), self.store.connection() as db:
            pending = db.execute("SELECT value FROM settings WHERE key='starterPending'").fetchone()
            if not pending or pending[0] != "1":
                return
            if not db.execute("SELECT 1 FROM profiles LIMIT 1").fetchone():
                pid = self.store._create(db, "Моя сборка", "1.20.1", "forge")
                db.execute("REPLACE INTO settings VALUES ('starterComponentsPending', ?)", (pid,))
            db.execute("REPLACE INTO settings VALUES ('starterPending', '0')")

    @contextmanager
    def _publish_build(self, status):
        with self.coordinator.operation(wait=True, timeout=10, status=status):
            self.require_mutations_allowed()
            pid = status.row["profileId"]
            if pid:
                if self.store.get("starterComponentsPending") != pid:
                    raise StarterAlreadyPrepared()
                self.require_profile_idle(pid)
                profile = self.store.profile(pid)
                if (profile["version"], profile["loader"]) != (status.row["version"], status.row["loader"]):
                    raise ValueError("Настройки сборки изменились. Открой лаунчер заново.")
            with self.selection_lock:
                yield

    def start_starter_components_in_background(self):
        """One deferred attempt per desktop opening, with durable retry after failure."""
        def schedule():
            with self.lock:
                pid = self.store.get("starterComponentsPending")
                if not pid:
                    return
                profiles = {row["id"]: row for row in self.store.all()}
                if pid not in profiles:
                    try:
                        with self.coordinator.registry(), lifecycle.guard():
                            self.require_mutations_allowed()
                            self.coordinator._require_no_update()
                            with self.store.connection() as db:
                                db.execute("DELETE FROM settings WHERE key='starterComponentsPending' AND value=?", (pid,))
                    except (ValueError, lifecycle.OperationCancelled):
                        pass  # Keep the request until the next desktop opening.
                    return
                if self.profile_running(pid):
                    return

                profile = profiles[pid]

                def prepare(status):
                    try:
                        if self.store.get("starterComponentsPending") == pid:
                            builtin_mods.prepare(self.store.root, self.store.folder(pid),
                                                 profile["version"], profile["loader"], status=status)
                            status.commit()
                            with lifecycle.guard(), self.store.connection() as db:
                                db.execute("DELETE FROM settings WHERE key='starterComponentsPending' AND value=?", (pid,))
                    except StarterAlreadyPrepared:
                        pass
                    return {"ok": True, "message": "Встроенные компоненты начальной сборки готовы.", "profileId": pid}

                try:
                    self.require_mutations_allowed()
                    self.builds.submit(profile["name"], profile["version"], profile["loader"], prepare, profile=pid)
                except (ValueError, lifecycle.OperationCancelled):
                    pass  # Closing, updater handoff or another job can win startup.
        try:
            return self.later(0, schedule)
        except lifecycle.OperationCancelled:
            return None

    def start_steam(self):
        if not _steam_start_enabled(self.store):
            return
        try:
            friends.start_background()
        except OSError:
            with lifecycle.guard():
                self.experience.notify("Не удалось запустить Steam автоматически. Открой Steam вручную.", "warning")

    def start_steam_in_background(self):
        # Registry/process discovery is optional startup work. Use the existing
        # tracked timer/activity path so HTTP can serve the first page without
        # waiting for Windows, and X cancels any not-yet-committed Steam spawn.
        try:
            return self.later(0, self.start_steam)
        except lifecycle.OperationCancelled:
            return None

    def _recover_shared_state(self):
        # Another window could have crashed since this window was opened.
        # Run only after acquiring the cross-process operation lock.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store._recover_moves(db)
        if self.initial_recovery:
            self.care.recover_pending()
        else:
            self.care._recover()
            self.initial_recovery = True
        self.sharing.recover_staging()
        self.community.recover_staging()
        self.packs.recover_staging()
        staging.prune_abandoned(self.store.root, "catalog-")
        if self.execution_snapshots is not None:
            from launcher import execution_lifecycle
            execution_lifecycle.prune(self.store.root, on_config_outcome=self._configuration_outcome)
        if self.snapshot_copies is not None:
            pending = self.snapshot_copies.recover_pending()
            for item in pending["items"]:
                if not pending["busy"] and item["state"] in {"interrupted", "cancelling"}:
                    self.experience.notify(
                        system_messages.translate(
                            "Найдено незавершённое создание сборки. Доступные действия — в разделе «Друзья».",
                            localization.current(self.store),
                        ),
                        "info", event_key="run-snapshot-copy-recovery:" + item["id"],
                    )

    def _configuration_outcome(self, outcome):
        if outcome.get("kind") == "selected-config" and outcome.get("status") == "retained":
            self.experience.notify(
                system_messages.translate(
                    "Изменённые настройки запуска сохранены в папке сборки: .blockharbor-config-backups.",
                    localization.current(self.store),
                ),
                "info",
            )
        if outcome.get("status") == "conflict":
            self.experience.notify(
                "Сохранены разные варианты общих настроек NeoForge. "
                "Резервные копии находятся в папке сборки: .blockharbor-config-backups.",
                "warning",
            )

    def _signal_close(self, reason):
        with self.lifecycle_lock:
            if self.close_reason is not None:
                return False
            self.close_reason = reason if reason in {"user", "update"} else "user"
            for timer in self.timers:
                timer.cancel()
            self.timers.clear()
            self.page_close = None
        self.scope.cancel()
        for component in (getattr(self, "transfers", None), getattr(self, "updates", None)):
            owned = getattr(component, "scope", None)
            if isinstance(owned, lifecycle.CancellationScope):
                owned.cancel()
        return True

    def request_close(self, reason="user"):
        """Immediately stop accepting work; finish cleanup outside HTTP/monitor locks."""
        if not self._signal_close(reason):
            return False
        thread = threading.Thread(target=self.close, name="blockharbor-close", daemon=True)
        thread.start()
        return True

    def close(self, reason="user", timeout=6):
        """Idempotent shutdown of this window's work, leaving live games untouched."""
        self._signal_close(reason)
        with self.lifecycle_lock:
            first = not self.cleanup_started
            if first:
                self.cleanup_started = True
                self.cleanup_thread = threading.current_thread()
            same_thread = self.cleanup_thread is threading.current_thread()
        if not first:
            if not same_thread:
                self.closed.wait(max(0, timeout))
            return
        deadline = time.monotonic() + max(0, timeout)

        def remaining(limit):
            return min(limit, max(0, deadline - time.monotonic()))

        def cleanup(callback):
            try:
                callback()
            except Exception:
                # A vanished temporary directory or failed history write must
                # not skip cancellation of the remaining owned resources.
                pass

        try:
            if self.shutdown:
                # BaseServer.shutdown must run off its serve_forever thread and
                # must never block cleanup when startup failed before serving.
                threading.Thread(target=self.shutdown, name="blockharbor-http-stop", daemon=True).start()
            updates = getattr(self, "updates", None)
            if updates and hasattr(updates, "close"):
                cleanup(lambda: updates.close(reason=self.close_reason, timeout=remaining(2)))
            transfers = getattr(self, "transfers", None)
            if transfers:
                cleanup(lambda: transfers.close(timeout=0))
            metrics = getattr(self, "metrics", None)
            if metrics and hasattr(metrics, "close"):
                cleanup(lambda: metrics.close(timeout=remaining(0.5)))
            downloads = getattr(self, "downloads", None)
            if downloads:
                cleanup(downloads.close)
            for run in tuple(getattr(self, "launch_runs", {}).values()):
                if run.get("friendAdapter"):
                    cleanup(run["friendAdapter"].close)
                if run.get("steamLan"):
                    cleanup(lambda: run["steamLan"].close(timeout=remaining(0.5)))
            room_exchange = getattr(self, "room_exchange", None)
            room_join = getattr(self, "room_join", None)
            room_appearance = getattr(self, "room_appearance", None)
            room_tcp = getattr(self, "room_tcp", None)
            if room_tcp is not None:
                cleanup(lambda: room_tcp.close(timeout=remaining(0.5)))
            if room_appearance is not None:
                cleanup(lambda: room_appearance.close(timeout=remaining(0.5)))
            if room_join is not None:
                cleanup(lambda: room_join.close(timeout=remaining(0.5)))
            if room_exchange is not None:
                cleanup(lambda: room_exchange.close(timeout=remaining(0.5)))
            window = getattr(self, "window", None)
            if window:
                cleanup(lambda: window.close(timeout=remaining(0.5)))
            getattr(self, "pending_world_backups", set()).clear()
            self.auth_generation = getattr(self, "auth_generation", 0) + 1
            with self.lifecycle_lock:
                workers = tuple(self.workers | self.scope.active_threads())
            for thread in workers:
                if thread is not threading.current_thread():
                    thread.join(remaining(4))
            if transfers:
                cleanup(lambda: transfers.close(timeout=remaining(0.5)))
        finally:
            # An uninterruptible OS DNS/file call may briefly retain a daemon
            # worker. Do not release its file transaction lock under that worker;
            # the process exits normally, or this owner releases it as it returns.
            with self.lifecycle_lock:
                remaining_workers = tuple(t for t in self.workers | self.scope.active_threads() if t is not threading.current_thread() and t.is_alive())
            coordinator = getattr(self, "coordinator", None)
            if coordinator:
                if remaining_workers:
                    def release():
                        for thread in remaining_workers:
                            thread.join()
                        coordinator.close()
                    threading.Thread(target=release, name="blockharbor-session-close", daemon=True).start()
                else:
                    coordinator.close()
            self.closed.set()

    @contextmanager
    def activity(self):
        """Bind HTTP/job work to the current window and track its cleanup."""
        thread = threading.current_thread()
        with self.lifecycle_lock:
            self.scope.check()
            existing = thread in self.workers
            self.workers.add(thread)
        try:
            with lifecycle.bind(self.scope):
                yield
        finally:
            if not existing:
                with self.lifecycle_lock:
                    self.workers.discard(thread)

    def later(self, delay, callback):
        def run():
            try:
                with self.activity():
                    callback()
            except lifecycle.OperationCancelled:
                pass
            finally:
                with self.lifecycle_lock:
                    self.timers.discard(timer)
        timer = threading.Timer(delay, run)
        timer.daemon = True
        with self.lifecycle_lock:
            self.scope.check()
            self.timers.add(timer)
            timer.start()
        return timer

    def page_event(self, event, page):
        if (event not in {"opened", "closed"} or not isinstance(page, str)
                or len(page) != 24 or any(c not in "0123456789abcdef" for c in page)):
            raise ValueError("Некорректное событие окна.")
        with self.lifecycle_lock:
            self.scope.check()
            if event == "opened":
                self.page = page
                self.page_close = None
                self.last_seen = time.monotonic()
            elif page == self.page:
                self.page_close = (page, time.monotonic() + 1.5)
        return {"ok": True}

    def window_closed(self):
        if self.window.closed():
            return True
        with self.lifecycle_lock:
            pending = self.page_close
        return bool(pending and pending[0] == self.page and time.monotonic() >= pending[1]
                    and self.window.page_closed())

    def window_state(self):
        # Page load and native registration are separate frontend events. Read
        # each owner under its own lock; observing state must never force a fit.
        with self.lifecycle_lock:
            opened = bool(self.page) and self.page_close is None
        return {"pageOpened": opened, **self.window.registration_state()}

    def __del__(self):
        coordinator = getattr(self, "coordinator", None)
        if coordinator:
            coordinator.close()

    def _clone_details(self, source, destination):
        with self.store.connection() as db:
            row = db.execute("SELECT description,group_name,color,cover FROM build_details WHERE profile=?", (source,)).fetchone()
            if row:
                db.execute("INSERT OR REPLACE INTO build_details(profile,description,group_name,color,cover) VALUES(?,?,?,?,?)", (destination, *row))

    def _can_update(self):
        if self.closing.is_set() or self.transfers.active() or self.builds.busy():
            return False
        state = self.coordinator.snapshot()
        return (state["launcherCount"] <= 1 and not state["runningProfiles"] and not self.game_running()
                and not self.job_snapshot()["busy"] and not any(p.poll() is None for p in self.prism_launches.values()))

    def check_updates_in_background(self):
        if self.closing.is_set():
            return
        if self.store.get("checkUpdatesOnStart", "1") != "1" or 0 <= time.time() - self.updates.checked < 24 * 3600:
            return
        try:
            self.updates.check()
            if self.update_available():
                self.experience.notify("Доступен BlockHarbor " + self.update_available() + ". Открой «Настройки → Загрузки и обновления», чтобы посмотреть изменения.", "info")
        except (ValueError, OSError):
            pass  # Details remain in the download centre; offline launch still works.

    def update_available(self):
        release = getattr(getattr(self, "updates", None), "release", None)
        return release["version"] if release and version_key(release["version"]) > version_key(VERSION) else ""

    def _shutdown_for_update(self):
        if not self.shutdown:
            raise ValueError("Перезапусти установленное приложение для обновления.")
        self.experience.notify("Управление передано установщику BlockHarbor.", "info")
        # Give the HTTP response and helper handshake time to finish.
        def finish():
            if self.closing.is_set() or not self.updates.handoff_ready:
                return
            if self.window.closed():
                self.request_close(reason="user")
                return
            with self.lifecycle_lock:
                leaving_page = self.page_close is not None
            if leaving_page:
                # Give reload's new opened event a chance to arrive. A real
                # fallback X is handled by the monitor as a user cancellation.
                self.later(0.2, finish)
                return
            self.request_close(reason="update")
        self.later(0.75, finish)

    def require_profile_idle(self, pid):
        self.store.profile(pid)
        self._require_execution_idle(pid)
        if pid in self.care.recovery_errors:
            raise ValueError(self.care.recovery_errors[pid])
        if self.profile_running(pid):
            raise ValueError("Закрой эту сборку в Minecraft или Prism во всех окнах перед изменением файлов.")
        require_idle_files(self.store.folder(pid))

    def _require_execution_idle(self, pid=None):
        if getattr(self, "execution_snapshots", None) is not None:
            from launcher import execution_lifecycle
            execution_lifecycle.require_idle(self.store.root, pid)

    def _execution_factory(self, prepared, run_id, profile_id, slot):
        # The implementation is exercised on both CI hosts; automatic product
        # use stays limited to reviewed built-in launch recipes on Windows x64.
        if (self.execution_snapshots is None or sys.platform != "win32"
                or platform.machine().lower() not in {"amd64", "x86_64"}
                or sys.maxsize <= 2**32):
            return None
        if prepared.loader == "neoforge":
            from launcher import execution_neoforge
            if not execution_neoforge.supports_runtime(prepared.runtime_identity()):
                return None
        elif prepared.loader == "vanilla":
            if prepared.version != "1.21.1" or prepared.java:
                return None
        elif prepared.loader != "fabric":
            return None
        from launcher import execution_lifecycle
        return lambda: execution_lifecycle.begin(
            self.store.root, profile_id=profile_id, run_id=run_id, slot=slot,
            session=self.coordinator.session, owner=self.coordinator.owner,
        )

    def require_mutations_allowed(self):
        self.scope.check()
        if self.uninstall_pending:
            raise ValueError("Открываем мастер удаления BlockHarbor. Дождись закрытия лаунчера.")
        if self.updates.pending and self.updates.pending.get("stage") in ("preparing", "launching"):
            raise ValueError("Подготавливается обновление BlockHarbor. Дождись установщика или отмени подготовку в центре загрузок.")

    def feature_action(self, action, params, *, read=False):
        self.scope.check()
        if action == "experienceSaveSkin" and not read:
            # This saves the player's choice. Publishing it to Minecraft
            # folders is a separate, coalesced background operation.
            return self.profile_autosave.add_to_wardrobe(params)
        service = next((item for item in self.features if action in item.ACTIONS), None)
        if service is self.sharing and product.friends_paused():
            raise ValueError("Обмен с друзьями временно отключён.")
        if service is self.community:
            features.require_community_sharing()
        reads = getattr(service, "READ_ACTIONS", {"updateState"} if service is self.updates else set())
        # Read-only queries, cancel controls and the atomic favorite flag stay
        # responsive during downloads without acquiring the game-files lock.
        concurrent = {"diagnostics", "packPreview", "packDiscard", "shareCreate", "shareInvite", "shareInspect", "shareCompare",
                      "transferCancel", "transferClear", "updateCancelInstall", "updateAutomatic", "updateState", "experienceFavorite",
                      "experiencePreferences", "experienceResetPreferences", "experienceReadNotifications", "experienceClearNotifications", "experienceNotify", "experienceClearBuildErrors", "exportBuildErrors", "experienceDownloadScreenshot"}
        if read or action in reads | concurrent:
            return self._feature_action(action, params, read=read)
        with self.coordinator.operation():
            return self._feature_action(action, params, read=read)

    def _feature_action(self, action, params, *, read=False):
        if action == "diagnostics":
            failure = self.game_exit if (self.game_exit or {}).get("profile") == params["id"] else None
            instance = None
            if (failure or {}).get("slot", 0):
                instance = game_runs.folder(self.store.root, params["id"], failure["slot"])
            result = analyze(self.store, params["id"], (failure or {}).get("code"), instance_dir=instance)
            result["currentComposition"] = run_composition_diagnostics.capture(
                getattr(self, "world_observations", None), self.coordinator.active_runs, params["id"])
            result["report"] = report_text(self.store, result)
            return result
        service = next((item for item in self.features if action in item.ACTIONS), None)
        if service is None:
            raise ValueError("Действие не найдено.")
        reads = getattr(service, "READ_ACTIONS", {"updateState"} if service is self.updates else set())
        if read and action not in reads:
            raise ValueError("Это действие требует запроса на изменение.")
        # Downloads are independent of Minecraft and must remain cancellable.
        concurrent = reads | {"updateDownload", "updateCancelInstall", "updateAutomatic", "transferCancel", "transferRetry", "transferClear", "updateChannel", "updateInstall", "updateRollback", "packPreview", "packDiscard", "shareCreate", "shareInvite", "shareInspect", "shareCompare", "experiencePreferences", "experienceResetPreferences", "experienceClearNotifications", "experienceReadNotifications", "experienceFavorite", "experienceNotify", "experienceClearBuildErrors", "exportBuildErrors", "experienceDownloadScreenshot"}
        if action in reads or action in {"packPreview", "shareCreate", "shareInvite", "shareInspect", "shareCompare"}:
            return service.handle(action, params)
        with self.lock:
            self.scope.check()
            if action not in {"updateCancelInstall", "updateAutomatic", "transferCancel", "transferClear", "experienceNotify"}:
                self.require_mutations_allowed()
            if self.job_snapshot()["busy"] and action not in concurrent:
                raise ValueError("Дождись завершения текущей операции.")
            pid = params.get("id")
            if service in (self.care, self.performance, self.sharing) and pid and action not in reads | {"careCheckUpdates", "carePin", "careRetention"}:
                self.require_profile_idle(pid)
            if action in service.JOBS:
                guarded = pid if (service in (self.care, self.performance, self.sharing) and action != "careCheckUpdates") or action == "communityPublish" else None
                return self.start_job(lambda status: service.handle(action, params, status), profile=guarded,
                                      job_data={"action": action, "profileId": pid if isinstance(pid, str) else ""})
            result = service.handle(action, params)
            if action not in concurrent and not (isinstance(result, dict) and result.get("review")):
                self.experience.notify((result or {}).get("message", "Изменения сохранены."), "success")
            return result

    def state(self):
        s = self.store
        settings = s.settings()
        language = localization.current(s)
        pid = settings.get("active")
        # A full response already reads the visible profile list below. Reuse
        # one activity/notification snapshot throughout this response instead
        # of rereading the same tables for its nested job and main-page state.
        job = self.ui_job_snapshot(include_activity=False)
        profiles = s.all()
        details = self.experience.metadata()
        try:
            extra_folders = game_runs.profiles_with_folders(s.root, (row["id"] for row in profiles))
        except (OSError, ValueError):
            extra_folders = set()
        for profile in profiles:
            profile.update({key: value for key, value in details.get(profile["id"], {}).items() if key != "profile"})
            profile["steamNoticeAcknowledged"] = e4steam.notice_acknowledged(
                settings, profile["id"], profile["version"], profile["loader"]
            )
            profile["extraGameFolders"] = profile["id"] in extra_folders
        active = next(
            (profile for profile in profiles if profile["id"] == pid),
            profiles[0] if profiles else None,
        )
        pid = active["id"] if active else ""
        activity = self._activity_state(pid, profiles=profiles)
        job["playActivity"] = activity
        version, loader = (active["version"], active["loader"]) if active else ("", "")
        steam_info = e4steam.compatibility(version, loader)
        supported = bool(active and steam_info["supported"])
        via_lan = steam_info["reason"] == "steam-lan"
        local_skin = bool(settings.get("mode", "local") == "local"
                            and skin_network.vanilla_skin.supported(version, loader))
        content = s.content(pid) if active else {kind: [] for kind in KINDS}
        folder = s.folder(pid) if active else None
        ready = supported and not via_lan and e4steam.installed(
            folder, version, loader, sizes={row["size"] for row in content["mods"]}
        )
        managed = skin_sync.managed_files(folder, version, loader, content["mods"])
        managed.update(builtin_mods.managed_files(folder, version, loader, content["mods"]))
        if ready:
            managed.update(e4steam.protected_names(version, loader))
        if folder and room_bridge.installed(folder):
            managed.add(room_bridge.FILENAME)
        for entry in content["mods"]:
            entry["managed"] = entry["name"] in managed
        lan_guest = (product.profile().development and version == "1.8" and loader == "vanilla"
                     and settings.get("mode", "local") == "local" and via_lan
                     and steam_lan.eligible("1.8.9", "vanilla"))
        preflight = False
        if product.profile().development and active:
            from launcher import friend_preflight
            preflight = friend_preflight.manual_supported(version, loader)
        configured = settings.get("memory", "auto")
        estimated = automatic_heap()
        return {
            "appVersion": VERSION,
            "appDisplayVersion": product.display_version(VERSION),
            "appDisplayName": product.profile().display_name,
            "buildProfile": product.profile().name,
            "buildId": product.build_id(),
            "roomFeaturesEnabled": self.run_snapshots is not None,
            "localExecutionEnabled": self.execution_snapshots is not None,
            "gameLanEnabled": product.friends_paused() and steam_lan._platform(),
            "privacyControls": not product.profile().development,
            **({"runSnapshots": self.run_snapshots.state(self.coordinator.active_runs())}
               if self.run_snapshots is not None else {}),
            **({"worldObservations": job["worldObservations"]} if "worldObservations" in job else {}),
            **({"runSnapshotCopies": job["runSnapshotCopies"]} if "runSnapshotCopies" in job else {}),
            **({"runSnapshotPreparation": job["runSnapshotPreparation"]} if "runSnapshotPreparation" in job else {}),
            **({"runGuestPreparations": job["runGuestPreparations"]} if "runGuestPreparations" in job else {}),
            **({"roomExchange": job["roomExchange"]} if "roomExchange" in job else {}),
            **({"roomJoin": job["roomJoin"]} if "roomJoin" in job else {}),
            **({"roomAppearance": job["roomAppearance"]} if "roomAppearance" in job else {}),
            **({"roomTcp": job["roomTcp"]} if "roomTcp" in job else {}),
            **({"roomCapabilities": self.room_capabilities(active)} if self.run_snapshots is not None else {}),
            "language": language,
            "windowState": self.window_state(),
            "capabilities": features.capabilities(),
            "experience": {"preferences": self.experience.preferences()},
            **{key: job[key] for key in ("notificationUnread", "notificationLatest")},
            "steamAutoStart": _steam_start_enabled(settings),
            "skinSharingEnabled": privacy.skin_sharing_enabled(s),
            "allowPrivateMods": privacy.private_mods_enabled(s),
            "uninstall": system_messages.translate_field(uninstall.availability(), "reason", language),
            "profiles": profiles,
            "deletedProfiles": s.deleted(),
            "active": pid,
            "playActivity": activity,
            "contents": content,
            "steam": {
                **steam_info,
                "preflight": preflight,
                **({"vanilla18Guest": True} if lan_guest else {}),
                "supported": supported,
                "version": version,
                "loader": loader,
                "canContinue": True,
                "acknowledged": steam_info["acknowledged"] or bool(active and active["steamNoticeAcknowledged"]),
                "message": system_messages.translate(
                    steam_info["message"] if active else "Сначала создай или выбери сборку.",
                    language,
                ),
                "installed": ready,
                "canEnable": not via_lan and loader == "vanilla" and e4steam.support(version, "fabric"),
                "reason": system_messages.translate(
                    "" if supported else (
                        "Для Steam нужен загрузчик модов."
                        if loader == "vanilla"
                        else e4steam.compatibility(version, loader)["message"]
                    ), language,
                ),
            },
            "skinNetwork": bool(aliases.skin_release(version, loader)) or skin_sync.support(version, loader),
            "skinSharing": system_messages.translate_field(
                skin_network.sharing_status(s, settings.get("nickname", "")), "message", language)
            if settings.get("mode", "local") == "local" else {"state": "official", "message": "", "canPlay": True, "recoverySaved": False},
            "skinSupport": local_skin or bool(aliases.skin_release(version, loader)),
            "canUseFabricSkin": not local_skin and loader == "vanilla"
            and bool(aliases.skin_release(version, "fabric")),
            "realName": settings.get("realName", ""),
            "nickname": settings.get("nickname", ""),
            "model": settings.get("model", "classic"),
            "skin": self.skin_path(settings.get("skinDigest", "")).is_file(),
            "account": self.account["name"] if self.account else "",
            "memory": estimated if configured == "auto" else int(configured),
            "autoMemory": configured == "auto",
            "distanceSettings": bool(active and distances.supported(version)),
            "recommendedMemory": estimated,
            "clientId": settings.get("clientId", ""),
            "versions": self.release_catalog(settings.get("versions", "[]")),
            "job": job,
            "mode": settings.get("mode", "local"),
            "gameRunning": job["gameRunning"],
            "gameExit": job["gameExit"],
            "localGameRunning": job["localGameRunning"],
            "runningProfiles": job["runningProfiles"],
            "runningCounts": job["runningCounts"],
            "preparingProfiles": job["preparingProfiles"],
            "launcherCount": job["launcherCount"],
        }

    def _activity_state(self, pid, *, profiles=None):
        try:
            if profiles is None:
                profiles = self.store.all()
            # Another window may archive this window's selected build. Match
            # state()'s visible fallback without changing its local selection.
            pid = next((row["id"] for row in profiles if row["id"] == pid),
                       profiles[0]["id"] if profiles else "")
            self.play_activity.observe(self.coordinator.active_runs)
            return self.play_activity.snapshot(pid)
        except (OSError, ValueError, sqlite3.Error):
            return {"available": False}

    def release_catalog(self, raw=None):
        cached = json.loads(self.store.get("versions", "[]") if raw is None else raw)
        # Older installations may only have cached a subset of today's releases.
        if cached and set(FALLBACK_VERSIONS).issubset(cached):
            return cached
        newer = [v for v in cached if v not in FALLBACK_VERSIONS]
        return list(dict.fromkeys(newer + FALLBACK_VERSIONS))

    def version_catalog(self):
        bundled = json.loads((HERE / "launcher" / "minecraft_versions.json").read_text(encoding="utf-8"))
        try:
            cached = json.loads(self.store.get("versionCatalog", "[]"))
        except ValueError:
            cached = []
        if not isinstance(cached, list):
            cached = []
        merged = {}
        for row in cached + bundled:
            if isinstance(row, dict) and version_ids.valid(row.get("id")) and row.get("type") in {"release", "snapshot", "old_beta", "old_alpha"}:
                merged.setdefault(row["id"], {"id": row["id"], "type": row["type"]})
        return list(merged.values())

    def refresh_releases(self, *, force=False):
        from launcher import game

        with self.catalog_lock, lifecycle.bind(self.scope):
            lifecycle.check()
            updated = float(self.store.get("releaseCatalogUpdated", "0"))
            if not force and 0 <= time.time() - updated < 24 * 3600:
                return self.release_catalog()
            catalog = game.version_catalog()
            releases = [row["id"] for row in catalog if row["type"] == "release"]
            if not releases:
                raise ValueError("Каталог Minecraft вернул пустой список.")
            with self.store.connection() as db:
                db.executemany(
                    "REPLACE INTO settings VALUES (?, ?)",
                    [
                        ("versions", json.dumps(releases)),
                        ("versionCatalog", json.dumps(catalog)),
                        ("releaseCatalogUpdated", str(time.time())),
                    ],
                )
            return self.release_catalog()

    def skin_path(self, digest=None):
        if digest is None:
            digest = self.store.get("skinDigest")
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
            return self.store.root / "skins" / (digest + ".png")
        return self.store.root / "skin.png"

    def _track_game(self, process, profile, *, prism=False, run_id=None, folder=None, slot=0):
        run_id = run_id or profile["id"]
        with self.process_lock:
            self.launch_runs.setdefault(run_id, {
                "profile": profile["id"], "folder": folder or self.store.folder(profile["id"]), "slot": slot,
            })
            if prism:
                self.prism_games[run_id] = (process, profile["name"])
            else:
                self.games[run_id] = (process, profile["name"])
            self.coordinator.attach(run_id, process)
            if self.room_join is not None and not prism:
                self.room_join.attach(run_id, process, self.coordinator.claims.get(run_id, {}).get("process"))
            if self.room_appearance is not None and not prism:
                self.room_appearance.attach(run_id)
            if getattr(self, "room_tcp", None) is not None and not prism:
                self.room_tcp.attach(run_id, process, self.coordinator.claims.get(run_id, {}).get("process"))
            if self.execution_snapshots is not None:
                self.execution_snapshots.attach(
                    run_id, profile["id"], slot,
                    self.coordinator.claims.get(run_id, {}).get("process"),
                    supported=not prism,
                )
            try:
                self.play_activity.record_launch(profile["id"], process)
            except (OSError, ValueError, sqlite3.Error):
                pass  # An activity journal failure must not fail an already running game.
            self.game_exit = None
            self.game_started_at[run_id] = time.time()
            if self.closing.is_set():
                return
            if type(getattr(process, "pid", None)) is int:
                if not prism:
                    self.launch_runs[run_id]["javaPid"] = process.pid
                self.metrics.start(profile["id"], process, run_id=run_id)
            if process.poll() is None:
                retro = getattr(process, "blockharbor_retro_skins", None) if not prism else None
                if retro is not None:
                    retro.allow_exchange = lambda: privacy.skin_sharing_enabled(self.store)
                launch = self.launch_runs[run_id]

                def restart(resume, original, still_selected):
                    from launcher.friend_join import Restart
                    request = Restart(run_id, process, profile, launch["folder"], launch["joinPlayer"],
                                      launch["joinMode"], resume, original)
                    request.schedule(self, still_selected)

                adapter = getattr(process, "blockharbor_friend", None) if not prism else None
                if adapter is not None and product.join_sync_enabled():
                    identity = self.coordinator.claims.get(run_id, {}).get("process")
                    if identity and "joinPlayer" in launch and launch.get("slot") == 0:
                        try:
                            adapter.attach(self, process, identity, profile, launch["folder"], restart,
                                           launch.pop("returnToWorld", None))
                            launch["friendAdapter"] = adapter
                        except (OSError, ValueError, RuntimeError):
                            adapter.close()
                    else:
                        adapter.close()
                channel = getattr(process, "blockharbor_lan", None) if not prism else None
                if (steam_lan.eligible(profile.get("version"), profile.get("loader"))
                        or channel is not None and steam_lan.quilt_bridge(profile.get("version"), profile.get("loader"))):
                    try:
                        appearance = getattr(channel, "skins", None)
                        if appearance is not None:
                            # Recheck at every new peer handoff. The user can
                            # revoke sharing in another open launcher window.
                            appearance.allow_exchange = lambda: privacy.skin_sharing_enabled(self.store)
                        sync = None
                        if (product.join_sync_enabled() and channel is not None
                                and profile.get("loader") in ("forge", "fabric", "quilt", "neoforge", "vanilla")
                                and "joinPlayer" in launch):
                            from launcher.friend_join import FriendJoin
                            identity = self.coordinator.claims.get(run_id, {}).get("process")
                            if identity:
                                sync = FriendJoin(launch["folder"], profile["version"], profile["loader"],
                                                  identity, restart, self.experience.notify,
                                                  launch.pop("returnToWorld", None),
                                                  allowed=lambda: privacy.private_mods_enabled(self.store),
                                                  local_18=(launch["joinMode"] == "local"
                                                            and not launch.get("lan189")))
                        legacy = {}
                        if channel is not None and launch.get("legacy18"):
                            # Only a Steam acceptance from this game menu can initiate
                            # the one-way switch. A guest never schedules a second jump.
                            if launch.get("lan189"):
                                if "legacyResume" in launch:
                                    legacy["legacy_resume"] = launch.pop("legacyResume")
                            else:
                                def switch_guest(receipt, still_selected):
                                    from launcher.friend_join import ReturnToWorld
                                    restart(ReturnToWorld(receipt, frozenset(), lan_189=True), (), still_selected)
                                legacy["legacy_restart"] = switch_guest
                        self.launch_runs[run_id]["steamLan"] = steam_lan.attach(
                            self.coordinator, run_id, profile, localization.current(self.store), self.experience.notify,
                            channel=channel, **({"sync": sync} if sync else {}), **legacy,
                            report=lambda *args: build_errors.record_steam(self.store, profile["id"], *args))
                    except (OSError, RuntimeError, ValueError, sqlite3.Error):
                        pass  # Optional Steam discovery must never interrupt an already running JVM.
                track = getattr(self.window, "track_game", None)
                if callable(track):
                    track(process)
                if not self.parked_for_game:
                    self.window.game_started()
                    self.parked_for_game = True

    def _prism_waiting(self, run_id, process):
        with self.process_lock:
            self.prism_waiting[run_id] = process
            if run_id not in self.prism_games:
                run = self.launch_runs.get(run_id)
                engine = run.setdefault("prismEngine", process) if run is not None else process
                # The observer is owned by this launcher and will be stopped
                # on close. Preserve the independent GUI until Java is known.
                self.coordinator.attach(run_id, engine if engine.poll() is None else process, stage="prism")

    def _prism_done(self, run_id):
        with self.process_lock:
            self.prism_waiting.pop(run_id, None)
            if self.closing.is_set():
                return
            run = self.launch_runs.get(run_id)
            if run is not None:
                run["prismDone"] = True
                if run.get("prismLaunching"):
                    return  # The returned engine handle has not been published yet.
            self._finish_prism_wait(run_id)

    def _finish_prism_wait(self, run_id):
        """Called with process_lock held after ordered Prism callbacks finish."""
        if run_id in self.prism_games:
            return
        run = self.launch_runs.get(run_id)
        process = (run or {}).get("prismEngine")
        if process is None or process.poll() is not None:
            process = self.prism_launches.get(run_id)
        if process is not None and process.poll() is None and run is not None:
            # Observation can fail while Prism's account dialog remains open.
            # Keep its directory reserved until this fallback handle exits.
            run["prismFallback"] = True
            self.prism_waiting[run_id] = process
            self.coordinator.attach(run_id, process, stage="prism")
            return
        self.prism_waiting.pop(run_id, None)
        self.prism_launches.pop(run_id, None)
        run = self.launch_runs.pop(run_id, None)
        self.coordinator.release(run_id)
        self.metrics.finish((run or {}).get("profile", run_id), 0, run_id=run_id)

    def _game_finished(self, code, name, run_id=""):
        check_missing = False
        run = self.launch_runs.pop(run_id, {})
        if run.get("friendAdapter"):
            run["friendAdapter"].close()
        if run.get("steamLan"):
            run["steamLan"].close()
        pid = run.get("profile", run_id)
        slot = run.get("slot", 0)
        if pid:
            started = self.game_started_at.pop(run_id, None)
            if (not code and started and run.get("folder") and product.profile().development
                    and (run.get("friendAdapter") or run.get("steamLan")) and not self.closing.is_set()):
                try:
                    build_errors.record_world_rejection(self.store, pid, run["folder"], started)
                except (OSError, ValueError, sqlite3.Error):
                    pass
            if code and not self.closing.is_set():
                try:
                    check_missing = build_errors.record_exit(
                        self.store, pid, code, started, folder=run.get("folder"), slot=slot,
                        java_pid=run.get("javaPid"),
                    )
                except (OSError, ValueError, sqlite3.Error):
                    pass  # Always finish process cleanup even if the journal is unavailable.
            self.coordinator.release(run_id)
            if self.room_appearance is not None:
                self.room_appearance.process_ended(run_id)
            if self.room_join is not None:
                self.room_join.process_ended(run_id)
            if getattr(self, "room_tcp", None) is not None:
                self.room_tcp.process_ended(run_id)
            if self.execution_snapshots is not None:
                self.execution_snapshots.discard(run_id)
                # Recovery performs bounded filesystem I/O in the normal
                # operation worker, never while process_state holds its lock.
                self.pending_execution_recovery = True
            self.metrics.finish(pid, code, run_id=run_id)
            # Every window now uses the canonical saves directory. Maintenance
            # waits for the entire build to be idle before taking a backup.
            self.pending_world_backups.add(pid)
        if code:
            self.game_exit = {
                "id": secrets.token_hex(6),
                "code": code,
                "profile": pid,
                "slot": slot,
                "message": f"Сборка «{name}» завершилась с кодом {code}. Подробности в разделе «Ошибки сборки».",
            }
            if check_missing is True:
                self.game_exit["checkMissing"] = True
            self.experience.notify(self.game_exit["message"], "error")

    def background_maintenance(self):
        # Called by the session monitor after game process state has been observed.
        # Backup I/O lives in the normal worker, never in the state/poll endpoint.
        if self.closing.is_set():
            return
        try:
            self.play_activity.observe(self.coordinator.active_runs)
        except (OSError, ValueError, sqlite3.Error):
            pass
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.execution_snapshots is not None and not self.job_snapshot()["busy"]:
                now = time.monotonic()
                if now >= self._next_execution_recovery_check:
                    self._next_execution_recovery_check = now + 5.0
                    try:
                        from launcher import execution_lifecycle
                        ready = execution_lifecycle.recoverable_config_outputs(self.store.root)
                    except (OSError, ValueError):
                        pass  # Ambiguous journals retain data; no speculative worker.
                    else:
                        if ready - self._execution_recovery_seen:
                            self.pending_execution_recovery = True
                        # One automatic attempt per observed completed lease.
                        # Persistent writeback failure waits for a normal user
                        # operation/reopen, rather than creating a job loop.
                        # Dropped names also bound this set to the current tree.
                        self._execution_recovery_seen = ready
            if getattr(self, "pending_execution_recovery", False) and not self.job_snapshot()["busy"]:
                self.pending_execution_recovery = False
                try:
                    # Acquiring coordinator.operation performs shared recovery
                    # before the callback; an ended config lease may itself
                    # still reserve a profile until that recovery completes.
                    self.start_job(lambda status: "Настройки завершённого запуска проверены.",
                                   job_data={"action": "afterGame"})
                except (ValueError, lifecycle.OperationCancelled):
                    self.pending_execution_recovery = True
            if self.pending_world_backups and not self.job_snapshot()["busy"] and not self.game_running():
                pid = self.pending_world_backups.pop()
                if any(p["id"] == pid for p in self.store.all()):
                    if not self.profile_running(pid):
                        self.start_job(lambda status: self.care.backup_after_game(pid, status) or "Копии миров актуальны.",
                                       profile=pid, job_data={"action": "afterGame"})
                    else:
                        self.pending_world_backups.add(pid)
        finally:
            self.lock.release()
        if not self.closing.is_set():
            self.community.tick_notifications(self.experience.notify)
            self.updates.tick_auto()
            self.updates.monitor_pending()

    def process_state(self):
        with self.process_lock:
            if self.closing.is_set():
                processes = [self.child] if self.child is not None else []
                processes += [row[0] for row in self.games.values()]
                processes += [row[0] for row in self.prism_games.values()]
                return {"gameRunning": any(process.poll() is None for process in processes), "gameExit": self.game_exit}
            if self.child is not None:
                code = self.child.poll()
                if code is not None:
                    self._game_finished(code, self.playing_name, self.playing_id)
                    self.child = None
            for pid, (process, name) in list(self.games.items()):
                code = process.poll()
                if code is not None:
                    self._game_finished(code, name, pid)
                    del self.games[pid]
            for pid, (process, name) in list(self.prism_games.items()):
                code = process.poll()
                if code is not None:
                    self._game_finished(code, name, pid)
                    del self.prism_games[pid]
                    self.prism_launches.pop(pid, None)
            for pid, process in list(self.prism_waiting.items()):
                # A watcher can exit with GAME still buffered on stdout. Only
                # on_done may release it after on_game has been delivered.
                if self.launch_runs.get(pid, {}).get("prismFallback") and process.poll() is not None:
                    self._finish_prism_wait(pid)
            running = self.child is not None or bool(self.games) or bool(self.prism_games)
            if not running and self.parked_for_game:
                self.parked_for_game = False
                self.last_seen = time.monotonic()
                self.window.game_ended()
            return {
                "gameRunning": running,
                "gameExit": self.game_exit,
            }

    def game_running(self):
        return self.process_state()["gameRunning"]

    def profile_running(self, pid):
        self.process_state()
        with self.process_lock:
            return (
                self.child is not None and self.playing_id == pid
            ) or any(
                self.launch_runs.get(key, {}).get("profile", key) == pid
                for key in self.games.keys() | self.prism_games.keys()
            ) or any(
                self.launch_runs.get(key, {}).get("profile", key) == pid and process.poll() is None
                for key, process in self.prism_launches.items()
            ) or pid in self.coordinator.snapshot()["runningProfiles"]

    def player_name(self):
        if self.store.get("mode", "local") == "local":
            return self.store.get("nickname") or "Player"
        return (self.account or {}).get("name") or self.store.get("realName")

    def requested_nickname(self, params):
        # An omitted value reuses the player's saved default. An explicitly
        # empty value is invalid, rather than silently launching as someone else.
        value = params.get("nickname", self.store.get("nickname") or "Player")
        return skins.validate_nickname(value if isinstance(value, str) else "")

    def job_snapshot(self):
        with self.jobs_lock:
            process = self.process_state()
            sessions = self.coordinator.snapshot()
            if self.child is not None and self.playing_id:
                sessions["runningProfiles"] = sorted(set(sessions["runningProfiles"]) | {self.playing_id})
                sessions["runningCounts"][self.playing_id] = sessions["runningCounts"].get(self.playing_id, 0) + 1
            return {**self.job, **process, **sessions, "localGameRunning": process["gameRunning"], "updateAvailable": self.update_available()}

    def ui_job_snapshot(self, *, include_activity=True):
        # UpdateService may call _can_update while holding its own lock. Read its
        # UI state only after job_snapshot releases jobs_lock, and never from
        # the internal job_snapshot used by that installation guard.
        snapshot = self.job_snapshot()
        language = localization.current(self.store)
        snapshot["builds"] = [system_messages.translate_field(row, "message", language)
                              for row in self.builds.snapshot()]
        # Presentation only: internal status, history and arbitrary nested data
        # remain untouched, and a running operation follows language changes.
        if "message" in snapshot:
            snapshot["message"] = system_messages.translate(snapshot["message"], language)
        if "guestPreparation" in snapshot:
            snapshot["guestPreparation"] = system_messages.translate_field(snapshot["guestPreparation"], "message", language)
        updates = self.updates.state()
        keys = (
            "current", "channel", "autoEnabled", "autoChecking", "checkedAt",
            "available", "ready", "pending", "error", "checkStatus", "startupResult",
        )
        progress = {key: updates.get(key) for key in keys}
        release = updates.get("release")
        progress["release"] = {key: release.get(key) for key in ("version", "compatible")} if release else None
        all_tasks = updates.get("transfers", {}).get("tasks", [])
        tasks = [row for row in all_tasks
                 if row.get("category") == "launcher-update"]
        active = {"queued", "downloading", "verifying"}
        progress["transfers"] = {"tasks": [row for row in tasks if row.get("state") in active]
                                 + [row for row in tasks if row.get("state") not in active][:6]}
        snapshot["updater"] = progress
        transfer_fields = ("id", "title", "category", "state", "bytes", "total", "rate", "message")
        snapshot["contentTransfers"] = {"tasks": [
            {key: row.get(key) for key in transfer_fields}
            for row in all_tasks
            if row.get("category") in {"content", "modpack", "community"} and row.get("state") in active
        ]}
        snapshot.update(self.experience.notification_state())
        if getattr(self, "world_observations", None) is not None:
            # File/process observation stays outside the job/process locks. It
            # grants no copy, launch, sharing or profile-selection authority.
            snapshot["worldObservations"] = self.world_observations.state(self.coordinator.active_runs())
        if self.snapshot_copies is not None:
            copies = self.snapshot_copies.state()
            if self.guest_preparations is not None:
                copies = {**copies, "items": [item for item in copies["items"]
                          if not self.guest_preparations.owns_copy(item["id"])]}
            snapshot["runSnapshotCopies"] = {
                **system_messages.translate_field(copies, "message", language),
                "items": [system_messages.translate_field(item, "message", language) for item in copies["items"]],
            }
        if self.snapshot_preparation is not None:
            profile_id = self.store.get("active")
            preparation = self.snapshot_preparation.state(
                profile_id, busy=self._snapshot_preparation_busy(profile_id) if profile_id else False,
                mode=self.store.get("mode", "local"),
            )
            if (preparation["item"] is not None and self.guest_preparations is not None
                    and self.guest_preparations.owns_copy(preparation["item"]["profileId"])):
                preparation = {**preparation, "item": None}
            snapshot["runSnapshotPreparation"] = {
                **preparation,
                "item": system_messages.translate_field(preparation["item"], "message", language)
                if preparation["item"] is not None else None,
            }
        if self.guest_preparations is not None:
            preparations = self.guest_preparations.state()
            snapshot["runGuestPreparations"] = {
                **preparations,
                "items": [system_messages.translate_field(item, "message", language)
                          for item in preparations["items"]],
            }
        if self.run_snapshots is not None:
            try:
                snapshot["roomExchange"] = self.room_exchange_state()
                if getattr(self.room_exchange, "worlds", None):
                    snapshot["friendWorlds"] = self.room_exchange.world_state()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, sqlite3.Error):
                # Optional exchange history cannot make ordinary launcher state
                # unusable. Null is an explicit UI error, never an empty/ready
                # replacement; strict exchange actions still reject the record.
                snapshot["roomExchange"] = None
            try:
                snapshot["roomJoin"] = self.room_join_state()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, sqlite3.Error):
                snapshot["roomJoin"] = None
            try:
                snapshot["roomAppearance"] = self.room_appearance_state()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, sqlite3.Error):
                snapshot["roomAppearance"] = None
            try:
                snapshot["roomTcp"] = self.room_tcp_state()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, sqlite3.Error):
                snapshot["roomTcp"] = None
        if include_activity:
            snapshot["playActivity"] = self._activity_state(self.store.get("active"))
        snapshot["startupNotice"] = ({"id": self.coordinator.session + ":bootstrap", "ok": True,
                                      "message": system_messages.translate(
                                          "Компоненты BlockHarbor подготовлены. Лаунчер готов к работе.", language)}
                                     if self.bootstrap_prepared else None)
        return snapshot

    def datapack_service(self):
        # World metadata, archives and the optional Paxi adapter are read only
        # when the user opens Datapacks. Ordinary startup and Play stay lazy.
        with self.lock:
            service = getattr(self, "_datapacks", None)
            if service is None:
                from launcher.datapacks import DatapackService
                service = self._datapacks = DatapackService(
                    self.store, self.care, self.transfers, owner=self.scope,
                )
            return service

    @staticmethod
    def _datapack_choices(params):
        # Backup and world-risk choices remain explicit. consentPaxi is a
        # validated compatibility field for old clients; a requested shared
        # datapack installation now includes its known required dependencies.
        if type(params.get("backup")) is not bool:
            raise ValueError("Выбери, создавать ли резервную копию перед изменением.")
        for key in ("consentPaxi", "acknowledgeRisk"):
            if key in params and type(params[key]) is not bool:
                raise ValueError("Некорректное подтверждение операции с датапаком.")
        return {
            "backup": params["backup"],
            "consent_paxi": params.get("consentPaxi", False),
            "acknowledge_risk": params.get("acknowledgeRisk", False),
        }

    def start_datapack_install(self, params):
        choices = self._datapack_choices(params)
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                if self.job["busy"]:
                    raise ValueError("Дождись завершения текущей операции.")
            service = self.datapack_service()
            token = params.get("token")
            target = service.target(token)
            self.require_profile_idle(target["id"])
            self.start_job(
                lambda status: service.install(token, status=status, **choices),
                profile=target["id"], cancellable=True,
                job_data={"kind": "datapack-install", "profile": target["id"],
                          "datapackToken": token, "datapackScope": target["scope"],
                          "datapackWorld": target["world"]},
                on_finish=lambda _final: service.discard(token),
            )
            return self.job_snapshot()

    def start_datapack_change(self, params):
        choices = self._datapack_choices(params)
        choices.pop("consent_paxi")
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                if self.job["busy"]:
                    raise ValueError("Дождись завершения текущей операции.")
            pid = params.get("id", "")
            self.require_profile_idle(pid)
            service = self.datapack_service()
            self.start_job(
                lambda status: service.change(
                    pid, params.get("scope", "build"), params.get("world", ""),
                    params.get("name"), params.get("operation"),
                    expected_sha256=params.get("expectedSha256", ""),
                    status=status, **choices,
                ),
                profile=pid, cancellable=True,
                job_data={"kind": "datapack-change", "profile": pid,
                          "datapackScope": params.get("scope", "build"),
                          "datapackWorld": params.get("world", ""),
                          "datapackName": params.get("name"),
                          "datapackOperation": params.get("operation")},
            )
            return self.job_snapshot()

    def build_import_service(self):
        # Import code, staging and provider metadata are entirely off the
        # launcher startup, state polling and ordinary Play paths.
        with self.lock:
            service = getattr(self, "_build_imports", None)
            if service is None:
                from launcher.build_import import ImportService
                service = self._build_imports = ImportService(self.store, self.transfers, owner=self.scope)
            return service

    def start_build_import(self, token, optional, revision):
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                if self.job["busy"]:
                    raise ValueError("Дождись завершения текущей операции.")
            service = self.build_import_service()
            if type(revision) is not int:
                raise ValueError("Обнови предпросмотр перед импортом.")
            scope = service.reserve(token, optional, revision=revision)
            try:
                self.start_job(lambda status: service.install(token, status), cancellable=True,
                               cancel_scope=scope, job_data={"kind": "build-import"},
                               on_finish=lambda final: service.finished(token, final))
            except BaseException:
                service.abandon_reservation(token)
                raise
        return service.snapshot(token)

    def start_run_snapshot_copy(self, params):
        """Prepare a new local profile from one explicitly selected live run.

        Resolve the run after the worker has acquired the shared operation
        lock. Once resolved, the retained snapshot is independent of the
        source process: closing that game need not destroy a valid new copy.
        """
        if self.run_snapshots is None:
            raise ValueError("Создание сборки из снимка доступно в development-сборке.")
        if (not isinstance(params, dict) or set(params) not in (
                {"runId", "snapshotId", "name"}, {"runId", "snapshotId", "name", "allowCatalog"})
                or type(params.get("allowCatalog", False)) is not bool
                or not isinstance(params["runId"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", params["runId"])
                or not isinstance(params["snapshotId"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])):
            raise ValueError("Для копии выбери актуальный снимок игрового запуска.")
        name = params["name"]
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 48
                or any(ord(char) < 32 for char in name)):
            raise ValueError("Название сборки должно содержать от 1 до 48 символов.")
        run_id, snapshot_id, name = params["runId"], params["snapshotId"], name.strip()
        allow_catalog = params.get("allowCatalog", False)
        copy_id = secrets.token_hex(16)
        service = self.run_snapshots

        def prepare(status):
            from launcher import run_materialize

            service.resolve_for_copy(run_id, snapshot_id, self.coordinator.active_runs())
            result = run_materialize.create_profile(self.store, snapshot_id, name=name, status=status, copy_id=copy_id,
                                                    busy=self._snapshot_preparation_busy,
                                                    **({"allow_catalog": True} if allow_catalog else {}))
            # The profile and copy receipt have committed atomically. Do not
            # turn a late cancellation into a report that it was never saved.
            return {"ok": True, "message": "Отдельная сборка создана из сохранённых файлов.",
                    "createdProfile": result["id"], "sourceSnapshotId": snapshot_id,
                    "fileCount": result["fileCount"], "byteCount": result["byteCount"],
                    **({"inputSources": result["inputSources"]} if "inputSources" in result else {})}

        return self.start_job(prepare, cancellable=True,
                              job_data={"kind": "run-snapshot-copy", "sourceRunId": run_id,
                                        "sourceSnapshotId": snapshot_id, "copyId": copy_id})

    def start_run_snapshot_search_copy(self, params):
        """Authorize one separate copy from this window's successful search.

        The accepted job/copy ID is retained with the search, so retrying an
        uncertain acknowledgement cannot allocate a second profile. Recovery
        remains an explicit journal action; replay never starts another worker.
        """
        if self.run_snapshots is None or self.snapshot_copies is None:
            raise ValueError("Создание сборки из снимка доступно в development-сборке.")
        if (not isinstance(params, dict) or set(params) not in (
                {"searchJob", "snapshotId", "name"}, {"searchJob", "snapshotId", "name", "allowCatalog"})
                or type(params.get("allowCatalog", False)) is not bool
                or not isinstance(params["searchJob"], str) or not re.fullmatch(r"[a-f0-9]{10}", params["searchJob"])
                or not isinstance(params["snapshotId"], str) or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])):
            raise ValueError("Результат поиска устарел. Повтори поиск.")
        name = params["name"]
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 48
                or any(ord(char) < 32 or ord(char) == 127 for char in name)):
            raise ValueError("Название сборки должно содержать от 1 до 48 символов.")
        search_job, snapshot_id, name = params["searchJob"], params["snapshotId"], name.strip()
        allow_catalog = params.get("allowCatalog", False)
        already = "Создание по этому поиску уже запрошено. Проверь сборки и незавершённые копии."

        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                binding = self.run_candidate_search
                if (not binding or not binding["ready"] or binding["searchJob"] != search_job
                        or binding["snapshotId"] != snapshot_id):
                    raise ValueError("Результат поиска устарел. Повтори поиск.")
                if binding["profiles"]:
                    raise ValueError("В поиске есть совпадающие сборки. Выбери подходящую или повтори поиск.")
                if binding.get("guest") is not None:
                    raise ValueError("По этому поиску уже принята подготовка. Проверь её карточку в разделе «Друзья».")
                claim = binding.get("copy")
                if claim is not None:
                    if (claim["name"] == name and claim.get("allowCatalog", False) is allow_catalog
                            and self.job["id"] == claim["job"]
                            and self.job.get("kind") == "run-snapshot-copy"
                            and self.job.get("copyOperation") == "search"
                            and self.job.get("copyId") == claim["id"]
                            and self.job.get("searchJob") == search_job
                            and self.job.get("sourceSnapshotId") == snapshot_id):
                        return {"job": claim["job"], "copyId": claim["id"], "replayed": True}
                    raise ValueError(already)
            copy_id = secrets.token_hex(16)

            def current():
                # Called with jobs_lock held; it performs no disk work.
                if self.run_candidate_search is not binding or not binding["ready"]:
                    raise ValueError("Результат поиска устарел. Повтори поиск.")

            def accept(job_id):
                current()
                if binding.get("copy") is not None:
                    raise ValueError(already)
                binding["copy"] = {"id": copy_id, "name": name, "job": job_id,
                                   "allowCatalog": allow_catalog}

            def prepare(status):
                from launcher import run_manifest, run_materialize

                with self.jobs_lock:
                    current()
                try:
                    # No live source lookup and no browser-supplied manifest.
                    # The materializer verifies these retained objects again
                    # before publishing through the ordinary recovery journal.
                    manifest = run_manifest.read_manifest(self.store.root, snapshot_id)
                    if manifest != binding["manifest"]:
                        raise ValueError("Сохранённые файлы для копии недоступны. Повтори поиск.")
                    lifecycle.check()
                    with self.jobs_lock:
                        current()
                    result = run_materialize.create_profile(self.store, snapshot_id, name=name, status=status,
                                                            copy_id=copy_id, select_on_commit=False,
                                                            busy=self._snapshot_preparation_busy,
                                                            **({"allow_catalog": True} if allow_catalog else {}))
                except OSError:
                    raise ValueError("Сохранённые файлы для копии недоступны. Повтори поиск.") from None
                # A committed copy is retained even if cancellation arrives
                # afterwards. Only the UI can make a separate current selection.
                return {"ok": True, "message": "Отдельная сборка создана из сохранённых файлов.",
                        "createdProfile": result["id"], "sourceSnapshotId": snapshot_id,
                        "fileCount": result["fileCount"], "byteCount": result["byteCount"],
                        **({"inputSources": result["inputSources"]} if "inputSources" in result else {})}

            response = self.start_job(prepare, cancellable=True, on_accept=accept,
                                      job_data={"kind": "run-snapshot-copy", "copyOperation": "search",
                                                "searchJob": search_job, "sourceSnapshotId": snapshot_id,
                                                "copyId": copy_id})
            return {**response, "copyId": copy_id, "replayed": False}

    def start_run_snapshot_recovery(self, params, *, discard=False):
        if self.snapshot_copies is None:
            raise ValueError("Создание сборки из снимка доступно в development-сборке.")
        if (not isinstance(params, dict) or set(params) != {"copyId"}
                or not isinstance(params["copyId"], str) or not re.fullmatch(r"[a-f0-9]{32}", params["copyId"])):
            raise ValueError("Выбери актуальную незавершённую копию сборки.")
        copy_id = params["copyId"]
        if self.guest_preparations is not None and self.guest_preparations.owns_copy(copy_id):
            raise ValueError("Эта копия относится к подготовке гостевой сборки. Используй её карточку в разделе «Друзья».")

        def recover(status):
            if discard:
                result = self.snapshot_copies.discard(copy_id, status=status)
                if result.get("createdProfile"):
                    message = "Сборка уже создана. Её файлы сохранены."
                elif result["retained"]:
                    message = "Создание сборки отменено. Неполные данные сохранены; исходная сборка не изменена."
                else:
                    message = "Создание отдельной сборки отменено."
                return {"ok": True, "message": message, "cancelled": result["cancelled"],
                        "retained": result["retained"], "sourceSnapshotId": result["snapshotId"],
                        **({"createdProfile": result["createdProfile"]} if result.get("createdProfile") else {})}
            result = self.snapshot_copies.resume(copy_id, status=status)
            return {"ok": True, "message": "Отдельная сборка создана из сохранённых файлов.",
                    "createdProfile": result["id"], "sourceSnapshotId": result["snapshotId"],
                    "fileCount": result["fileCount"], "byteCount": result["byteCount"],
                    **({"inputSources": result["inputSources"]} if "inputSources" in result else {})}

        return self.start_job(recover, cancellable=not discard,
                              job_data={"kind": "run-snapshot-copy", "copyId": copy_id,
                                        **({"copyOperation": "discard"} if discard else {})})

    def _snapshot_preparation_busy(self, profile_id):
        if self.profile_running(profile_id) or profile_id in self.care.recovery_errors:
            return True
        try:
            self._require_execution_idle(profile_id)
        except ValueError:
            return True
        return False

    def start_run_snapshot_preparation(self, params):
        if self.snapshot_preparation is None:
            raise ValueError("Подготовка Minecraft для копии доступна в development-сборке.")
        if (not isinstance(params, dict) or set(params) != {"profileId", "snapshotId"}
                or not isinstance(params["profileId"], str) or not re.fullmatch(r"[a-f0-9]{32}", params["profileId"])
                or not isinstance(params["snapshotId"], str) or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])):
            raise ValueError("Для подготовки выбери актуальную копию сборки из снимка.")
        profile_id, snapshot_id = params["profileId"], params["snapshotId"]
        if self.guest_preparations is not None and self.guest_preparations.owns_copy(profile_id):
            raise ValueError("Эта копия относится к подготовке гостевой сборки. Используй её карточку в разделе «Друзья».")

        def busy(pid):
            if pid in self.care.recovery_errors:
                raise ValueError(self.care.recovery_errors[pid])
            return self._snapshot_preparation_busy(pid)

        def prepare(status):
            result = self.snapshot_preparation.prepare(profile_id, snapshot_id, status=status, busy=busy)
            return {"ok": True, "message": "Minecraft подготовлен. Сборку можно запустить кнопкой «Играть».", **result}

        return self.start_job(prepare, profile=profile_id, cancellable=True,
                              job_data={"kind": "run-snapshot-prepare", "profileId": profile_id,
                                        "sourceSnapshotId": snapshot_id})

    def start_run_snapshot_candidates(self, params):
        """Queue a read-only comparison with the source resolved in the worker."""
        if self.run_snapshots is None:
            raise ValueError("Поиск по снимку доступен в development-сборке.")
        if (not isinstance(params, dict) or set(params) != {"runId", "snapshotId"}
                or not isinstance(params["runId"], str) or not re.fullmatch(r"[a-f0-9]{32}", params["runId"])
                or not isinstance(params["snapshotId"], str) or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])):
            raise ValueError("Для поиска выбери актуальный снимок игрового запуска.")
        run_id, snapshot_id = params["runId"], params["snapshotId"]

        def busy(profile_id):
            if self.profile_running(profile_id) or profile_id in self.care.recovery_errors:
                return True
            try:
                self._require_execution_idle(profile_id)
            except ValueError:
                return True
            return False

        def inspect(status):
            from launcher import run_candidates, run_guest_preparation, run_manifest

            manifest = self.run_snapshots.resolve_for_copy(run_id, snapshot_id, self.coordinator.active_runs())
            report = run_candidates.find(self.store, manifest, busy=busy, status=status)
            lifecycle.check()
            # Retain only one bounded manifest and the exact candidate IDs.
            # Publication of ready happens together with the terminal job, so
            # instant completion cannot race the UI's follow-up request.
            retained = run_manifest.validate_manifest(manifest)
            if run_manifest.manifest_id(retained) != snapshot_id or report["sourceSnapshotId"] != snapshot_id:
                raise ValueError("Результат поиска устарел. Повтори поиск.")
            with self.jobs_lock:
                self.run_candidate_search = {
                    "searchJob": self.job["id"], "snapshotId": snapshot_id,
                    "manifest": retained,
                    "profiles": frozenset(row["profileId"] for row in report["rows"]
                                          if row["compositionMatch"] == "exact"),
                    "ready": False,
                }
            return {"ok": True, "message": "Проверка местных сборок завершена.",
                    "sourceSnapshotId": snapshot_id, "candidateSearch": report,
                    "guestPreparation": run_guest_preparation.capability(retained, mode=self.store.get("mode", "local"))}

        return self.start_job(inspect, cancellable=True,
                              job_data={"kind": "run-snapshot-candidates", "sourceRunId": run_id,
                                        "sourceSnapshotId": snapshot_id})

    def start_run_snapshot_candidate_recheck(self, params):
        """Fresh read-only inspection bound to this window's successful search."""
        if self.run_snapshots is None:
            raise ValueError("Выбор по результату поиска доступен в development-сборке.")
        if (not isinstance(params, dict) or set(params) != {"searchJob", "snapshotId", "profileId"}
                or not isinstance(params["searchJob"], str) or not re.fullmatch(r"[a-f0-9]{10}", params["searchJob"])
                or not isinstance(params["snapshotId"], str) or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])
                or not isinstance(params["profileId"], str) or not re.fullmatch(r"[a-f0-9]{32}", params["profileId"])):
            raise ValueError("Выбери сборку из актуального результата поиска.")
        search_job, snapshot_id, profile_id = params["searchJob"], params["snapshotId"], params["profileId"]
        with self.jobs_lock:
            binding = self.run_candidate_search
            if (not binding or not binding["ready"] or binding["searchJob"] != search_job
                    or binding["snapshotId"] != snapshot_id or profile_id not in binding["profiles"]):
                raise ValueError("Результат поиска устарел. Повтори поиск.")

        def current():
            with self.jobs_lock:
                if self.run_candidate_search is not binding or not binding["ready"]:
                    raise ValueError("Результат поиска устарел. Повтори поиск.")

        def inspect(status):
            from launcher import run_candidates

            current()
            result = run_candidates.recheck(self.store, binding["manifest"], profile_id,
                                           busy=self._snapshot_preparation_busy, status=status)
            lifecycle.check()
            current()
            return {"ok": True, "message": "Повторная проверка выбранной сборки завершена.",
                    "sourceSnapshotId": snapshot_id, "candidateRecheck": result}

        # Deliberately no profile= argument: a read-only failure must not add
        # an operation error record to the candidate's personal build history.
        return self.start_job(inspect, cancellable=True,
                              job_data={"kind": "run-snapshot-candidate-recheck", "profileId": profile_id,
                                        "sourceSnapshotId": snapshot_id, "searchJob": search_job})

    def _guest_preparation_job(self, operation_id, *, operation="resume", snapshot_id=None, on_accept=None):
        def prepare(status):
            if operation == "cancel":
                result = self.guest_preparations.cancel(operation_id)
                return {"ok": True, "message": "Подготовка гостевой сборки отменена. Сохранённые сборки не удалены.",
                        "guestPreparationResult": result}
            result = self.guest_preparations.run(
                operation_id, status=status, busy=self._snapshot_preparation_busy,
                require_idle=self.require_profile_idle,
            )
            return {"ok": True, "message": "Подготовка завершена. Выбранные файлы повторно проверены.",
                    "guestPreparationResult": result}

        # The existing branch is read-only. Do not attach profile= here, which
        # would write an operation error into a personal candidate's history.
        # The service calls require_idle before every copy/install write.
        return self.start_job(prepare, cancellable=operation != "cancel", on_accept=on_accept,
                              job_data={"kind": "run-guest-preparation", "operationId": operation_id,
                                        "guestPreparationOperation": operation,
                                        **({"sourceSnapshotId": snapshot_id} if snapshot_id else {})})

    def start_run_guest_preparation(self, params):
        if self.guest_preparations is None:
            raise ValueError("Подготовка гостевой сборки доступна в development-сборке.")
        if (not isinstance(params, dict) or not isinstance(params.get("mode"), str)
                or params["mode"] not in {"existing", "copy"}
                or set(params) != ({"searchJob", "snapshotId", "mode", "profileId"}
                                   if params.get("mode") == "existing" else
                                   {"searchJob", "snapshotId", "mode", "name", "allowCatalog"})
                or not isinstance(params.get("searchJob"), str)
                or not re.fullmatch(r"[a-f0-9]{10}", params["searchJob"])
                or not isinstance(params.get("snapshotId"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", params["snapshotId"])
                or params["mode"] == "existing" and (not isinstance(params.get("profileId"), str)
                    or not re.fullmatch(r"[a-f0-9]{32}", params["profileId"]))
                or params["mode"] == "copy" and (type(params.get("allowCatalog")) is not bool
                    or not isinstance(params.get("name"), str) or not 1 <= len(params["name"].strip()) <= 48
                    or any(ord(char) < 32 or ord(char) == 127 for char in params["name"]))):
            raise ValueError("Выбери действие из актуального результата поиска сборок.")
        search_job, snapshot_id = params["searchJob"], params["snapshotId"]
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                binding = self.run_candidate_search
                if (not binding or not binding["ready"] or binding["searchJob"] != search_job
                        or binding["snapshotId"] != snapshot_id):
                    raise ValueError("Результат поиска устарел. Повтори поиск.")
                if binding.get("copy") is not None:
                    raise ValueError("По этому поиску уже создаётся отдельная копия. Проверь сборки и незавершённые копии.")
                if params["mode"] == "existing" and params["profileId"] not in binding["profiles"]:
                    raise ValueError("Выбери совпадающую сборку из актуального результата поиска.")
                if params["mode"] == "copy" and binding["profiles"]:
                    raise ValueError("В поиске есть совпадающие сборки. Выбери подходящую или повтори поиск.")
                if self.job["busy"] and binding.get("guest") is None:
                    raise ValueError("Дождись завершения текущей операции.")
            # Commit the complete intent before acknowledging it. This is
            # deliberately outside jobs_lock: start_job.on_accept is memory-only.
            accepted = self.guest_preparations.reserve(
                search_job, snapshot_id, binding["manifest"], mode=params["mode"],
                profile_id=params.get("profileId"), name=params.get("name"),
                allow_catalog=params.get("allowCatalog", False),
            )
            operation_id = accepted["operationId"]
            with self.jobs_lock:
                prior = binding.get("guest")
                if prior is not None and prior["operationId"] != operation_id:
                    raise ValueError("По этому поиску уже принята другая подготовка.")
                claim = prior or {"operationId": operation_id, "job": None}
                binding["guest"] = claim
                if accepted["replayed"] or prior is not None:
                    current_job = claim["job"] if (self.job.get("id") == claim["job"]
                        and self.job.get("kind") == "run-guest-preparation"
                        and self.job.get("operationId") == operation_id) else None
                    return {"operationId": operation_id, "job": current_job, "replayed": True}

            def accept(job_id):
                claim["job"] = job_id

            try:
                started = self._guest_preparation_job(operation_id, operation="start",
                                                      snapshot_id=snapshot_id, on_accept=accept)
            except (ValueError, RuntimeError):
                # Another job can win the scheduler after the durable commit.
                # A refused thread creation likewise leaves the accepted
                # operation visible for an explicit resume.
                return {"operationId": operation_id, "job": None, "replayed": False}
            return {**started, "operationId": operation_id, "replayed": False}

    def _guest_operation_id(self, params):
        if self.guest_preparations is None:
            raise ValueError("Подготовка гостевой сборки доступна в development-сборке.")
        if (not isinstance(params, dict) or set(params) != {"operationId"}
                or not isinstance(params["operationId"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", params["operationId"])):
            raise ValueError("Выбери сохранённую подготовку гостевой сборки.")
        return params["operationId"]

    def resume_run_guest_preparation(self, params):
        operation_id = self._guest_operation_id(params)
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                if self.job["busy"]:
                    if (self.job.get("kind") == "run-guest-preparation"
                            and self.job.get("operationId") == operation_id
                            and self.job.get("guestPreparationOperation") != "cancel"):
                        return {"operationId": operation_id, "job": self.job["id"], "replayed": True}
                    raise ValueError("Дождись завершения текущей операции.")
            item = next((row for row in self.guest_preparations.state()["items"]
                         if row["operationId"] == operation_id), None)
            if item is None or not item["canResume"]:
                raise ValueError(item["message"] if item else "Эта подготовка больше недоступна.")
            response = self._guest_preparation_job(operation_id, snapshot_id=item["sourceSnapshotId"])
            return {**response, "operationId": operation_id, "replayed": False}

    def cancel_run_guest_preparation(self, params):
        operation_id = self._guest_operation_id(params)
        self.require_mutations_allowed()
        accepted = self.guest_preparations.request_cancel(operation_id)
        if not accepted["accepted"]:
            return {"ok": True, "operationId": operation_id, "cancelRequested": False}
        with self.jobs_lock:
            scope = self.catalog_scope if (self.job["busy"]
                and self.job.get("kind") == "run-guest-preparation"
                and self.job.get("operationId") == operation_id) else None
            running = self.job["busy"]
            if scope is not None:
                self.job["cancelRequested"] = True
        if scope is not None:
            scope.cancel()
        elif not running:
            try:
                response = self._guest_preparation_job(operation_id, operation="cancel")
            except ValueError:
                response = {}  # The durable intent remains visible if another job wins.
            return {**response, "ok": True, "operationId": operation_id, "cancelRequested": True}
        return {"ok": True, "operationId": operation_id, "cancelRequested": True}

    def room_exchange_service(self):
        if self.run_snapshots is None:
            raise ValueError("Обмен комнат доступен в development-сборке.")
        with self.room_exchange_lock:
            if self.room_exchange is None:
                from launcher.room_exchange import RoomExchange
                from launcher.room_source import LocalRoomSources
                from launcher.room_transport import create_transport
                # This factory has no browser/environment override. Construction
                # and cached_state are local; transport starts only on an action.
                sources = LocalRoomSources(self.store, self.run_snapshots, self.world_observations,
                                           self.coordinator.active_runs)
                self.room_exchange = RoomExchange(self.store, create_transport(), source_resolver=sources.resolve,
                                                  busy=self._snapshot_preparation_busy, discovery=True)
            return self.room_exchange

    def room_exchange_state(self):
        from launcher.room_exchange import validate_public_state
        return validate_public_state(self.room_exchange_service().cached_state())

    def room_join_service(self):
        if self.run_snapshots is None or self.guest_preparations is None:
            raise ValueError("Вход в мир доступен в development-сборке.")
        with self.room_exchange_lock:
            if self.room_join is None:
                from launcher.room_join import RoomJoins
                exchange = self.room_exchange_service()
                if not callable(getattr(exchange, "set_join_handler", None)):
                    raise ValueError("Адаптер входа в мир недоступен.")
                self.room_join = RoomJoins(exchange, self.guest_preparations)
            return self.room_join

    def room_join_state(self):
        return self.room_join_service().cached_state()

    def room_appearance_service(self):
        if self.run_snapshots is None:
            raise ValueError("Внешность отдельного окна доступна в development-сборке.")
        with self.room_exchange_lock:
            if self.room_appearance is None:
                from launcher.room_appearance import RoomAppearance
                joins = self.room_join_service()
                if not callable(getattr(joins.exchange, "set_appearance_handler", None)):
                    raise ValueError("Адаптер внешности комнаты недоступен.")
                self.room_appearance = RoomAppearance(self.store, joins)
            return self.room_appearance

    def room_appearance_state(self):
        return self.room_appearance_service().cached_state()

    def apply_player_skin(self):
        if self.room_appearance is not None:
            try:
                self.room_appearance.apply_player_skin(self.player_name())
            except (OSError, ValueError, sqlite3.Error):
                # The profile is saved locally even if the game stops.
                pass

    def room_capabilities(self, profile):
        from launcher.room_capabilities import describe
        selected = dict(profile or {})
        if profile:
            from launcher import game
            record = game._record(self.store.folder(profile["id"]))
            if record.get("version") == profile["version"] and record.get("loader") == profile["loader"]:
                selected["loaderVersion"] = record.get("loader_version")
        return describe(selected, tcp_component=True)

    def room_tcp_service(self):
        if self.run_snapshots is None:
            raise ValueError("Подключение Vanilla через Steam доступно в development-сборке.")
        with self.room_exchange_lock:
            if getattr(self, "room_tcp", None) is None:
                from launcher.room_tcp_service import TcpRooms
                self.room_tcp = TcpRooms(self.room_exchange_service(), self.coordinator)
            return self.room_tcp

    def room_tcp_state(self):
        if self.run_snapshots is None:
            raise ValueError("Подключение Vanilla через Steam доступно в development-сборке.")
        from launcher.room_tcp_state import validate_state
        service = getattr(self, "room_tcp", None)
        if service is None:
            from launcher.room_tcp_service import FORMAT, RECIPE, POLICY, supported
            value = {"format": FORMAT, "supported": supported(), "recipe": RECIPE,
                     "identityPolicy": POLICY, "liveGameAcceptance": "NOT_RUN",
                     "runs": [], "hosts": [], "rooms": [], "connections": []}
        else:
            value = service.cached_state()
        return validate_state(value)

    def room_tcp_action(self, action, params):
        from launcher.room_tcp_service import _keys, _id
        self.scope.check()
        fields = {"roomTcpRefresh": set(), "roomTcpGrant": {"runId", "worldSessionId", "peerId"},
                  "roomTcpRevoke": {"hostId", "peerId"}, "roomTcpClose": {"hostId"},
                  "roomTcpConnect": {"targetId", "runId"}, "roomTcpDisconnect": {"connectionId"}}.get(action)
        if fields is None:
            raise ValueError("Неизвестное действие комнаты Vanilla.")
        _keys(params, fields)
        for key in fields:
            _id(params[key])
        if action not in {"roomTcpRevoke", "roomTcpClose", "roomTcpDisconnect"}:
            self.require_mutations_allowed()
        service = self.room_tcp_service()
        if action == "roomTcpRefresh":
            service.refresh()
        elif action == "roomTcpGrant":
            service.grant(params["runId"], params["worldSessionId"], params["peerId"])
        elif action == "roomTcpRevoke":
            service.revoke(params["hostId"], params["peerId"])
        elif action == "roomTcpClose":
            service.close_host(params["hostId"])
        elif action == "roomTcpConnect":
            service.connect(params["targetId"], params["runId"])
        else:
            service.disconnect(params["connectionId"])
        return {"ok": True, "roomTcp": self.room_tcp_state(), "roomExchange": self.room_exchange_state()}

    def room_appearance_action(self, action, params):
        from launcher.room_appearance_protocol import identity, keys, number, require
        self.scope.check()
        common = {"runId", "appearanceSessionId", "expectedRevision"}
        fields = {"roomAppearanceRefresh": set(),
                  "roomAppearanceSelect": common | {"skinId", "expectedMainRevision"},
                  "roomAppearanceSharing": common | {"sharing"},
                  "roomAppearanceMakeMain": common | {"expectedMainRevision"}}.get(action)
        require(fields is not None)
        keys(params, fields)
        if action != "roomAppearanceRefresh":
            self.require_mutations_allowed()
            for name in ("runId", "appearanceSessionId"):
                identity(params[name])
            number(params["expectedRevision"], 1)
        service = self.room_appearance_service()
        if action == "roomAppearanceRefresh":
            service.refresh()
        else:
            arguments = (params["runId"], params["appearanceSessionId"], params["expectedRevision"])
            if action == "roomAppearanceSelect":
                service.select(*arguments, params["skinId"], params["expectedMainRevision"])
            elif action == "roomAppearanceSharing":
                service.sharing(*arguments, params["sharing"])
            else:
                service.make_main(*arguments, params["expectedMainRevision"])
                self.experience.sync_game_wardrobes()
        return {"ok": True, "roomAppearance": service.cached_state()}

    def room_join_action(self, action, params):
        from launcher.room_join_protocol import identity, keys, number
        self.scope.check()
        fields = {"roomJoinRefresh": set(), "roomJoinGrant": {"offerId", "revision"},
                  "roomJoinRevoke": {"offerId", "revision"},
                  "roomJoinStart": {"targetId", "revision", "operationId", "profileId"},
                  "roomJoinCancel": {"joinId"}}.get(action)
        if fields is None:
            raise ValueError("Неизвестный запрос входа в мир.")
        keys(params, fields)
        for key in fields:
            number(params[key], 1) if key == "revision" else identity(params[key])
        if action != "roomJoinCancel":
            self.require_mutations_allowed()
        service = self.room_join_service()
        item_id = None
        if action == "roomJoinRefresh":
            service.refresh()
        elif action == "roomJoinGrant":
            item_id = service.grant(params["offerId"], params["revision"])
        elif action == "roomJoinRevoke":
            item_id = service.revoke(params["offerId"], params["revision"])
        elif action == "roomJoinCancel":
            item_id = service.cancel(params["joinId"])
        else:
            # Inspect the exact room outside App.lock. Once accepted, the normal
            # M2 launch repeats a local, idempotent guard at every spawn boundary.
            item_id = service.begin(params["targetId"], params["revision"], params["operationId"], params["profileId"])
            try:
                with self.lock:
                    started = self.action("play", {"id": params["profileId"], "guestPreparationId": params["operationId"], "roomJoinId": item_id})
            except BaseException:
                service.failed(item_id)
                raise
            return {"roomJoin": service.cached_state(), "itemId": item_id, "job": started["job"]}
        return {"roomJoin": service.cached_state(), "itemId": item_id}

    @staticmethod
    def _room_exchange_parameters(action, params):
        if not isinstance(params, dict):
            raise ValueError("Некорректный запрос обмена.")
        fields = {
            "roomExchangeRefresh": set(),
            "roomExchangeConnect": {"peerId", "roomId", "revision"} | ({"approvalId"} if "approvalId" in params else set()),
            "roomExchangeInvite": {"runId", "snapshotId", "peerId"},
            "roomExchangePreviewHost": {"runId", "snapshotId"},
            "roomExchangeGrant": {"previewId", "revision", "peerId", "contentIds"},
            "roomExchangeRevoke": {"offerId", "revision"},
            "roomExchangeGetOffer": {"peerId", "roomId", "revision"},
            "roomExchangeAccept": {"offerId", "revision", "allowExecutable", "allowCatalog"},
            "roomExchangeReceive": {"targetId"}, "roomExchangeResume": {"targetId"},
            "roomExchangeCancel": {"targetId"}, "roomExchangeSearch": {"targetId", "revision"},
            "roomExchangePrepare": {"searchJob", "targetId", "revision", "mode"} |
                ({"profileId"} if params.get("mode") == "existing" else {"name"}),
        }.get(action)
        if fields is None or set(params) != fields:
            raise ValueError("Некорректный запрос обмена.")
        for key in fields:
            value = params[key]
            if key.endswith("Id") or key == "searchJob":
                width = 64 if key == "snapshotId" else 10 if key == "searchJob" else 32
                if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{" + str(width) + "}", value):
                    raise ValueError("Некорректный идентификатор обмена.")
            elif key == "revision" and (type(value) is not int or not 1 <= value < 2**53):
                raise ValueError("Описание обмена устарело.")
            elif key in {"allowExecutable", "allowCatalog"} and type(value) is not bool:
                raise ValueError("Подтверди разрешения на получение файлов.")
            elif key == "mode" and (not isinstance(value, str) or value not in {"existing", "copy"}):
                raise ValueError("Выбери способ подготовки сборки.")
            elif key == "name" and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 48
                    or any(ord(char) < 32 or ord(char) == 127 for char in value)):
                raise ValueError("Укажи название отдельной сборки.")
            elif key == "contentIds" and (not isinstance(value, list) or len(value) > 4000
                    or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item) for item in value)
                    or len(value) != len(set(value))):
                raise ValueError("Выбери файлы из актуального описания передачи.")

    def room_exchange_action(self, action, params):
        self.scope.check()
        if self.run_snapshots is None:
            raise ValueError("Обмен комнат доступен в development-сборке.")
        self._room_exchange_parameters(action, params)
        # Network operations run outside App.lock. The HTTP handler authenticates
        # the caller before entering here; no peer bytes become local API tokens.
        if action != "roomExchangeCancel":
            self.require_mutations_allowed()
        service = self.room_exchange_service()
        if action == "roomExchangeConnect":
            from launcher.room_connect import connect
            return self.start_job(lambda status: connect(self, service, params, status), cancellable=True,
                                  job_data={"kind": "friend-connect"})
        if action == "roomExchangeInvite":
            from launcher.room_connect import invite
            item_id = invite(service, self.room_join_service(), params)
            return {"roomExchange": self.room_exchange_state(), "itemId": item_id}
        if action == "roomExchangePreviewHost":
            from launcher.room_exchange import validate_preview
            return validate_preview(service.preview_host(params["runId"], params["snapshotId"]))
        if action == "roomExchangeSearch":
            return self._room_exchange_search(service, params)
        if action == "roomExchangePrepare":
            return self._room_exchange_prepare(service, params)
        if action in {"roomExchangeRefresh", "roomExchangeReceive", "roomExchangeResume"}:
            target_id = params.get("targetId")
            with self.jobs_lock:
                if self.job["busy"]:
                    if (target_id and self.job.get("kind") == "room-exchange-receive"
                            and self.job.get("roomTargetId") == target_id and not self.job.get("cancelRequested")):
                        return {"job": self.job["id"]}
                    raise ValueError("Дождись завершения текущей операции.")

            def work(status):
                if target_id is None:
                    service.refresh()
                    if self.room_join is not None:
                        self.room_join.refresh()
                else:
                    method = service.resume if action == "roomExchangeResume" else service.receive
                    method(target_id, status=status)
                lifecycle.check()
                return {"ok": True, "message": "Состояние обмена обновлено.",
                        "roomExchange": self.room_exchange_state(), "roomTargetId": target_id}

            return self.start_job(work, cancellable=True,
                                  job_data={"kind": "room-exchange-receive" if target_id else "room-exchange-refresh",
                                            "roomTargetId": target_id})
        item_id = None
        if action == "roomExchangeGrant":
            item_id = service.grant(params["previewId"], params["revision"], params["peerId"],
                                    content_ids=tuple(params["contentIds"]))
        elif action == "roomExchangeRevoke":
            service.revoke(params["offerId"], params["revision"])
        elif action == "roomExchangeGetOffer":
            service.fetch_offer(params["peerId"], params["roomId"], params["revision"])
        elif action == "roomExchangeAccept":
            item_id = service.accept(params["offerId"], params["revision"], allow_executable=params["allowExecutable"],
                                     allow_catalog=params["allowCatalog"])
        elif action == "roomExchangeCancel":
            service.cancel(params["targetId"])
            with self.jobs_lock:
                scope = self.catalog_scope if (self.job["busy"] and self.job.get("kind") == "room-exchange-receive"
                    and self.job.get("roomTargetId") == params["targetId"]) else None
                if scope is not None:
                    self.job["cancelRequested"] = True
            if scope is not None:
                scope.cancel()
        if item_id is not None and (not isinstance(item_id, str) or not re.fullmatch(r"[a-f0-9]{32}", item_id)):
            raise ValueError("Не удалось подтвердить результат обмена.")
        return {"roomExchange": self.room_exchange_state(), "itemId": item_id}

    def _room_exchange_search(self, service, params):
        target_id, revision = params["targetId"], params["revision"]

        def inspect(status):
            from launcher import run_candidates, run_guest_preparation, run_manifest
            manifest = service.resolve_received_target(target_id, revision)
            retained = run_manifest.validate_manifest(manifest)
            snapshot_id = run_manifest.manifest_id(retained)
            report = run_candidates.find(self.store, retained, busy=self._snapshot_preparation_busy, status=status)
            lifecycle.check()
            # A cancel/replacement during the scan cannot authorize preparation.
            if service.resolve_received_target(target_id, revision) != retained:
                raise ValueError("Принятое описание изменилось. Повтори поиск.")
            with self.jobs_lock:
                self.room_candidate_search = {
                    "searchJob": self.job["id"], "targetId": target_id, "revision": revision,
                    "snapshotId": snapshot_id, "manifest": retained, "ready": False,
                    "profiles": frozenset(row["profileId"] for row in report["rows"] if row["compositionMatch"] == "exact"),
                }
            return {"ok": True, "message": "Проверка местных сборок завершена.", "roomTargetId": target_id,
                    "roomRevision": revision, "sourceSnapshotId": snapshot_id, "roomCandidateSearch": report,
                    "guestPreparation": run_guest_preparation.capability(retained, mode=self.store.get("mode", "local"))}

        # Only job acceptance is serialized with prepare's durable reserve.
        # The worker scans outside App.lock. A concurrent HTTP Search cannot
        # replace the window's authority halfway through accepting Prepare.
        with self.lock:
            return self.start_job(inspect, cancellable=True, job_data={"kind": "room-exchange-search",
                                  "roomTargetId": target_id, "roomRevision": revision})

    def _room_exchange_prepare(self, service, params):
        from launcher import run_manifest
        with self.lock:
            self.require_mutations_allowed()
            with self.jobs_lock:
                binding = self.room_candidate_search
                if (not binding or not binding["ready"] or binding["searchJob"] != params["searchJob"]
                        or binding["targetId"] != params["targetId"] or binding["revision"] != params["revision"]):
                    raise ValueError("Результат поиска комнаты устарел. Повтори поиск.")
                if params["mode"] == "existing" and params["profileId"] not in binding["profiles"]:
                    raise ValueError("Выбери совпадающую сборку из актуального поиска.")
                if params["mode"] == "copy" and binding["profiles"]:
                    raise ValueError("В поиске есть совпадающие сборки. Выбери подходящую или повтори поиск.")
                if self.job["busy"] and binding.get("guest") is None:
                    raise ValueError("Дождись завершения текущей операции.")
            received = service.resolve_received_target(params["targetId"], params["revision"])
            if received != binding["manifest"] or run_manifest.manifest_id(received) != binding["snapshotId"]:
                raise ValueError("Принятое описание изменилось. Повтори поиск.")
            # Ready means every received object was published to the owned CAS.
            # Preparation gets no new catalogue or peer-transfer permission.
            accepted = self.guest_preparations.reserve(binding["searchJob"], binding["snapshotId"], received,
                mode=params["mode"], profile_id=params.get("profileId"), name=params.get("name"), allow_catalog=False)
            operation_id = accepted["operationId"]
            with self.jobs_lock:
                prior = binding.get("guest")
                if prior is not None and prior["operationId"] != operation_id:
                    raise ValueError("Для этого описания уже принята другая подготовка.")
                claim = prior or {"operationId": operation_id, "job": None}
                binding["guest"] = claim
                if accepted["replayed"] or prior is not None:
                    current_job = claim["job"] if (self.job.get("id") == claim["job"]
                        and self.job.get("kind") == "run-guest-preparation" and self.job.get("operationId") == operation_id) else None
                    return {"operationId": operation_id, "job": current_job, "replayed": True}

            def accept(job_id):
                claim["job"] = job_id

            try:
                started = self._guest_preparation_job(operation_id, operation="start", snapshot_id=binding["snapshotId"], on_accept=accept)
            except lifecycle.OperationCancelled:
                raise
            except (ValueError, RuntimeError):
                return {"operationId": operation_id, "job": None, "replayed": False}
            return {**started, "operationId": operation_id, "replayed": False}

    def start_job(self, fn, *, profile=None, job_data=None, cancellable=False, allow_running=False,
                  cancel_scope=None, on_finish=None, on_accept=None):
        self.require_mutations_allowed()
        with self.jobs_lock:
            if self.job["busy"]:
                raise ValueError("Дождись завершения текущей операции.")
            if (job_data or {}).get("kind") == "run-snapshot-candidates":
                self.run_candidate_search = None
            if (job_data or {}).get("kind") == "room-exchange-search":
                self.room_candidate_search = None
            jid = secrets.token_hex(5)
            if on_accept is not None:
                # Memory-only acceptance under the same lock as job publication.
                # The callback must not acquire jobs_lock or perform disk I/O.
                on_accept(jid)
            self.job = {**(job_data or {}), "id": jid, "busy": True, "ok": True, "message": "Подготовка…"}
            operation_scope = (cancel_scope or lifecycle.CancellationScope()) if cancellable else self.scope
            self.catalog_scope = operation_scope if cancellable else None
            if cancellable:
                self.job["cancellable"] = True
        remove_cancel = self.scope.on_cancel(operation_scope.cancel) if cancellable else lambda: None

        def status(msg):
            lifecycle.check()
            with self.jobs_lock:
                self.job["message"] = str(msg)[:700]

        def progress(snapshot):
            with self.jobs_lock:
                if self.job["id"] == jid:
                    self.job.update(snapshot)

        status.progress = progress

        def finish(final):
            with self.jobs_lock:
                if self.job["id"] != jid:
                    return
                if (self.job.get("kind") in {"run-snapshot-candidates", "run-snapshot-candidate-recheck", "room-exchange-search"}
                        and (self.job.get("cancelRequested") or operation_scope.event.is_set())):
                    # These jobs only observe files. An accepted cancellation
                    # even after the final read must not authorize UI selection.
                    final = {"ok": False, "busy": False, "cancelled": True,
                              "message": ("Поиск местных сборок отменён." if self.job["kind"] in {"run-snapshot-candidates", "room-exchange-search"}
                                         else "Проверка выбранной сборки отменена. Текущий выбор сохранён.")}
                if self.job.get("kind") == "run-snapshot-candidates":
                    binding = self.run_candidate_search
                    if (binding and binding["searchJob"] == jid and final.get("ok")
                            and not final.get("cancelled")
                            and final.get("sourceSnapshotId") == binding["snapshotId"]):
                        binding["ready"] = True
                    else:
                        self.run_candidate_search = None
                if self.job.get("kind") == "room-exchange-search":
                    binding = self.room_candidate_search
                    if (binding and binding["searchJob"] == jid and final.get("ok") and not final.get("cancelled")
                            and final.get("roomTargetId") == binding["targetId"] and final.get("roomRevision") == binding["revision"]
                            and final.get("sourceSnapshotId") == binding["snapshotId"]):
                        binding["ready"] = True
                    else:
                        self.room_candidate_search = None
                if self.job.get("kind") == "catalog-install" and "items" not in final:
                    state = "cancelled" if final.get("cancelled") else "error"
                    items = [{**row, "status": state, "error": final["message"], "detail": ""}
                             if row["status"] not in catalog_batch.TERMINAL else dict(row)
                             for row in self.job.get("items", [])]
                    final.update(items=items, summary=catalog_batch.summary(items))
                if self.job.get("kind") == "friend-preflight":
                    self.job.pop("friendCode", None)
                self.job.update(final)
                self.job["cancellable"] = False
                if self.catalog_scope is operation_scope:
                    self.catalog_scope = None
            if on_finish is not None:
                on_finish(final)
            return final

        def worker():
            try:
                with self.activity():
                    with lifecycle.bind(operation_scope), self.coordinator.operation(wait=True, status=status):
                        self.scope.check()
                        if profile and not allow_running:
                            self.require_profile_idle(profile)
                        result = fn(status)
                final = ({**result, "busy": False} if isinstance(result, dict)
                         else {"message": result or "Готово.", "ok": True, "busy": False})
            except lifecycle.OperationCancelled:
                cancelled = ("Операция с датапаком отменена." if (job_data or {}).get("kind", "").startswith("datapack-")
                             else "Создание отдельной сборки отменено." if (job_data or {}).get("kind") == "run-snapshot-copy"
                             else "Подготовка Minecraft отменена. Сборка и проверенный кэш сохранены." if (job_data or {}).get("kind") == "run-snapshot-prepare"
                             else "Подготовка гостевой сборки остановлена. Её состояние сохранено в разделе «Друзья»." if (job_data or {}).get("kind") == "run-guest-preparation"
                             else "Поиск местных сборок отменён." if (job_data or {}).get("kind") == "run-snapshot-candidates"
                              else "Обмен остановлен. Проверенные файлы сохранены." if (job_data or {}).get("kind", "").startswith("room-exchange-")
                             else "Проверка выбранной сборки отменена. Текущий выбор сохранён." if (job_data or {}).get("kind") == "run-snapshot-candidate-recheck"
                             else "Установка отменена. Уже установленные группы сохранены.")
                final = {"message": "Лаунчер закрыт. Операция остановлена." if self.closing.is_set() else cancelled, "ok": False, "busy": False, "cancelled": True}
            except modrinth.NeedsReview as exc:
                final = {
                    "message": str(exc),
                    "ok": False,
                    "busy": False,
                    "review": exc.review,
                }
            except Exception as exc:
                if profile and not self.closing.is_set():
                    try:
                        build_errors.record_operation(self.store, profile, self.job["message"], exc)
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # Preserve the operation error if its history cannot be written.
                final = {
                    "message": str(exc)[:1000] or "Операция не удалась.",
                    "ok": False,
                    "busy": False,
                }
                if isinstance(exc, CommunityCatalogError) and exc.reason_code == "PUBLISH_RATE_BAN":
                    # Structured status reaches the existing UI job polling flow.
                    # It affects only publication; all other launcher APIs remain available.
                    final["publicationBan"] = {
                        "blockedUntil": exc.blocked_until,
                        "retryAfterSeconds": exc.retry_after,
                    }
            read_only_candidate_job = (job_data or {}).get("kind") in {
                "run-snapshot-candidates", "run-snapshot-candidate-recheck", "room-exchange-search",
            }
            if read_only_candidate_job:
                # A late accepted cancel is normalized by finish. Publish its
                # actual result before recording the notification, never a
                # success notice followed by a cancelled selection check.
                final = finish(final)
                if final is None:
                    return
            try:
                quiet = final["ok"] and (job_data or {}).get("action") in {"play", "afterGame"}
                if not quiet and not self.closing.is_set():
                    self.experience.notify(final["message"], "success" if final["ok"] else "error")
            except (OSError, sqlite3.Error):
                pass  # A history failure must not hide the operation's result.
            if not read_only_candidate_job:
                finish(final)

        def owned_worker():
            try:
                # Keep completion/notification cleanup inside the owned lifetime,
                # not just the main file transaction above.
                with self.activity():
                    worker()
            except lifecycle.OperationCancelled:
                finish({"message": "Лаунчер закрыт. Операция остановлена.", "ok": False, "busy": False, "cancelled": True})
            finally:
                remove_cancel()

        thread = None
        try:
            with self.lifecycle_lock:
                self.scope.check()
                thread = threading.Thread(target=owned_worker, daemon=True, name="blockharbor-operation")
                thread.start()
        except BaseException:
            # A failed thread creation has no worker to publish completion or
            # unregister its parent callback. Do not leave this window busy.
            # If a child actually started, its owned lifetime remains in charge.
            if thread is None or thread.ident is None:
                with self.jobs_lock:
                    if self.job["id"] == jid:
                        self.job.update(ok=False, busy=False, cancellable=False, message="Операция не удалась.")
                        if self.catalog_scope is operation_scope:
                            self.catalog_scope = None
                remove_cancel()
            raise
        return {"job": jid}

    def save_appearance(self, params, uploaded):
        if params.get("skinDestination") == "profile":
            return self.profile_autosave.save(params, uploaded)
        if "profileSession" in params or "profileRevision" in params:
            raise ValueError("Некорректный запрос автосохранения профиля.")
        store = self.store
        model = params.get("model", store.get("model", "classic"))
        skins._check_model(model)
        if params.get("skinDestination") == "java":
            current = self.skin_path()
            if not uploaded and not current.is_file():
                raise ValueError("Сначала выбери PNG со скином игрока.")
            pixels = skins.appearance_skin(uploaded or current, model)

            def save_for_java(status):
                digest = skins.save_texture(store.root, pixels)
                store.set_many({"skinDigest": digest, "model": model})
                self.experience.sync_game_wardrobes()
                return "PNG и модель сохранены. Теперь можно установить скин в Java-профиле."

            return self.start_job(save_for_java)

        nick = self.requested_nickname(params)
        mode = store.get("mode", "local")
        real = (self.account or {}).get("name") or params.get(
            "realName", store.get("realName")
        )
        if real:
            real = skins.validate_nickname(real)
        target = nick if mode == "local" else real
        current = self.skin_path()
        pixels = (
            skins.appearance_skin(uploaded or current, model)
            if uploaded or current.is_file()
            else None
        )
        profile = store.profile(params["id"])
        version, loader = profile["version"], profile["loader"]
        convert = bool(
            pixels
            and loader == "vanilla"
            and params.get("fabric") == "1"
            and aliases.skin_release(version, "fabric")
        )
        if convert:
            loader = "fabric"
        apply_skin = bool(pixels and aliases.skin_release(version, loader))
        if uploaded and not apply_skin:
            raise ValueError(
                f"Для скина выбери совместимую сборку с загрузчиком модов. Текущая сборка: {version} · {loader}."
            )
        if apply_skin and not target:
            raise ValueError("Укажи имя своего профиля Minecraft для установки скина.")
        if self.profile_running(profile["id"]) and (apply_skin or convert):
            raise ValueError(
                "Закрой Minecraft и ещё раз сохрани параметры, чтобы игра загрузила новый скин."
            )
        folder = store.folder(profile["id"])

        def save(status):
            values = {"nickname": nick, "realName": real or "", "model": model}
            if apply_skin:
                status("Применяем скин в сборке…")
                aliases.ensure_skin_support(folder, version, loader)
                values["skinDigest"] = skins.save_texture(store.root, pixels)
            if (
                mode != "local"
                and target
                and (version, loader) == ("1.20.1", "fabric")
                and (
                    target != nick or (folder / "config" / "nameprotect.json").is_file()
                )
            ):
                aliases.apply_alias(folder, target, nick)
            if apply_skin:
                skins.install_local_skin(pixels, folder, target, model)
            with store.connection() as db:
                if convert:
                    row = db.execute(
                        "UPDATE profiles SET loader='fabric' WHERE id=? AND loader='vanilla'",
                        (profile["id"],),
                    )
                    if row.rowcount != 1:
                        raise ValueError(
                            "Сборка изменилась во время сохранения. Открой профиль заново."
                        )
                db.executemany("REPLACE INTO settings VALUES (?, ?)", store.player_items(values))
            store.remember(values)
            self.experience.sync_game_wardrobes()
            return "Успешно сохранено"

        return self.start_job(save, profile=profile["id"])

    def import_card(self, src, pid):
        profile = self.store.profile(pid)
        if (profile["version"], profile["loader"]) != ("1.20.1", "fabric"):
            raise ValueError("Карточки игроков поддерживают сборки Fabric 1.20.1.")
        cards.read_card(src)
        payload = src.read_bytes()
        own_name = self.player_name()
        folder = self.store.folder(pid)

        def apply(status):
            status("Применяем карточку игрока и проверяем компоненты сборки…")
            with tempfile.TemporaryDirectory(dir=self.store.root) as td:
                card = Path(td) / "friend.bhplayer"
                card.write_bytes(payload)
                return cards.apply_card(card, folder, own_name=own_name)

        return self.start_job(apply, profile=pid)

    def save_settings(self, p):
        """Order one page's autosaves without locking unrelated game files."""
        session, revision = p.get("settingsSession"), p.get("settingsRevision")
        ordered = "settingsSession" in p or "settingsRevision" in p
        if ordered and (
            not isinstance(session, str)
            or not re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", session)
            or type(revision) is not int or not 1 <= revision <= 2**53 - 1
        ):
            raise ValueError("Некорректный запрос.")
        with self.settings_save_lock:
            def snapshot():
                privacy.save_snapshot(self.store)
                if "language" in p:
                    localization.save_snapshot(self.store)

            def receipt(saved_revision, **extra):
                fields = ("mode", "clientId", "memory", "steamAutoStart", "skinSharingEnabled", "allowPrivateMods", "language")
                saved = {key: self.store.get(key) for key in fields if key in p}
                if "steamAutoStart" in saved:
                    saved["steamAutoStart"] = _steam_start_enabled(saved)
                if "skinSharingEnabled" in saved:
                    saved["skinSharingEnabled"] = privacy.skin_sharing_enabled(self.store)
                if "allowPrivateMods" in saved:
                    saved["allowPrivateMods"] = privacy.private_mods_enabled(self.store)
                return {"ok": True, "settingsRevision": saved_revision, "settings": saved, **extra}

            moment = time.monotonic()
            self.settings_save_sessions = {
                key: value for key, value in self.settings_save_sessions.items()
                if moment - value[1] <= 3600
            }
            if ordered:
                prior = self.settings_save_sessions.get(session)
                if prior and revision <= prior[0]:
                    if revision == prior[0]:
                        # The database commit may have succeeded before an INI
                        # write failed. Retry its snapshots, never the old edit.
                        snapshot()
                    return receipt(prior[0], ignored=True)
                if prior is None and len(self.settings_save_sessions) >= 256:
                    raise ValueError("Некорректный запрос.")
            result = self._action("settings", p)
            # The database is already committed. Protect that revision even if
            # a following INI write fails, so a delayed older request cannot
            # overwrite it. Validation/DB failures do not consume a revision.
            if ordered:
                self.settings_save_sessions[session] = (revision, moment)
            snapshot()
            return receipt(revision) if ordered else result

    def action(self, action, p):
        self.scope.check()
        if action == "friendInviteRequest":
            self.require_mutations_allowed()
            if set(p) != {"peerId", "token"}:
                raise ValueError("Некорректный запрос.")
            self.room_exchange_service().ask_for_invite(p["peerId"], p["token"])
            return {"ok": True}
        if action in ROOM_TCP_ACTIONS:
            return self.room_tcp_action(action, p)
        if action in ROOM_APPEARANCE_ACTIONS:
            return self.room_appearance_action(action, p)
        if action in ROOM_JOIN_ACTIONS:
            return self.room_join_action(action, p)
        if action in ROOM_EXCHANGE_ACTIONS:
            return self.room_exchange_action(action, p)
        if action == "startRunGuestPreparation":
            return self.start_run_guest_preparation(p)
        if action == "resumeRunGuestPreparation":
            return self.resume_run_guest_preparation(p)
        if action == "cancelRunGuestPreparation":
            return self.cancel_run_guest_preparation(p)
        if action in {"getRunSharedInputs", "saveRunSharedInputs"}:
            if self.run_snapshots is None:
                raise ValueError("Выбор общих файлов доступен в development-сборке.")
            saving = action == "saveRunSharedInputs"
            keys = {"profileId", "revision", "paths"} if saving else {"profileId"}
            if (not isinstance(p, dict) or set(p) != keys
                    or not isinstance(p.get("profileId"), str)
                    or not re.fullmatch(r"[a-f0-9]{32}", p["profileId"])
                    or saving and (not isinstance(p.get("revision"), str)
                                   or not re.fullmatch(r"[a-f0-9]{64}", p["revision"])
                                   or not isinstance(p.get("paths"), list))):
                raise ValueError("Выбери общие файлы из актуального списка сборки.")
            from launcher import run_shared_inputs
            if not saving:
                # Only bounded names and metadata, never file bodies or a
                # caller-selected directory. No inventory is read at startup.
                return run_shared_inputs.describe(self.store, p["profileId"])
            self.require_mutations_allowed()
            with self.coordinator.operation():
                if self.job_snapshot()["busy"]:
                    raise ValueError("Дождись завершения текущей операции.")
                self.require_profile_idle(p["profileId"])
                return run_shared_inputs.save(self.store, p["profileId"], p["paths"], p["revision"])
        if action == "recheckRunSnapshotCandidate":
            return self.start_run_snapshot_candidate_recheck(p)
        if action == "cancelRunSnapshotCandidateRecheck":
            if self.run_snapshots is None:
                raise ValueError("Выбор по результату поиска доступен в development-сборке.")
            if (not isinstance(p, dict) or set(p) != {"job"}
                    or not isinstance(p["job"], str) or not re.fullmatch(r"[a-f0-9]{10}", p["job"])):
                raise ValueError("Укажи точную операцию проверки выбранной сборки.")
            with self.jobs_lock:
                if p["job"] != self.job["id"] or self.job.get("kind") != "run-snapshot-candidate-recheck":
                    raise ValueError("Эта проверка уже завершена или заменена новой операцией.")
                scope = self.catalog_scope if self.job["busy"] else None
                if scope is not None:
                    self.job["cancelRequested"] = True
            if scope is not None:
                scope.cancel()
            return {"ok": True, "cancelRequested": scope is not None}
        if action == "findRunSnapshotCandidates":
            return self.start_run_snapshot_candidates(p)
        if action == "cancelRunSnapshotCandidates":
            if self.run_snapshots is None:
                raise ValueError("Поиск по снимку доступен в development-сборке.")
            if not isinstance(p, dict) or set(p) != {"job"} or not isinstance(p["job"], str):
                raise ValueError("Некорректный запрос отмены поиска.")
            with self.jobs_lock:
                if p["job"] != self.job["id"] or self.job.get("kind") != "run-snapshot-candidates":
                    raise ValueError("Этот поиск уже завершён или заменён новой операцией.")
                scope = self.catalog_scope if self.job["busy"] else None
                if scope is not None:
                    self.job["cancelRequested"] = True
            if scope is not None:
                scope.cancel()
            return {"ok": True, "cancelRequested": scope is not None}
        if action == "createRunSnapshotCopy":
            return self.start_run_snapshot_copy(p)
        if action == "createRunSnapshotSearchCopy":
            return self.start_run_snapshot_search_copy(p)
        if action == "resumeRunSnapshotCopy":
            return self.start_run_snapshot_recovery(p)
        if action == "discardRunSnapshotCopy":
            return self.start_run_snapshot_recovery(p, discard=True)
        if action == "prepareRunSnapshotCopy":
            return self.start_run_snapshot_preparation(p)
        if action == "cancelRunSnapshotPreparation":
            if self.snapshot_preparation is None:
                raise ValueError("Подготовка Minecraft для копии доступна в development-сборке.")
            if (not isinstance(p, dict) or set(p) != {"job"}
                    or not isinstance(p["job"], str) or not re.fullmatch(r"[a-f0-9]{10}", p["job"])):
                raise ValueError("Укажи точную операцию подготовки Minecraft.")
            with self.jobs_lock:
                if p["job"] != self.job["id"] or self.job.get("kind") != "run-snapshot-prepare":
                    raise ValueError("Эта подготовка уже завершена или заменена новой операцией.")
                scope = self.catalog_scope if self.job["busy"] else None
                if scope is not None:
                    self.job["cancelRequested"] = True
            if scope is not None:
                scope.cancel()
            return {"ok": True, "cancelRequested": scope is not None}
        if action == "cancelRunSnapshotCopy":
            if self.run_snapshots is None:
                raise ValueError("Создание сборки из снимка доступно в development-сборке.")
            if (not isinstance(p, dict) or set(p) != {"job"}
                    or not isinstance(p["job"], str)):
                raise ValueError("Некорректный запрос отмены копирования.")
            with self.jobs_lock:
                if p["job"] != self.job["id"] or self.job.get("kind") != "run-snapshot-copy":
                    raise ValueError("Это копирование уже завершено или заменено новой операцией.")
                scope = self.catalog_scope if self.job["busy"] else None
                copy_id = self.job.get("copyId")
            if scope is not None:
                if not isinstance(copy_id, str) or not re.fullmatch(r"[a-f0-9]{32}", copy_id):
                    raise ValueError("Это копирование уже завершено или заменено новой операцией.")
                # Commit the cancellation intent before signalling the worker.
                # SQLite must not be entered while jobs_lock is held.
                self.snapshot_copies.request_cancel(copy_id)
                with self.jobs_lock:
                    if (self.job["id"] != p["job"] or self.job.get("kind") != "run-snapshot-copy"
                            or self.job.get("copyId") != copy_id or not self.job["busy"]
                            or self.catalog_scope is not scope):
                        scope = None
                    else:
                        self.job["cancelRequested"] = True
                if scope is not None:
                    scope.cancel()
            return {"ok": True, "cancelRequested": scope is not None}
        if action == "compareRunSnapshots":
            if self.run_snapshots is None:
                raise ValueError("Сравнение снимков запуска доступно в development-сборке.")
            if not isinstance(p, dict) or set(p) != {"requiredRunId", "candidateRunId"}:
                raise ValueError("Для сравнения нужны идентификаторы двух игровых запусков.")
            # Local metadata only: this read remains available during file work
            # and never accepts an object identifier, arbitrary path or URL.
            active_runs = self.coordinator.active_runs()
            result = self.run_snapshots.compare(
                p["requiredRunId"], p["candidateRunId"], active_runs,
            )
            from launcher import run_current_comparison
            current = run_current_comparison.unavailable()
            observer = getattr(self, "world_observations", None)
            if observer is not None:
                try:
                    # The observer owns progress for every active run. A pair
                    # filtered here would incorrectly prune other live worlds.
                    current = run_current_comparison.validate_public(observer.compare(
                        active_runs, p["requiredRunId"], p["candidateRunId"],
                    ))
                except lifecycle.OperationCancelled:
                    raise
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    # Optional live evidence cannot replace the saved-input
                    # result or authorize preparation of a different target.
                    current = run_current_comparison.unavailable()
            return {**result, "currentComposition": current}
        if action == "settings" and set(p) == {"language"}:
            # Interface preferences never acquire the Minecraft files lock or
            # rewrite account, privacy, memory, and launch-mode settings.
            self.require_mutations_allowed()
            return {"ok": True, "language": localization.save(self.store, p["language"])}
        if action == "settings":
            self.require_mutations_allowed()
            return self.save_settings(p)
        if action in {"cancelCatalogInstall", "cancelFriendPreflight"}:
            kind = "catalog-install" if action == "cancelCatalogInstall" else "friend-preflight"
            with self.jobs_lock:
                if p.get("job") != self.job["id"] or self.job.get("kind") != kind:
                    raise ValueError("Эта установка уже завершена или заменена новой операцией.")
                scope = self.catalog_scope if self.job["busy"] else None
                if scope is not None:
                    self.job["cancelRequested"] = True
            if scope is not None:
                scope.cancel()
            return {"ok": True, "cancelRequested": scope is not None}
        if action == "diagnostics" or any(action in service.ACTIONS for service in self.features):
            return self.feature_action(action, p)
        # Window-specific selection can change while another window prepares a
        # different build. Every filesystem mutation uses the shared operation lock.
        if action in {"select", "logout", "folder", "gameRunsFolder", "openSteam", "openDownloads", "saveSkin", "saveDiagnostics"}:
            return self._action(action, p)
        if action in {"retryBuild", "dismissBuild"}:
            self.require_mutations_allowed()
            return self.builds.resolve(p.get("id"), retry=action == "retryBuild")
        with self.coordinator.operation(wait=action == "create", timeout=2):
            return self._action(action, p)

    def _action(self, action, p, *, friend_restart=None):
        s = self.store
        if action == "diagnostics" or any(action in service.ACTIONS for service in self.features):
            return self.feature_action(action, p)
        self.require_mutations_allowed()
        if action in {"remove", "enableSteam", "skinInstall", "aliasInstall", "prepareSteam", "repairSteamSettings"}:
            if self.job_snapshot()["busy"]:
                raise ValueError("Дождись завершения текущей операции.")
            self.require_profile_idle(p["id"])
        if action == "friendPreflight":
            if not product.profile().development:
                raise ValueError("Сверка сборок доступна в Development.")
            from launcher import friend_preflight
            return friend_preflight.start(self, p)
        if action == "gameDistances":
            profile = s.profile(p["id"])
            folder = s.folder(p["id"])
            if "expected" in p:
                if (
                    self.profile_running(p["id"])
                    or self.job_snapshot()["busy"]
                ):
                    raise ValueError(
                        "Закрой Minecraft и дождись завершения операции перед изменением дальности."
                    )
                require_idle_files(folder)
                self.care.before_change(profile["id"], "Изменение дальности в игре")
                distances.apply(folder, profile["version"], p["expected"])
            return distances.preview(folder, profile["version"])
        if action == "resolveLocalMods" and product.game_features_enabled():
            if set(p) != {"id", "receipts"}:
                raise ValueError("Некорректный запрос.")
            return self.local_imports.start(self, p["id"], p["receipts"])
        if action in ("missingMods", "installMissingMods"):
            pid, event = p.get("id"), p.get("event")
            expected = {"id", "event"} if action == "missingMods" else {"id", "event", "revision"}
            failure = self.game_exit or {}
            if (set(p) != expected or failure.get("id") != event or failure.get("profile") != pid
                    or not failure.get("checkMissing") or not isinstance(pid, str)):
                raise ValueError("Ошибка запуска уже не актуальна.")
            self.require_profile_idle(pid)
            if action == "missingMods":
                return missing_mods.inspect(s, pid)
            return self.start_job(
                lambda status: missing_mods.install(self, pid, event, p["revision"], status),
                profile=pid, job_data={"kind": "missing-mods", "profileId": pid}, cancellable=True,
            )
        if action == "installModrinth":
            pid = p["id"]
            s.profile(pid)
            self.require_profile_idle(pid)
            if "items" in p:
                selected = modrinth._selections(p["items"])
                request = {"id": pid, "items": selected}
            else:
                request = {key: p[key] for key in ("id", "kind", "project", "version")}
                if p.get("source", "all") != "all":
                    request["source"] = p["source"]
                selected = [request]
            return self.start_job(
                lambda status: catalog_batch.install(
                    s, pid, selected, status, self.lock, p.get("acknowledgement", ""),
                    before_publish=lambda: self.care.before_change(pid, "Установка дополнений"),
                    transfer=self.transfers,
                    after_publish=lambda releases: [self.care.remember_project(pid, release, {"title": release.title, "description": release.description}) for release in releases],
                    on_progress=status.progress, review_request=request,
                    publisher=self.care.publish_addons, advisory=True,
                ), profile=pid, job_data=catalog_batch.initial_snapshot(pid, selected), cancellable=True
            )
        if action == "create":
            name, version, loader = input_profile(
                p.get("name"), p.get("version"), p.get("loader")
            )
            allow_without_steam = e4steam.notice_permission(p)
            if self.job_snapshot()["busy"]:
                raise ValueError("Дождись завершения текущей операции.")
            loader_catalog.require_supported(s.root / "game-cache", version, loader)
            if loader == "cleanroom":
                from launcher import cleanroom

                def create_cleanroom(status):
                    result = cleanroom.create_profile(s, self.care, name, status=status)
                    return {"ok": True, "message": "Создана отдельная тестовая сборка Cleanroom.", "profileId": result["id"]}

                return self.start_job(create_cleanroom, cancellable=True)
            steam_notice = allow_without_steam and not e4steam.support(version, loader)
            if builtin_mods.supported(version, loader):
                selected = s.get("active")

                def create_with_components(status):
                    def prepare(folder):
                        builtin_mods.prepare(s.root, folder, version, loader, status=status)
                        status.commit()

                    # Late completions must not steal selection from another build.
                    pid = s.create(name, version, loader, prepare=prepare, steam_notice=steam_notice,
                                   activate=lambda: self.builds.last_requested == status.row["id"]
                                   and s.get("active") == selected)
                    return {"ok": True, "message": "Сборка создана. Встроенные компоненты готовы.", "profileId": pid}

                return self.builds.submit(name, version, loader, create_with_components)
            pid = s.create(name, version, loader, steam_notice=steam_notice)
        elif action == "cleanroomCopy":
            from launcher import cleanroom

            source = s.profile(p["id"])
            if (source["version"], source["loader"]) != ("1.12.2", "forge"):
                raise ValueError("Для тестовой копии Cleanroom выбери сборку Forge 1.12.2.")
            cleanroom.require_ready(source["version"])
            if self.job_snapshot()["busy"]:
                raise ValueError("Дождись завершения текущей операции.")
            self.require_profile_idle(source["id"])
            name, _, _ = input_profile(p.get("name"), "1.12.2", "cleanroom")
            expected = p.get("fingerprint")
            if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise ValueError("Сначала проверь состав исходной сборки перед созданием тестовой копии.")

            def copy_cleanroom(status):
                if cleanroom.migration_preview(s, self.care, source["id"])["fingerprint"] != expected:
                    raise ValueError("Исходная сборка изменилась после проверки. Открой создание тестовой копии заново.")
                result = cleanroom.create_profile(s, self.care, name, source_pid=source["id"], status=status)
                return {"ok": True, "message": "Тестовая копия Cleanroom готова. Моды и миры находятся в отдельной сборке.",
                        "profileId": result["id"], "migration": result.get("migration")}

            return self.start_job(copy_cleanroom, profile=source["id"], cancellable=True)
        elif action == "purgeBuild":
            pid = p["id"]

            def purge(status):
                status("Безвозвратно удаляем файлы сборки…")
                self._require_execution_idle(pid)
                if self.profile_running(pid):
                    raise ValueError("Закрой все окна этой сборки перед удалением её файлов.")
                s.purge_profile(pid, before_remove=lambda: game_runs.purge_owned(s.root, pid))
                self.care.purge(pid)
                with s.connection() as db:
                    db.execute("DELETE FROM build_details WHERE profile=?", (pid,))
                    db.execute("DELETE FROM settings WHERE key=?", ("steamNotice:" + pid,))
                return "Файлы сборки удалены с диска."

            return self.start_job(purge)
        elif action in ("deleteBuild", "restoreBuild"):
            pid = p["id"]
            if self.job_snapshot()["busy"]:
                raise ValueError("Дождись завершения текущей операции и повтори.")
            if action == "deleteBuild":
                self._require_execution_idle(pid)
                if self.profile_running(pid):
                    raise ValueError(
                        "Закрой эту сборку в Minecraft или Prism перед удалением."
                    )
            s.move_profile(pid, restore=action == "restoreBuild")
            if action == "deleteBuild":
                self.prism_launches.pop(pid, None)
        elif action == "renameBuild":
            if set(p) != {"id", "name", "expected"}:
                raise ValueError("Некорректный запрос.")
            return {"ok": True, "name": s.rename_profile(p["id"], p["name"], p["expected"])}
        elif action == "select":
            with self.selection_lock:
                s.profile(p["id"])
                s.set("active", p["id"])
        elif action == "remove":
            self.require_profile_idle(p["id"])
            return self.care.mutate(p["id"], p["kind"], [p["name"]], "remove", force=True)
        elif action == "saveNickname":
            nick = self.requested_nickname(p)
            s.set("nickname", nick)
            return {"ok": True, "nickname": nick, "message": "Успешно сохранено"}
        elif action == "saveProfile":
            nick = self.requested_nickname(p)
            model = p.get("model")
            if model not in ("classic", "slim"):
                raise ValueError("Неизвестная модель.")
            real = p.get("realName", "").strip()
            if real:
                skins.validate_nickname(real)
            s.set_many({"realName": real, "nickname": nick, "model": model})
        elif action == "settings":
            import uuid

            client_id = p.get("clientId", s.get("clientId", ""))
            if not isinstance(client_id, str):
                raise ValueError("Client ID должен быть в формате UUID.")
            client_id = client_id.strip()
            if client_id:
                try:
                    client_id = str(uuid.UUID(client_id))
                except ValueError:
                    raise ValueError("Client ID должен быть в формате UUID.") from None
            mode = p.get("mode", s.get("mode", "local"))
            if mode not in ("local", "direct", "prism"):
                raise ValueError("Неизвестный режим запуска.")
            if mode == "direct" and not client_id:
                raise ValueError(
                    "Введи Client ID для входа через собственное приложение Microsoft."
                )
            memory = p.get("memory", s.get("memory", "auto"))
            if memory != "auto":
                memory = int(memory)
                if not 1024 <= memory <= 32768:
                    raise ValueError("Можно выделить от 1024 до 32768 МБ памяти.")
            changed_client = "clientId" in p and client_id != s.get("clientId")
            steam_auto = p.get("steamAutoStart", _steam_start_enabled(s))
            if not isinstance(steam_auto, bool):
                raise ValueError("Подтверди выбор автоматического запуска Steam.")
            skin_sharing = p.get("skinSharingEnabled", privacy.skin_sharing_enabled(s))
            if type(skin_sharing) is not bool:
                raise ValueError("Выбери, публиковать ли ник и скин для друзей.")
            normalized = {"memory": str(memory), "clientId": client_id, "mode": mode,
                          "steamAutoStart": "1" if steam_auto else "0",
                          "skinSharingEnabled": "1" if skin_sharing else "0"}
            if "allowPrivateMods" in p:
                if not product.profile().development or type(p["allowPrivateMods"]) is not bool:
                    raise ValueError("Проверь настройку обмена приватными модами.")
                normalized["allowPrivateMods"] = privacy.PRIVATE_AUTO if p["allowPrivateMods"] else "0"
            # An older window has its own account/mode. A partial preferences
            # save must not publish its omitted local values over newer defaults
            # selected in another window.
            values = {key: value for key, value in normalized.items() if key in p}
            # Ignore legacy flags without overwriting the previous preferences
            # in case the player rolls back to a client with these controls.
            if product.profile().development:
                values.pop("steamAutoStart", None)
            if privacy.fixed_shared_skins():
                values.pop("skinSharingEnabled", None)
            if "language" in p:
                values["language"] = localization.validate(p["language"])
            s.set_many(values)
            if changed_client:
                self.auth_generation += 1
                self.account = None
        elif action == "uninstallLauncher":
            if not self.shutdown:
                raise ValueError("Открой установленный BlockHarbor через его ярлык, чтобы запустить удаление.")
            if not self._can_update():
                raise ValueError("Закрой Minecraft и остальные окна BlockHarbor и дождись завершения загрузок перед удалением.")
            self._require_execution_idle()
            # The native wizard opens only after these exact Python/bootstrap
            # processes exit. It still performs its own full session checks and
            # offers the normal, default-preserve choice; this does not delete data.
            uninstall.launch()
            self.uninstall_pending = True
            self.later(0.5, self.request_close)
            return {"ok": True, "closing": True,
                    "message": "BlockHarbor закрывается. Сейчас откроется мастер удаления."}
        elif action == "logout":
            self.auth_generation += 1
            self.account = None
        elif action in ("skinInstall", "aliasInstall"):
            target = skins.validate_nickname(p.get("target", ""))
            profile = s.profile(p["id"])
            folder = s.folder(p["id"])
            starter = profile["version"] == "1.20.1" and profile["loader"] == "fabric"
            nickname = s.get("nickname")
            if action == "aliasInstall":
                if not starter:
                    raise ValueError(
                        "Автоустановка псевдонимов поддерживается для Fabric 1.20.1."
                    )
                skins.validate_nickname(nickname)
            elif not self.skin_path().is_file():
                raise ValueError("Сначала выбери PNG-скин.")

            def apply_local(status):
                if action == "aliasInstall":
                    status("Проверяем и устанавливаем компоненты отображения ника…")
                    aliases.apply_alias(folder, target, nickname)
                    return (
                        "Ник применён в сборке «"
                        + profile["name"]
                        + "». Перезапусти Minecraft."
                    )
                status("Проверяем и устанавливаем CustomSkinLoader…")
                aliases.ensure_skin_support(
                    folder, profile["version"], profile["loader"]
                )
                skins.install_local_skin(
                    self.skin_path(), folder, target, s.get("model", "classic")
                )
                return (
                    "Скин применён в сборке «"
                    + profile["name"]
                    + "». Перезапусти Minecraft."
                )

            return self.start_job(apply_local, profile=p["id"])
        elif action == "versions":

            def versions(status):
                status("Загружаем список релизов Minecraft…")
                rows = self.refresh_releases(force=True)
                return f"Доступно релизов: {len(rows)}."

            return self.start_job(versions)
        elif action == "signin":
            client = s.get("clientId")
            if not client:
                raise ValueError("Укажи одобренный Client ID в настройках.")
            generation = self.auth_generation

            def signin(status):
                from launcher import game

                account = game.login(client, status=status)
                with self.lock:
                    if generation != self.auth_generation:
                        raise ValueError(
                            "Настройки входа изменились. Войди в выбранный профиль ещё раз."
                        )
                    self.account = account
                return "Вход выполнен: " + account["name"]

            return self.start_job(signin)
        elif action in ("uploadSkin", "renameOnline"):
            if not self.account:
                raise ValueError("Нужен вход Microsoft во вкладке настроек.")
            session = self.account
            image = self.skin_path()
            nick = s.get("nickname")
            model = s.get("model", "classic")
            if action == "renameOnline":
                skins.validate_nickname(nick)

            def apply_online(status):
                status("Отправляем изменение в Minecraft…")
                if action == "renameOnline":
                    skins.change_name(nick, session["access_token"])
                    session["name"] = nick
                    return "Имя Java-профиля изменено."
                skins.upload_skin(image, model, session["access_token"])
                return "Скин загружен в профиль Minecraft. Перезайди в игру."

            return self.start_job(apply_online)
        elif action == "openSteam":
            return {"ok": True, "steamAction": friends.open_steam()}
        elif action == "openDownloads":
            file_exports.open_downloads()
            return {"ok": True}
        elif action == "saveSkin":
            name = skins.validate_nickname(s.get("nickname") or "BlockHarbor") + ".png"
            path = file_exports.save_to_downloads(name, skins.normalized_skin(self.skin_path()))
            return {"ok": True, "name": path.name, "path": str(path),
                    "message": "Скин сохранён в «Загрузки»: " + path.name}
        elif action == "saveDiagnostics":
            text = p.get("text")
            if not isinstance(text, str) or len(text.encode("utf-8")) > 1024 * 1024:
                raise ValueError("Размер отчёта должен быть не больше 1 МБ.")
            path = file_exports.save_to_downloads("BlockHarbor-diagnostics.txt", text.encode("utf-8-sig"))
            return {"ok": True, "name": path.name, "path": str(path),
                    "message": "Отчёт сохранён в «Загрузки»: " + path.name}
        elif action in ("prepareSteam", "repairSteamSettings"):
            pid = p["id"]
            profile = s.profile(pid)
            version, loader = profile["version"], profile["loader"]
            if not e4steam.support(version, loader):
                raise ValueError("Выбери совместимую сетевую сборку.")
            if self.profile_running(pid):
                raise ValueError("Закрой игру и повтори подготовку Steam.")
            folder = s.folder(pid)

            def prepare_steam(status):
                if action == "repairSteamSettings":
                    status("Проверяем настройки открытия мира…")
                    return steam_network.repair_settings(folder)
                e4steam.ensure(
                    folder,
                    version,
                    loader,
                    status,
                    cache_dir=s.root / "steam-mod-cache",
                )
                return "Файлы для игры через Steam готовы."

            return self.start_job(prepare_steam, profile=pid)
        elif action == "enableSteam":
            profile = s.profile(p["id"])
            if profile["loader"] != "vanilla" or not e4steam.support(
                profile["version"], "fabric"
            ):
                raise ValueError("Переход на Fabric для этой сборки недоступен.")
            if self.profile_running(profile["id"]):
                raise ValueError("Закрой Minecraft перед изменением загрузчика.")
            folder = s.folder(profile["id"])

            def enable(status):
                self.care.before_change(profile["id"], "Переход на Fabric для Steam")
                e4steam.ensure(
                    folder,
                    profile["version"],
                    "fabric",
                    status,
                    cache_dir=s.root / "steam-mod-cache",
                )
                s.enable_fabric(profile["id"])
                return f"Сборка «{profile['name']}» готова для Steam. Нажми «Играть»."

            return self.start_job(enable, profile=profile["id"])
        elif action == "play":
            from launcher import game

            if self.updates.pending and (not self.updates.pending.get("automatic") or self.updates.pending.get("stage") in {"preparing", "launching"}):
                raise ValueError("Запланировано обновление лаунчера. Отмени его в «Настройки → Загрузки и обновления» перед новым запуском игры.")

            pro = s.profile(p["id"])
            if any(row["busy"] and row["profileId"] == pro["id"] for row in self.builds.snapshot()):
                raise ValueError("Дождись завершения подготовки этой сборки.")
            guest_id = p.get("guestPreparationId")
            join_id = p.get("roomJoinId")
            join_service = self.room_join_service() if join_id is not None else None
            if join_id is not None:
                if "allowWithoutSteam" in p:
                    raise ValueError("Для входа в выбранный мир требуется Steam без смены способа соединения.")
                join_service.guard(join_id, guest_id, pro["id"])
            if "guestPreparationId" in p:
                if (self.guest_preparations is None or not isinstance(guest_id, str)
                        or not re.fullmatch(r"[a-f0-9]{32}", guest_id)):
                    raise ValueError("Выбери завершённую подготовку для запуска с проверкой.")
                # Validate authority before queuing any launch work. The worker
                # reads it again after waiting for the common operation lock.
                self.guest_preparations.for_launch(guest_id, pro["id"])
            allow_without_steam = e4steam.notice_permission(p)
            if pro["id"] in self.care.recovery_errors:
                raise ValueError(self.care.recovery_errors[pro["id"]])
            mode = s.get("mode", "local")
            if guest_id is not None and mode not in {"local", "direct"}:
                raise ValueError("Запуск гостевой сборки с проверкой предназначен для встроенного режима.")
            if pro["loader"] in ("bta", "cleanroom") and mode == "prism":
                raise ValueError("Этот профиль запускается встроенным движком BlockHarbor. Выбери локальный или прямой режим запуска в настройках; Prism для него не нужен.")
            session = self.account
            if mode == "direct" and not session:
                raise ValueError("Войди в Microsoft в настройках выбранного режима.")
            session = dict(session) if session else None
            nick = ""
            if mode == "local":
                nick = self.requested_nickname(p)
                # Persist the accepted explicit choice now. A launch queued
                # behind another window must never roll back a later edit.
                if "nickname" in p and nick != s.get("nickname"):
                    s.set("nickname", nick)
            # A queued launch keeps one identity even if another window logs
            # out, renames the account or changes the launch mode meanwhile.
            target = nick if mode == "local" else session["name"] if mode == "direct" else self.player_name()
            if friend_restart is not None:
                if not product.join_sync_enabled() and not (
                    friend_restart.lan_189 and steam_lan.eligible("1.8", "vanilla")
                    and steam_lan.eligible("1.8.9", "vanilla")
                ):
                    raise ValueError("Автоматическая сверка при входе отключена.")
                friend_restart.verify(pro, mode, target)
            lan_189 = friend_restart is not None and friend_restart.lan_189
            if "vanilla18Guest" in p:
                # A distinct user choice before launch. Neither the server nor
                # any mod can choose a client, a path or a remote address.
                if (p["vanilla18Guest"] is not True or not product.profile().development
                        or mode != "local" or pro["version"] != "1.8" or pro["loader"] != "vanilla"
                        or friend_restart is not None or join_id is not None or guest_id is not None
                        or allow_without_steam or not steam_lan.eligible("1.8", "vanilla")
                        or not steam_lan.eligible("1.8.9", "vanilla")):
                    raise ValueError("Этот сетевой запуск доступен только для локального профиля Vanilla 1.8.")
                if self.profile_running(pro["id"]):
                    raise ValueError("Сначала закрой запущенное окно этой сборки.")
                lan_189 = True
            guest_manifest = None
            appearance_service, appearance_primary = None, None
            if (self.run_snapshots is not None and mode in {"local", "direct"}
                    and pro["version"] == "1.21.1" and pro["loader"] == "neoforge"):
                try:
                    appearance_service = self.room_appearance_service()
                    if appearance_service.capability["supported"]:
                        # Freeze primary pixels before the job waits behind another
                        # operation. A later primary edit applies to later launches.
                        appearance_primary = appearance_service.capture_primary()
                except (OSError, ValueError, sqlite3.Error):
                    # Optional room history/cosmetics cannot block ordinary Play.
                    # Explicit M4 admission was guarded independently above.
                    appearance_service, appearance_primary = None, None

            def play(status):
                if friend_restart is None:
                    return play_once(status)
                friend_restart.verify(s.profile(pro["id"]), mode, target)
                plan = friend_restart.install(self, status)
                try:
                    return play_once(status)
                except BaseException:
                    # Restore only our unchanged additions and only if Java did not start.
                    if plan is not None and not self.profile_running(pro["id"]):
                        plan.rollback()
                    raise
                finally:
                    if plan is not None:
                        plan.close()

            def play_once(status):
                nonlocal guest_manifest
                # Re-read after waiting for another launcher's file operation.
                pro.update(s.profile(pro["id"]))
                if lan_189 and (pro["version"], pro["loader"]) != ("1.8", "vanilla"):
                    raise ValueError("Сборка изменилась. Выбери Vanilla 1.8.")
                if pro["id"] in self.care.recovery_errors:
                    raise ValueError(self.care.recovery_errors[pro["id"]])
                if guest_id is not None:
                    from launcher import run_candidates
                    selected = self.guest_preparations.for_launch(guest_id, pro["id"])
                    guest_manifest = selected["manifest"]
                    status("Проверяем сохранённый состав перед игровым запуском…")
                    run_candidates.recheck(s, guest_manifest, pro["id"],
                                           busy=self._snapshot_preparation_busy, status=status)
                    lifecycle.check()
                if join_service is not None:
                    join_service.guard(join_id, guest_id, pro["id"])
                source = s.folder(pro["id"]).resolve()
                run_id = self.coordinator.claim(pro["id"], concurrent=True, share_worlds=True)
                try:
                    slot = self.coordinator.run_slot(run_id)
                    if appearance_primary is not None:
                        appearance_service.prepare_run(run_id, pro["id"], slot, appearance_primary, player_name=target)
                    if join_service is not None:
                        join_service.claimed(join_id, run_id, slot)
                    self.metrics.prepare(pro["id"], run_id=run_id)
                    if lan_189:
                        if slot != 0 or guest_id is not None or join_service is not None:
                            raise ValueError("Оставь открытым одно окно Vanilla 1.8 и подключись заново.")
                        folder = game_runs.vanilla_189_guest(s.root, pro["id"])
                    else:
                        folder = game_runs.prepare(s.root, pro["id"], source, slot, status, share_worlds=True)
                    with self.process_lock:
                        self.launch_runs[run_id] = {"profile": pro["id"], "folder": folder, "slot": slot}
                        if product.join_sync_enabled() and mode in ("local", "direct") and guest_id is None:
                            self.launch_runs[run_id].update(joinPlayer=target, joinMode=mode, lan189=lan_189,
                                returnToWorld=friend_restart.resume if friend_restart else None)
                        elif (product.profile().development and mode == "local" and slot == 0
                              and guest_id is None and join_service is None and not allow_without_steam
                              and pro["version"] == "1.8" and pro["loader"] == "vanilla"
                              and steam_lan.eligible("1.8.9", "vanilla")):
                            self.launch_runs[run_id].update(legacy18=True, lan189=lan_189,
                                                            joinPlayer=target, joinMode=mode)
                            if friend_restart is not None:
                                self.launch_runs[run_id]["legacyResume"] = friend_restart.resume.selection
                    return launch_claimed(status, run_id, folder, slot)
                finally:
                    # Release only this attempt; another window can use the same build.
                    with self.process_lock:
                        retained = any(run_id in group for group in (self.games, self.prism_games, self.prism_launches, self.prism_waiting))
                        if not retained:
                            if join_service is not None:
                                join_service.failed(join_id)
                            if self.room_appearance is not None:
                                self.room_appearance.process_ended(run_id)
                            if self.room_join is not None:
                                self.room_join.adapters.discard(run_id)
                            if getattr(self, "room_tcp", None) is not None:
                                self.room_tcp.discard(run_id)
                            self.launch_runs.pop(run_id, None)
                            self.coordinator.release(run_id)
                            if self.execution_snapshots is not None:
                                self.execution_snapshots.discard(run_id)
                            self.metrics.finish(pro["id"], 0, run_id=run_id)

            def memory_for_launch():
                configured = s.get("performanceMemory:" + pro["id"], s.get("memory", "auto"))
                return automatic_heap() if configured == "auto" else int(configured)

            def launch_claimed(status, run_id, folder, slot):
                if allow_without_steam:
                    e4steam.acknowledge_notice(s, pro["id"], pro["version"], pro["loader"])
                image = self.skin_path()
                client_version = "1.8.9" if lan_189 else pro["version"]
                skin_result = skin_network.prepare_player(
                    s, folder, client_version, pro["loader"], target,
                    image if image.is_file() else None, s.get("model", "classic"),
                    mode=mode, status=status, notify=self.experience.notify,
                )
                if lan_189:
                    # Both clients use protocol 47. The invitation is for a 1.8
                    # world. Use the actual patch version for all JVM bindings.
                    # Ordinary Play and the host never touch this directory.
                    status("Готовим Vanilla 1.8.9 для входа в мир 1.8…")
                    cache = s.root / "game-cache"
                    installed = game.install(client_version, "vanilla", cache, folder, status)
                    prepared = game.prepare_launch(cache, folder, expected_installed=installed,
                                                   expected_version=client_version, expected_loader="vanilla")
                    def before_lan_start():
                        selected = s.profile(pro["id"])
                        if (selected["version"], selected["loader"]) != ("1.8", "vanilla"):
                            raise ValueError("Сборка изменилась. Выбери Vanilla 1.8.")
                        if friend_restart is not None:
                            friend_restart.verify(selected, mode, target)
                        if game_runs.vanilla_189_guest(s.root, pro["id"]) != folder:
                            raise ValueError("Папка сетевого клиента изменилась.")
                        skin_network.enforce_privacy(s, folder)
                    status("Запускаем сетевой клиент Vanilla 1.8.9…")
                    process = game.launch_local(
                        cache, folder, nick, memory_mb=memory_for_launch(), status=status,
                        before_start=before_lan_start, prepared=prepared, require_lan=True,
                        vanilla_skin=skin_result.get("vanilla") if isinstance(skin_result, dict) else None)
                    self._track_game(process, pro, run_id=run_id, folder=folder, slot=slot)
                    return "Для мира Vanilla 1.8 запущен сетевой клиент 1.8.9."
                omitted = builtin_mods.omitted(folder, pro["version"], pro["loader"])
                if "steam" not in omitted and e4steam.ensure_if_supported(
                    folder,
                    pro["version"],
                    pro["loader"],
                    status,
                    cache_dir=s.root / "steam-mod-cache",
                ) and "bridge" not in omitted:
                    room_bridge.prepare(folder, pro["version"], pro["loader"])
                def prepare_wardrobe(loader_version=None):
                    # Restore missing dependencies first. A swallowed optional
                    # warning must still fail closed if an active built-in
                    # selector is incompatible with the actual loader.
                    result = self.experience.prepare_game_wardrobe(
                        pro["id"], status=status, player_name=target,
                        player_id=game._java_offline_uuid(target) if mode == "local" else (session or {}).get("id") if mode == "direct" else None,
                        instance_dir=folder, loader_version=loader_version,
                    )
                    builtin_mods.require_loader(folder, pro["version"], pro["loader"], loader_version)
                    return result
                if mode == "prism":
                    from launcher import prism

                    with self.process_lock:
                        self.launch_runs[run_id]["prismLaunching"] = True
                    process = prism.launch(
                        s.root,
                        folder,
                        pro["name"],
                        pro["version"],
                        pro["loader"],
                        memory_for_launch(),
                        status,
                        on_game=lambda child: self._track_game(child, pro, prism=True, run_id=run_id, folder=folder, slot=slot),
                        on_waiting=lambda child: self._prism_waiting(run_id, child),
                        on_done=lambda: self._prism_done(run_id),
                        on_prepared=prepare_wardrobe,
                        before_start=lambda: skin_network.enforce_privacy(s, folder),
                    )
                    with self.process_lock:
                        run = self.launch_runs.get(run_id)
                        if run is not None:
                            run["prismLaunching"] = False
                            self.prism_launches[run_id] = process
                            if process.poll() is None:
                                run["prismEngine"] = process
                                if run_id not in self.prism_games:
                                    self.coordinator.attach(run_id, process, stage="prism")
                            if run.get("prismDone"):
                                self._finish_prism_wait(run_id)
                    return "Запуск передан Prism. При первом входе заверши настройку аккаунта."
                cache = s.root / "game-cache"
                installed = game.install(pro["version"], pro["loader"], cache, folder, status,
                                         **({"required_loader_version": guest_manifest["runtime"]["loaderVersion"]}
                                            if guest_manifest is not None else {}))
                launch_options = {}
                def before_game_start():
                    skin_network.enforce_privacy(s, folder)
                    if join_service is not None:
                        join_service.guard(join_id, guest_id, pro["id"])
                if self.execution_snapshots is not None:
                    from launcher import run_shared_inputs
                    # One completed install choice feeds cosmetics, command
                    # construction and the capture of this actual slot folder.
                    prepared = game.prepare_launch(
                        cache, folder, expected_installed=installed,
                        expected_version=pro["version"], expected_loader=pro["loader"],
                    )
                    loader_version = prepared.loader_version
                    launch_options = {
                        "prepared": prepared,
                        "capture": lambda value: self.execution_snapshots.capture(
                            run_id, pro["id"], slot, value,
                            **run_shared_inputs.capture_options(
                                self.store, pro["id"], required_manifest=guest_manifest,
                            ), status=status,
                            **({"required_manifest": guest_manifest} if guest_manifest is not None else {}),
                        ),
                    }
                    execution_factory = self._execution_factory(prepared, run_id, pro["id"], slot)
                    if execution_factory is not None:
                        launch_options["execution_factory"] = execution_factory
                    if execution_factory is not None and self.run_snapshots is not None:
                        launch_options["observe_world"] = prepared.loader == "neoforge"
                        if prepared.loader == "vanilla":
                            try:
                                tcp_service = self.room_tcp_service()
                            except lifecycle.OperationCancelled:
                                raise
                            except (OSError, ValueError, sqlite3.Error):
                                # This optional observer must not turn broken
                                # room history into a failure of ordinary Play.
                                launch_options.pop("execution_factory", None)
                            else:
                                launch_options["on_tcp_world_prepared"] = lambda plan: tcp_service.register(plan, pro["name"][:80].strip())
                        eligible = (prepared.version == "1.21.1" and prepared.loader == "neoforge"
                                    and prepared.loader_version == "21.1.267" and not prepared.java and e4steam.CORE_VERSION == "0.3.8"
                                    and e4steam.installed(folder, pro["version"], pro["loader"]))
                        if eligible:
                            current_join = join_service or self.room_join_service()
                            from launcher.room_connect import host_identity
                            local_identity = (current_join.exchange.transport.local_identity()
                                              if join_service is not None else host_identity(current_join))
                            if local_identity is not None and current_join.capability["supported"]:
                                if join_service is not None:
                                    local_identity = join_service.guard(join_id, guest_id, pro["id"])
                                launch_options["join_context"] = {"runId": run_id, "profileId": pro["id"], "slot": slot,
                                                                  "expectedSteamId": local_identity}
                                launch_options["on_join_prepared"] = current_join.register
                                launch_options["join_required"] = join_service is not None
                                if appearance_primary is not None:
                                    launch_options["appearance_context"] = appearance_service.launch_context(run_id)
                                    launch_options["on_appearance_prepared"] = appearance_service.register
                                    launch_options["appearance_required"] = False
                    if join_service is not None and "join_context" not in launch_options:
                        raise ValueError("Выбранный запуск не поддерживает подтверждённый вход через Steam.")
                else:
                    # Legacy/source profiles retain their existing launch contract.
                    record = game._record(folder)
                    loader_version = record.get("loader_version") if (
                        record.get("id") == installed
                        and record.get("version") == pro["version"]
                        and record.get("loader") == pro["loader"]
                        and record.get("cache") == str(cache.resolve())
                    ) else None
                prepare_wardrobe(loader_version)
                if friend_restart is not None:
                    from launcher.friend_adapter import Selection
                    if isinstance(friend_restart.resume.selection, Selection):
                        launch_options["friend_return"] = True
                memory = memory_for_launch()
                if mode == "local":
                    if isinstance(skin_result, dict):
                        selected = skin_result.get("vanilla") or skin_result.get("lan_skin")
                        if selected is not None:
                            launch_options["vanilla_skin"] = selected
                    process = game.launch_local(
                        cache, folder, nick, memory_mb=memory, status=status,
                        before_start=before_game_start,
                        **launch_options,
                    )
                else:
                    process = game.launch(
                        cache, folder, session, memory_mb=memory, status=status,
                        before_start=before_game_start,
                        **launch_options,
                    )
                self._track_game(process, pro, run_id=run_id, folder=folder, slot=slot)
                return f"Запущен Minecraft {pro['version']} · {pro['name']} · окно {slot + 1}."

            return self.start_job(play, profile=pro["id"],
                                  job_data={"action": "play", "profileId": pro["id"],
                                            **({"kind": "lan-guest"} if lan_189 else
                                               {"kind": "friend-mods"} if friend_restart else {}),
                                            **({"roomJoinId": join_id} if join_id is not None else {}),
                                            **({"guestPreparationId": guest_id} if guest_id is not None else {})},
                                  allow_running=True,
                                  on_finish=friend_restart.finish if friend_restart is not None else
                                            (lambda final: join_service.failed(join_id) if not final.get("ok") else None)
                                            if join_service is not None else None)
        elif action in {"folder", "gameRunsFolder"}:
            s.profile(p["id"])
            folder = s.folder(p["id"]) if action == "folder" else game_runs.profile_directory(s.root, p["id"])
            if not folder.is_dir():
                raise ValueError("Папки дополнительных окон появятся после повторного запуска сборки.")
            if sys.platform == "win32":
                self.window.open_windows_folder(folder)
            else:
                subprocess.Popen(
                    ["open" if sys.platform == "darwin" else "xdg-open", str(folder)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        else:
            raise ValueError("Действие не найдено.")
        return {"ok": True}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 64

    def server_bind(self):
        # A numeric loopback origin never needs a reverse DNS lookup. An
        # offline Windows resolver may otherwise stall startup for seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    server_version = "BlockHarbor"
    # Simple writes have fixed wire schemas. Account roles, external paths
    # and options for other operations must never travel with these actions.
    action_fields = {
        **dict.fromkeys(("select", "folder", "gameRunsFolder", "deleteBuild", "purgeBuild", "restoreBuild"), {"id"}),
        "create": {"name", "version", "loader", "allowWithoutSteam"},
        "retryBuild": {"id"}, "dismissBuild": {"id"},
        "resolveLocalMods": {"id", "receipts"},
        "friendInviteRequest": {"peerId", "token"},
        "friendPreflight": {"id", "code"}, "cancelFriendPreflight": {"job"},
        "settings": {"settingsSession", "settingsRevision", "mode", "memory", "clientId",
                     "steamAutoStart", "skinSharingEnabled", "allowPrivateMods", "language"},
        "saveNickname": {"nickname"},
        "saveProfile": {"nickname", "realName", "model"},
        "logout": set(),
    }

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def handle(self):
        def abort():
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        remove = self.app.scope.on_cancel(abort)
        try:
            with self.app.activity():
                super().handle()
        except (lifecycle.OperationCancelled, BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            remove()

    @property
    def app(self):
        return self.server.app

    def reply(
        self, code, body, content="application/json; charset=utf-8", cache="no-store", *, skin_model=None
    ):
        # Only the dedicated error field of failed API responses is system
        # text. Never walk successful payloads, logs, metadata, or user fields.
        if code >= 400 and isinstance(body, dict) and isinstance(body.get("error"), str):
            body = {**body, "error": system_messages.translate(
                body["error"], localization.current(self.app.store))}
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if skin_model in ("slim", "classic"):
            self.send_header("X-BlockHarbor-Skin-Model", skin_model)
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)

    def security_headers(self):
        # The same policy also covers streamed exports and their ticket replies.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; script-src-attr 'none'; style-src 'self'; img-src 'self' data: https://cdn.modrinth.com; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )

    def trusted(self, need_token):
        host = "127.0.0.1:" + str(self.server.server_port)
        origins = self.headers.get_all("Origin", [])
        fetch_sites = self.headers.get_all("Sec-Fetch-Site", [])
        if (
            self.headers.get_all("Host", []) != [host]
            or (origins and origins != ["http://" + host])
            or (fetch_sites and fetch_sites not in (["same-origin"], ["none"]))
        ):
            self.reply(403, {"error": "Доступ только из локального окна."})
            return False
        if need_token:
            supplied = self.headers.get_all("Authorization", [])
            if len(supplied) != 1 or not hmac.compare_digest(
                supplied[0].encode(), b"Bearer " + self.app.token.encode()
            ):
                self.reply(
                    403, {"error": "Открой BlockHarbor.exe, чтобы восстановить сессию."}
                )
                return False
            self.app.last_seen = time.monotonic()
        return True

    def body_length(self):
        # This server accepts bounded Content-Length bodies only. Reject
        # ambiguous framing instead of choosing one of conflicting headers.
        values = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_all("Transfer-Encoding", [])
            or len(values) != 1
            or not re.fullmatch(r"[0-9]{1,20}", values[0])
        ):
            raise ValueError("Некорректная длина запроса.")
        return int(values[0])

    def request_target(self):
        """Only unambiguous, origin-form requests from the desktop UI."""
        try:
            target = urlsplit(self.path)
            if (not self.path.startswith("/") or target.netloc or target.scheme
                    or "#" in self.path or "\\" in target.path or "//" in target.path
                    or any(part in (".", "..") for part in target.path.split("/"))):
                raise ValueError
            if target.query:
                # All API parameters are single-valued, including blank values
                # and keys whose spelling was percent-encoded by the browser.
                values = parse_qs(target.query, keep_blank_values=True, max_num_fields=64, errors="strict")
                if any(not key or len(items) != 1 or "\x00" in key or "\x00" in items[0]
                       for key, items in values.items()):
                    raise ValueError
            return target
        except ValueError:
            self.reply(400, {"error": "Некорректный запрос."})
            return None

    def json_object(self, length):
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Передача запроса прервана.")

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("В запросе повторяется имя поля.")
                result[key] = value
            return result

        def invalid_number(_):
            raise ValueError("Некорректное число в запросе.")

        def finite_number(value):
            number = float(value)
            if not math.isfinite(number):
                invalid_number(value)
            return number

        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                              parse_constant=invalid_number, parse_float=finite_number)
        except (UnicodeError, RecursionError):
            raise ValueError("Некорректный запрос.") from None
        if not isinstance(data, dict):
            raise ValueError("Ожидается объект запроса.")

        def validate(value, depth=0):
            if depth > 32:
                raise ValueError("Некорректный запрос.")
            if isinstance(value, dict):
                for key, child in value.items():
                    validate(key, depth + 1)
                    validate(child, depth + 1)
            elif isinstance(value, list):
                for child in value:
                    validate(child, depth + 1)
            elif isinstance(value, str) and re.search(r"[\x00\ud800-\udfff]", value):
                raise ValueError("Некорректный запрос.")

        validate(data)
        return data

    def do_GET(self):
        u = self.request_target()
        if u is None:
            return
        attachment = u.path.startswith("/api/build-download/")
        content_icon = u.path.startswith("/api/content-icon/")
        media_image = u.path.startswith("/api/media/")
        if not self.trusted(
            u.path not in STATIC and not attachment and not content_icon and not media_image
        ):
            return
        try:
            if media_image:
                try:
                    if not u.path.endswith(".png"):
                        raise ValueError("Нет изображения.")
                    path = self.app.experience.media(u.path.removeprefix("/api/media/").removesuffix(".png"))
                    return self.reply(200, path.read_bytes(), "image/png", cache="private, max-age=31536000, immutable")
                except (ValueError, OSError):
                    return self.reply(404, b"", "image/png")
            if u.path == "/api/profile-receipt":
                params = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                return self.reply(200, self.app.profile_autosave.read_receipt(params))
            if u.path == "/api/feature":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                action = q.pop("action", "")
                result = self.app.feature_action(action, q, read=True)
                if action == "experienceState" and isinstance(result, dict) and "gameWardrobe" in result:
                    result = {**result, "gameWardrobe": system_messages.translate_field(
                        result["gameWardrobe"], "hint", localization.current(self.app.store))}
                return self.reply(200, result)
            if attachment:
                ticket = u.path.removeprefix("/api/build-download/")
                cookie = SimpleCookie(self.headers.get("Cookie", "")).get("bh_export")
                try:
                    file, name = self.app.downloads.take(
                        ticket, cookie.value if cookie else ""
                    )
                except ValueError as error:
                    return self.reply(403, {"error": str(error)})
                with file:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header(
                        "Content-Disposition",
                        "attachment; filename=BlockHarbor.zip; filename*=UTF-8''"
                        + quote(name, safe=""),
                    )
                    self.send_header(
                        "Content-Length", str(os.fstat(file.fileno()).st_size)
                    )
                    self.send_header("Cache-Control", "no-store")
                    self.security_headers()
                    self.end_headers()
                    while block := file.read(1024 * 1024):
                        lifecycle.check()
                        self.wfile.write(block)
                return
            if content_icon:
                try:
                    if not u.path.endswith(".png"):
                        raise ValueError("Изображение не найдено.")
                    digest = u.path.removeprefix("/api/content-icon/").removesuffix(
                        ".png"
                    )
                    image = self.app.store.icons.read(digest)
                except (OSError, ValueError):
                    return self.reply(404, b"", "image/png")
                return self.reply(
                    200,
                    image,
                    "image/png",
                    cache="private, max-age=31536000, immutable",
                )
            if u.path in STATIC:
                path = HERE / "ui" / STATIC[u.path]
                payload = path.read_bytes()
                if u.path == "/":
                    opening = None
                    if product.profile().development and re.fullmatch(r"window=[a-f0-9]{24}", u.query):
                        if hmac.compare_digest(u.query[7:], self.app.window.marker):
                            opening = self.app.store.opening_appearance
                    payload = launcher_html(payload, opening)
                    if opening is not None and getattr(self.app.window, "_native_helper", False):
                        payload = payload.replace(b'<html lang="ru"', b'<html lang="ru" data-native-host="true"', 1)
                self.reply(200, payload, MIME[path.suffix])
            elif u.path == "/api/state":
                with self.app.lock:
                    state = self.app.state()
                self.reply(200, state)
            elif u.path == "/api/room-exchange":
                if u.query:
                    raise ValueError("Некорректный запрос обмена.")
                self.reply(200, self.app.room_exchange_state())
            elif u.path == "/api/room-join":
                if u.query:
                    raise ValueError("Некорректный запрос входа в мир.")
                self.reply(200, self.app.room_join_state())
            elif u.path == "/api/room-appearance":
                if u.query:
                    raise ValueError("Некорректный запрос внешности окна.")
                self.reply(200, self.app.room_appearance_state())
            elif u.path == "/api/room-tcp":
                if u.query:
                    raise ValueError("Некорректный запрос комнаты Vanilla.")
                self.reply(200, self.app.room_tcp_state())
            elif u.path == "/api/catalog/sources":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                self.reply(200, catalog_sources.describe(self.app.store.profile(q["id"]), q["kind"], q.get("q", "")))
            elif u.path in ("/api/modrinth/filters", "/api/catalog/filters"):
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                options = modrinth.catalog_filters.schema(q["kind"])
                if "q" not in q and "id" in q:
                    from launcher import catalog_loaders
                    with lifecycle.bind(self.app.scope):
                        options.update(catalog_loaders.describe(self.app.store.root / "game-cache",
                                                               self.app.store.profile(q["id"]), q["kind"]))
                self.reply(
                    200,
                    modrinth.dependency_suggestions(q["q"]) if "q" in q else options,
                )
            elif u.path == "/api/mod-conflicts":
                q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                if q.get("refresh", "0") not in {"0", "1"}:
                    raise ValueError("Некорректный режим проверки модов.")
                with lifecycle.bind(self.app.scope):
                    result = compatibility.instance_report(self.app.store, q.get("id", ""),
                                                           refresh=q.get("refresh") == "1")
                self.reply(200, system_messages.mod_conflicts(result, localization.current(self.app.store)))
            elif u.path == "/api/steam/check":
                q = parse_qs(u.query)
                result = dict(steam_network.check(self.app.store, q["id"][0]))
                language = localization.current(self.app.store)
                for field in ("log", "configNote", "modNote"):
                    if isinstance(result.get(field), str):
                        result[field] = system_messages.translate(result[field], language)
                self.reply(200, result)
            elif u.path == "/api/steam/compatibility":
                q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                pid, acknowledged = q.get("id"), False
                if pid is not None:
                    profile = self.app.store.profile(pid)
                    version, loader = profile["version"], profile["loader"]
                    acknowledged = e4steam.notice_acknowledged(
                        self.app.store.settings(), pid, version, loader
                    )
                else:
                    _, version, loader = input_profile("Сборка", q.get("version"), q.get("loader"))
                result = e4steam.compatibility(version, loader, acknowledged=acknowledged)
                result["message"] = system_messages.translate(
                    result["message"], localization.current(self.app.store)
                )
                if pid is not None:
                    result["id"] = pid
                self.reply(200, result)
            elif u.path in ("/api/modrinth/check", "/api/catalog/check"):
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                result = modrinth.check(
                    self.app.store, q["id"], q["kind"], q["project"], q["version"], source=q.get("source", "all")
                )
                self.reply(200, result)
            elif u.path in ("/api/modrinth/search", "/api/modrinth/versions", "/api/catalog/search", "/api/catalog/versions"):
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                store = self.app.store
                if u.path.endswith("/search"):
                    result = self.app.catalog_search.search(
                        store.profile(q["id"]),
                        q["kind"],
                        q.get("q", ""),
                        q.get("offset", 0),
                        json.loads(q.get("filters", "{}")),
                        q.get("sort", "relevance"),
                        source=q.get("source", "all"),
                        installed_files=modrinth._files(store.content_folder(q["id"], q["kind"]), q["kind"], include_disabled=True),
                    )
                else:
                    result = modrinth.versions(store, q["id"], q["kind"], q["project"], source=q.get("source", "all"))
                self.reply(200, result)
            elif u.path in {"/api/datapacks/state", "/api/datapacks/worlds"}:
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                with lifecycle.bind(self.app.scope):
                    service = self.app.datapack_service()
                    result = (service.worlds(q.get("id", "")) if u.path.endswith("/worlds") else
                              service.state(q.get("id", ""), q.get("scope", "build"), q.get("world", "")))
                    result["running"] = self.app.profile_running(q.get("id", ""))
                    result["runningReason"] = "Выйди из Minecraft этой сборки перед изменением датапаков." if result["running"] else ""
                self.reply(200, result)
            elif u.path == "/api/build-import/state":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                self.reply(200, self.app.build_import_service().snapshot(q.get("token"),
                           details=q.get("details") == "1", after=q.get("after")))
            elif u.path == "/api/job":
                self.reply(200, self.app.ui_job_snapshot())
            elif u.path == "/api/releases":
                query = parse_qs(u.query)
                force = query.get("refresh") == ["1"]
                try:
                    if not force and query.get("cached") == ["1"]:
                        versions = self.app.release_catalog()
                    else:
                        versions = self.app.refresh_releases(force=force)
                    result = {"versions": versions, "stale": False}
                except lifecycle.OperationCancelled:
                    raise
                except (OSError, ValueError, preparation.DownloadError):
                    result = {"versions": self.app.release_catalog(), "stale": True, "message": "Не удалось обновить каталог Mojang. Доступны сохранённые версии."}
                result["allVersions"] = self.app.version_catalog()
                self.reply(200, result)
            elif u.path == "/api/loaders":
                q = parse_qs(u.query, keep_blank_values=True)
                _, version, _ = input_profile("Сборка", q.get("version", [None])[0], "vanilla")
                with lifecycle.bind(self.app.scope):
                    lifecycle.check()
                    result = loader_catalog.availability(
                        self.app.store.root / "game-cache", version, refresh=q.get("refresh") == ["1"]
                    )
                self.reply(200, result)
            elif u.path == "/api/cleanroom/migration":
                from launcher import cleanroom

                q = parse_qs(u.query, keep_blank_values=True)
                pid = q.get("id", [None])[0]
                cleanroom.require_ready("1.12.2")
                if self.app.job_snapshot()["busy"]:
                    raise ValueError("Дождись завершения текущей операции.")
                self.app.require_profile_idle(pid)
                with lifecycle.bind(self.app.scope), self.app.coordinator.operation():
                    result = cleanroom.migration_preview(self.app.store, self.app.care, pid)
                runtime = cleanroom.availability("1.12.2")
                result["components"] = [
                    {"name": "Cleanroom", "version": runtime["loaderVersion"]},
                    {"name": "Temurin Java", "version": cleanroom.CATALOG["java"]["id"].removeprefix("temurin-")},
                    *runtime["components"],
                ]
                self.reply(200, result)
            elif u.path == "/api/card":
                store = self.app.store
                real = self.app.player_name()
                image = self.app.skin_path()
                self.reply(
                    200,
                    cards.build_card(
                        real,
                        store.get("nickname") or real,
                        image if image.is_file() else None,
                    ),
                    "application/octet-stream",
                )
            elif u.path == "/api/skin.png":
                self.reply(
                    200, skins.normalized_skin(self.app.skin_path()), "image/png"
                )
            elif u.path == "/api/preview":
                buf = io.BytesIO()
                skins.skin_preview(
                    self.app.skin_path(),
                    parse_qs(u.query).get(
                        "model", [self.app.store.get("model", "classic")]
                    )[0],
                ).save(buf, format="PNG")
                self.reply(200, buf.getvalue(), "image/png")
            else:
                self.reply(404, {"error": "Страница не найдена."})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            self.reply(400, {"error": str(exc)})

    def do_POST(self):
        u = self.request_target()
        if u is None:
            return
        if u.path == "/api/window":
            if not self.trusted(False):
                return
            try:
                length = self.body_length()
                if not 0 < length <= 1024:
                    raise ValueError("Некорректное событие окна.")
                data = self.json_object(length)
                if u.query or set(data) != {"token", "event", "page"}:
                    raise ValueError("Некорректное событие окна.")
                supplied = data.get("token")
                if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), self.app.token.encode()):
                    return self.reply(403, {"error": "Сессия окна недействительна."})
                return self.reply(200, self.app.page_event(data.get("event"), data.get("page")))
            except (ValueError, TypeError, AttributeError):
                return self.reply(400, {"error": "Некорректное событие окна."})
        if not self.trusted(True):
            return
        error_target = None
        try:
            length = self.body_length()
            if u.path.startswith(("/api/build-import/", "/api/datapacks/")) and u.path.count("/") != 3:
                raise ValueError("Некорректный запрос.")
            if u.path.startswith("/api/datapacks/"):
                endpoint = u.path.rsplit("/", 1)[-1]
                if endpoint not in {"preview", "install", "change", "discard"}:
                    raise ValueError("Неизвестная операция с датапаком.")
                if endpoint != "discard":
                    self.app.require_mutations_allowed()
                with lifecycle.bind(self.app.scope):
                    if endpoint == "preview":
                        if not 0 < length <= MAX_ADDON:
                            raise ValueError("ZIP датапака пуст или превышает допустимый размер.")
                        q = {k: v[0] for k, v in parse_qs(u.query).items()}
                        pid = q.get("id", "")
                        self.app.store.profile(pid)
                        result = self.app.datapack_service().preview(
                            pid, q.get("scope", "build"), q.get("world", ""),
                            q.get("name", ""), self.rfile, length,
                        )
                        result = {**result, "errors": list(result.get("errors", []))}
                        result["running"] = self.app.profile_running(pid)
                        result["runningReason"] = "Выйди из Minecraft этой сборки перед установкой датапака." if result["running"] else ""
                        if result["running"]:
                            result["blocked"] = True
                            result.setdefault("errors", []).append(
                                "Выйди из Minecraft этой сборки перед установкой датапака."
                            )
                        return self.reply(200, result)
                    if not 0 < length <= 16 * 1024:
                        raise ValueError("Некорректный запрос операции с датапаком.")
                    data = self.json_object(length)
                    if endpoint == "install":
                        return self.reply(200, self.app.start_datapack_install(data))
                    if endpoint == "change":
                        return self.reply(200, self.app.start_datapack_change(data))
                    return self.reply(200, self.app.datapack_service().discard(data.get("token")))
            if u.path.startswith("/api/build-import/"):
                endpoint = u.path.rsplit("/", 1)[-1]
                # Stopping owned work must remain possible while an update or
                # uninstall blocks starting new mutations.
                if endpoint not in {"cancel", "discard"}:
                    self.app.require_mutations_allowed()
                service = self.app.build_import_service()
                with lifecycle.bind(self.app.scope):
                    if endpoint == "preview":
                        return self.reply(200, service.stage(self.rfile, length))
                    if endpoint == "manual":
                        if not 0 <= length <= MAX_ADDON:
                            raise ValueError("Недопустимый размер ручного файла.")
                        q = {k: v[0] for k, v in parse_qs(u.query).items()}
                        return self.reply(200, service.manual(q.get("token"), q.get("file"), self.rfile, length))
                    if not 0 < length <= 512 * 1024:
                        raise ValueError("Некорректный запрос импорта.")
                    data = self.json_object(length)
                    token = data.get("token")
                    if endpoint == "install":
                        return self.reply(200, self.app.start_build_import(token, data.get("optional", []), data.get("revision")))
                    if endpoint == "cancel":
                        return self.reply(200, service.cancel(token))
                    if endpoint == "discard":
                        return self.reply(200, service.discard(token))
                    raise ValueError("Неизвестная операция импорта.")
            if u.path == "/api/catalog/check":
                if not 1 <= length <= 32 * 1024:
                    raise ValueError("Выбранный список дополнений слишком большой.")
                data = self.json_object(length)
                with lifecycle.bind(self.app.scope):
                    result = catalog_batch.check_selection(self.app.store, data["id"], data["items"])
                return self.reply(200, result)
            if u.path in ("/api/build-export", "/api/mrpack-export"):
                if not 0 < length <= 1024:
                    raise ValueError("Некорректный запрос выгрузки.")
                data = self.json_object(length)
                if (u.query or set(data) - {"id", "worlds", "loaderFiles", "saveToDownloads"}
                        or any(type(value) is not bool for key, value in data.items() if key != "id")):
                    raise ValueError("Некорректный запрос выгрузки.")
                pid, worlds = data["id"], data.get("worlds") is True
                archive = tempfile.TemporaryFile(dir=self.app.store.root)
                loader_file_count = 0
                try:
                    with lifecycle.bind(self.app.scope), self.app.lock, self.app.coordinator.operation():
                        if self.app.job_snapshot()["busy"]:
                            raise ValueError("Дождись завершения текущей операции.")
                        if worlds:
                            folder = self.app.store.folder(pid)
                            if self.app.profile_running(pid):
                                raise ValueError(
                                    "Закрой эту сборку перед выгрузкой миров."
                                )
                            require_idle_files(folder)
                        if u.path == "/api/mrpack-export":
                            self.app.require_profile_idle(pid)
                            name = self.app.packs.export_pack(pid, archive)
                        else:
                            from launcher import game, loader_files

                            include_loader = data.get("loaderFiles", True) is not False
                            profile = self.app.store.profile(pid)
                            if include_loader and profile["loader"] == "neoforge":
                                with game._install_lock(self.app.store.root / "game-cache"):
                                    loader_files.prepare_export(self.app.store, pid)
                                    name = build_archive.export_build(
                                        self.app.store, pid, archive, worlds, include_loader_files=True,
                                    )
                            else:
                                name = build_archive.export_build(self.app.store, pid, archive, worlds)
                            with zipfile.ZipFile(archive) as prepared:
                                manifest = json.loads(prepared.read(build_archive.MANIFEST))
                                if manifest.get("loaderFiles") is True:
                                    inputs = json.loads(prepared.read(loader_files.SECTION + "/" + loader_files.MANIFEST))
                                    loader_file_count = 1 + len(inputs["libraries"])
                            archive.seek(0)
                        if data.get("saveToDownloads") is not True:
                            ticket, cookie = self.app.downloads.issue(archive, name)
                    if data.get("saveToDownloads") is True:
                        with archive:
                            archive.seek(0)
                            saved = file_exports.save_stream_to_downloads(name, archive)
                        return self.reply(200, {"saved": True, "name": saved.name, "path": str(saved),
                                               "loaderFiles": loader_file_count > 0,
                                               "loaderFileCount": loader_file_count})
                except BaseException:
                    archive.close()
                    raise
                url = "/api/build-download/" + ticket
                response = json.dumps(
                    {"download": url, "name": name, "loaderFiles": loader_file_count > 0,
                     "loaderFileCount": loader_file_count}, ensure_ascii=False
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response)))
                self.send_header("Cache-Control", "no-store")
                self.security_headers()
                self.send_header(
                    "Set-Cookie",
                    f"bh_export={cookie}; Path={url}; Max-Age=300; HttpOnly; SameSite=Strict",
                )
                self.end_headers()
                self.wfile.write(response)
                return
            if u.path == "/api/cover":
                if not 0 < length <= 12 * 1024 * 1024:
                    raise ValueError("Размер обложки: до 12 МБ.")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("Передача обложки прервана.")
                pid = parse_qs(u.query).get("id", [""])[0]
                with self.app.lock, self.app.coordinator.operation():
                    self.app.require_mutations_allowed()
                    return self.reply(200, self.app.experience.set_cover(pid, raw))
            if u.path in ("/api/build-import", "/api/mrpack-import"):
                maximum = 2 * 1024**3 if u.path == "/api/mrpack-import" else build_archive.MAX_ZIP
                if not 0 < length <= maximum:
                    raise ValueError("Выбери .mrpack размером до 2 ГБ." if u.path == "/api/mrpack-import" else "Выбери ZIP сборки размером до 8 ГБ.")
                with tempfile.TemporaryFile(dir=self.app.store.root) as archive:
                    if length > shutil.disk_usage(self.app.store.root).free:
                        raise ValueError("Недостаточно места на диске для ZIP сборки.")
                    remaining = length
                    while remaining:
                        block = self.rfile.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError("Передача ZIP прервана.")
                        archive.write(block)
                        remaining -= len(block)
                    with self.app.lock, self.app.coordinator.operation():
                        self.app.require_mutations_allowed()
                        if self.app.job_snapshot()["busy"]:
                            raise ValueError("Дождись завершения текущей операции.")
                        if u.path == "/api/mrpack-import":
                            archive.seek(0)
                            result = self.app.packs.stage_import(archive)
                        else:
                            result = build_archive.import_build(self.app.store, archive)
                return self.reply(200, result)
            if u.path in ("/api/profile", "/api/skin-preview"):
                if not 0 <= length <= 1024 * 1024:
                    raise ValueError("Файл скина превышает 1 МБ.")
                parameters = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                if set(parameters) - {"nickname", "realName", "model", "id", "fabric", "skinDestination",
                                      "profileSession", "profileRevision"}:
                    raise ValueError("Некорректный запрос.")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("Передача скина прервана.")
                if u.path == "/api/skin-preview":
                    preview = io.BytesIO()
                    detected = skins.detect_skin_model(raw)
                    skins.skin_preview(raw, parameters.get("model", "classic")).save(
                        preview, format="PNG"
                    )
                    return self.reply(200, preview.getvalue(), "image/png", skin_model=detected)
                if parameters.get("skinDestination") == "profile":
                    revision = parameters.get("profileRevision")
                    if revision is not None:
                        if not re.fullmatch(r"[1-9][0-9]{0,15}", revision):
                            raise ValueError("Некорректный запрос автосохранения профиля.")
                        parameters["profileRevision"] = int(revision)
                    return self.reply(200, self.app.save_appearance(parameters, raw))
                with self.app.lock, self.app.coordinator.operation():
                    self.app.require_mutations_allowed()
                    return self.reply(200, self.app.save_appearance(parameters, raw))
            if u.path == "/api/file":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                skin = q.get("kind") == "skin"
                card = q.get("kind") == "card"
                limit = 65536 if card else (1024 * 1024 if skin else MAX_ADDON)
                if not 0 < length <= limit:
                    raise ValueError("Недопустимый размер файла.")
                with tempfile.TemporaryDirectory(dir=self.app.store.root) as td:
                    tmp = Path(td) / "upload"
                    with tmp.open("wb") as out:
                        left = length
                        while left:
                            part = self.rfile.read(min(1 << 20, left))
                            if not part:
                                raise ValueError("Передача файла прервана.")
                            out.write(part)
                            left -= len(part)
                    operation = q.get("dependencies")
                    if operation in ("plan", "install"):
                        if q["kind"] != "mods":
                            raise ValueError("Зависимости доступны только для модов.")
                        pid, name = q["id"], q["name"]
                        with lifecycle.bind(self.app.scope), self.app.coordinator.operation():
                            self.app.require_mutations_allowed()
                            self.app.require_profile_idle(pid)
                            if self.app.job_snapshot()["busy"]:
                                raise ValueError("Дождись завершения текущей операции.")
                            if operation == "install":
                                error_target = (pid, "Установка " + name + " с зависимостями")
                            report, request = modrinth.manual_plan(self.app.store, pid, name, tmp)
                            if operation == "plan":
                                return self.reply(200, report)
                            try:
                                message = modrinth.install_selection(
                                    self.app.store, pid, request["items"], lambda _: None, self.app.lock,
                                    q.get("acknowledgement", ""), local_mod=(name, tmp), request=request,
                                    transfer=self.app.transfers,
                                    before_publish=lambda: self.app.care.before_change(pid, "Добавление мода с зависимостями"),
                                    after_publish=lambda releases: [self.app.care.remember_project(pid, r) for r in releases],
                                    publisher=self.app.care.publish_addons,
                                )
                            except modrinth.NeedsReview as exc:
                                return self.reply(200, {"review": exc.review})
                            return self.reply(200, {"ok": True, "message": message})
                    with self.app.lock, self.app.coordinator.operation():
                        self.app.require_mutations_allowed()
                        if card:
                            return self.reply(200, self.app.import_card(tmp, q["id"]))
                        if skin:
                            skins.validate_skin(tmp)
                            digest = skins.save_texture(self.app.store.root, skins.normalized_skin(tmp))
                            self.app.store.set("skinDigest", digest)
                            self.app.experience.sync_game_wardrobes()
                        else:
                            if self.app.job_snapshot()["busy"]:
                                raise ValueError("Дождись завершения текущей операции.")
                            self.app.require_profile_idle(q["id"])
                            if q.get("check") != "1":
                                error_target = (q["id"], "Добавление файла " + q["name"])
                            if q.get("check") == "1":
                                return self.reply(200, modrinth.manual_check(
                                    self.app.store, q["id"], q["kind"], q["name"], tmp
                                ))
                            self.app.care.before_change(q["id"], "Добавление файла " + q["name"])
                            self.app.store.import_file(
                                q["id"], q["kind"], q["name"], tmp, allow_loader_mismatch=True
                            )
                            if q["kind"] == "mods" and product.game_features_enabled():
                                pid, name = q["id"], q["name"]
                                file = self.app.store.content_folder(pid, "mods") / name
                                token = self.app.local_imports.remember(pid, name, modrinth.file_stamp(file))
                                if operation == "batch":
                                    return self.reply(200, {"ok": True, "receipt": token})
                                job = self.app.local_imports.start(self.app, pid, [token])
                                return self.reply(200, {"ok": True, **job})
                            return self.reply(200, {"ok": True})
                return self.reply(200, {"ok": True})
            if u.path != "/api/action" or u.query or not 1 <= length <= 2 * 1024 * 1024:
                raise ValueError("Некорректный запрос.")
            data = self.json_object(length)
            action = data.pop("action", None)
            if not isinstance(action, str) or not action:
                raise ValueError("Неизвестная операция.")
            if action in self.action_fields and data.keys() - self.action_fields[action]:
                raise ValueError("Некорректный запрос.")
            if action == "settings" and "memory" in data and data["memory"] != "auto":
                value = data["memory"]
                if type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,5}", str(value)):
                    raise ValueError("Можно выделить от 1024 до 32768 МБ памяти.")
            if action == "fitWindow":
                attached = self.app.window.adjust(data.get("marker"))
                return self.reply(200, {"attached": attached, "customChrome": getattr(self.app.window, "custom_chrome", False)})
            if action == "windowControl":
                if data.get("command") == "downloads":
                    file_exports.open_downloads()
                    return self.reply(200, {"ok": True})
                return self.reply(200, self.app.window.control(data.get("command"), data.get("marker")))
            if action in ROOM_EXCHANGE_ACTIONS:
                result = self.app.room_exchange_action(action, data)
            elif action in ROOM_JOIN_ACTIONS:
                result = self.app.room_join_action(action, data)
            elif action in ROOM_APPEARANCE_ACTIONS:
                result = self.app.room_appearance_action(action, data)
            elif action in ROOM_TCP_ACTIONS:
                result = self.app.room_tcp_action(action, data)
            elif action == "diagnostics" or any(action in service.ACTIONS for service in self.app.features):
                result = self.app.feature_action(action, data)
            else:
                with self.app.lock:
                    result = self.app.action(action, data)
            self.reply(200, result)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            if error_target and not self.app.closing.is_set():
                try:
                    build_errors.record_operation(self.app.store, *error_target, exc)
                except (OSError, ValueError, sqlite3.Error):
                    pass
            self.reply(400, {"error": str(exc) or "Операция не удалась."})


def run():
    if sys.argv[1:] == ["--desktop-host"]:
        from launcher.desktop_host import main as desktop_host_main
        raise SystemExit(desktop_host_main())
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=default_root())
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--profile", help="Open a build from its desktop shortcut")
    parser.add_argument("--prepare-legacy-acceptance", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--legacy-forge-source", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.data = platforms.validate_data_root(args.data)
    if args.prepare_legacy_acceptance:
        if args.data.resolve() == default_root().resolve():
            raise ValueError("Для проверки специальных профилей укажи отдельную тестовую папку через --data.")
        from launcher import legacy_acceptance
        legacy_acceptance.prepare_data(args.data, source_pid=args.legacy_forge_source)
        return
    if args.legacy_forge_source:
        raise ValueError("Источник тестовой копии используется только с --prepare-legacy-acceptance.")
    app = App(args.data)
    monitor = None
    try:
        app.initialize_first_run()
        if args.profile:
            app.store.profile(args.profile)
            app.store.set("active", args.profile)
        with Server(("127.0.0.1", 0), Handler) as server:
            server.app = app
            app.shutdown = server.shutdown
            url = "http://127.0.0.1:" + str(server.server_port) + "/#" + app.token

            def watch():
                while not app.closing.wait(0.2):
                    # Explicit X has priority over games, queues and update waits.
                    # A hidden native frame is still alive and does not enter here.
                    if not args.no_browser and app.window_closed():
                        app.request_close(reason="user")
                        return
                    try:
                        with app.activity():
                            app.game_running()
                            app.background_maintenance()
                    except lifecycle.OperationCancelled:
                        return
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # A maintenance error must not disable X detection.

            monitor = threading.Thread(target=watch, daemon=True, name="blockharbor-session")
            monitor.start()
            if args.no_browser:
                print(url, flush=True)
            else:
                app.window.show(url)
                app.start_starter_components_in_background()
                app.start_steam_in_background()
                app.updates.start_auto()
            if not app.closing.is_set():
                server.serve_forever(poll_interval=0.2)
    finally:
        app.close()
        if monitor:
            monitor.join(timeout=2)
    if getattr(app.window, "startup_error", None):
        raise RuntimeError(app.window.startup_error)


if __name__ == "__main__":
    try:
        run()
    except StartupCancelled:
        pass
    except Exception as e:
        if sys.platform != "win32":
            raise
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, str(e), product.profile().display_name, 16)
