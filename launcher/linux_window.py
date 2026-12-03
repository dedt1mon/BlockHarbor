"""GTK3/WebKit desktop host with portal-backed HTML file selection."""

from __future__ import annotations

import threading
from pathlib import Path

from .desktop_host import allowed_navigation, commands, external_https, ready


def run(config):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gio, GLib, Gtk, WebKit2

    initialized, _ = Gtk.init_check(None)
    if not initialized:
        raise RuntimeError("Desktop display is unavailable")
    GLib.set_application_name("BlockHarbor")
    GLib.set_prgname("io.github.dedt1mon.BlockHarbor")
    profile = Path(config["profile"])
    manager = WebKit2.WebsiteDataManager(base_data_directory=str(profile / "data"),
                                        base_cache_directory=str(profile / "cache"))
    context = WebKit2.WebContext.new_with_website_data_manager(manager)
    web = WebKit2.WebView.new_with_context(context)
    web.get_settings().set_enable_developer_extras(False)
    web.get_settings().set_allow_file_access_from_file_urls(False)
    web.get_settings().set_allow_universal_access_from_file_urls(False)
    window = Gtk.Window(title="BlockHarbor")
    window.set_default_size(1360, 840)
    window.set_position(Gtk.WindowPosition.CENTER)
    window.add(web)
    window.connect("destroy", lambda *_: Gtk.main_quit())
    dialogs = set()

    def external(url):
        if external_https(url):
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except GLib.Error:
                return False
            return True
        return False

    def policy(_web, decision, kind):
        if kind in {WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION}:
            action = decision.get_navigation_action()
            url = action.get_request().get_uri()
            if allowed_navigation(url, config["url"]) and kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
                decision.use()
            else:
                decision.ignore()
                if action.is_user_gesture():
                    external(url)
            return True
        return False

    def chooser(_web, request):
        # WebKit's default is GtkFileChooserDialog, which can bypass the portal.
        # Native selects only the files granted by the user; no home permission.
        dialog = Gtk.FileChooserNative.new("Выбрать файл", window, Gtk.FileChooserAction.OPEN, "Выбрать", "Отмена")
        dialog.set_select_multiple(request.get_select_multiple())
        file_filter = request.get_mime_types_filter()
        if file_filter is not None:
            dialog.add_filter(file_filter)
        dialogs.add(dialog)

        def selected(native, response):
            try:
                files = native.get_filenames() if response == Gtk.ResponseType.ACCEPT else []
                request.select_files(files) if files else request.cancel()
            finally:
                dialogs.discard(native)
                native.destroy()

        dialog.connect("response", selected)
        dialog.show()
        return True

    def command(value):
        if value == "close":
            window.destroy()
        elif value == "hide":
            window.hide()
        elif value == "focus":
            window.show_all()
            window.deiconify()
            window.present()
        elif value == "minimize":
            window.iconify()
        elif value == "maximize":
            window.unmaximize() if window.is_maximized() else window.maximize()
        return GLib.SOURCE_REMOVE

    def reader():
        for value in commands():
            GLib.idle_add(command, value)

    web.connect("decide-policy", policy)
    web.connect("run-file-chooser", chooser)
    web.connect("permission-request", lambda _web, request: (request.deny(), True)[1])
    web.connect("close", lambda *_: window.destroy())
    web.connect("web-process-terminated", lambda *_: window.destroy())
    window.show_all()
    web.load_uri(config["url"])
    ready()
    threading.Thread(target=reader, daemon=True, name="desktop-host-commands").start()
    Gtk.main()
    for dialog in list(dialogs):
        dialog.destroy()
    return 0
