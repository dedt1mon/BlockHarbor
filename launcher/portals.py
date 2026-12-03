"""User-selected export destinations without host home-directory permissions."""

from __future__ import annotations

import os
import secrets
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import lifecycle

BUS = "org.freedesktop.portal.Desktop"
OBJECT = "/org/freedesktop/portal/desktop"


def local_path(uri):
    if not isinstance(uri, str) or any(ord(c) < 32 for c in uri):
        raise ValueError("Системный диалог вернул неверный путь.")
    parsed = urlsplit(uri)
    path = unquote(parsed.path, errors="strict")
    if (parsed.scheme != "file" or parsed.netloc not in {"", "localhost"}
            or parsed.query or parsed.fragment or "\x00" in path or not Path(path).is_absolute()):
        raise ValueError("Системный диалог не предоставил локальный файл.")
    return Path(path)


def _choose(method, title, options):
    from gi.repository import Gio, GLib

    lifecycle.check()
    context = GLib.MainContext.new()
    context.push_thread_default()
    connection, subscription, timer, handle = None, None, None, None
    received, errors = [], []
    loop = GLib.MainLoop.new(context, False)
    deadline = time.monotonic() + 600
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        token = "blockharbor_" + secrets.token_hex(16)
        options = {**options, "handle_token": GLib.Variant("s", token), "modal": GLib.Variant("b", True)}

        def response(_connection, _sender, path, _interface, _signal, parameters, *_user_data):
            if path != handle:
                return
            received.append(parameters.unpack())
            loop.quit()

        # Subscribe before requesting; the portal can answer immediately.
        subscription = connection.signal_subscribe(BUS, "org.freedesktop.portal.Request", "Response",
                                                    None, None, Gio.DBusSignalFlags.NONE, response)
        answer = connection.call_sync(BUS, OBJECT, "org.freedesktop.portal.FileChooser", method,
                                      GLib.Variant("(ssa{sv})", ("", title, options)),
                                      GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, 10000, None)
        handle = answer.unpack()[0]

        def check_cancelled(*_args):
            try:
                lifecycle.check()
                if time.monotonic() > deadline:
                    raise ValueError("Время выбора файла истекло.")
            except Exception as exc:
                errors.append(exc)
                loop.quit()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        timer = GLib.timeout_source_new(100)
        timer.set_callback(check_cancelled)
        timer.attach(context)
        loop.run()
        if errors:
            raise errors[0]
        if not received or received[0][0] != 0:
            raise ValueError("Выбор файла отменён.")
        uris = received[0][1].get("uris", [])
        if not isinstance(uris, (list, tuple)) or len(uris) != 1:
            raise ValueError("Выбери один файл или папку.")
        return local_path(uris[0])
    finally:
        if timer is not None:
            timer.destroy()
        if connection is not None and handle is not None and not received:
            try:
                connection.call_sync(BUS, handle, "org.freedesktop.portal.Request", "Close", None,
                                     None, Gio.DBusCallFlags.NONE, 1000, None)
            except GLib.Error:
                pass
        if connection is not None and subscription is not None:
            connection.signal_unsubscribe(subscription)
        context.pop_thread_default()


def save_file(filename):
    from gi.repository import GLib
    return _choose("SaveFile", "Сохранить файл BlockHarbor", {"current_name": GLib.Variant("s", filename)})


def open_directory():
    from gi.repository import Gio, GLib
    folder = _choose("OpenFile", "Открыть папку с файлами BlockHarbor", {"directory": GLib.Variant("b", True)})
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        descriptors = Gio.UnixFDList.new()
        index = descriptors.append(descriptor)
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        connection.call_with_unix_fd_list_sync(BUS, OBJECT, "org.freedesktop.portal.OpenURI", "OpenDirectory",
            GLib.Variant("(sha{sv})", ("", index, {})), GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE,
            10000, descriptors, None)
    finally:
        os.close(descriptor)
    return folder
