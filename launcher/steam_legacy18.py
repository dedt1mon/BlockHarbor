"""One selected, authenticated 1.8 world can transfer to the 1.8.9 guest.

No mod protocol. Neither a status query nor a listing can trigger a restart.
The original and replacement game each own a separate helper and JVM channel.
"""
from .lan_login import LoginGate
from .steam_lan_link import Pending


class Legacy18:
    def __init__(self, observer, notify, restart, resume):
        self.observer, self.notify, self.restart = observer, notify, restart
        self.resume = resume if type(resume) is Pending and restart is None else None
        self.menu = self.request = self.gate = None
        self.leaving = self.waiting = False
        self.until = self.refresh = 0

    def attach(self, link):
        self.gate = LoginGate(self.observer.identity, "1.8") if self.restart else None
        link.enable_legacy18(self.gate)

    def disconnect(self):
        if self.request:
            self.request.complete(False)
        self.gate = self.request = None
        self.waiting = False
        if self.menu:
            self.resume = None

    def _warn(self, message="Мир 1.8 изменился или недоступен. Попроси друга пригласить тебя заново."):
        try:
            self.notify(message, "warning")
        except Exception:
            pass

    def step(self, link, entries, now):
        if self.leaving:
            return
        obs = self.observer
        if obs.browsing and obs.menu and now >= self.refresh:
            self.refresh = now + 1
            obs.channel.legacy_worlds(obs.menu, entries)
        if self.resume:
            # Bind the receipt only to the first title menu. A newer choice,
            # opening another screen, or loss of the user cancels auto-return.
            if (link.joining() or obs.world or obs.menu and not obs.title
                    or self.menu and obs.menu != self.menu):
                self.resume = None
            elif obs.menu:
                if not self.menu:
                    self.menu, self.until = obs.menu, min(self.resume._expires, now + 45)
                if now >= self.until:
                    self.resume = None
                    self._warn()
                elif link.resume(self.resume, obs.menu):
                    self.resume = None

        if self.gate:
            while (request := self.gate.poll()) is not None:
                if (not self.request and request.confirmed()
                        and link.select(request.port, "manual")):
                    self.request = request
                else:
                    request.complete(False)
            if self.request and not self.request.alive():
                link.abort()
        if not link.joining():
            if self.request:
                self.request.complete(False)
                self.request = None
            if self.waiting and link.failure() in {"timeout", "host-changed", "disconnected"}:
                self._warn()
            self.waiting = False
            return

        self.waiting = True
        receipt = link.pending()
        if not receipt or not self.restart:
            return

        def selected():
            if link.pending() is not receipt or obs.channel.world():
                return False
            if receipt.manual:
                return bool(self.request and self.request.confirmed())
            return obs.channel.menu() == receipt.menu

        try:
            if not selected():
                link.abort()
                return
            self.restart(receipt, selected)
            self.leaving = True
        except (OSError, ValueError, RuntimeError) as exc:
            link.abort()
            self._warn(str(exc) or "Не удалось открыть сетевой клиент 1.8.9.")
