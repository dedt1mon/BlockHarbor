"""Development only. One explicit Steam or in-game selection, at most one guest restart.

The two JVMs never exchange executable files. The launcher keeps this authority
in memory only. Its regular Play job owns the directory transaction, UI progress,
account and process supervisor. A fresh Steam grant is required after restart.
"""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, field, replace
import socket
import threading
import time

from . import friend_mods, lifecycle, privacy, private_mods, product, sessions, steam_lan
from .lan_login import LoginGate


def _background(fn):
    result = Future()

    def run():
        try:
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)

    threading.Thread(target=run, name="bh-friend-scan", daemon=True).start()
    return result


def announce(entries, *, full_address=False):
    """Local unicast only. Never multicast a Steam listener onto a physical LAN."""
    if not entries:
        return
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.bind(("127.0.0.1", 0))
        for title, port in entries:
            # The title is text, never a second Minecraft port or a command.
            title = "".join(c if c.isalnum() or c in "._-" else " " for c in title[:64]).strip()
            if title and type(port) is int and 1024 <= port <= 65535:
                address = f"127.0.0.1:{port}" if full_address else str(port)
                packet = f"[MOTD]{title}[/MOTD][AD]{address}[/AD]".encode("utf-8")
                sender.sendto(packet, ("127.0.0.1", 4445))


class _ManualTransfer:
    """Finish only the selected private download after handing off the owned login.

    Minecraft times out an unanswered Login while a large JAR is in transit.
    The Play job requests WM_CLOSE while the owned login is still live. The
    original Steam thread then keeps only that authenticated selection alive,
    independently of the old game window. It never approves the old socket.
    """
    def __init__(self, pending, exchange):
        self.pending, self.exchange = pending, exchange
        self.stopped = threading.Event()
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.files = ()

    def drain(self, link):
        # Still on the GameLan thread. Never transfer provider ownership or
        # handle unrelated invitations while the old game process exits.
        link.skins = None
        try:
            while not self.stopped.is_set() and link.pending() is self.pending:
                if self.exchange.done:
                    with self.lock:
                        if not self.stopped.is_set() and not self.exchange.error:
                            self.files, self.exchange.files = self.exchange.files, ()
                    break
                link.tick(None, listening=False, discover=False)
                self.stopped.wait(0.01)
        except (OSError, RuntimeError, ValueError):
            pass  # The waiting Play job reports lost authority without reconnecting.
        finally:
            self.exchange.close()
            self.finished.set()

    def take(self, status, revoked):
        status("Получаем приватные моды через Steam…")
        update = getattr(status, "progress", None)
        deadline = time.monotonic() + private_mods.TRANSFER_SECONDS
        while not self.finished.wait(0.1):
            lifecycle.check()
            if self.stopped.is_set() or revoked():
                raise ValueError("Разрешение на установку отозвано.")
            if time.monotonic() >= deadline:
                raise ValueError("Время передачи модов истекло. Подключись заново.")
            total = sum(item.size for item in self.exchange.files)
            if total and callable(update):
                update({"friendDownload": {"done": self.exchange.received, "total": total}})
        lifecycle.check()
        if revoked():
            raise ValueError("Разрешение на установку отозвано.")
        with self.lock:
            if not self.files or self.stopped.is_set():
                raise ValueError(self.exchange.error or "Связь с миром прервалась. Подключись заново.")
            files, self.files = self.files, ()
            return files

    def close(self):
        self.stopped.set()
        with self.lock:
            files, self.files = self.files, ()
        private_mods.release(files)


@dataclass(frozen=True)
class ReturnToWorld:
    selection: object
    required: frozenset
    private: tuple = field(default=(), repr=False)
    transfer: _ManualTransfer | None = field(default=None, repr=False)
    lan_189: bool = False


class FriendJoin:
    """Owned by the Steam worker. No blocking catalog or mod I/O on its pump."""
    def __init__(self, folder, version, loader, identity, restart, notify, resume=None, *,
                 allowed=lambda: False, local_18=False):
        # The *base* 1.8 client predates Minecraft's LAN server entry.
        # Only an explicit guest selection can request the official 1.8.9
        # client. The host and all normal launches stay on the selected build.
        self.local_18 = (local_18 and version == "1.8" and loader == "vanilla"
                         and product.profile().development)
        self.folder, self.allowed = folder, allowed
        self.exchange = None
        self.transfer = None
        self.unknown = []
        self.version, self.loader = version, loader
        self.identity = identity
        self.restart, self.notify = restart, notify
        self.scan = _background(lambda: friend_mods.inventory(folder, version, loader))
        self.return_to = resume
        self.resume_menu = None
        self.resume_until = 0
        self.resuming = self.leaving = False
        self.request = self.check = self.selected = self.gate = None
        self.cancel = threading.Event()
        self.next_list = 0

    def inventory(self):
        if not self.scan.done():
            return None
        return False if self.scan.exception() else self.scan.result()

    def attach(self, link):
        self.gate = LoginGate(self.identity, self.version)
        link.loader = self.loader
        link.login_gate = self.gate
        link.inventory = self.inventory
        if self.loader != "vanilla":
            link.private_factory = self._exchange

    def _exchange(self, peer, manifest, missing, *, host):
        return private_mods.Exchange(self.folder, self.version, self.loader, self.allowed,
                                     peer, manifest, missing, host=host)

    def _clear(self, accepted=False):
        if self.exchange:
            self.exchange.close()
            self.exchange = None
        self.cancel.set()
        if self.request:
            self.request.complete(accepted)
        self.check = self.selected = self.request = None
        self.return_to = None
        self.resuming = False

    def disconnect(self):
        if self.selected or self.request or self.resuming:
            self._clear()
        self.gate = None

    def _stop(self, link, message=None):
        self._clear()
        link.abort()
        if message:
            self.notify(message, "warning")

    def step(self, link, observer, entries, now):
        if self.leaving:
            return
        if observer.browsing and now >= self.next_list:
            self.next_list = now + 1.4
            try:
                announce(entries, full_address=self.version in steam_lan._FULL_ADDRESS)
            except OSError:
                pass  # Invitations remain available when the LAN browser closes.
        if self.return_to and not self.resuming:
            # A second selection, leaving the first menu or opening a world
            # revokes auto-return. Never join later on an unrelated visit.
            menu = observer.menu
            if (link.joining() or observer.world or (self.resume_menu and menu != self.resume_menu)
                    or menu and not observer.title):
                self._clear()
            elif menu:
                if not self.resume_menu:
                    self.resume_menu, self.resume_until = menu, now + 45
                if now >= self.resume_until:
                    return self._stop(link, "Мир друга больше не доступен. Проверь подключение к Steam.")
                if link.resume(self.return_to.selection, menu):
                    self.resuming = True

        # A browser status ping never reaches this queue. A dispatched Steam
        # join is also a JVM Login, and must not cause another selection.
        while (request := self.gate.poll()) is not None:
            if link.dispatched(request.port):
                request.complete(True)
            elif (not self.request and request.confirmed()
                  and link.select(request.port, "manual")):
                self.request = request
            else:
                request.complete(False)
        if self.request and not self.request.alive():
            return self._stop(link)
        if not link.joining():
            if self.selected or self.request or self.resuming:
                message = None if link.failure() == "menu-changed" else (
                    "Мир друга изменился или недоступен. Подключись заново.")
                self._stop(link, message)
            return
        pending = link.pending()
        if self.selected and pending is not self.selected:
            return self._stop(link)
        if not pending:
            return
        mine = self.inventory()
        if mine is None:
            return
        if mine is False or pending.hashes is False:
            return self._stop(link, "Не удалось проверить список модов. Сверь сборку с другом.")
        if self.loader == "vanilla" and pending.hashes:
            return self._stop(link, "Мир с модами требует совместимого загрузчика.")
        if pending.manual and not self.request:
            return self._stop(link)
        # A live manual Login or an accepted invitation in the same menu is
        # required at both job reservation and graceful close.
        def still_selected():
            channel = observer.channel
            return (link.pending() is pending and (not self.unknown or self.allowed()) and not channel.world()
                    and (self.request.confirmed() if pending.manual else channel.menu() == pending.menu))

        if self.local_18 and not self.resuming:
            try:
                self.restart(ReturnToWorld(pending, frozenset(), lan_189=True), mine, still_selected)
            except (ValueError, RuntimeError, OSError) as exc:
                return self._stop(link, str(exc) or "Не удалось подготовить сетевой клиент 1.8.9.")
            self.leaving = True
            self.cancel.set()
            return
        if self.resuming:
            if not self.return_to.required.issubset(mine):
                return self._stop(link, "Состав модов после запуска изменился. Подключись ещё раз.")
            missing = ()
        else:
            missing = tuple(sorted(set(pending.hashes) - set(mine)))
        if missing:
            if not self.check:
                self.selected = pending
                self.cancel = threading.Event()
                cancelled = self.cancel.is_set
                unknown = self.unknown = []
                self.check = _background(lambda: friend_mods.resolve(
                    missing, self.version, self.loader, cancelled, unknown=unknown))
                return
            if not self.check.done():
                return
            try:
                files = self.check.result()
            except ValueError as exc:
                return self._stop(link, str(exc))
            except Exception:
                return self._stop(link, "Не удалось проверить моды в Modrinth. Попробуй ещё раз.")
            private, transfer = (), None
            if self.unknown:
                if not self.exchange:
                    try:
                        if not self.allowed():
                            return self._stop(link, "В мире есть моды вне Modrinth. Включи обмен в настройках приватности.")
                        self.exchange = link.request_private(pending, tuple(self.unknown))
                    except (ValueError, OSError, RuntimeError) as exc:
                        return self._stop(link, str(exc))
                if not self.exchange.done:
                    # Normally wait for the host's approved file list. Slow
                    # host staging must not consume the whole JVM Login window.
                    if not pending.manual or (not self.exchange.files and self.request.remaining() > 8):
                        return
                    transfer = _ManualTransfer(pending, self.exchange)
                elif self.exchange.error or not self.exchange.files:
                    return self._stop(link, self.exchange.error or "Обмен модами отменён.")
                else:
                    private = self.exchange.files
            if files or self.unknown:
                required = frozenset(mine) | frozenset(item.digest for item in files) | frozenset(self.unknown)
                try:
                    self.restart(ReturnToWorld(pending, required, private, transfer), mine, still_selected)
                except (ValueError, RuntimeError, OSError) as exc:
                    return self._stop(link, str(exc) or "Не удалось подготовить повторный запуск Minecraft.")
                if transfer:
                    self.transfer, self.exchange = transfer, None
                elif self.exchange:
                    # Ownership of the verified temporary files passed to Restart.
                    self.exchange.files = ()
                self.leaving = True
                self.cancel.set()
                # Keep the held Login asleep until the owned game closes.
                # Never forward the old client's login to the host.
                return
        if link.approve(pending):
            self._clear(accepted=True)


class Restart:
    """In-memory handoff from GameLan to the launcher's existing Play worker."""
    def __init__(self, run_id, process, profile, folder, player, mode, resume, original):
        self.run_id, self.process = run_id, process
        self.profile, self.folder = dict(profile), folder
        self.player, self.mode = player, mode
        self.private = resume.private
        self.transfer = getattr(resume, "transfer", None)
        if self.transfer:
            resume = replace(resume, transfer=None)
        self.resume, self.original = (replace(resume, private=()) if self.private else resume), original
        self.lan_189 = isinstance(resume, ReturnToWorld) and resume.lan_189 is True
        self.ready = threading.Event()
        self.accepted = False

    def schedule(self, app, still_selected):
        pid = self.profile["id"]
        if not product.profile().development or not app.lock.acquire(timeout=0.25):
            raise ValueError("Повтори вход, когда лаунчер завершит текущую операцию.")
        try:
            with app.coordinator.operation():
                running = app.coordinator.active_runs(pid)
                if (len(running) != 1 or running[0]["runId"] != self.run_id or running[0]["slot"] != 0
                        or self.folder != app.store.folder(pid).resolve() or app.closing.is_set()):
                    if self.lan_189:
                        raise ValueError("Для входа в мир 1.8 оставь открытым одно окно этой сборки.")
                    raise ValueError("Для установки модов оставь открытым одно окно этой сборки.")
                identity = running[0]["process"]
                if (not identity or self.process.poll() is not None
                        or sessions.process_identity(self.process.pid) != identity or not still_selected()):
                    raise ValueError("Вход в мир отменён.")
                # Reserve the job before requesting WM_CLOSE. A busy launcher,
                # changed account or disabled mode cannot strand the player.
                app._action("play", {"id": pid}, friend_restart=self)
                self.accepted = app.window.close_game_for_mods(self.process, identity, still_selected)
                if not self.accepted:
                    if self.lan_189:
                        raise ValueError("Не удалось закрыть Minecraft для перехода в сетевую игру.")
                    raise ValueError("Не удалось закрыть окно Minecraft для установки модов.")
        finally:
            self.ready.set()
            app.lock.release()

    def verify(self, profile, mode, player):
        if (not product.profile().development or mode not in ("local", "direct")
                or (mode, player) != (self.mode, self.player)
                or any(profile.get(k) != self.profile.get(k) for k in ("id", "version", "loader"))):
            raise ValueError("Профиль запуска или сборка изменились. Подключись заново.")

        if self.lan_189:
            from .steam_lan_link import Pending
            ticket = self.resume.selection
            if (mode != "local" or profile.get("version") != "1.8" or profile.get("loader") != "vanilla"
                    or type(ticket) is not Pending or ticket._version != "1.8" or ticket._loader != "vanilla"
                    or ticket._consumed or ticket._expires <= time.monotonic()
                    or len(ticket.world) != 16 or not ticket.menu
                    or ticket.hashes != () or self.private or self.transfer
                    or self.original != () or self.resume.required):
                raise ValueError("Сетевой клиент 1.8.9 доступен только для выбранного мира Vanilla 1.8.")

    def install(self, app, status):
        try:
            return self._install(app, status)
        finally:
            self.finish()

    def finish(self, final=None):
        # Also runs if cancellation or an account change prevented install().
        if self.transfer:
            self.transfer.close()
        private_mods.release(self.private)
        self.private = ()

    def _install(self, app, status):
        if not self.ready.wait(5) or not self.accepted:
            raise ValueError("Повторный запуск Minecraft отменён.")
        pid = self.profile["id"]
        status("Переходим на совместимый сетевой клиент 1.8.9…" if self.lan_189
               else "Закрываем Minecraft для установки модов…")
        deadline = time.monotonic() + 35
        while self.process.poll() is None:
            if time.monotonic() >= deadline:
                raise ValueError("Minecraft не завершил работу. Файлы сборки сохранены.")
            lifecycle.wait(0.1)
        app.process_state()
        if self.process.poll() != 0:
            if self.lan_189:
                raise ValueError("Minecraft завершился с ошибкой. Вход в мир 1.8 отменён.")
            raise ValueError("Minecraft завершился с ошибкой. Установка модов отменена.")
        app._recover_shared_state()
        app.require_profile_idle(pid)
        version, loader = self.profile["version"], self.profile["loader"]
        if (self.folder != app.store.folder(pid).resolve()
                or friend_mods.inventory(self.folder, version, loader) != self.original):
            raise ValueError("Сборка изменилась. Подключись к миру ещё раз.")
        if self.lan_189:
            # No JAR exchange and no mutation of the selected instance.
            self.verify(app.store.profile(pid), self.mode, self.player)
            lifecycle.check()
            return None

        def revoked():
            return app.closing.is_set() or bool((self.private or self.transfer)
                                                and not privacy.private_mods_enabled(app.store))

        if self.transfer:
            self.private = self.transfer.take(status, revoked)
        status("Проверяем файлы сборки…")
        plan = friend_mods.prepare(self.folder, version, loader, self.resume.selection.hashes,
                                   status, revoked, private=self.private)
        try:
            app.require_profile_idle(pid)
            lifecycle.check()
            if revoked():
                raise ValueError("Разрешение на установку отозвано.")
            plan.commit()
            if not self.resume.required.issubset(friend_mods.inventory(self.folder, version, loader)):
                raise ValueError("Изменился список модов. Подключись заново.")
            status("Возвращаемся в мир друга…")
            return plan
        except BaseException:
            plan.rollback()
            plan.close()
            raise
