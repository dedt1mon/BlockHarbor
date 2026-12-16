"""Manual host-side Steam friends picker. Called on a dedicated Windows UI thread.

Only the worker owns Steam. The fallback picker sees opaque session keys,
names and invitation states. No network calls or game commands run here.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import struct
import sys
import time
import unicodedata

# Windows provides keyboard navigation, list scrolling and Escape/Alt+F4.
_INVITE, _SUBTITLE, _LIST, _HINT, _GUIDE, _COUNT = 1, 10, 11, 12, 13, 14
_WM_COMMAND, _WM_TIMER, _WM_CLOSE = 0x111, 0x113, 0x10
_LB_GETCURSEL, _LB_SETCURSEL = 0x188, 0x186
_LB_GETTOPINDEX, _LB_SETTOPINDEX, _LB_SETITEMHEIGHT = 0x18E, 0x197, 0x1A0
_VISIBLE_ROWS = 6

_STRINGS = {
    "ru": {
        "title": "Пригласить друзей Steam · BlockHarbor",
        "count": "Друзья Steam · {count}",
        "loading": "Получаем список друзей из Steam…",
        "empty": "Steam пока не показывает друзей.\r\nДобавь друга в Steam. Список обновится автоматически.",
        "unavailable": "Не удалось получить список друзей.\r\nПроверь подключение к Steam и статус «В сети».",
        "guide": "Пусть друг запустит Minecraft {version} через BlockHarbor Development и примет приглашение в Steam.",
        "steam": "Пусть друг сначала запустит Minecraft {version} через BlockHarbor Development. Иначе при принятии приглашения Steam может открыть Spacewar (App ID 480).",
        "rows": {"online": "В сети", "offline": "Не в сети",
                 "sending": "Отправляем…", "steam-sent": "Отправлено в Steam",
                 "failed": "Ошибка отправки"},
        "buttons": {"close": "Закрыть", "select": "Выбери друга",
                    "online": "Пригласить через Steam", "offline": "Друг не в сети",
                    "sending": "Отправляем…",
                    "steam-sent": "Приглашение отправлено в Steam", "failed": "Повторить отправку"},
    },
    "en": {
        "title": "Invite Steam friends · BlockHarbor",
        "count": "Steam friends · {count}",
        "loading": "Getting your Steam friends…",
        "empty": "No friends to show yet.\r\nAdd a friend on Steam. The list will update automatically.",
        "unavailable": "Could not load your friends.\r\nCheck your Steam connection and set your status to Online.",
        "guide": "Ask your friend to launch Minecraft {version} with BlockHarbor Development and accept your invitation in Steam.",
        "steam": "Ask your friend to start Minecraft {version} through BlockHarbor Development first. Otherwise accepting the invite may open Spacewar (App ID 480).",
        "rows": {"online": "Online", "offline": "Offline",
                 "sending": "Sending…", "steam-sent": "Sent to Steam",
                 "failed": "Send failed"},
        "buttons": {"close": "Close", "select": "Select a friend",
                    "online": "Invite via Steam", "offline": "Friend offline",
                    "sending": "Sending…",
                    "steam-sent": "Invitation sent to Steam", "failed": "Try again"},
    },
}
_CAN_SEND = {"online", "failed"}
_ROW_COLORS = {"online": 0xFED69B, "offline": 0xAAB0A1,
               "sending": 0x96D4EE, "steam-sent": 0xFED69B, "failed": 0xA8BAFF}


def _display_name(name):
    # Steam persona names are external text. Keep list items on a single line
    # and prevent bidi overrides from impersonating a right-hand status.
    clean = "".join(ch for ch in name[:128] if unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Zl", "Zp"})
    return clean.strip() or "Steam"


class _Selection:
    """A click belongs to the same identity and name even if the list reorders."""

    def __init__(self, get_rows, send, closed):
        self.get_rows, self.send, self.closed = get_rows, send, closed
        self.rows = ()
        self.selected = None
        self.pending = {}
        self.state = "loading"
        self.started = time.monotonic()

    def update(self):
        rows = tuple(self.get_rows())
        state = getattr(self.get_rows, "state", "empty")
        if len(set(key for key, _, _ in rows)) != len(rows):
            rows, state = (), "unavailable"
        now = time.monotonic()
        if state == "loading" and now - self.started >= 8:
            state = "unavailable"
        self.state = "ready" if rows else state if state in {"loading", "unavailable"} else "empty"
        current = []
        pending = {}
        for key, name, status in rows:
            if status not in _ROW_COLORS:
                status = "offline"
            pair = key, name
            if pair in self.pending and self.pending[pair][0] == status:
                original, deadline = self.pending[pair]
                pending[pair] = original, deadline
                status = "sending" if now < deadline else "failed"
            current.append((key, name, status))
        self.pending = pending
        self.rows = tuple(current)
        if not any(row[:2] == self.selected for row in self.rows):
            self.selected = None

    def select(self, index):
        self.selected = self.rows[index][:2] if 0 <= index < len(self.rows) else None

    def status(self):
        for key, name, status in self.rows:
            if self.selected == (key, name):
                return status
        return "select" if self.rows else "close"

    def invite(self):
        # Recheck the selected friend and availability after a concurrent roster refresh.
        before = self.status()
        self.update()
        if before in _CAN_SEND and self.status() == before and not self.closed.is_set():
            original = self.pending.get(self.selected, (before,))[0]
            accepted = self.send(self.selected[0])
            self.pending[self.selected] = original, time.monotonic() + 5 if accepted else 0
            self.update()


def _wide(text):
    return text.encode("utf-16le") + b"\x00\x00"


def _template(title):
    """Build an in-memory DLGTEMPLATE. No external string enters its layout."""
    style = 0x82C800C0  # Captioned popup with a system menu, custom font and clipped children
    exstyle = 0x88  # TOOLWINDOW | TOPMOST
    width, height = 296, 210
    static = 0x50000080  # SS_NOPREFIX
    items = [(_SUBTITLE, 0x82, static, 12, 10, 170, 14),
             (_COUNT, 0x82, static | 2, 182, 10, width-194, 14),
             (_HINT, 0x82, static | 1, 18, 64, width-36, 42),
             # WS_VSCROLL | WS_TABSTOP | LBS_NOTIFY | LBS_NOINTEGRALHEIGHT
             # LBS_OWNERDRAWFIXED | LBS_HASSTRINGS keeps accessible labels.
             (_LIST, 0x83, 0x40210151, 12, 28, width-24, 102),
             (_GUIDE, 0x82, static, 12, 137, width-24, 33),
             (_INVITE, 0x80, 0x5001000B, 12, 174, width-24, 24)]  # BS_OWNERDRAW
    data = bytearray(struct.pack("<IIHhhhhHH", style, exstyle, len(items), 0, 0, width, height, 0, 0))
    data += _wide(title) + struct.pack("<H", 10) + _wide("Segoe UI")
    for item, cls, flags, x, y, cx, cy in items:
        data += bytes(-len(data) % 4)
        data += struct.pack("<IIhhhhHHHHH", flags, 0, x, y, cx, cy, item, 0xffff, cls, 0, 0)
    return bytes(data)


class _DrawItem(c.Structure):
    _fields_ = [("kind", w.UINT), ("id", w.UINT), ("item", w.UINT), ("action", w.UINT),
                ("state", w.UINT), ("window", w.HWND), ("dc", w.HDC), ("rect", w.RECT),
                ("data", c.c_size_t)]


class _Monitor(c.Structure):
    _fields_ = [("size", w.DWORD), ("bounds", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


def _api():
    # Configure pointer sizes explicitly. Do not truncate 64-bit HWNDs or
    # callback results, and keep non-Windows imports free of Win32 bindings.
    user, gdi = c.WinDLL("user32", use_last_error=True), c.WinDLL("gdi32", use_last_error=True)
    handle, ptr, uint, signed = w.HANDLE, c.c_void_p, w.UINT, c.c_ssize_t
    for lib, specs in (
        (user, {
            "CreateDialogIndirectParamW": (handle, handle, ptr, handle, ptr, signed),
            "DestroyWindow": (w.BOOL, handle), "GetForegroundWindow": (handle,),
            "MonitorFromWindow": (handle, handle, w.DWORD),
            "GetMonitorInfoW": (w.BOOL, handle, ptr), "GetWindowRect": (w.BOOL, handle, ptr),
            "GetClientRect": (w.BOOL, handle, ptr),
            "SetWindowPos": (w.BOOL, handle, handle, c.c_int, c.c_int, c.c_int, c.c_int, uint),
            "SetForegroundWindow": (w.BOOL, handle), "ShowWindow": (w.BOOL, handle, c.c_int),
            "GetDlgItem": (handle, handle, c.c_int), "GetCapture": (handle,),
            "SetWindowTextW": (w.BOOL, handle, w.LPCWSTR), "EnableWindow": (w.BOOL, handle, w.BOOL),
            "SendMessageW": (signed, handle, uint, w.WPARAM, w.LPARAM),
            "GetMessageW": (c.c_int, ptr, handle, uint, uint),
            "IsDialogMessageW": (w.BOOL, handle, ptr), "TranslateMessage": (w.BOOL, ptr),
            "DispatchMessageW": (signed, ptr), "SetTimer": (c.c_size_t, handle, c.c_size_t, uint, ptr),
            "FillRect": (c.c_int, handle, ptr, handle), "DrawFocusRect": (w.BOOL, handle, ptr),
            "DrawTextW": (c.c_int, handle, w.LPCWSTR, c.c_int, ptr, uint),
            "InvalidateRect": (w.BOOL, handle, ptr, w.BOOL),
        }),
        (gdi, {
            "GetStockObject": (handle, c.c_int), "SetDCBrushColor": (w.COLORREF, handle, w.COLORREF),
            "SetTextColor": (w.COLORREF, handle, w.COLORREF), "SetBkColor": (w.COLORREF, handle, w.COLORREF),
        }),
    ):
        for name, (result, *args) in specs.items():
            proc = getattr(lib, name)
            proc.restype, proc.argtypes = result, args
    return user, gdi


def _run(words, subtitle, closed, picker, version):
    if sys.platform != "win32" or closed.is_set():
        return
    user, gdi = _api()
    template = _template(words["title"])
    monitor = user.MonitorFromWindow(user.GetForegroundWindow(), 2)
    done = False
    rendered = None
    list_state = button_status = None

    def brush(dc, background, foreground):
        # COLORREF is BGR. DC_BRUSH is a stock object and must not be freed.
        gdi.SetTextColor(dc, foreground)
        gdi.SetBkColor(dc, background)
        gdi.SetDCBrushColor(dc, background)
        return gdi.GetStockObject(18)

    def render(window):
        nonlocal rendered, list_state, button_status
        box = user.GetDlgItem(window, _LIST)
        rows = picker.rows
        if rows != rendered:
            top = user.SendMessageW(box, _LB_GETTOPINDEX, 0, 0)
            first = rendered[top][:2] if rendered and 0 < top < len(rendered) else None
            user.SendMessageW(box, 0x0B, 0, 0)  # WM_SETREDRAW
            user.SendMessageW(box, 0x184, 0, 0)  # LB_RESETCONTENT
            rendered = rows
            for index, (_, friend, state) in enumerate(rows):
                label = _display_name(friend) + " · " + words["rows"][state]
                text = c.create_unicode_buffer(label)
                if user.SendMessageW(box, 0x180, 0, c.addressof(text)) != index:
                    raise OSError("Steam friend list unavailable")
            names = tuple(row[:2] for row in rows)
            if picker.selected:
                user.SendMessageW(box, _LB_SETCURSEL, names.index(picker.selected), 0)
            if first in names:
                user.SendMessageW(box, _LB_SETTOPINDEX, names.index(first), 0)
            user.SendMessageW(box, 0x0B, 1, 0)
            user.ShowWindow(user.GetDlgItem(window, _HINT), 0 if rows else 5)
            user.ShowWindow(box, 5 if rows else 0)
            user.InvalidateRect(box, None, True)
            count = words["count"].format(count=len(rows)) if rows else ""
            user.SetWindowTextW(user.GetDlgItem(window, _COUNT), count)
        if picker.state != list_state:
            list_state = picker.state
            if not rows:
                user.SetWindowTextW(user.GetDlgItem(window, _HINT), words[list_state])
        status = picker.status()
        if button_status != status:
            button_status = status
            button = user.GetDlgItem(window, _INVITE)
            user.SetWindowTextW(button, words["buttons"][status])
            user.EnableWindow(button, status == "close" or status in _CAN_SEND)
            user.InvalidateRect(button, None, False)
            guide = "steam" if status in {"online", "failed", "steam-sent"} else "guide"
            user.SetWindowTextW(user.GetDlgItem(window, _GUIDE), words[guide].format(version=version))

    def draw_item(draw):
        selected = draw.state & 1
        rect = c.byref(draw.rect)
        if draw.id == _LIST:
            if not rendered or draw.item >= len(rendered):
                return
            _, name, status = rendered[draw.item]
            bg = 0x394735 if selected else 0x161710
            fg = 0xAFBDB7 if status == "offline" else 0xE8F2EF
            user.FillRect(draw.dc, rect, brush(draw.dc, bg, fg))
            r = draw.rect
            gutter = max(4, (r.bottom - r.top) // 3)
            split = r.left + (r.right - r.left) * 3 // 5
            left = w.RECT(r.left + gutter, r.top, split - gutter, r.bottom)
            right = w.RECT(split, r.top, r.right - gutter, r.bottom)
            # Keep statuses visible when a long name needs ellipsis.
            user.DrawTextW(draw.dc, _display_name(name), -1, c.byref(left), 0x8824)
            gdi.SetTextColor(draw.dc, _ROW_COLORS[status])
            user.DrawTextW(draw.dc, words["rows"][status], -1, c.byref(right), 0x8826)
        else:
            active = button_status in _CAN_SEND or button_status == "close"
            bg, fg = (0x78F4C5, 0x162018) if active else (0x303930, 0xC7D2CD)
            user.FillRect(draw.dc, rect, brush(draw.dc, 0x5AD7AA if selected else bg, fg))
            user.DrawTextW(draw.dc, words["buttons"][button_status or "select"], -1, rect, 0x8825)
        if draw.state & 0x10:
            user.DrawFocusRect(draw.dc, rect)

    @c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    def procedure(window, message, wp, lp):
        nonlocal done
        try:
            if message == _WM_CLOSE or (message == _WM_COMMAND and wp & 0xffff == 2):
                done = True
                return 1
            if message in (0x136, 0x138):  # WM_CTLCOLORDLG / STATIC
                return brush(wp, 0x202119, 0xE8F2EF if lp == user.GetDlgItem(window, _SUBTITLE) else 0xAFBDB7)
            if message == 0x134:  # WM_CTLCOLORLISTBOX
                return brush(wp, 0x161710, 0xE8F2EF)
            if message == 0x2B and wp in (_INVITE, _LIST) and lp:  # WM_DRAWITEM
                draw_item(_DrawItem.from_address(lp))
                return 1
            if message == _WM_TIMER:
                if closed.is_set():
                    done = True
                elif not user.GetCapture():
                    picker.update()
                    render(window)
                return 1
            if message == _WM_COMMAND:
                control, event = wp & 0xffff, wp >> 16
                if control == _LIST and event == 1:  # LBN_SELCHANGE
                    picker.select(user.SendMessageW(lp, _LB_GETCURSEL, 0, 0))
                elif control == _LIST and event == 2:  # LBN_DBLCLK
                    index = user.SendMessageW(lp, _LB_GETCURSEL, 0, 0)
                    if 0 <= index < len(rendered) and rendered[index][:2] == picker.selected:
                        picker.invite()
                elif control == _INVITE and event == 0:
                    if button_status == "close":
                        done = True
                        return 1
                    picker.invite()
                else:
                    return 0
                render(window)
                return 1
            return 0
        except Exception:
            done = True  # Never let an exception escape a ctypes callback.
            return 0

    window = user.CreateDialogIndirectParamW(None, template, None, procedure, 0)
    if not window:
        raise c.WinError(c.get_last_error())
    try:
        user.SetWindowTextW(user.GetDlgItem(window, _SUBTITLE), subtitle)
        box, rect = user.GetDlgItem(window, _LIST), w.RECT()
        if user.GetClientRect(box, c.byref(rect)) and rect.bottom >= _VISIBLE_ROWS:
            user.SendMessageW(box, _LB_SETITEMHEIGHT, 0, rect.bottom // _VISIBLE_ROWS)
        picker.update()
        render(window)
        info, rect = _Monitor(), w.RECT()
        info.size = c.sizeof(info)
        if user.GetMonitorInfoW(monitor, c.byref(info)) and user.GetWindowRect(window, c.byref(rect)):
            area = info.work
            dx = area.right - area.left - (rect.right - rect.left)
            dy = area.bottom - area.top - (rect.bottom - rect.top)
            user.SetWindowPos(window, None, area.left + max(0, dx // 2), area.top + max(0, dy // 2),
                              0, 0, 0x15)  # NOSIZE | NOZORDER | NOACTIVATE
        if done or closed.is_set() or not user.SetTimer(window, 1, 180, None):
            return
        user.ShowWindow(window, 5)  # SW_SHOW
        user.SetForegroundWindow(window)
        msg = w.MSG()
        while not done and user.GetMessageW(c.byref(msg), None, 0, 0) > 0:
            if not user.IsDialogMessageW(window, c.byref(msg)):
                user.TranslateMessage(c.byref(msg))
                user.DispatchMessageW(c.byref(msg))
    finally:
        user.DestroyWindow(window)


def show_picker(language, port, version, get_rows, send, closed):
    words = _STRINGS["ru" if language == "ru" else "en"]
    _run(words, f"Minecraft {version}   ·   LAN {port}", closed,
         _Selection(get_rows, send, closed), version)
