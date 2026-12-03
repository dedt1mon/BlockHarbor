"""Open an authentication page through the desktop portal when sandboxed."""

from __future__ import annotations

import webbrowser

from . import platforms


def open(url):
    if platforms.flatpak():
        from .desktop_host import external_https
        if not external_https(url):
            return False
        try:
            from gi.repository import Gio
            return bool(Gio.AppInfo.launch_default_for_uri(url, None))
        except Exception:
            return False
    return webbrowser.open(url)
