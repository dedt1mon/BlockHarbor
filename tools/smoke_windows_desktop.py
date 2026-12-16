"""Capture real setup, uninstall and installed desktop UI on clean Windows CI.

No browser fixture, system Python/Java dependency in the launched application,
user browser profile, Steam start or Minecraft download is used. A runner that
does not expose an interactive desktop writes an explicit unavailable report.
Required CI gates pass --require-desktop so that unavailable is a failure,
never a successful skipped acceptance. Keep the existing functional Windows
release smoke as a separate required gate.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import ctypes
from ctypes import wintypes as wt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import struct
import subprocess
import tempfile
import time
import traceback
from urllib.request import Request, ProxyHandler, build_opener
import zlib

if __package__:
    from .windows_payload import read_payload
else:
    from windows_payload import read_payload


NATIVE_HOST_CLASS = "BlockHarborWindow"
CLASSIC_HOST_CLASS = "Chrome_WidgetWin_1"
INSTALLER_BACKGROUND = bytes.fromhex("161510")
INSTALLER_PANEL = bytes.fromhex("212019")
INSTALLER_ACCENTS = tuple(bytes.fromhex(value) for value in ("78f4c5", "9fffd7", "61d8aa"))


def known_local_app_data():
    """Use the same current-user KnownFolder as the native full-removal helper."""
    class Guid(ctypes.Structure):
        _fields_ = [("data1", ctypes.c_uint32), ("data2", ctypes.c_uint16),
                    ("data3", ctypes.c_uint16), ("data4", ctypes.c_ubyte * 8)]

    folder_id = Guid(0xF1B32785, 0x6FBA, 0x4FCF,
                     (ctypes.c_ubyte * 8)(0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91))
    shell, ole = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(Guid), ctypes.c_uint32,
                                         ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_int32
    ole.CoTaskMemFree.argtypes, ole.CoTaskMemFree.restype = [ctypes.c_void_p], None
    value = ctypes.c_wchar_p()
    result = shell.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(value))
    try:
        if result < 0 or not value:
            raise RuntimeError("Windows did not return the current user's LocalAppData folder")
        folder = Path(value.value)
        if not folder.is_absolute() or not folder.is_dir():
            raise RuntimeError("Windows returned an unavailable LocalAppData folder")
        return folder
    finally:
        if value:
            ole.CoTaskMemFree(value)


def shared_skin_credential_targets(vault, credential_type):
    """Read only names in the exact app namespace, freeing the WinCred array."""
    pointer = ctypes.POINTER(credential_type)
    array = ctypes.POINTER(pointer)()
    count = ctypes.c_uint32()
    proc = vault.api.CredEnumerateW
    proc.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                     ctypes.POINTER(ctypes.POINTER(pointer))]
    proc.restype = ctypes.c_int
    if not proc("BlockHarbor/SharedSkin/v1/*", 0, ctypes.byref(count), ctypes.byref(array)):
        if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND: empty namespace.
            return set()
        raise RuntimeError("Could not inspect shared-skin credentials before the destructive fixture")
    try:
        if count.value > 4096 or (count.value and not array):
            raise RuntimeError("Unexpected credential enumeration result")
        targets = set()
        for index in range(count.value):
            if not array[index]:
                raise RuntimeError("Unexpected empty credential record")
            record = array[index].contents
            if record.Type != 1 or not record.TargetName or not record.TargetName.startswith("BlockHarbor/SharedSkin/v1/"):
                raise RuntimeError("Unexpected credential in the full-uninstall fixture namespace")
            targets.add(record.TargetName)
        return targets
    finally:
        if array:
            vault.api.CredFree(array)


def full_uninstall_root_stamp(folder):
    info = folder.lstat()
    if (not stat.S_ISDIR(info.st_mode) or folder.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise RuntimeError("Full-uninstall fixture root was replaced or redirected")
    return info.st_dev, info.st_ino


def require_owned_full_uninstall_root(folder, marker_name, marker_content, stamp):
    """Refuse deletion if anything beyond our exclusively created fixture exists."""
    if folder.name != "BlockHarbor" or full_uninstall_root_stamp(folder) != stamp:
        raise RuntimeError("Full-uninstall fixture directory identity changed")
    if {path.name for path in folder.iterdir()} != {marker_name}:
        raise RuntimeError("Full-uninstall fixture contains unexpected data; refuse cleanup")
    marker = folder / marker_name
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or marker.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400
            or info.st_nlink != 1 or info.st_size != len(marker_content)
            or marker.read_bytes() != marker_content):
        raise RuntimeError("Full-uninstall fixture ownership marker changed")


def installer_palette_pixels(bgr):
    """Recognize the exact normal, hover and pressed theme colours in a DIB."""
    return {
        "background": sum(bgr[index:index + 3] == INSTALLER_BACKGROUND for index in range(0, len(bgr), 4)),
        "accent": sum(bgr[index:index + 3] in INSTALLER_ACCENTS for index in range(0, len(bgr), 4)),
    }


def installer_dropdown_pixels(width, height, bgr):
    """Require the expanded list itself, including its selected native row."""
    if width < 100 or height < 100 or len(bgr) != width * height * 4:
        raise ValueError("Expanded language list pixels have invalid dimensions")
    pixels = [bgr[index:index + 3] for index in range(0, len(bgr), 4)]
    total = len(pixels)
    return {"samplePixels": total,
            "panelFraction": sum(pixel == INSTALLER_PANEL for pixel in pixels) / total,
            "accentFraction": sum(pixel == INSTALLER_ACCENTS[0] for pixel in pixels) / total,
            "lightTextPixels": sum(min(pixel) >= 150 for pixel in pixels),
            "paleFraction": sum(min(pixel) >= 230 for pixel in pixels) / total}


def installer_choice_pixels(width, height, bgr, bounds, dpi=96):
    """Locate the painted checkbox/radio at the actual left or right edge."""
    left, top, right, bottom = bounds
    size, inset = max(1, round(16 * dpi / 96)), max(1, round(dpi / 96))
    if (len(bgr) != width * height * 4 or not 0 <= left < right <= width
            or not 0 <= top < bottom <= height or right - left < size * 3 or bottom - top < size):
        raise ValueError("Native choice has invalid visible bounds")
    y0 = top + (bottom - top - size) // 2
    result = {}
    for side, x0 in (("left", left + inset), ("right", right - inset - size)):
        pixels = [bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
                  for y in range(y0, y0 + size) for x in range(x0, x0 + size)]
        margin = max(1, size * 3 // 8)
        center = [bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
                  for y in range(y0 + margin, y0 + size - margin)
                  for x in range(x0 + margin, x0 + size - margin)]
        result[side] = {
            "panelFraction": sum(all(abs(pixel[i] - INSTALLER_PANEL[i]) <= 1 for i in range(3))
                                 for pixel in pixels) / len(pixels),
            "accentFraction": sum(pixel in INSTALLER_ACCENTS for pixel in pixels) / len(pixels),
            "centerAccentFraction": sum(pixel in INSTALLER_ACCENTS for pixel in center) / len(center),
        }
    return result


def require_installer_footer(buttons, client_left, client_width, dpi):
    """Check the actual enabled wizard buttons in their visual order."""
    bounds = [button["bounds"] for button in buttons]
    assert bounds, "Wizard lost all navigation buttons"
    margin, gap = (round(value * dpi / 96) for value in (16, 10))
    assert abs(bounds[0][0] - client_left - margin) <= 1, "Installer footer leaves unused space on the left"
    assert abs(client_left + client_width - bounds[-1][2] - margin) <= 1, \
        "Installer footer leaves unused space on the right"
    widths = [right - left for left, _, right, _ in bounds]
    assert min(widths) > 0 and max(widths) - min(widths) <= 1, "Installer buttons have unequal widths"
    for previous, current in zip(bounds, bounds[1:]):
        assert abs(current[0] - previous[2] - gap) <= 1, "Installer buttons overlap or have an excessive gap"


def require_language_layout(evidence):
    """Verify visible captions, physical button order and full-width native picker."""
    expected = {
        "Русский": ("ОК", "Отмена"), "English": ("OK", "Cancel"),
        "Deutsch": ("OK", "Abbrechen"), "Español": ("Aceptar", "Cancelar"),
        "Français": ("OK", "Annuler"), "Português Brasileiro": ("OK", "Cancelar"),
        "Polski": ("OK", "Anuluj"), "中文(简体)": ("确定", "取消"),
        "日本語": ("OK", "キャンセル"), "العربية": ("موافق", "إلغاء"),
    }
    name, dpi = evidence["selected"], evidence["dpi"]
    ok, cancel = evidence["ok"], evidence["cancel"]
    assert (ok["text"], cancel["text"]) == expected.get(name), "Language buttons do not match the selected language"
    first, last = (cancel, ok) if name == "العربية" else (ok, cancel)
    require_installer_footer([first, last], evidence["clientLeft"], evidence["clientWidth"], dpi)
    a, b, field = first["bounds"], last["bounds"], evidence["field"]
    assert a[1::2] == b[1::2] and a[3] > a[1], "Language buttons do not share a single row"
    assert abs(field[0] - a[0]) <= 1 and abs(field[2] - b[2]) <= 1, "Language picker does not span the dialog"
    assert field[1] < field[3] <= a[1] - round(10 * dpi / 96) + 1, "Language picker and buttons overlap"


def require_installer_rtl(evidence):
    """NSIS mirrors coordinates and sets reading/alignment styles, not LAYOUTRTL."""
    rtl_reading, mirrored = 0x2000, 0x400000
    assert evidence["windowExStyle"] & (rtl_reading | mirrored), "Arabic wizard lacks RTL reading direction"
    label = evidence["label"]
    assert label["class"] == "Static" and label["exStyle"] & (rtl_reading | mirrored), \
        "Arabic disclosure lacks native RTL reading direction"
    alignment = label["style"] & 0x1f
    assert alignment == 2 or (label["exStyle"] & mirrored and alignment == 0), \
        "Arabic disclosure is not right aligned"
    footer = evidence["footer"]
    assert footer["cancel"]["bounds"][2] <= footer["next"]["bounds"][0], \
        "Arabic footer did not mirror Cancel and Next"
    if footer.get("back"):
        assert footer["next"]["bounds"][2] <= footer["back"]["bounds"][0], \
            "Arabic footer did not mirror Back"
    for choice in evidence["choices"]:
        assert choice["class"] == "Button" and choice["exStyle"] & (rtl_reading | mirrored), \
            "Arabic choice lacks native RTL reading direction"
        assert choice["style"] & 0x20 or choice["exStyle"] & mirrored, \
            "Arabic choice does not place its indicator on the right"
        right, left = choice["pixels"]["right"], choice["pixels"]["left"]
        if choice["style"] & 0xf in (4, 9):  # BS_RADIOBUTTON / BS_AUTORADIOBUTTON
            # A supersampled radio has a small solid centre, unlike a filled
            # checkbox. Compare the dot or empty circle with the opposite edge.
            if choice["checked"]:
                assert right["centerAccentFraction"] > left["centerAccentFraction"] + 0.5, \
                    "Arabic choice indicator was painted on the wrong side"
                assert right["accentFraction"] >= 0.04 and right["centerAccentFraction"] >= 0.75, \
                    "Arabic checked radio indicator is not visible at the right edge"
            else:
                assert right["panelFraction"] > left["panelFraction"] + 0.2, \
                    "Arabic choice indicator was painted on the wrong side"
                assert right["panelFraction"] >= 0.25 and right["centerAccentFraction"] <= 0.05, \
                    "Arabic unchecked radio indicator is not visible at the right edge"
            continue
        assert right["panelFraction"] + right["accentFraction"] > left["panelFraction"] + left["accentFraction"] + 0.2, \
            "Arabic choice indicator was painted on the wrong side"
        if choice["checked"]:
            assert right["accentFraction"] >= 0.1 and right["centerAccentFraction"] >= 0.25, \
                "Arabic checked indicator is not visible at the right edge"
        else:
            assert right["panelFraction"] >= 0.35 and right["centerAccentFraction"] <= 0.05, \
                "Arabic unchecked indicator is not visible at the right edge"


def installer_control_pixels(width, height, bgr, bounds, dpi=96, *, highlight_colour=None):
    """Check visible text on the screen, not a separately repainted control."""
    left, top, right, bottom = bounds
    padding = max(2, round(3 * dpi / 96))
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return None
    left, top, right, bottom = left + padding, top + padding, right - padding, bottom - padding
    if right <= left or bottom <= top:
        return None
    highlight = bytes(highlight_colour) if highlight_colour is not None else None
    text_pixels = dark_pixels = highlight_pixels = 0
    for y in range(top, bottom):
        for x in range(left, right):
            pixel = bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
            text_pixels += min(pixel) >= 150
            dark_pixels += max(pixel) <= 110
            highlight_pixels += pixel == highlight
    return {"samplePixels": (right - left) * (bottom - top),
            "textPixels": text_pixels, "darkPixels": dark_pixels, "highlightPixels": highlight_pixels}


def installer_field_background_visible(probe, *, selected=False):
    if selected:
        # A long native selection can reach either narrow side sample together
        # with ClearType glyphs and the caret. Verify its real state and colour
        # across the field; the following collapsed-selection repaint still
        # requires the original strict panel-colour samples on both sides.
        selection = probe.get("selection") or {}
        return (selection.get("focused") is True
                and 0 <= selection.get("start", -1) < selection.get("end", -1)
                and probe["pixels"]["highlightPixels"] > 0)
    return min(probe["roundedCorners"]["sidePanelFractions"]) >= 0.85


def installer_field_corners(width, height, bgr, bounds, dpi=96):
    """Distinguish a rounded native Edit from a square or overpainted field."""
    left, top, right, bottom = bounds
    size = max(1, round(2 * dpi / 96))
    if (not 0 <= left < right <= width or not 0 <= top < bottom <= height
            or right - left < size * 8 or bottom - top < size * 6):
        return None

    def fraction(rectangle, colour):
        x0, y0, x1, y1 = rectangle
        samples = [(y * width + x) * 4 for y in range(y0, y1) for x in range(x0, x1)]
        # HALFTONE can dither an otherwise solid background by one level per
        # channel. Keep the spatial gate strict; this tolerance cannot confuse
        # the darker page background with the field's distinct panel colour.
        return sum(all(abs(bgr[index + channel] - colour[channel]) <= 1 for channel in range(3))
                   for index in samples) / len(samples)

    corners = [(left, top, left + size, top + size),
               (right - size, top, right, top + size),
               (left, bottom - size, left + size, bottom),
               (right - size, bottom - size, right, bottom)]
    middle = (top + bottom) // 2
    # These panel samples apply after selection is collapsed. A long selected
    # path may paint highlight/text over them even though the field is intact.
    sides = [(left + size, middle - size, left + size * 2, middle + size),
             (right - size * 2, middle - size, right - size, middle + size)]
    return {"cornerBackgroundFractions": [fraction(rectangle, INSTALLER_BACKGROUND) for rectangle in corners],
            "sidePanelFractions": [fraction(rectangle, INSTALLER_PANEL) for rectangle in sides]}


def message_footer_pixels(width, height, bgr, dpi=96):
    """Detect the observed white MessageBox footer, allowing small text glyphs."""
    scale = max(1, dpi) / 96
    inset = max(1, round(4 * scale))
    left, right = inset, width - inset
    top, bottom = max(inset, height - round(44 * scale)), height - inset
    pale = samples = 0
    for y in range(top, bottom):
        for x in range(left, right):
            pixel = bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
            pale += min(pixel) >= 180
            samples += 1
    return {"samplePixels": samples, "paleFraction": pale / samples if samples else 1}


class Deadline:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def wait(self, predicate, description, seconds=20):
        end = min(self.end, time.monotonic() + seconds)
        while time.monotonic() < end:
            result = predicate()
            if result:
                return result
            time.sleep(0.15)
        raise TimeoutError(description)


def png_bytes(width, height, bgr):
    """Encode a top-down 32-bit GDI DIB without another runtime dependency."""
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgr[2::4], bgr[1::4], bgr[0::4]
    rows = b"".join(b"\0" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


class ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
                ("heap", ctypes.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
                ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
                ("exe", wt.WCHAR * 260)]


class MouseInput(ctypes.Structure):
    # Fixed Windows widths also make the INPUT layout verifiable on Linux.
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32),
                ("mouseData", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]


class KeyboardInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


class HardwareInput(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint32), ("wParamL", ctypes.c_uint16), ("wParamH", ctypes.c_uint16)]


class InputPayload(ctypes.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeyboardInput), ("hi", HardwareInput)]


class Input(ctypes.Structure):
    _anonymous_ = ("payload",)
    _fields_ = [("type", ctypes.c_uint32), ("payload", InputPayload)]


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND),
                ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
                ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
                ("rcCaret", ctypes.c_int32 * 4)]


class WindowPlacement(ctypes.Structure):
    # Desktop Win32 WINDOWPLACEMENT is 44 bytes on both x86 and x64.
    _fields_ = [("length", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("showCmd", ctypes.c_uint32), ("ptMinPosition", ctypes.c_int32 * 2),
                ("ptMaxPosition", ctypes.c_int32 * 2), ("rcNormalPosition", ctypes.c_int32 * 4)]


class ComboBoxInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("rcItem", ctypes.c_int32 * 4),
                ("rcButton", ctypes.c_int32 * 4), ("stateButton", ctypes.c_uint32),
                ("hwndCombo", wt.HWND), ("hwndItem", wt.HWND), ("hwndList", wt.HWND)]


def usable_restored_window(state, desktop_size):
    """An unzoomed flag alone can also describe a minimized, off-screen window."""
    if not state.get("visible") or state.get("iconic") or state.get("zoomed"):
        return False
    rect = state.get("outer")
    if not rect or len(rect) != 4:
        return False
    left, top, right, bottom = rect
    width, height = desktop_size
    return (min(right, width) - max(left, 0) >= 640
            and min(bottom, height) - max(top, 0) >= 400)


def frontend_ready(state):
    """PID/window registration alone does not mean the page has loaded."""
    window = state.get("windowState") if isinstance(state, dict) else None
    return (isinstance(window, dict) and window.get("pageOpened") is True
            and window.get("attached") is True and window.get("customChrome") is False
            and window.get("shellKind") == "classic")


def native_content_pixels(width, height, bgr, dpi=96):
    """Inspect the rendered main view below the static header and sidebar.

    The fresh dark home has text and a detailed hero. A blank native surface or
    the static HTML shell alone cannot satisfy these content measurements.
    """
    scale = max(1, dpi) / 96
    css_width = width / scale
    sidebar = 65 if css_width <= 720 else 184 if css_width <= 1030 else 226
    left, top = round((sidebar + 30) * scale), round(140 * scale)
    right, bottom = width - round(20 * scale), height - round(15 * scale)
    count, dark, bright, colors = 0, 0, 0, set()
    for y in range(max(0, top), min(height, bottom)):
        for x in range(max(0, left), min(width, right)):
            pixel = bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
            count += 1
            dark += max(pixel) < 100
            bright += min(pixel) > 180
            colors.add(tuple(channel // 16 for channel in pixel))
    return {"sampledPixels": count, "darkFraction": dark / count if count else 0,
            "brightPixels": bright, "quantizedColors": len(colors)}


def rendered_main_content(pixels):
    return (pixels["sampledPixels"] > 0 and pixels["darkFraction"] >= 0.35
            and pixels["brightPixels"] >= 200 and pixels["quantizedColors"] >= 24)


def native_header_pixels(width, height, bgr, dpi=96, *, viewport=None):
    """Detect unrendered/covered HTML using its actual native viewport.

    The centre band avoids caption text and buttons. The upper-right region
    permits small light control glyphs but catches a large browser popup.
    A classic renderer HWND excludes Chromium's client-drawn caption, which
    GetClientRect on the top-level window does not. Bounds use physical pixels.
    """
    scale = max(1, dpi) / 96
    left, top, right, bottom = viewport if viewport is not None else (0, 0, width, height)
    if not (0 <= left < right <= width and 0 <= top < bottom <= height) or (viewport is not None and
            (right - left < round(220 * scale) or bottom - top < round(80 * scale))):
        raise ValueError("Header probe requires a visible complete renderer viewport")
    content_width = right - left

    def fraction(bounds, predicate):
        left, top, right, bottom = bounds
        points = [bgr[(y * width + x) * 4:(y * width + x) * 4 + 3]
                  for y in range(max(0, top), min(height, bottom))
                  for x in range(max(0, left), min(width, right))]
        return sum(predicate(pixel) for pixel in points) / len(points) if points else 0

    return {
        "topDarkFraction": fraction((left + content_width * 35 // 100, top + round(8 * scale),
                                     left + content_width * 65 // 100, top + round(24 * scale)),
                                    lambda pixel: max(pixel) < 100),
        "upperRightPaleFraction": fraction((right - round(200 * scale), top + round(8 * scale),
                                            right - round(12 * scale), top + round(80 * scale)),
                                           lambda pixel: min(pixel) >= 180),
    }


def scroll_pixel_change(width, height, before, after, dpi=96, *, viewport=None):
    """Observe scrolling in one fixed geometry, separately from the sidebar."""
    if len(before) != width * height * 4 or len(after) != len(before):
        raise ValueError("Scroll captures must have identical complete pixel buffers")
    scale = max(1, dpi) / 96
    origin_x, origin_y, end_x, end_y = viewport if viewport is not None else (0, 0, width, height)
    if not (0 <= origin_x < end_x <= width and 0 <= origin_y < end_y <= height):
        raise ValueError("Scroll capture requires its visible renderer viewport")
    css_width, css_height = (end_x - origin_x) / scale, (end_y - origin_y) / scale
    sidebar = 65 if css_width <= 720 else 184 if css_width <= 1030 else 226

    def changed(left, top, right, bottom):
        samples = differences = 0
        for y in range(max(origin_y, origin_y + round(top * scale)), min(end_y, origin_y + round(bottom * scale)), 3):
            for x in range(max(origin_x, origin_x + round(left * scale)), min(end_x, origin_x + round(right * scale)), 3):
                offset = (y * width + x) * 4
                differences += max(abs(before[offset + channel] - after[offset + channel]) for channel in range(3)) > 12
                samples += 1
        if not samples:
            raise ValueError("Scroll capture has no usable application region")
        return differences / samples

    return {"mainChanged": changed(sidebar + 28, 140, css_width - 30, css_height - 30),
            "asideChanged": changed(12, 85, sidebar - 12, css_height - 90)}


def mouse_click_inputs(x, y, bounds):
    """One real click at a physical pixel, including negative monitor origins."""
    left, top, width, height = bounds
    if not (width > 0 and height > 0 and left <= x < left + width and top <= y < top + height):
        raise AssertionError("Native button is outside the virtual desktop")
    # Target the centre of that physical pixel in the normalized 0..65535 range.
    absolute_x = min(65535, ((x - left) * 2 + 1) * 65536 // (2 * width))
    absolute_y = min(65535, ((y - top) * 2 + 1) * 65536 // (2 * height))
    events = (Input * 3)()
    events[0].mi = MouseInput(absolute_x, absolute_y, 0, 0xC001, 0, 0)  # MOVE | ABSOLUTE | VIRTUALDESK
    events[1].mi.dwFlags = 0x0002  # LEFTDOWN
    events[2].mi.dwFlags = 0x0004  # LEFTUP
    return events


def mouse_wheel_inputs(x, y, bounds, delta):
    if type(delta) is not int or not delta or delta % 120 or not -32760 <= delta <= 32760:
        raise ValueError("Wheel input needs a bounded nonzero multiple of WHEEL_DELTA")
    events = (Input * 2)()
    events[0] = mouse_click_inputs(x, y, bounds)[0]
    events[1].mi.mouseData = ctypes.c_uint32(delta).value
    events[1].mi.dwFlags = 0x0800  # MOUSEEVENTF_WHEEL, processed by the actual browser.
    return events


class Native:
    def __init__(self, *, output=None, report=None):
        self.output, self.report = output, report
        self.failure_pids = set()
        self.verified_browser_windows = set()
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.prop_callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, ctypes.c_void_p, wt.HANDLE, ctypes.c_size_t)
        signatures = {
            "EnumWindows": (wt.BOOL, [self.callback, wt.LPARAM]),
            "EnumChildWindows": (wt.BOOL, [wt.HWND, self.callback, wt.LPARAM]),
            "EnumPropsExW": (ctypes.c_int, [wt.HWND, self.prop_callback, wt.LPARAM]),
            "GetWindowThreadProcessId": (wt.DWORD, [wt.HWND, ctypes.POINTER(wt.DWORD)]),
            "GetClassNameW": (ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int]),
            "GetWindowTextW": (ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int]),
            "GetWindowRect": (wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT)]),
            "GetWindowPlacement": (wt.BOOL, [wt.HWND, ctypes.POINTER(WindowPlacement)]),
            "GetDpiForWindow": (wt.UINT, [wt.HWND]),
            "GetSysColor": (wt.DWORD, [ctypes.c_int]),
            "GetAncestor": (wt.HWND, [wt.HWND, wt.UINT]),
            "GetParent": (wt.HWND, [wt.HWND]),
            "GetForegroundWindow": (wt.HWND, []),
            "GetGUIThreadInfo": (wt.BOOL, [wt.DWORD, ctypes.POINTER(GuiThreadInfo)]),
            "WindowFromPoint": (wt.HWND, [wt.POINT]),
            "RealChildWindowFromPoint": (wt.HWND, [wt.HWND, wt.POINT]),
            "SendInput": (wt.UINT, [wt.UINT, ctypes.POINTER(Input), ctypes.c_int]),
            "GetClientRect": (wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT)]),
            "DrawTextW": (ctypes.c_int, [wt.HDC, wt.LPCWSTR, ctypes.c_int,
                                         ctypes.POINTER(wt.RECT), wt.UINT]),
            "RedrawWindow": (wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT), wt.HANDLE, wt.UINT]),
            "ClientToScreen": (wt.BOOL, [wt.HWND, ctypes.POINTER(wt.POINT)]),
            "ScreenToClient": (wt.BOOL, [wt.HWND, ctypes.POINTER(wt.POINT)]),
            "GetWindowLongPtrW": (ctypes.c_ssize_t, [wt.HWND, ctypes.c_int]),
            "GetDlgCtrlID": (ctypes.c_int, [wt.HWND]),
            "GetDlgItem": (wt.HWND, [wt.HWND, ctypes.c_int]),
            "GetComboBoxInfo": (wt.BOOL, [wt.HWND, ctypes.POINTER(ComboBoxInfo)]),
            "IsWindow": (wt.BOOL, [wt.HWND]),
            "IsWindowVisible": (wt.BOOL, [wt.HWND]),
            "IsWindowEnabled": (wt.BOOL, [wt.HWND]),
            "IsIconic": (wt.BOOL, [wt.HWND]),
            "IsZoomed": (wt.BOOL, [wt.HWND]),
            "ShowWindow": (wt.BOOL, [wt.HWND, ctypes.c_int]),
            "SetForegroundWindow": (wt.BOOL, [wt.HWND]),
            "SetWindowPos": (wt.BOOL, [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wt.UINT]),
            "SendMessageTimeoutW": (ctypes.c_ssize_t, [wt.HWND, wt.UINT, wt.WPARAM,
                 wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]),
            "GetSystemMetrics": (ctypes.c_int, [ctypes.c_int]),
            "GetDC": (wt.HDC, [wt.HWND]),
            "ReleaseDC": (ctypes.c_int, [wt.HWND, wt.HDC]),
            "OpenInputDesktop": (wt.HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD]),
            "CloseDesktop": (wt.BOOL, [wt.HANDLE]),
            "GetProcessWindowStation": (wt.HANDLE, []),
            "GetUserObjectInformationW": (wt.BOOL, [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                     wt.DWORD, ctypes.POINTER(wt.DWORD)]),
            "SetThreadDpiAwarenessContext": (ctypes.c_void_p, [ctypes.c_void_p]),
        }
        for name, (result, args) in signatures.items():
            proc = getattr(self.user, name)
            proc.restype, proc.argtypes = result, args
        for name, result, args in (
            ("CreateCompatibleDC", wt.HDC, [wt.HDC]),
            ("CreateCompatibleBitmap", wt.HBITMAP, [wt.HDC, ctypes.c_int, ctypes.c_int]),
            ("SelectObject", wt.HANDLE, [wt.HDC, wt.HANDLE]),
            ("DeleteObject", wt.BOOL, [wt.HANDLE]),
            ("DeleteDC", wt.BOOL, [wt.HDC]),
            ("BitBlt", wt.BOOL, [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]),
            ("GetDIBits", ctypes.c_int, [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                                        ctypes.c_void_p, ctypes.c_void_p, wt.UINT]),
        ):
            proc = getattr(self.gdi, name)
            proc.restype, proc.argtypes = result, args
        for name, result, args in (
            ("CreateToolhelp32Snapshot", wt.HANDLE, [wt.DWORD, wt.DWORD]),
            ("Process32FirstW", wt.BOOL, [wt.HANDLE, ctypes.POINTER(ProcessEntry)]),
            ("Process32NextW", wt.BOOL, [wt.HANDLE, ctypes.POINTER(ProcessEntry)]),
            ("CloseHandle", wt.BOOL, [wt.HANDLE]),
        ):
            proc = getattr(self.kernel, name)
            proc.restype, proc.argtypes = result, args
        self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        self.owned_pids = set()

    def available(self):
        flags = (wt.DWORD * 3)()
        needed = wt.DWORD()
        station = self.user.GetProcessWindowStation()
        visible = self.user.GetUserObjectInformationW(station, 1, flags, ctypes.sizeof(flags), ctypes.byref(needed)) and flags[2] & 1
        desktop = self.user.OpenInputDesktop(0, False, 1)
        if desktop:
            self.user.CloseDesktop(desktop)
        return bool(visible and desktop and self.user.GetSystemMetrics(0) >= 640 and self.user.GetSystemMetrics(1) >= 480)

    def descendants(self, root):
        self.owned_pids.add(root)
        snapshot = self.kernel.CreateToolhelp32Snapshot(2, 0)
        if snapshot == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        rows = []
        try:
            entry = ProcessEntry()
            entry.size = ctypes.sizeof(entry)
            more = self.kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                rows.append((entry.pid, entry.parent))
                more = self.kernel.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            self.kernel.CloseHandle(snapshot)
        allowed = {root}
        for _ in range(32):
            expanded = allowed | {pid for pid, parent in rows if parent in allowed or (pid in self.owned_pids and parent in self.owned_pids)}
            if expanded == allowed:
                break
            allowed = expanded
        self.owned_pids.update(allowed)
        return allowed

    def text(self, handle, *, kind=False):
        value = ctypes.create_unicode_buffer(2048)
        proc = self.user.GetClassNameW if kind else self.user.GetWindowTextW
        proc(handle, value, len(value))
        return value.value

    def windows(self, process, *, native=False):
        allowed, found = self.descendants(process.pid), []

        @self.callback
        def visit(handle, _):
            pid = wt.DWORD()
            self.user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            classes = (NATIVE_HOST_CLASS, "Chrome_WidgetWin_1", "MozillaWindowClass") if native else ("#32770",)
            if (pid.value in allowed and self.user.IsWindowVisible(handle)
                    and self.text(handle, kind=True) in classes):
                found.append(handle)
            return True

        self.user.EnumWindows(visit, 0)
        return found

    def controls(self, window):
        rows = []

        @self.callback
        def visit(handle, _):
            if self.user.IsWindowVisible(handle):
                rows.append({"hwnd": handle, "id": self.user.GetDlgCtrlID(handle),
                    "class": self.text(handle, kind=True), "text": self.text(handle),
                    "style": hex(self.user.GetWindowLongPtrW(handle, -16) & 0xFFFFFFFF),
                    "enabled": bool(self.user.IsWindowEnabled(handle))})
            return True

        self.user.EnumChildWindows(window, visit, 0)
        return rows

    def control(self, window, text):
        return next((row["hwnd"] for row in self.controls(window) if text in row["text"]), None)

    def rtl_layout(self, window, label, capture, choices=()):
        """Read native styles/geometry plus the already captured screen pixels."""
        def control(handle):
            rectangle = wt.RECT()
            assert handle and self.user.GetWindowRect(handle, ctypes.byref(rectangle)), "RTL control bounds are unavailable"
            return {"class": self.text(handle, kind=True), "style": self.user.GetWindowLongPtrW(handle, -16),
                    "exStyle": self.user.GetWindowLongPtrW(handle, -20),
                    "bounds": [rectangle.left, rectangle.top, rectangle.right, rectangle.bottom]}

        footer = {name: control(self.user.GetDlgItem(window, identifier)) for name, identifier in (("cancel", 2), ("next", 1))}
        back = self.user.GetDlgItem(window, 3)
        if back and self.user.IsWindowVisible(back) and self.user.IsWindowEnabled(back):
            footer["back"] = control(back)
        require_installer_footer(list(footer.values()), capture["clientOrigin"][0],
                                 capture["clientSize"][0], capture["dpi"])
        result = {"windowExStyle": self.user.GetWindowLongPtrW(window, -20),
                  "label": control(label), "footer": footer, "choices": []}
        origin_x, origin_y = max(capture["outer"][0], 0), max(capture["outer"][1], 0)
        for handle in choices:
            row = control(handle)
            x0, y0, x1, y1 = row["bounds"]
            row["checked"] = bool(self.send(handle, 0xf0))  # BM_GETCHECK
            row["pixels"] = installer_choice_pixels(*self.last_capture_pixels,
                [x0 - origin_x, y0 - origin_y, x1 - origin_x, y1 - origin_y], capture["dpi"])
            result["choices"].append(row)
        return result

    def edit_selection(self, window, handle):
        start, end = wt.DWORD(), wt.DWORD()
        self.send(handle, 0x00B0, ctypes.addressof(start), ctypes.addressof(end))  # EM_GETSEL
        colour = self.user.GetSysColor(13)  # COLOR_HIGHLIGHT, COLORREF is 0x00bbggrr.
        return {"start": start.value, "end": end.value,
                "focused": self.input_state(window)["focusHwnd"] == handle,
                "highlightBgr": [(colour >> 16) & 255, (colour >> 8) & 255, colour & 255]}

    def text_fit(self, handle):
        """Measure the actual native label with its selected font and width."""
        assert handle and self.user.IsWindowVisible(handle), "Disclosure label is not visible"
        assert self.text(handle, kind=True) == "Static", "Disclosure must be a native text label"
        client, outer = wt.RECT(), wt.RECT()
        assert self.user.GetClientRect(handle, ctypes.byref(client))
        assert self.user.GetWindowRect(handle, ctypes.byref(outer))
        width, height = client.right - client.left, client.bottom - client.top
        assert width > 0 and height > 0, "Disclosure label has no visible area"
        caption = self.text(handle)
        result = {"text": caption, "controlId": self.user.GetDlgCtrlID(handle),
                  "client": [width, height],
                  "outer": [outer.left, outer.top, outer.right, outer.bottom],
                  "required": None}
        font = self.send(handle, 0x0031)  # WM_GETFONT; same font used to paint Static.
        if not font:
            return {**result, "measurementUnavailable": "Control did not expose its selected font"}
        dc = self.user.GetDC(handle)
        assert dc, "Could not measure the native disclosure label"
        previous = None
        try:
            previous = self.gdi.SelectObject(dc, font)
            # GDI handles are process-private. Some Windows builds reject a
            # font owned by the installer; never substitute our default font
            # and report a false fit. Preserve bounds/text for capture review.
            if not previous or previous == ctypes.c_void_p(-1).value:
                return {**result, "measurementUnavailable": "Windows did not allow measuring the installer-owned font"}
            measured = wt.RECT(0, 0, width, 0)
            # DT_WORDBREAK | DT_CALCRECT | DT_NOPREFIX: calculate the complete
            # wrapped text without changing the control, font or screen pixels.
            required = self.user.DrawTextW(dc, caption, -1, ctypes.byref(measured), 0xC10)
            assert required > 0, "Native disclosure text could not be measured"
            return {**result, "required": [measured.right - measured.left, measured.bottom - measured.top]}
        finally:
            if previous and previous != ctypes.c_void_p(-1).value:
                self.gdi.SelectObject(dc, previous)
            self.user.ReleaseDC(handle, dc)

    def send(self, handle, message, wparam=0, lparam=0):
        result = ctypes.c_size_t()
        if not self.user.SendMessageTimeoutW(handle, message, wparam, lparam, 3, 1500, ctypes.byref(result)):
            raise RuntimeError("Window control did not respond within 1.5 seconds")
        return result.value

    def click(self, handle, *, before_input=None):
        root = self.user.GetAncestor(handle, 2) if handle else None  # GA_ROOT
        pid, control_pid = wt.DWORD(), wt.DWORD()
        if root:
            self.user.GetWindowThreadProcessId(root, ctypes.byref(pid))
            self.user.GetWindowThreadProcessId(handle, ctypes.byref(control_pid))
        kind = self.text(handle, kind=True) if handle else ""
        # A language selector is a real read-only ComboBox. Its first click
        # must open the native popup under the same ownership/hit-test checks
        # as buttons; editable combos and arbitrary controls remain excluded.
        allowed = kind == "Button" or (kind == "ComboBox"
            and self.user.GetWindowLongPtrW(handle, -16) & 3 == 3)  # CBS_DROPDOWNLIST
        if (not root or pid.value not in self.owned_pids or self.text(root, kind=True) != "#32770"
                or control_pid.value != pid.value or not allowed
                or not self.user.IsWindowVisible(handle) or not self.user.IsWindowEnabled(handle)):
            raise AssertionError("Expected an owned visible enabled installer button or language list")
        row = {"controlId": self.user.GetDlgCtrlID(handle), "controlClass": kind, "before": self.input_state(root)}
        if self.report is not None:
            self.report.setdefault("nativeClicks", []).append(row)
        try:
            current_pid = wt.DWORD()
            self.user.GetWindowThreadProcessId(root, ctypes.byref(current_pid))
            if (current_pid.value != pid.value or current_pid.value not in self.owned_pids
                    or self.user.GetAncestor(root, 2) != root or self.text(root, kind=True) != "#32770"
                    or not self.user.IsWindowVisible(root) or not self.user.IsWindowEnabled(root)):
                raise AssertionError("Owned installer dialog changed before input activation")
            # A hosted-runner console can rise after SendInput queues the click.
            # Keep only this verified dialog above unrelated windows until its
            # wizard destroys it. Do not raise a disabled owner over its modal.
            row["topmostBefore"] = bool(self.user.GetWindowLongPtrW(root, -20) & 0x8)
            if not row["topmostBefore"]:
                row["topmostRequested"] = bool(self.user.SetWindowPos(root, wt.HWND(-1), 0, 0, 0, 0, 0x13))
                if not row["topmostRequested"]:
                    raise RuntimeError("Owned installer dialog could not retain its input z-order")
            row["topmostPinned"] = bool(self.user.GetWindowLongPtrW(root, -20) & 0x8)
            if not row["topmostPinned"]:
                raise RuntimeError("Owned installer dialog did not retain its input z-order")
            # BM_CLICK can silently do nothing when a dialog is inactive. Use
            # actual mouse input after verified activation, without attaching
            # input queues or retrying a reused Next/Install/Finish button.
            row["foregroundRequested"] = bool(self.user.SetForegroundWindow(root))
            Deadline(3).wait(lambda: self.user.GetForegroundWindow() == root,
                             "Owned installer dialog could not become foreground", 3)
            rect = wt.RECT()
            assert self.user.GetWindowRect(handle, ctypes.byref(rect))
            assert rect.right > rect.left and rect.bottom > rect.top, "Native control has no visible area"
            point = wt.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            bounds = tuple(self.user.GetSystemMetrics(index) for index in (76, 77, 78, 79))
            events = mouse_click_inputs(point.x, point.y, bounds)
            row["activated"] = self.input_state(root)
            current_pid, control_pid = wt.DWORD(), wt.DWORD()
            self.user.GetWindowThreadProcessId(root, ctypes.byref(current_pid))
            self.user.GetWindowThreadProcessId(handle, ctypes.byref(control_pid))
            # Check the actual physical target immediately before injection; an
            # overlapping or foreign window must never receive this click.
            if (current_pid.value != pid.value or self.user.GetForegroundWindow() != root
                    or control_pid.value != pid.value or self.text(handle, kind=True) != kind
                    or (kind == "ComboBox" and self.user.GetWindowLongPtrW(handle, -16) & 3 != 3)
                    or self.user.GetAncestor(handle, 2) != root
                    or not self.user.IsWindowVisible(handle) or not self.user.IsWindowEnabled(handle)
                    or self.user.WindowFromPoint(point) != handle):
                raise AssertionError("Owned installer control is not the unobscured foreground hit target")
            if before_input is not None:
                # A narrowly scoped caller can recheck its source page after
                # activation. This primitive still injects at most one click.
                before_input()
                if (self.user.GetForegroundWindow() != root
                        or self.user.WindowFromPoint(point) != handle):
                    raise AssertionError("Owned installer control changed after its page check")
            sent = self.user.SendInput(len(events), events, ctypes.sizeof(Input))
            row["eventsInserted"] = sent
            if sent != len(events):
                if sent == 2:  # A partial insert may leave the left button down.
                    release = Input()
                    release.mi.dwFlags = 0x0004
                    try:
                        row["releaseInserted"] = self.user.SendInput(1, ctypes.byref(release), ctypes.sizeof(Input))
                    except Exception as error:
                        row["releaseError"] = type(error).__name__
                raise RuntimeError(f"Native mouse input inserted {sent} of {len(events)} events")
        finally:
            row["after"] = self.input_state(root)

    def check(self, handle, checked):
        if bool(self.send(handle, 0xF0)) != checked:  # BM_GETCHECK
            self.click(handle)
            Deadline(3).wait(lambda: bool(self.send(handle, 0xF0)) == checked,
                             "Native checkbox or radio did not reach its requested state", 3)

    def key(self, window, control, virtual_key):
        """Wait for the owned GUI to process the preceding click before typing."""
        original_pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(window, ctypes.byref(original_pid))

        def focused():
            current_pid, control_pid = wt.DWORD(), wt.DWORD()
            self.user.GetWindowThreadProcessId(window, ctypes.byref(current_pid))
            self.user.GetWindowThreadProcessId(control, ctypes.byref(control_pid))
            if (original_pid.value not in self.owned_pids or current_pid.value != original_pid.value
                    or control_pid.value != original_pid.value
                    or self.user.GetAncestor(control, 2) != window
                    or self.text(window, kind=True) != "#32770"
                    or self.text(control, kind=True) not in ("Button", "ComboBox")
                    or not self.user.IsWindowVisible(control) or not self.user.IsWindowEnabled(control)):
                raise AssertionError("Installer keyboard target is no longer an owned visible control")
            state = self.input_state(window)
            return state if (state["guiThreadAvailable"] and state["rootIsForeground"]
                             and state["focusHwnd"] == control) else None

        row = {"controlId": self.user.GetDlgCtrlID(control), "controlHwnd": control, "virtualKey": virtual_key}
        if self.report is not None:
            self.report.setdefault("installerKeys", []).append(row)
        # SendInput inserts events; the target thread may still be processing
        # the click, especially when an already-selected radio does not change.
        row["focused"] = Deadline(3).wait(focused, "Owned installer control did not receive keyboard focus", 3)
        row["beforeInput"] = focused()
        if not row["beforeInput"]:
            raise AssertionError("Installer control lost keyboard focus before input")
        events = (Input * 2)()
        events[0].type = events[1].type = 1
        events[0].ki.wVk = events[1].ki.wVk = virtual_key
        # Arrow-cluster keys are extended; without E0 Windows can interpret
        # them as numeric-keypad keys whose meaning depends on NumLock.
        key_flags = 1 if virtual_key in (0x23, 0x24, 0x25, 0x26, 0x27, 0x28) else 0
        events[0].ki.dwFlags = key_flags
        events[1].ki.dwFlags = key_flags | 2
        inserted = self.user.SendInput(2, events, ctypes.sizeof(Input))
        row["eventsInserted"] = inserted
        if inserted != 2:
            if inserted == 1:
                # Release a possibly inserted key-down without replaying it.
                release = events[1]
                row["releaseInserted"] = self.user.SendInput(1, ctypes.byref(release), ctypes.sizeof(Input))
            raise RuntimeError("Installer keyboard input was not fully inserted")

    def combo_popup(self, window, combo):
        """Resolve only this owned dialog's real, currently expanded list."""
        dialog_pid, combo_pid, popup_pid = wt.DWORD(), wt.DWORD(), wt.DWORD()
        self.user.GetWindowThreadProcessId(window, ctypes.byref(dialog_pid))
        self.user.GetWindowThreadProcessId(combo, ctypes.byref(combo_pid))
        if (dialog_pid.value not in self.owned_pids or combo_pid.value != dialog_pid.value
                or self.user.GetAncestor(combo, 2) != window
                or self.text(window, kind=True) != "#32770" or self.text(combo, kind=True) != "ComboBox"
                or not self.user.IsWindowVisible(combo) or self.send(combo, 0x0157) != 1):  # CB_GETDROPPEDSTATE
            raise AssertionError("Language list is not an owned expanded native ComboBox")
        info = ComboBoxInfo()
        info.cbSize = ctypes.sizeof(info)
        if not self.user.GetComboBoxInfo(combo, ctypes.byref(info)) or info.hwndCombo != combo or not info.hwndList:
            raise RuntimeError("Native ComboBox did not expose its popup")
        self.user.GetWindowThreadProcessId(info.hwndList, ctypes.byref(popup_pid))
        if (popup_pid.value != dialog_pid.value or self.text(info.hwndList, kind=True) != "ComboLBox"
                or not self.user.IsWindowVisible(info.hwndList)):
            raise AssertionError("Language popup is no longer an owned visible native list")
        return info.hwndList

    def drag(self, window, start, end):
        """Exercise the real caption/resize input path of this owned host."""
        pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        marker = self.marker(window)
        kind = self.text(window, kind=True)
        if (pid.value not in self.owned_pids or kind not in (NATIVE_HOST_CLASS, CLASSIC_HOST_CLASS)
                or not marker or not self.user.IsWindowVisible(window)):
            raise AssertionError("Expected our visible registered native host for mouse drag")
        self.user.SetForegroundWindow(window)
        Deadline(3).wait(lambda: self.user.GetForegroundWindow() == window,
                         "Native host could not become foreground for mouse drag", 3)
        point = wt.POINT(*start)
        hit = self.user.WindowFromPoint(point)
        if hit != window and self.user.GetAncestor(hit, 2) != window:
            raise AssertionError("Native drag start is obscured by another window")
        bounds = tuple(self.user.GetSystemMetrics(index) for index in (76, 77, 78, 79))

        def insert(event):
            if self.user.SendInput(1, ctypes.byref(event), ctypes.sizeof(Input)) != 1:
                raise RuntimeError("Windows rejected native drag input")

        insert(mouse_click_inputs(*start, bounds)[0])
        down, up = Input(), Input()
        down.mi.dwFlags, up.mi.dwFlags = 0x0002, 0x0004
        try:
            insert(down)
            time.sleep(0.08)
            for step in range(1, 9):
                current_pid = wt.DWORD()
                self.user.GetWindowThreadProcessId(window, ctypes.byref(current_pid))
                if (current_pid.value != pid.value or current_pid.value not in self.owned_pids
                        or self.text(window, kind=True) != kind or self.marker(window) != marker
                        or self.user.GetForegroundWindow() != window):
                    raise AssertionError("The owned host changed during mouse drag")
                x = round(start[0] + (end[0] - start[0]) * step / 8)
                y = round(start[1] + (end[1] - start[1]) * step / 8)
                insert(mouse_click_inputs(x, y, bounds)[0])
                time.sleep(0.04)
        finally:
            insert(up)

    def host_identity(self, window):
        pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        marker, kind = self.marker(window), self.text(window, kind=True)
        if (pid.value not in self.owned_pids or kind != CLASSIC_HOST_CLASS or not marker
                or not self.user.IsWindow(window) or not self.user.IsWindowVisible(window)):
            raise AssertionError("Expected the visible owned classic application window")
        return pid.value, marker, kind

    def renderer_viewport(self, window):
        """Get the sole large visible renderer child of this exact owned host."""
        identity = self.host_identity(window)
        self.descendants(identity[0])
        outer = wt.RECT()
        if not self.user.GetWindowRect(window, ctypes.byref(outer)):
            raise RuntimeError("Classic application bounds are unavailable")
        candidates = []
        for row in self.controls(window):
            if row["class"] != "Chrome_RenderWidgetHostHWND":
                continue
            child = row["hwnd"]
            pid, bounds = wt.DWORD(), wt.RECT()
            self.user.GetWindowThreadProcessId(child, ctypes.byref(pid))
            if (pid.value not in self.owned_pids or self.user.GetAncestor(child, 2) != window
                    or not self.user.IsWindowVisible(child)
                    or self.text(child, kind=True) != "Chrome_RenderWidgetHostHWND"
                    or not self.user.GetWindowRect(child, ctypes.byref(bounds))):
                raise RuntimeError("Classic renderer is no longer an owned visible child")
            if not (outer.left <= bounds.left < bounds.right <= outer.right
                    and outer.top <= bounds.top < bounds.bottom <= outer.bottom):
                raise RuntimeError("Classic renderer leaves its application's bounds")
            if (bounds.right - bounds.left >= (outer.right - outer.left) // 2
                    and bounds.bottom - bounds.top >= (outer.bottom - outer.top) // 2):
                candidates.append([bounds.left, bounds.top, bounds.right, bounds.bottom])
        if self.host_identity(window) != identity:
            raise RuntimeError("The classic application changed during renderer inspection")
        if len(candidates) != 1:
            raise RuntimeError("Classic application has no unique visible renderer viewport")
        return candidates[0]

    def host_input(self, window, point, *, click=False, wheel=0):
        """Physical input only after revalidating the same unobscured app HWND."""
        identity = self.host_identity(window)
        self.user.SetForegroundWindow(window)
        Deadline(3).wait(lambda: self.user.GetForegroundWindow() == window,
                         "Classic application could not become foreground", 3)
        target = wt.POINT(*point)
        hit = self.user.WindowFromPoint(target)
        if (self.host_identity(window) != identity or self.user.GetForegroundWindow() != window
                or (hit != window and self.user.GetAncestor(hit, 2) != window)):
            raise AssertionError("Classic application input target is obscured or changed")
        bounds = tuple(self.user.GetSystemMetrics(index) for index in (76, 77, 78, 79))
        if click and wheel:
            raise ValueError("A physical click and wheel action must be separate")
        if click:
            events = mouse_click_inputs(*point, bounds)
        elif wheel:
            events = mouse_wheel_inputs(*point, bounds, wheel)
        else:
            events = (Input * 1)()
            events[0] = mouse_click_inputs(*point, bounds)[0]
        inserted = self.user.SendInput(len(events), events, ctypes.sizeof(Input))
        if self.report is not None:
            self.report.setdefault("hostInputs", []).append({"action": "click" if click else "wheel" if wheel else "move",
                                                             "wheelDelta": wheel, "eventsInserted": inserted})
        if inserted != len(events):
            if click and inserted == 2:
                release = events[2]
                self.user.SendInput(1, ctypes.byref(release), ctypes.sizeof(Input))
            raise RuntimeError("Classic application mouse input was not fully inserted")

    def input_state(self, window):
        """Record handles only; never inspect an unrelated foreground caption."""
        foreground = self.user.GetForegroundWindow()
        info = GuiThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        thread = self.user.GetWindowThreadProcessId(window, None)
        available = bool(thread and self.user.GetGUIThreadInfo(thread, ctypes.byref(info)))
        return {"foregroundHwnd": foreground or 0, "rootIsForeground": foreground == window,
                "guiThreadAvailable": available, "activeHwnd": info.hwndActive or 0,
                "focusHwnd": info.hwndFocus or 0, "captureHwnd": info.hwndCapture or 0}

    def window_state(self, window):
        rect = wt.RECT()
        bounds = ([rect.left, rect.top, rect.right, rect.bottom]
                  if self.user.GetWindowRect(window, ctypes.byref(rect)) else None)
        placement = WindowPlacement()
        placement.length = ctypes.sizeof(placement)
        positioned = self.user.GetWindowPlacement(window, ctypes.byref(placement))
        return {"outer": bounds, "iconic": bool(self.user.IsIconic(window)),
                "zoomed": bool(self.user.IsZoomed(window)),
                "visible": bool(self.user.IsWindowVisible(window)),
                "windowPlacement": ({"showCmd": placement.showCmd, "flags": placement.flags,
                    "minPosition": list(placement.ptMinPosition), "maxPosition": list(placement.ptMaxPosition),
                    "normalRect": list(placement.rcNormalPosition)} if positioned else None),
                "style": hex(self.user.GetWindowLongPtrW(window, -16) & 0xFFFFFFFF),
                "inputState": self.input_state(window)}

    def marker(self, window):
        result = []

        @self.prop_callback
        def visit(_, name, value, __):
            if name and name > 0xFFFF and value == 1:
                key = ctypes.wstring_at(name)
                match = re.fullmatch(r"BlockHarbor\.frame\.([a-f0-9]{24})", key)
                if match:
                    result.append(match[1])
            return True

        self.user.EnumPropsExW(window, visit, 0)
        return result[0] if result else None

    def capture(self, window, path, *, focus=True, primary_id=1):
        was_topmost = bool(self.user.GetWindowLongPtrW(window, -20) & 0x8) if focus else False
        try:
            if focus:
                self.user.SetForegroundWindow(window)
                if not was_topmost:
                    self.user.SetWindowPos(window, wt.HWND(-1), 0, 0, 0, 0, 0x13)
                time.sleep(0.25)
            return self._capture_pixels(window, path, primary_id=primary_id)
        finally:
            # Preserve a wizard-lifetime pin, including its owned modal. A
            # temporary capture lift alone must restore its original z-order,
            # even if bounds/GDI validation raises before pixels are available.
            if focus and not was_topmost:
                self.user.SetWindowPos(window, wt.HWND(-2), 0, 0, 0, 0, 0x13)

    def _capture_pixels(self, window, path, *, primary_id=1):
        rect = wt.RECT()
        assert self.user.GetWindowRect(window, ctypes.byref(rect)), "Native window bounds are unavailable"
        left, top = max(rect.left, 0), max(rect.top, 0)
        right, bottom = min(rect.right, self.user.GetSystemMetrics(0)), min(rect.bottom, self.user.GetSystemMetrics(1))
        width, height = right - left, bottom - top
        assert 100 <= width <= 7680 and 100 <= height <= 4320, "Window is outside the visible desktop"
        screen = self.user.GetDC(None)
        memory = self.gdi.CreateCompatibleDC(screen)
        bitmap = self.gdi.CreateCompatibleBitmap(screen, width, height)
        previous = self.gdi.SelectObject(memory, bitmap)
        try:
            assert self.gdi.BitBlt(memory, 0, 0, width, height, screen, left, top, 0x40CC0020), "Desktop capture failed"
            self.gdi.SelectObject(memory, previous)
            info = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0))
            pixels = ctypes.create_string_buffer(width * height * 4)
            assert self.gdi.GetDIBits(screen, bitmap, 0, height, pixels, info, 0) == height, "Desktop bitmap read failed"
            raw = pixels.raw
            self.last_capture_pixels = (width, height, raw)
            # Save even a blank loading/error surface. Content validation belongs
            # to the success gate, otherwise diagnostics lose the failed state.
            path.write_bytes(png_bytes(width, height, raw))
            blue_values = len(set(raw[::4]))
            counts = installer_palette_pixels(raw)
            primary_accent = None
            primary = self.user.GetDlgItem(window, primary_id)
            button_rect = wt.RECT()
            if primary and self.user.GetWindowRect(primary, ctypes.byref(button_rect)):
                # The native theme paints normal / hover / pressed states;
                # count only those exact brand colours inside the real button.
                primary_accent = sum(raw[(y * width + x) * 4:(y * width + x) * 4 + 3] in INSTALLER_ACCENTS
                    for y in range(max(0, button_rect.top - top), min(height, button_rect.bottom - top))
                    for x in range(max(0, button_rect.left - left), min(width, button_rect.right - left)))
            controls = self.controls(window)
            directory_controls = []
            for control in controls:
                if (control["id"], control["class"]) not in ((1019, "Edit"), (1000, "Edit"), (1001, "Button")):
                    continue
                bounds = wt.RECT()
                if not self.user.GetWindowRect(control["hwnd"], ctypes.byref(bounds)):
                    continue
                rectangle = [bounds.left - left, bounds.top - top, bounds.right - left, bounds.bottom - top]
                selection = self.edit_selection(window, control["hwnd"]) if control["class"] == "Edit" else None
                probe = installer_control_pixels(width, height, raw, rectangle, self.user.GetDpiForWindow(window) or 96,
                    highlight_colour=selection["highlightBgr"] if selection else None)
                point = wt.POINT((bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2)
                parent = self.user.GetParent(control["hwnd"])
                parent_point = wt.POINT(point.x, point.y)
                mapped = self.user.ScreenToClient(parent, ctypes.byref(parent_point))
                # Cross-thread WindowFromPoint treats transparent group boxes as
                # opaque. Use it for top-level ownership, then the API that skips
                # group boxes to resolve the actual child inside this page.
                hit_target = (mapped and self.user.GetAncestor(self.user.WindowFromPoint(point), 2) == window
                    and self.user.RealChildWindowFromPoint(parent, parent_point) == control["hwnd"])
                directory_controls.append({"id": control["id"], "bounds": rectangle, "pixels": probe, "selection": selection,
                    "roundedCorners": installer_field_corners(width, height, raw, rectangle,
                        self.user.GetDpiForWindow(window) or 96) if control["class"] == "Edit" else None,
                    "hitTargetMatches": bool(hit_target)})
        finally:
            self.gdi.SelectObject(memory, previous)
            self.gdi.DeleteObject(bitmap)
            self.gdi.DeleteDC(memory)
            self.user.ReleaseDC(None, screen)
        client, origin = wt.RECT(), wt.POINT(0, 0)
        self.user.GetClientRect(window, ctypes.byref(client))
        self.user.ClientToScreen(window, ctypes.byref(origin))
        kind = self.text(window, kind=True)
        dpi = self.user.GetDpiForWindow(window) or 96
        viewport = None
        if kind == CLASSIC_HOST_CLASS:
            renderer = self.renderer_viewport(window)
            viewport = [renderer[0] - left, renderer[1] - top, renderer[2] - left, renderer[3] - top]
        return {"file": path.name, "size": [width, height], "outer": [rect.left, rect.top, rect.right, rect.bottom],
                "clientOrigin": [origin.x, origin.y], "clientSize": [client.right, client.bottom],
                "style": hex(self.user.GetWindowLongPtrW(window, -16) & 0xFFFFFFFF),
                "class": kind, "palettePixels": counts, "primaryAccentPixels": primary_accent,
                "directoryControls": directory_controls,
                "messageFooterPixels": message_footer_pixels(width, height, raw, dpi) if kind == "#32770" else None,
                "blueChannelValues": blue_values,
                "rendererViewport": viewport,
                "dpi": dpi, "windowPlacement": self.window_state(window)["windowPlacement"],
                "nativeHeaderPixels": native_header_pixels(width, height, raw, dpi, viewport=viewport)
                    if kind in (NATIVE_HOST_CLASS, CLASSIC_HOST_CLASS) else None,
                "nativeContentPixels": native_content_pixels(width, height, raw, dpi)
                    if kind in (NATIVE_HOST_CLASS, CLASSIC_HOST_CLASS) else None,
                "inputState": self.input_state(window),
                "controls": [{key: value for key, value in row.items() if key != "hwnd"} for row in controls]}

    def failure(self, process, stage, *, browser=False):
        """Preserve the real failed page before cleanup, without masking its error."""
        if process is None or self.output is None or self.report is None or process.pid in self.failure_pids:
            return
        self.failure_pids.add(process.pid)
        diagnosis = {"stage": stage, "processExit": process.poll(), "windows": []}
        self.report.setdefault("failureDiagnostics", []).append(diagnosis)
        try:
            # An unregistered browser may display the bearer launch URL in its
            # error chrome. Never inspect its controls or capture its pixels.
            # Installer diagnostics use only the setup-owned native dialogs.
            windows = ([window for window in self.windows(process, native=True) if self.marker(window)
                        and (self.text(window, kind=True) != CLASSIC_HOST_CLASS
                             or window in getattr(self, "verified_browser_windows", set()))]
                       if browser else self.windows(process))
            for index, window in enumerate(dict.fromkeys(windows)):
                # A timed-out window may be hung. Never synchronously activate,
                # resize or send control messages merely to take diagnostics.
                row = {"class": self.text(window, kind=True),
                       "controls": [{key: value for key, value in control.items() if key != "hwnd"}
                                    for control in self.controls(window)]}
                diagnosis["windows"].append(row)
                # Preserve minimized/off-screen geometry even when no visible
                # pixels can be captured. Do not activate the failed window.
                row.update(self.window_state(window))
                try:
                    row.update(self.capture(window, self.output / f"failure-{process.pid}-{index}.png", focus=False))
                except Exception as error:
                    row["captureError"] = type(error).__name__
                    if isinstance(error, AssertionError):
                        row["captureMessage"] = str(error)
        except Exception as error:
            diagnosis["diagnosticError"] = type(error).__name__


def page(native, process, timer, text, seconds=25):
    def find():
        for window in native.windows(process):
            if native.control(window, text):
                return window
        return None
    try:
        return timer.wait(find, "Native page did not appear: " + text, seconds)
    except Exception:
        native.failure(process, "Waiting for native page: " + text)
        raise


class _WelcomePageChanged(RuntimeError):
    pass


def preview_welcome_next(native, process, timer, window, welcome_text, directory_text, locale):
    """Recover one lost-focus Welcome click, never a reused consent/action page.

    The first destination timeout and its diagnostics remain in the report.
    Only this read-only language preview transition may send a second real
    click, with the original page checked again after activation. Every retry
    still has to reach Directory through the normal page assertion.
    """
    original_pid = process.pid
    owner = wt.DWORD()
    original_thread = native.user.GetWindowThreadProcessId(window, ctypes.byref(owner))
    body = native.control(window, welcome_text)
    button = native.user.GetDlgItem(window, 1)
    if not body or not button:
        raise AssertionError("Language preview is not on its Welcome page")
    body_text = native.text(body)
    report = native.report
    clicks = report.get("nativeClicks", []) if report is not None else []
    first_index = len(clicks)
    native.click(button)
    recorded = report.get("nativeClicks", []) if report is not None else []
    first = recorded[first_index] if len(recorded) == first_index + 1 else {}
    try:
        return page(native, process, timer, directory_text)
    except TimeoutError as first_error:
        recovery = {"language": locale, "sourcePage": "WelcomeBody", "destinationPage": "DirectoryBody",
                    "window": window, "ownerPid": owner.value, "nextControl": button,
                    "firstClickIndex": first_index, "firstDestinationTimedOut": True,
                    "retryInputSent": False}
        if report is not None:
            report.setdefault("previewWelcomeRecoveries", []).append(recovery)

        def same_dialog():
            if process.pid != original_pid or process.poll() is not None:
                return "process-ended"
            if set(native.windows(process)) != {window}:
                return "window-changed-or-modal"
            current = wt.DWORD()
            thread = native.user.GetWindowThreadProcessId(window, ctypes.byref(current))
            if (not original_thread or thread != original_thread or current.value != owner.value
                    or current.value not in native.owned_pids or native.text(window, kind=True) != "#32770"
                    or native.user.GetAncestor(window, 2) != window
                    or not native.user.IsWindowVisible(window) or not native.user.IsWindowEnabled(window)):
                return "owner-changed-or-disabled"
            return None

        def destination():
            if same_dialog() is None and native.control(window, directory_text):
                return window
            return None

        def same_source():
            reason = same_dialog()
            if reason is not None:
                return reason
            if (native.control(window, welcome_text) != body or native.text(body) != body_text
                    or native.text(body, kind=True) != "Static"
                    or not native.user.IsWindowVisible(body) or native.control(window, directory_text)):
                return "source-page-changed"
            if (native.user.GetDlgItem(window, 1) != button or native.text(button, kind=True) != "Button"
                    or native.user.GetAncestor(button, 2) != window
                    or not native.user.IsWindowVisible(button) or not native.user.IsWindowEnabled(button)):
                return "next-control-changed-or-disabled"
            return None

        found = destination()
        if found:
            recovery["outcome"] = "destination-after-timeout"
            return found
        recovery["beforeRetry"] = native.input_state(window)
        reason = same_source()
        if reason is None and not (first.get("controlId") == 1 and first.get("controlClass") == "Button"
                and first.get("eventsInserted") == 3
                and first.get("before", {}).get("rootIsForeground") is True
                and first.get("activated", {}).get("rootIsForeground") is True
                and first.get("after", {}).get("rootIsForeground") is False
                and recovery["beforeRetry"].get("rootIsForeground") is False):
            reason = "focus-loss-not-confirmed"
        if reason is not None:
            recovery.update(outcome="not-retried", reason=reason)
            raise first_error

        def still_welcome():
            reason = same_source()
            if reason is not None:
                recovery["reason"] = reason
                raise _WelcomePageChanged("Welcome page changed before retry input")

        try:
            native.click(button, before_input=still_welcome)
            recovery["retryInputSent"] = True
        except _WelcomePageChanged:
            # The original input may have completed while activation waited.
            # Its Directory page is success; do not click its reused Next HWND.
            found = destination()
            if found:
                recovery["outcome"] = "destination-before-retry-input"
                return found
            recovery["outcome"] = "source-changed-before-retry-input"
            raise first_error
        except Exception as error:
            recovery.update(outcome="retry-input-failed", error=type(error).__name__)
            raise
        try:
            found = page(native, process, timer, directory_text)
            if destination() != found:
                recovery["reason"] = same_dialog() or "destination-page-changed"
                raise AssertionError("Recovered Directory page no longer belongs to the original live dialog")
        except Exception as error:
            recovery.update(outcome="retry-destination-failed", error=type(error).__name__)
            raise
        recovery["outcome"] = "destination-after-retry"
        return found


def kill_owned(process):
    if process is not None and process.poll() is None:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False,
                       timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        process.wait(timeout=15)


def choose_installer_language(native, process, timer, output, report, locale, *, exercise_escape=False):
    """Use the real popup and physical keys; preserve pixels before accepting."""
    names = {"ru": "Русский", "ja": "日本語", "ar": "العربية"}
    window = timer.wait(lambda: next((handle for handle in native.windows(process)
                       if native.text(handle) in ("BlockHarbor", "BlockHarbor Development")
                       and any(row["class"] == "ComboBox" for row in native.controls(handle))), None),
                       "Branded language selector did not appear", 25)
    combo = next(row["hwnd"] for row in native.controls(window) if row["class"] == "ComboBox")
    count = native.send(combo, 0x0146)  # CB_GETCOUNT
    assert count == 10, "Installer must offer all ten supported languages"
    style = native.user.GetWindowLongPtrW(combo, -16)
    assert style & 3 == 3 and style & 0x10 and style & 0x200 and style & 0x10000, \
        "Language picker must retain a tabbable native owner-drawn ComboBox with accessible strings"
    labels = []
    for index in range(count):
        size = native.send(combo, 0x0149, index)  # CB_GETLBTEXTLEN
        assert 0 < size < 512, "Language picker exposed invalid accessible text"
        value = ctypes.create_unicode_buffer(size + 1)
        assert native.send(combo, 0x0148, index, ctypes.addressof(value)) == size  # CB_GETLBTEXT
        labels.append(value.value)
    assert len(set(labels)) == count and all(value in labels for value in names.values()), \
        "Native language picker lost its localized Japanese, Arabic or Russian names"
    selected = labels.index(names[locale])
    record = {"count": count, "chosen": locale, "nativeComboBox": True,
              "accessibleStrings": labels, "ownerDrawn": True, "keyboard": {}}

    def language_layout():
        def bounds(handle):
            rect = wt.RECT()
            assert handle and native.user.GetWindowRect(handle, ctypes.byref(rect))
            return [rect.left, rect.top, rect.right, rect.bottom]

        def button(identifier):
            handle = native.user.GetDlgItem(window, identifier)
            assert handle and native.user.IsWindowVisible(handle) and native.user.IsWindowEnabled(handle)
            caption = ctypes.create_unicode_buffer(128)
            native.send(handle, 0x000D, len(caption), ctypes.addressof(caption))  # WM_GETTEXT
            return {"text": caption.value, "bounds": bounds(handle)}

        client, origin = wt.RECT(), wt.POINT(0, 0)
        assert native.user.GetClientRect(window, ctypes.byref(client))
        assert native.user.ClientToScreen(window, ctypes.byref(origin))
        index = native.send(combo, 0x0147)
        assert index < count, "Language selector opened without a selection"
        evidence = {"selected": labels[index], "dpi": native.user.GetDpiForWindow(window) or 96,
                    "clientLeft": origin.x, "clientWidth": client.right, "field": bounds(combo),
                    "ok": button(1), "cancel": button(2)}
        require_language_layout(evidence)
        return evidence

    record["initialLayout"] = language_layout()

    def opened():
        native.click(combo)
        timer.wait(lambda: native.send(combo, 0x0157) == 1, "Language list did not open from a real click", 3)

    def key_select(key, expected):
        native.key(window, combo, key)
        timer.wait(lambda: native.send(combo, 0x0147) == expected, "Language arrow/typeahead selection did not change", 3)

    opened()
    if exercise_escape:
        key_select(0x24, 0)  # Home: select the first item.
        key_select(0x28, 1)  # Down: prove native arrow navigation.
        english = next(index for index, value in enumerate(labels) if value == "English")
        key_select(0x45, english)  # E: standard ComboBox incremental search.
        native.key(window, combo, 0x1B)
        timer.wait(lambda: native.user.IsWindow(window) and native.send(combo, 0x0157) == 0,
                   "Escape did not close only the expanded language list", 3)
        assert process.poll() is None and native.user.IsWindowVisible(window)
        record["keyboard"].update(arrowNavigation=True, typeahead=True, escapePreservedDialog=True)
        opened()
    key_select(0x24, 0)
    for index in range(selected):
        key_select(0x28, index + 1)
    popup = native.combo_popup(window, combo)
    # Never focus or redraw a replacement surface: capture the visible popup
    # that the user actually opened, including its native text and selection.
    time.sleep(0.15)
    expanded = native.capture(popup, output / ("setup-language-expanded-" + locale + ".png"), focus=False)
    report["captures"].append(expanded)
    expanded["dropdownPixels"] = installer_dropdown_pixels(*native.last_capture_pixels)
    pixels = expanded["dropdownPixels"]
    assert pixels["panelFraction"] >= 0.65, "Expanded language list retained a system background"
    assert 0.025 <= pixels["accentFraction"] <= 0.25, "Expanded language selection lost the launcher accent"
    assert pixels["lightTextPixels"] >= 100 and pixels["paleFraction"] < 0.08, \
        "Expanded language names are missing or the list retained a light surface"
    record["expandedPopup"] = {"file": expanded["file"], "class": expanded["class"],
                               "selectedText": labels[selected], "selectedIndex": selected, **pixels}
    record["branded"] = True
    native.key(window, combo, 0x0D)
    timer.wait(lambda: not native.user.IsWindow(window) or native.send(combo, 0x0157) == 0,
               "Enter did not accept the native dropdown selection", 3)
    if native.user.IsWindow(window):
        assert native.send(combo, 0x0147) == selected, "Closing the popup changed the chosen language"
        record["confirmedLayout"] = language_layout()
        shot = native.capture(window, output / ("setup-language-" + locale + ".png"))
        report["captures"].append(shot)
        assert shot["palettePixels"]["background"] > 1000 and shot["palettePixels"]["accent"] > 20
        native.key(window, combo, 0x0D)
    timer.wait(lambda: not native.user.IsWindow(window), "Enter did not confirm the chosen installer language", 5)
    record["keyboard"].update(homeAndArrowsSelected=True, enterAccepted=True)
    return record


def exercise_folder_picker(native, process, wizard, timer, directory, edit, root, output, report):
    """Exercise Browse on a known isolated folder, without installing there."""
    tree = root / "Папки для установки"
    tree.mkdir()
    for i in range(24):
        (tree / ("Каталог " + str(i))).mkdir()
    selected = tree / "Игровая папка"
    selected.mkdir()
    browse = next(row["hwnd"] for row in native.controls(wizard)
                  if row["id"] == 1001 and row["class"] == "Button")

    def change(handle, value):
        text = ctypes.create_unicode_buffer(str(value))
        assert native.send(handle, 0x000C, 0, ctypes.addressof(text)), "Unable to set the owned edit field"

    def current():
        text = ctypes.create_unicode_buffer(32768)
        native.send(edit, 0x000D, len(text), ctypes.addressof(text))
        return Path(text.value).resolve()

    def open_picker():
        native.click(browse)
        picker = page(native, process, timer, "Поиск папок в текущем каталоге", 10)
        assert picker != wizard and not native.user.IsWindowEnabled(wizard), "Browse must own a modal window"
        return picker

    def close_picker(picker, confirm):
        native.click(native.user.GetDlgItem(picker, 1 if confirm else 2))
        timer.wait(lambda: not native.user.IsWindow(picker) and native.user.IsWindowEnabled(wizard),
                   "Folder browser did not return to its owning wizard", 5)

    change(edit, tree)
    picker = open_picker()
    folder_list = native.user.GetDlgItem(picker, 2114)
    assert native.send(folder_list, 0x018B) == 25, "Folder browser did not start in the configured directory"
    assert native.user.IsWindowVisible(native.user.GetDlgItem(picker, 2115)), "Missing themed scrollbar"
    native.send(folder_list, 0x020A, (0xffff & -120) << 16, 0)
    assert native.send(folder_list, 0x018E) > 0, "Mouse wheel did not scroll the folder list"
    shot = native.capture(picker, output / "setup-folder-browser.png")
    report["captures"].append(shot)
    assert shot["palettePixels"]["background"] > 1000 and shot["palettePixels"]["accent"] > 20
    close_picker(picker, False)
    assert current() == tree.resolve(), "Cancelling Browse changed the destination"
    picker = open_picker()
    query, folder_list = (native.user.GetDlgItem(picker, key) for key in (2113, 2114))
    change(query, "no-such-folder")
    assert native.send(folder_list, 0x018B) == 0 and not native.user.IsWindowEnabled(native.user.GetDlgItem(picker, 1))
    change(query, "игровАЯ")
    assert native.send(folder_list, 0x018B) == 1, "Folder search did not match the localized name"
    report["captures"].append(native.capture(picker, output / "setup-folder-search.png"))
    close_picker(picker, True)
    target = selected / "BlockHarbor"
    assert current() == target.resolve() and not target.exists(), "Browse changed the filesystem or lost its selection"
    change(edit, directory)
    assert current() == directory.resolve(), "Directory edit did not restore the actual fixture destination"
    report["folderPicker"] = {"wheel": True, "cancel": True, "query": True, "selected": True}


def preview_installer_languages(native, setup, root, timer, output, report, environment, actual_data):
    """Read every non-Russian wizard before cancelling, without installing."""
    from installer_localization import read_catalog

    for locale, text in read_catalog().items():
        if locale == "ru":  # The full install/update/uninstall scenario below uses Russian.
            continue
        target = root / ("language-preview-" + locale)
        # Select the new scripts through the real popup, proving its opaque
        # LangDLL item data selects the correct localized wizard afterwards.
        chooser = locale in ("ja", "ar")
        process = subprocess.Popen(subprocess.list2cmdline([str(setup)] + ([] if chooser else ["/LANG=" + locale]))
                                   + " /D=" + str(target), env=environment)
        record = {"language": locale, "pages": []}
        report.setdefault("installerLanguagePreviews", []).append(record)
        try:
            if chooser:
                record["chooser"] = choose_installer_language(native, process, timer, output, report, locale)
            for key in ("WelcomeBody", "DirectoryBody", "PrivacyBody", "ShortcutBody"):
                window = page(native, process, timer, text[key].splitlines()[0][:60])
                record["pages"].append(key)
                if locale == "ar":
                    # Preserve the actual Arabic surface before any RTL gate.
                    # NSIS uses mirrored coordinates plus RTLREADING/SS_RIGHT,
                    # not WS_EX_LAYOUTRTL on its top-level wizard.
                    shot = native.capture(window, output / ("setup-ar-" + key + ".png"))
                    report["captures"].append(shot)
                    choice_keys = ({"PrivacyBody": ("DisableSkinSharing", "DisableAutomaticUpdates"),
                                    "ShortcutBody": ("DesktopShortcut", "TaskbarPin", "StartPin")}).get(key, ())
                    choices = [native.control(window, text[name]) for name in choice_keys]
                    rtl = native.rtl_layout(window, native.control(window, text[key].splitlines()[0][:60]), shot, choices)
                    record.setdefault("rtlPages", {})[key] = rtl
                    require_installer_rtl(rtl)
                    record["rightToLeft"] = True
                    if key == "PrivacyBody":
                        initial = bool(native.send(choices[0], 0xf0))
                        for checked in (True, False):
                            native.check(choices[0], checked)
                            shot = native.capture(window, output / ("setup-ar-checkbox-" + str(checked).lower() + ".png"))
                            report["captures"].append(shot)
                            state = native.rtl_layout(window, native.control(window, text[key].splitlines()[0][:60]), shot, choices)
                            record.setdefault("rtlCheckboxStates", []).append(state)
                            require_installer_rtl(state)
                        native.check(choices[0], initial)
                if key == "PrivacyBody":
                    label = native.control(window, text[key].splitlines()[0][:60])
                    measure = native.text_fit(label)
                    record["privacyText"] = measure
                    if measure["required"] is not None:
                        assert measure["required"][0] <= measure["client"][0], "Translated privacy text is too wide: " + locale
                        assert measure["required"][1] <= measure["client"][1], "Translated privacy text is clipped: " + locale
                    shot = native.capture(window, output / ("setup-privacy-" + locale + ".png"))
                    report["captures"].append(shot)
                    assert shot["palettePixels"]["background"] > 1000
                    assert shot["palettePixels"]["accent"] > 20
                if key == "WelcomeBody":
                    preview_welcome_next(native, process, timer, window, text[key].splitlines()[0][:60],
                                         text["DirectoryBody"].splitlines()[0][:60], locale)
                elif key != "ShortcutBody":
                    native.click(native.user.GetDlgItem(window, 1))
            native.click(native.user.GetDlgItem(window, 2))
            cancel = page(native, process, timer, text["CancelSetup"].splitlines()[0])
            native.click(native.user.GetDlgItem(cancel, 6))  # IDYES: cancel before the copy section.
            timer.wait(lambda: process.poll() is not None, "Language preview did not cancel: " + locale, 10)
            assert process.returncode == 1, "Language preview did not exit as a user cancellation"
            assert not target.exists(), "Preview copied application files before consent"
            assert not os.path.lexists(actual_data), "Cancelled preview wrote user preferences"
            record["cancelledBeforeInstall"] = True
        finally:
            kill_owned(process)


def preview_uninstaller_languages(native, uninstaller, install_dir, timer, output, report, environment, actual_data):
    """Check retained-language selection and translated destructive disclosures.

    Each run cancels on the confirmation page. The only fixture is our own
    newly-created language INI in the previously absent KnownFolder data root.
    """
    from installer_localization import read_catalog

    if os.path.lexists(actual_data):
        raise RuntimeError("Language preview refused pre-existing launcher data")
    actual_data.mkdir()
    snapshot = actual_data / "language-preferences.ini"
    try:
        for locale, text in read_catalog().items():
            if locale == "ru":
                continue
            snapshot.write_bytes(b"\xff\xfe" + ("[interface]\r\nlanguage=" + locale + "\r\n").encode("utf-16-le"))
            process = subprocess.Popen(subprocess.list2cmdline([str(uninstaller)])
                                       + " _?=" + str(install_dir), env=environment)
            record = {"language": locale, "snapshotRead": True}
            report.setdefault("uninstallerLanguagePreviews", []).append(record)
            try:
                window = page(native, process, timer, text["RemoveApp"])
                for key in ("RemoveDataBody", "DataLocation"):
                    label = native.control(window, text[key].splitlines()[0][:60])
                    measure = native.text_fit(label)
                    record[key] = measure
                    if measure["required"] is not None:
                        assert measure["required"][0] <= measure["client"][0], "Translated removal warning is too wide: " + locale
                        assert measure["required"][1] <= measure["client"][1], "Translated removal warning is clipped: " + locale
                shot = native.capture(window, output / ("uninstall-choices-" + locale + ".png"))
                report["captures"].append(shot)
                if locale == "ar":
                    choices = [native.control(window, text[name]) for name in ("RemoveApp", "RemoveAll")]
                    record["rtlChoices"] = native.rtl_layout(window, native.control(window, text["RemoveDataBody"].splitlines()[0][:60]), shot, choices)
                    require_installer_rtl(record["rtlChoices"])
                assert shot["palettePixels"]["background"] > 1000
                assert shot["palettePixels"]["accent"] > 20
                native.click(native.control(window, text["RemoveAll"]))
                if locale == "ar":
                    timer.wait(lambda: native.send(choices[1], 0xf0) == 1, "Arabic removal radio did not become checked", 3)
                    shot = native.capture(window, output / "uninstall-choices-ar-all.png")
                    report["captures"].append(shot)
                    record["rtlAllSelected"] = native.rtl_layout(window, native.control(window, text["RemoveDataBody"].splitlines()[0][:60]), shot, choices)
                    require_installer_rtl(record["rtlAllSelected"])
                native.click(native.user.GetDlgItem(window, 1))
                window = page(native, process, timer, text["RemoveAllSummary"].splitlines()[0][:60])
                assert native.control(window, text["RemoveAllSummary"].splitlines()[-1]), "Translated server-retention disclosure is missing"
                native.click(native.user.GetDlgItem(window, 2))
                timer.wait(lambda: process.poll() is not None, "Translated uninstaller did not cancel: " + locale, 10)
                assert process.returncode == 1
                assert (install_dir / "BlockHarbor.exe").is_file(), "Preview removed the application"
                assert snapshot.is_file(), "Preview removed local data"
                record["cancelledBeforeRemoval"] = True
            finally:
                kill_owned(process)
        assert set(actual_data.iterdir()) == {snapshot}, "Unexpected files appeared during language previews"
        snapshot.unlink()
        actual_data.rmdir()
    except Exception:
        # Never recursively remove a changed or unknown user-data root.
        if (actual_data.is_dir() and not actual_data.is_symlink()
                and not getattr(actual_data.lstat(), "st_file_attributes", 0) & 0x400
                and set(actual_data.iterdir()) == {snapshot}):
            snapshot.unlink()
            actual_data.rmdir()
        raise


def assert_no_steam():
    import winreg
    # Refuse to start the application if this runner can launch a real client.
    for hive, key in ((winreg.HKEY_CLASSES_ROOT, r"steam\shell\open\command"),
                      (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam")):
        try:
            with winreg.OpenKey(hive, key):
                raise RuntimeError("Desktop smoke requires a clean runner without Steam")
        except FileNotFoundError:
            pass
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.getenv(key) and (Path(os.environ[key]) / "Steam" / "steam.exe").exists():
            raise RuntimeError("Desktop smoke requires a clean runner without Steam")


def packaged_native_host(installed, local):
    """Resolve the helper extracted from this exact installed portable payload."""
    payload_hash = read_payload(installed).digest.hex()
    app_cache = local / "BlockHarbor" / "app" / ("2.0-" + payload_hash[:16])
    generation = (app_cache / "current").read_text(encoding="utf-8")
    if not re.fullmatch(r"files-[A-Za-z0-9_-]+", generation):
        raise RuntimeError("Installed runtime generation has an invalid name")
    packaged = (app_cache / generation).resolve()
    if not packaged.is_relative_to(app_cache.resolve()):
        raise RuntimeError("Installed runtime generation is outside its payload cache")
    receipt = json.loads((packaged / ".installed.json").read_text(encoding="utf-8"))
    if receipt.get("Package") != payload_hash:
        raise RuntimeError("Installed runtime receipt does not match this portable payload")
    helper = packaged / "runtime" / "BlockHarborWindow.exe"
    if not helper.is_file() or not helper.resolve().is_relative_to(packaged):
        raise RuntimeError("Installed payload does not contain its native window helper")
    return helper.resolve()


def trusted_browser_profiles(environment, data):
    """Independent release gate for installed browsers and our fresh profiles."""
    products = ("Google/Chrome/Application/chrome.exe", "BraveSoftware/Brave-Browser/Application/brave.exe",
                "Chromium/Application/chrome.exe", "Vivaldi/Application/vivaldi.exe",
                "Microsoft/Edge/Application/msedge.exe")
    # os.environ is case-insensitive on Windows; the copied launch environment
    # is an ordinary dict and normally exposes upper-case keys instead.
    environment = {key.upper(): value for key, value in environment.items()}
    profiles = {}
    # The smoke creates fresh data and launches exactly one window. Its first
    # allocated SessionCoordinator slot is 1; zero means not yet allocated.
    base = Path(data).resolve() / "window-profile-window-1"
    for product in products:
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if not environment.get(key.upper()):
                continue
            directory = Path(environment[key.upper()]).resolve()
            candidate = directory / product
            if not candidate.is_file():
                continue
            executable = candidate.resolve()
            if not executable.is_relative_to(directory):
                raise RuntimeError("A browser installation is redirected outside its expected directory")
            if executable in profiles:
                continue
            fingerprint = hashlib.sha256(str(executable).casefold().encode("utf-8")).hexdigest()[:12]
            profile = (base if executable.name.lower() == "msedge.exe" else
                       base.with_name(executable.stem.lower() + "-" + fingerprint + "-" + base.name))
            profiles[executable] = profile
    return profiles


def chromium_argument(command, name):
    """Accept both Windows quoting forms, reject duplicate/malformed switches."""
    switch = re.escape(name)
    if not isinstance(command, str) or len(re.findall(r'(?:^|\s)"?' + switch + r'(?:=|\s|$)', command)) != 1:
        raise RuntimeError("The owned browser has no unique required application argument")
    expression = (r'(?:^|\s)(?:"' + switch + r'=(?P<whole>[^"\r\n]+)"|'
                  + switch + r'="(?P<quoted>[^"\r\n]+)"|'
                  + switch + r'=(?P<plain>[^\s"]+))(?=\s|$)')
    matches = list(re.finditer(expression, command))
    if len(matches) != 1:
        raise RuntimeError("The owned browser has an invalid application argument")
    return next(value for value in matches[0].groupdict().values() if value is not None)


def owned_app_address(native, window, marker, *, expected_executable=None, expected_profiles=None):
    """Read only the already-owned host's launch URL, without logging it.

    Normal application startup intentionally does not print its bearer URL.
    The PID comes from our own descendant HWND and the URL must carry that
    window's independently registered, one-use marker. The native gate also
    checks its executable against this release's extracted payload helper.
    """
    pid = wt.DWORD()
    native.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    if pid.value not in native.owned_pids:
        raise RuntimeError("Refusing to inspect a host process not owned by this smoke")
    kind = native.text(window, kind=True)
    if kind not in (NATIVE_HOST_CLASS, "Chrome_WidgetWin_1"):
        raise RuntimeError("The owned window is not a supported application host")
    if expected_executable is not None and kind != NATIVE_HOST_CLASS:
        raise RuntimeError("The native smoke opened a browser fallback instead of the packaged host")
    if expected_profiles is not None and kind != CLASSIC_HOST_CLASS:
        raise RuntimeError("The classic desktop gate did not open a browser application window")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = ("$ErrorActionPreference = 'Stop'; "
              "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
              "$p = Get-CimInstance Win32_Process -Filter 'ProcessId = " + str(pid.value) + "' "
              "-Property ExecutablePath,CommandLine -OperationTimeoutSec 30; "
              "$p | Select-Object ExecutablePath, CommandLine | ConvertTo-Json -Compress")
    # The process deadline includes cold PowerShell/module startup; the CIM
    # operation has its own shorter limit. Neither changes frontend readiness.
    try:
        result = subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Timed out inspecting the smoke-owned host process after 60 seconds") from None
    if result.returncode:
        raise RuntimeError("Cannot inspect the smoke-owned host launch address")
    current_pid = wt.DWORD()
    native.user.GetWindowThreadProcessId(window, ctypes.byref(current_pid))
    if (current_pid.value != pid.value or current_pid.value not in native.owned_pids
            or native.text(window, kind=True) != kind or native.marker(window) != marker):
        raise RuntimeError("The smoke-owned host window changed while inspecting its launch address")
    try:
        details = json.loads(result.stdout.lstrip("\ufeff"))
        command, executable = details["CommandLine"], details["ExecutablePath"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Cannot read the smoke-owned host process details") from None
    if expected_executable is not None and (not isinstance(executable, str)
            or Path(executable).resolve() != Path(expected_executable).resolve()):
        raise RuntimeError("The native window process is not this payload's packaged helper")
    if expected_profiles is not None:
        try:
            expected_profile = expected_profiles.get(Path(executable).resolve()) if isinstance(executable, str) else None
            if expected_profile is None:
                raise RuntimeError("The classic window executable is not a trusted installed browser")
            profile = Path(chromium_argument(command, "--user-data-dir"))
            if (profile.resolve() != expected_profile or not profile.is_dir() or profile.is_symlink()
                    or getattr(profile.lstat(), "st_file_attributes", 0) & 0x400):
                raise RuntimeError("The classic browser is not using this smoke's isolated profile")
            classic_address = chromium_argument(command, "--app")
        except (OSError, ValueError, TypeError):
            raise RuntimeError("The classic browser has invalid executable or profile details") from None
    else:
        classic_address = None
    option = r"--url\s+" if kind == NATIVE_HOST_CLASS else r"--app="
    address = r"http://127\.0\.0\.1:\d+/\?window=[a-f0-9]{24}#[A-Za-z0-9_-]{32,128}"
    matches = list(re.finditer(r'(?:^|\s)' + option + r'(?P<quote>"?)(?P<url>' + address
                              + r')(?P=quote)(?=\s|$)', command if isinstance(command, str) else ""))
    if len(matches) != 1:
        raise RuntimeError("The owned host has no unique loopback launch address")
    if classic_address is not None and classic_address != matches[0]["url"]:
        raise RuntimeError("The browser application address does not match its isolated launch")
    match = re.fullmatch(r"(http://127\.0\.0\.1:\d+/)\?window=([a-f0-9]{24})#([A-Za-z0-9_-]{32,128})", matches[0]["url"])
    if match.group(2) != marker:
        raise RuntimeError("The owned host address does not match its registered window marker")
    return match.group(1), match.group(3)


def desktop(native, installed, root, timer, output, report, version, *, privacy_choices=None, language_choice=None):
    local, data = root / "local", root / "data"
    local.mkdir()
    data.mkdir()
    if privacy_choices is not None:
        (data / "installer-privacy.json").write_bytes(privacy_choices)
    if language_choice is not None:
        (data / "installer-language.json").write_bytes(language_choice)
    # Seed an existing metadata-only profile for the native UI/installer check.
    # Fresh-start built-in downloads have their own creation tests; this gate
    # must keep measuring the desktop without depending on mod CDN availability.
    profile_id = secrets.token_hex(16)
    with closing(sqlite3.connect(data / "settings.sqlite3")) as database:
        with database:
            database.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            database.execute("CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL)")
            database.execute("INSERT INTO profiles VALUES (?, ?, ?, ?)", (profile_id, "Моя сборка", "1.20.1", "forge"))
            database.executemany("INSERT INTO settings VALUES (?, ?)", [
                ("checkUpdatesOnStart", "0"), ("autoUpdate", "0"), ("starterPending", "0"), ("active", profile_id)])
    for kind in ("mods", "shaderpacks", "resourcepacks"):
        (data / "instances" / profile_id / kind).mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, LOCALAPPDATA=str(local))
    # Keep bounded, opt-in startup milestones after the temporary installation
    # is removed. The host never records URLs, tokens or profile paths here.
    diagnostics = output / "native-host"
    diagnostics.mkdir(parents=True, exist_ok=True)
    environment["BLOCKHARBOR_NATIVE_DIAGNOSTICS"] = str(diagnostics.resolve())
    windows = Path(os.environ["SystemRoot"])
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    for variable in ("JAVA_HOME", "JDK_HOME", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP",
                     "VIRTUAL_ENV", "CONDA_PREFIX", "GOROOT", "GOPATH"):
        environment.pop(variable, None)
    assert_no_steam()
    expected_profiles = trusted_browser_profiles(environment, data)
    if not expected_profiles:
        raise RuntimeError("Classic desktop smoke requires an installed supported browser")
    process = subprocess.Popen([str(installed), "--data", str(data)], env=environment)
    try:
        def registered():
            if process.poll() is not None:
                raise RuntimeError("Installed launcher exited before its desktop opened")
            for window in native.windows(process, native=True):
                marker = native.marker(window)
                if marker:
                    if native.text(window, kind=True) != CLASSIC_HOST_CLASS:
                        raise AssertionError("Classic desktop gate opened a different shell despite installed browsers")
                    style = native.user.GetWindowLongPtrW(window, -16)
                    assert style & 0x00C40000 == 0x00C40000, "Classic application lost its native caption or resize frame"
                    return window, marker
            return None

        window, marker = timer.wait(registered, "Launcher did not register its classic application window", 90)
        original_pid = wt.DWORD()
        native.user.GetWindowThreadProcessId(window, ctypes.byref(original_pid))

        def capture(name, *, wait_for_content=False, content_timeout=15, focus=True):
            attempted = False

            def rendered():
                nonlocal attempted
                current_pid = wt.DWORD()
                native.user.GetWindowThreadProcessId(window, ctypes.byref(current_pid))
                if (not native.user.IsWindow(window)
                        or current_pid.value != original_pid.value
                        or current_pid.value not in native.owned_pids
                        or native.text(window, kind=True) != CLASSIC_HOST_CLASS
                        or native.marker(window) != marker):
                    raise RuntimeError("The original classic host disappeared or changed before capture")
                shot = native.capture(window, output / (name + ".png"), focus=focus and not attempted)
                attempted = True
                if not wait_for_content or rendered_main_content(shot["nativeContentPixels"]):
                    return shot
                return None

            shot = (timer.wait(rendered, "Native host did not render its main view", content_timeout)
                    if wait_for_content else rendered())
            report["captures"].append(shot)
            assert shot["blueChannelValues"] > 5, "Desktop capture is blank"
            assert shot["class"] == CLASSIC_HOST_CLASS and shot["windowPlacement"], "Classic window placement is unavailable"
            assert rendered_main_content(shot["nativeContentPixels"]), "Native launcher main view is blank or unrendered"
            assert shot["nativeHeaderPixels"]["topDarkFraction"] >= 0.9, "Classic launcher application header is unrendered or covered"
            assert shot["nativeHeaderPixels"]["upperRightPaleFraction"] < 0.1, "Classic launcher has a pale browser popup over its application controls"
            return shot

        # Keep verifying that this exact portable payload contains its fallback
        # helper, but require the selected classic shell to use a trusted browser
        # and this fresh data directory's isolated profile. A browser error page
        # may expose its launch URL: do not capture until the page handshake.
        packaged_native_host(installed, local)
        base, token = owned_app_address(native, window, marker, expected_profiles=expected_profiles)
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None):
            headers = {"Authorization": "Bearer " + token}
            if body is not None:
                headers["Content-Type"] = "application/json"
                body = json.dumps(body).encode("utf-8")
            # Never include authenticated URLs, launch arguments or tokens in reports.
            with opener.open(Request(base + path, data=body, headers=headers), timeout=8) as response:
                return json.loads(response.read())

        def loaded():
            if process.poll() is not None:
                raise RuntimeError("Installed launcher exited before its frontend loaded")
            state = call("api/state")
            return state if frontend_ready(state) else None

        # Only the page's own load event and fitWindow request can establish this
        # state. Never attach on its behalf: PID discovery can precede WebView2.
        frontend = timer.wait(loaded, "Classic frontend did not complete its actual page/window handshakes", 30)
        assert frontend["appVersion"] == version
        if language_choice is not None:
            assert frontend["language"] == "ru", "Installed launcher ignored the installer's language seed"
            assert not (data / "installer-language.json").exists(), "Installer language was not consumed once"
            report["installerLanguageHandoff"] = {"language": "ru", "consumedOnce": True}
        if privacy_choices is not None:
            assert frontend["skinSharingEnabled"] is False, "Installed launcher ignored the installer skin opt-out"
            assert not (data / "installer-privacy.json").exists(), "Installer privacy choice was not consumed once"
            with closing(sqlite3.connect(data / "settings.sqlite3")) as database:
                choices = dict(database.execute("SELECT key,value FROM settings WHERE key IN ('skinSharingEnabled','autoUpdate')"))
            assert choices == {"skinSharingEnabled": "0", "autoUpdate": "0"}, "Installer opt-outs were not persisted"
            report["installerPrivacyHandoff"] = {"skinSharingDisabled": True, "automaticUpdatesDisabled": True, "consumedOnce": True}
        native.verified_browser_windows.add(window)
        capture("launcher-initial-render", wait_for_content=True, content_timeout=30, focus=False)
        report["desktop"] = {"bundledRuntime": True, "isolatedData": True, "captionRemoved": False,
                             "gameLaunched": False, "steamPresent": False, "automaticUpdates": False,
                             "hostClass": CLASSIC_HOST_CLASS, "packagedNativeFallbackVerified": True,
                             "trustedBrowserVerified": True, "isolatedBrowserProfileVerified": True,
                             "shellKind": "classic", "browserFallback": False,
                             "frontendState": frontend["windowState"], "windowStates": {}}

        def restored():
            state = native.window_state(window)
            bounds = (native.user.GetSystemMetrics(0), native.user.GetSystemMetrics(1))
            return state if usable_restored_window(state, bounds) else None

        states = report["desktop"]["windowStates"]
        states["normal"] = timer.wait(restored, "Native launcher has no usable normal window", 5)
        capture("launcher-normal", wait_for_content=True)

        def rect():
            value = wt.RECT()
            if not native.user.GetWindowRect(window, ctypes.byref(value)):
                raise RuntimeError("Native host lost its bounds")
            return value.left, value.top, value.right, value.bottom

        def verify_scroll(label):
            fixed_bounds = rect()
            dpi = native.user.GetDpiForWindow(window) or 96
            factor = dpi / 96
            renderer = native.renderer_viewport(window)
            viewport = [renderer[0] - max(fixed_bounds[0], 0), renderer[1] - max(fixed_bounds[1], 0),
                        renderer[2] - max(fixed_bounds[0], 0), renderer[3] - max(fixed_bounds[1], 0)]
            css_width = (renderer[2] - renderer[0]) / factor
            sidebar = 65 if css_width <= 720 else 184 if css_width <= 1030 else 226
            # The main padding contains no select/number inputs that could
            # consume wheel changes. Move here before the baseline so a hover
            # change in the sidebar cannot stand in for scrolling.
            point = (renderer[0] + round((sidebar + 8) * factor),
                     renderer[1] + round((renderer[3] - renderer[1]) * 0.6))
            native.host_input(window, point)

            def stable_snapshot(name, *, baseline=None, direction=None):
                previous = None

                def observe():
                    nonlocal previous
                    assert rect() == fixed_bounds, "Window geometry changed during the scrolling check"
                    identity = native.host_identity(window)
                    assert identity[:2] == (original_pid.value, marker), "Scroll target changed"
                    shot = native.capture(window, output / (name + ".png"), focus=False)
                    assert shot["rendererViewport"] == viewport, "Renderer geometry changed during the scrolling check"
                    width, height, pixels = native.last_capture_pixels
                    if previous is None:
                        previous = pixels
                        return None
                    stability = scroll_pixel_change(width, height, previous, pixels, dpi, viewport=viewport)
                    previous = pixels
                    if stability["mainChanged"] > 0.001 or stability["asideChanged"] > 0.001:
                        return None
                    difference = scroll_pixel_change(width, height, baseline, pixels, dpi, viewport=viewport) if baseline is not None else None
                    if difference is not None:
                        assert difference["asideChanged"] <= 0.003, "Wheel input changed the sidebar instead of scrolling main content"
                        if direction == "down" and difference["mainChanged"] < 0.01:
                            return None
                        if direction == "up" and difference["mainChanged"] > 0.003:
                            return None
                    assert rendered_main_content(shot["nativeContentPixels"]), "Scrolled Home content is blank or unrendered"
                    return shot, pixels, difference

                result = timer.wait(observe, "Physical wheel input did not produce stable " + (direction or "initial") + " Home content", 12)
                report["captures"].append(result[0])
                return result

            initial, pixels, _ = stable_snapshot("launcher-home-" + label)
            native.host_input(window, point, wheel=-480)
            down, _, changed = stable_snapshot("launcher-home-" + label + "-down", baseline=pixels, direction="down")
            native.host_input(window, point, wheel=480)
            restored_shot, _, returned = stable_snapshot("launcher-home-" + label + "-restored", baseline=pixels, direction="up")
            assert initial["size"] == down["size"] == restored_shot["size"], "Scroll snapshots changed geometry"
            report["desktop"].setdefault("physicalScrolling", []).append({
                "page": "home", "afterResize": label, "wheelDelta": 480, "size": initial["size"],
                "down": changed, "restored": returned, "stableFramesRequired": 2})

        before = rect()
        scale = native.user.GetDpiForWindow(window) / 96
        caption = (before[0] + round(220 * scale), before[1] + round(24 * scale))
        native.drag(window, caption, (caption[0] + 42, caption[1] + 28))
        timer.wait(lambda: rect()[0] >= before[0] + 20 and rect()[1] >= before[1] + 12,
                   "Dragging the real titlebar did not move the native window", 5)
        states["dragged"] = native.window_state(window)
        # CI's desktop may be only 1024px wide: restore the observed original
        # bounds before reaching for its right edge. Movement was verified above
        # exclusively from mouse input; this only keeps the resize target visible.
        assert native.user.SetWindowPos(window, 0, before[0], before[1],
                                        before[2] - before[0], before[3] - before[1], 0x14)
        timer.wait(lambda: rect() == before, "Could not return the resize target to the desktop", 5)
        before = rect()
        edge = (before[2] - max(2, round(3 * scale)), before[3] - max(2, round(3 * scale)))
        # Keep the fresh Home view taller than its viewport at both sizes,
        # so wheel input must move real page content after each live resize.
        target_width = min(before[2] - before[0] - 70, 900)
        target_height = min(before[3] - before[1] - 50, 560)
        native.drag(window, edge, (edge[0] - (before[2] - before[0] - target_width),
                                   edge[1] - (before[3] - before[1] - target_height)))
        timer.wait(lambda: rect()[2] - rect()[0] <= target_width
                   and rect()[3] - rect()[1] <= target_height,
                   "Dragging the native bottom-right edge did not shrink the window", 5)
        states["shrunk"] = native.window_state(window)
        verify_scroll("shrunk")
        before = rect()
        edge = (before[2] - max(2, round(3 * scale)), before[3] - max(2, round(3 * scale)))
        native.drag(window, edge, (edge[0] + 40, edge[1] + 32))
        timer.wait(lambda: rect()[2] - rect()[0] > before[2] - before[0] + 20
                   and rect()[3] - rect()[1] > before[3] - before[1] + 15,
                   "Dragging the native bottom-right edge did not enlarge the window", 5)
        states["enlarged"] = native.window_state(window)
        verify_scroll("enlarged")
        capture("launcher-dragged-resized", wait_for_content=True)

        def command(value):
            result = call("api/action", {"action": "windowControl", "command": value, "marker": marker})
            assert result.get("ok"), result
            return result

        command("minimize")
        timer.wait(lambda: native.user.IsIconic(window), "Native minimize did not minimize the launcher", 5)
        states["minimized"] = native.window_state(window)
        native.send(window, 0x0112, 0xF120)  # WM_SYSCOMMAND / SC_RESTORE, as the native caption requests.
        states["restoredAfterMinimize"] = timer.wait(restored, "Windows could not restore the launcher to a usable window", 5)
        command("maximize")
        timer.wait(lambda: native.user.IsZoomed(window), "Native maximize did not maximize the launcher", 5)
        states["maximized"] = native.window_state(window)
        capture("launcher-maximized", wait_for_content=True)
        command("maximize")
        states["restoredAfterMaximize"] = timer.wait(restored, "Native maximize toggle did not restore a usable launcher window", 5)
        capture("launcher-restored", wait_for_content=True)
        command("close")
        timer.wait(lambda: not native.user.IsWindow(window), "Native close did not close the launcher", 15)
        timer.wait(lambda: process.poll() is not None, "Installed launcher did not shut down after closing its window", 20)
        assert process.returncode == 0, "Launcher exited unsuccessfully after native close"
        report["desktop"]["windowControls"] = ["drag", "shrink", "enlarge", "minimize", "maximize", "restore", "close"]
    except Exception:
        native.failure(process, "Installed launcher desktop", browser=True)
        raise
    finally:
        kill_owned(process)


def run(args, report):
    # Import the Windows registry guard only when executing on the release host;
    # the address/capture helpers remain testable on the Linux validation job.
    from smoke_windows_release import check_registry, digest, ensure_ci

    ensure_ci()
    native = Native(output=args.output, report=report)
    if not native.available():
        report.update(status="unavailable", reason="Hosted Windows runner has no accessible interactive input desktop")
        print("UNAVAILABLE: native screenshots require an interactive Windows desktop")
        return
    timer = Deadline(args.timeout)
    report["interactiveDesktop"] = True
    # The production helper deliberately ignores LOCALAPPDATA overrides. Its
    # real KnownFolder and WinCred namespace may only be used on this guarded,
    # fresh hosted runner, and both must be empty before creating our fixture.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from launcher.skin_identity import WindowsCredentials, _Credential
    vault = WindowsCredentials()
    actual_data = known_local_app_data() / "BlockHarbor"
    if os.path.lexists(actual_data):
        raise RuntimeError("Full-uninstall smoke refused a pre-existing BlockHarbor data root")
    if shared_skin_credential_targets(vault, _Credential):
        raise RuntimeError("Full-uninstall smoke refused pre-existing shared-skin credentials")
    # An unknown origin exercises local key deletion and the remote-incomplete
    # finish page without sending any HTTP request or claiming a real nickname.
    fixture_origin = "https://bh-smoke.test.invalid"
    fixture_name = "bhsmoke" + secrets.token_hex(4)
    fixture_key = secrets.token_hex(32)
    fixture_target = vault.target(fixture_origin, fixture_name)
    fixture_seeded = False
    report["fullUninstallFixturePreflight"] = {"knownFolderRootAbsent": True, "credentialNamespaceEmpty": True}
    with tempfile.TemporaryDirectory(prefix="bh-desktop-smoke-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        root = Path(temporary)
        folder = root / "Проверка интерфейса"
        wizard_temp = root / "wizard-temp"
        wizard_temp.mkdir()
        wizard_environment = dict(os.environ, TEMP=str(wizard_temp), TMP=str(wizard_temp))
        preview_installer_languages(native, args.setup.resolve(), root, timer, args.output,
                                    report, wizard_environment, actual_data)
        setup = subprocess.Popen(subprocess.list2cmdline([str(args.setup.resolve())]) + " /D=" + str(folder), env=wizard_environment)
        reinstall_process = None
        uninstaller_process = None
        wait_probes = []
        try:
            def capture(window, name, *, wizard=True, focus=True, primary_id=1):
                shot = native.capture(window, args.output / (name + ".png"), focus=focus, primary_id=primary_id)
                report["captures"].append(shot)
                assert shot["blueChannelValues"] > 5, "Desktop capture is blank"
                assert shot["palettePixels"]["background"] > 1000, "Installer dark background is missing"
                assert shot["palettePixels"]["accent"] > 20, "Installer BlockHarbor accent is missing"
                assert (shot["primaryAccentPixels"] or 0) > 20, "Installer primary button theme is missing"
                if wizard:
                    buttons = []
                    for control_id in (3, 1, 2):
                        button = native.user.GetDlgItem(window, control_id)
                        if button and native.user.IsWindowVisible(button):
                            rectangle = wt.RECT()
                            assert native.user.GetWindowRect(button, ctypes.byref(rectangle))
                            if not native.user.IsWindowEnabled(button):
                                assert rectangle.left == rectangle.right, "Disabled navigation reserves a footer slot"
                                continue
                            bounds = [rectangle.left, rectangle.top, rectangle.right, rectangle.bottom]
                            assert bounds[0] >= shot["outer"][0] and bounds[2] <= shot["outer"][2]
                            assert bounds[1] >= shot["outer"][1] and bounds[3] <= shot["outer"][3]
                            buttons.append({"id": control_id, "bounds": bounds})
                    require_installer_footer(buttons, shot["clientOrigin"][0], shot["clientSize"][0], shot["dpi"])
                    shot["footerButtons"] = buttons
                    assert not any(row["id"] in (1028, 1256, 1035, 1045) for row in native.controls(window)), "Legacy branding or white separator is visible"
                else:
                    footer = shot["messageFooterPixels"]
                    assert footer and footer["samplePixels"] > 500, "Warning footer is not visible"
                    assert footer["paleFraction"] < 0.08, "Warning retained a white native footer"
                return shot

            def check_disclosure(window, text, page_name):
                handle = native.control(window, text)
                assert handle, "Full removal lost its cleanup disclosure"
                measured = native.text_fit(handle)
                measured["page"] = page_name
                # Keep the actual text and both bounds in the artifact even
                # when a new translation or font makes the assertion fail.
                report.setdefault("disclosureText", []).append(measured)
                if measured["required"] is not None:
                    assert measured["required"][0] <= measured["client"][0], "Uninstall disclosure overflows its label width"
                    assert measured["required"][1] <= measured["client"][1], "Uninstall disclosure is clipped vertically"
                return measured

            purge_notice = "Ключи общих скинов в Windows тоже будут удалены."
            remote_notice = "Без связи с сервисом или прежнего ключа общая запись может остаться."

            def check_full_choices(window, page_name):
                assert native.control(window, remote_notice), "Full removal must disclose possible remote retention"
                description = check_disclosure(window, purge_notice, page_name)
                note = check_disclosure(window, "Папка данных:", page_name + "-accounts")
                assert "Учётные записи Microsoft и Steam сохранятся." in note["text"]
                assert description["outer"][3] <= note["outer"][1], "Full-removal description overlaps the accounts note"

            report["installerLanguages"] = choose_installer_language(
                native, setup, timer, args.output, report, "ru", exercise_escape=True)
            window = page(native, setup, timer, "Мастер установит")
            capture(window, "setup-welcome")
            native.click(native.user.GetDlgItem(window, 2))
            cancel = page(native, setup, timer, "Отменить установку BlockHarbor?")
            capture(cancel, "setup-cancel-confirmation", wizard=False, primary_id=6)
            native.click(native.user.GetDlgItem(cancel, 7))  # IDNO: keep the current wizard.
            timer.wait(lambda: not native.user.IsWindow(cancel) and native.user.IsWindowEnabled(window),
                       "Declining setup cancellation did not return to the wizard", 5)
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Выбери папку для приложения")
            directory_controls = native.controls(window)
            directory_edit = next(row["hwnd"] for row in directory_controls if row["id"] == 1019 and row["class"] == "Edit")
            directory_text = ctypes.create_unicode_buffer(32768)
            native.send(directory_edit, 0x000D, len(directory_text), ctypes.addressof(directory_text))
            assert Path(directory_text.value).resolve() == folder.resolve(), "Installer directory field lost the selected path"

            def check_rounded_path(shot, control_id, *, selected=False):
                probe = next((row for row in shot["directoryControls"] if row["id"] == control_id), None)
                assert probe and probe["pixels"] and probe["roundedCorners"], "Native path field is outside the visible page"
                assert probe["hitTargetMatches"], "Native path field is covered by another control"
                assert probe["pixels"]["textPixels"] >= max(8, round(8 * (shot["dpi"] / 96) ** 2)), "Native path text is painted over"
                corners = probe["roundedCorners"]
                assert min(corners["cornerBackgroundFractions"]) >= 0.85, "Native path field still has square corners"
                assert installer_field_background_visible(probe, selected=selected), "Native path field lost its active selection or panel background"

            def check_directory(shot, *, normal_colours):
                check_rounded_path(shot, 1019, selected=not normal_colours)
                for control_id in (1019, 1001):
                    probe = next((row for row in shot["directoryControls"] if row["id"] == control_id), None)
                    assert probe and probe["pixels"], "Installer directory control is outside the visible page"
                    assert probe["hitTargetMatches"], "Installer directory control is covered by another control"
                    pixels = probe["pixels"]
                    assert pixels["textPixels"] >= max(8, round(8 * (shot["dpi"] / 96) ** 2)), "Installer directory text is painted over"
                    if normal_colours:
                        assert pixels["darkPixels"] > pixels["samplePixels"] / 2, "Installer directory control lost its dark theme"

            check_directory(capture(window, "setup-directory-selection"), normal_colours=False)
            # NSIS initially selects the path. Windows paints that selection with
            # the system highlight colour; inspect the normal field background
            # with a collapsed selection, while retaining the exact path/text.
            native.send(directory_edit, 0x00B1, 0, 0)  # EM_SETSEL
            assert native.send(directory_edit, 0x00B0) == 0, "Installer path selection did not collapse"  # EM_GETSEL
            native.send(directory_edit, 0x000D, len(directory_text), ctypes.addressof(directory_text))
            assert Path(directory_text.value).resolve() == folder.resolve(), "Installer path changed after clearing its selection"
            group = next(row["hwnd"] for row in directory_controls if row["id"] == 1020 and row["class"] == "Button")
            # Repaint the group after its sibling edit/button. A visible HWND or
            # WM_PRINTCLIENT alone would miss a group that paints over both.
            native.user.SetForegroundWindow(window)
            timer.wait(lambda: native.user.GetForegroundWindow() == window, "Installer directory is not foreground", 3)
            assert native.user.RedrawWindow(window, None, None, 0x185)  # INVALIDATE | ERASE | ALLCHILDREN | UPDATENOW
            assert native.user.RedrawWindow(group, None, None, 0x105)  # INVALIDATE | ERASE | UPDATENOW
            time.sleep(0.15)  # Let the compositor present this repaint without moving/reactivating the window.
            directory_shot = capture(window, "setup-directory", focus=False)
            check_directory(directory_shot, normal_colours=True)
            exercise_folder_picker(native, setup, window, timer, folder, directory_edit, root, args.output, report)
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Отключить обмен общими никами и скинами")
            native.check(native.control(window, "Отключить обмен общими никами и скинами"), True)
            privacy_updates = native.control(window, "Отключить автоматические проверки и обновления")
            native.check(privacy_updates, True)
            privacy_link = native.control(window, "Полная политика приватности")
            assert privacy_link, "Installer omitted its privacy-policy link"
            capture(window, "setup-privacy")
            link_rect, updates_rect, page_client = wt.RECT(), wt.RECT(), wt.RECT()
            page_origin = wt.POINT(0, 0)
            privacy_page = native.user.GetParent(privacy_link)
            assert native.user.GetWindowRect(privacy_link, ctypes.byref(link_rect))
            assert native.user.GetWindowRect(privacy_updates, ctypes.byref(updates_rect))
            assert native.user.GetClientRect(privacy_page, ctypes.byref(page_client))
            assert native.user.ClientToScreen(privacy_page, ctypes.byref(page_origin))
            report["privacyPolicyLink"] = {
                "outer": [link_rect.left, link_rect.top, link_rect.right, link_rect.bottom],
                "pageClient": [page_origin.x + page_client.left, page_origin.y + page_client.top,
                               page_origin.x + page_client.right, page_origin.y + page_client.bottom],
                "previousCheckboxBottom": updates_rect.bottom}
            assert (page_origin.x + page_client.left <= link_rect.left < link_rect.right <= page_origin.x + page_client.right
                    and page_origin.y + page_client.top <= link_rect.top < link_rect.bottom <= page_origin.y + page_client.bottom), \
                "Privacy-policy link is clipped by its parent page"
            assert updates_rect.bottom <= link_rect.top, "Privacy-policy link overlaps the preceding checkbox"
            report["privacyPolicyLink"]["fullyVisible"] = True
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Создать ярлык на рабочем столе")
            desktop_box = native.control(window, "Создать ярлык на рабочем столе")
            native.check(desktop_box, False)
            native.key(window, desktop_box, 0x20)
            timer.wait(lambda: native.send(desktop_box, 0xF0) == 1, "Themed checkbox did not respond to Space", 3)
            native.key(window, desktop_box, 0x20)
            timer.wait(lambda: native.send(desktop_box, 0xF0) == 0, "Themed checkbox did not toggle off with Space", 3)
            for label in ("Закрепить на панели задач", "Закрепить в меню «Пуск»"):
                native.check(native.control(window, label), True)
            native.click(native.user.GetDlgItem(window, 3))
            window = page(native, setup, timer, "Отключить обмен общими никами и скинами")
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Создать ярлык на рабочем столе")
            for label, expected in (("Создать ярлык на рабочем столе", 0),
                                    ("Закрепить на панели задач", 1), ("Закрепить в меню «Пуск»", 1)):
                checkbox = native.control(window, label)
                assert checkbox and native.send(checkbox, 0xF0) == expected, "Back lost a Windows shortcut choice"
            capture(window, "setup-shortcuts")
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Нажми «Показать ярлык»", 150)
            assert native.control(window, "Закрепить на панели задач") and native.control(window, "Закрепить на начальном экране")
            capture(window, "setup-pin-help")
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, setup, timer, "Запустить BlockHarbor")
            native.check(native.control(window, "Запустить BlockHarbor"), False)
            shortcut = native.control(window, "Показать ярлык для закрепления")
            assert shortcut and native.send(shortcut, 0xF0) == 0, "Explorer must only open by explicit request"
            capture(window, "setup-finish")
            native.click(native.user.GetDlgItem(window, 1))
            timer.wait(lambda: setup.poll() is not None, "Setup finish button did not exit", 20)
            assert setup.returncode == 0
            timer.wait(lambda: not tuple(wizard_temp.rglob("BlockHarborTheme.dll")), "Setup retained its loaded theme DLL in the private temp directory", 10)
            report["installerThemeDllReleased"] = True
            installed, uninstaller = folder / "BlockHarbor.exe", folder / "Uninstall.exe"
            assert installed.is_file() and uninstaller.is_file()
            assert digest(installed) == digest(args.portable)
            check_registry(folder, args.version)
            # This root was absent at preflight. Move only the installer's exact
            # handoff to our isolated runtime data, then remove its empty parent.
            # Unexpected files stop the test; they are never recursively removed.
            privacy_file = actual_data / "installer-privacy.json"
            privacy_choices = privacy_file.read_bytes()
            assert json.loads(privacy_choices) == {"format": 1, "skinSharingEnabled": 0, "autoUpdate": 0}
            language_file = actual_data / "installer-language.json"
            language_choice = language_file.read_bytes()
            assert json.loads(language_choice) == {"format": 1, "language": "ru"}
            assert set(actual_data.iterdir()) == {privacy_file, language_file}, "Unexpected files appeared in the installer handoff root"
            privacy_file.unlink()
            language_file.unlink()
            actual_data.rmdir()
            desktop(native, installed, root, timer, args.output, report, args.version,
                    privacy_choices=privacy_choices, language_choice=language_choice)
            if os.path.lexists(actual_data) or shared_skin_credential_targets(vault, _Credential):
                raise RuntimeError("Full-uninstall fixture environment changed before credential creation")
            fixture_seeded = True
            vault.remember(fixture_origin, fixture_name, fixture_key)
            assert vault.read(fixture_origin, fixture_name) == [fixture_key], "Fixture credential was not saved intact"
            assert shared_skin_credential_targets(vault, _Credential) == {fixture_target}, "Unexpected shared-skin credential appeared"
            preview_uninstaller_languages(native, uninstaller, folder, timer, args.output,
                                          report, wizard_environment, actual_data)
            assert vault.read(fixture_origin, fixture_name) == [fixture_key], "Cancelled language previews changed the protected skin key"
            # _?= keeps NSIS on this exact executable/process for reliable GUI
            # ownership. NSIS documents that it must be the unquoted last arg.
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\BlockHarbor", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as registered:
                protocol, kind = winreg.QueryValueEx(registered, "UninstallWaitProtocol")
                assert protocol == 1 and kind == winreg.REG_DWORD
            for _ in range(2):
                wait_probes.append(subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"], stdin=subprocess.PIPE))
            uninstaller_process = subprocess.Popen(subprocess.list2cmdline([str(uninstaller),
                "/WAITPID=" + str(wait_probes[0].pid), "/WAITBOOTSTRAP=" + str(wait_probes[1].pid)]) + " _?=" + str(folder), env=wizard_environment)
            # Keep both owners alive, then only bootstrap: the wizard must not
            # enter while either process is still completing its normal exit.
            for index in range(2):
                before = time.monotonic()
                while time.monotonic() - before < .6:
                    assert uninstaller_process.poll() is None
                    assert not native.windows(uninstaller_process), "Uninstaller ignored its live handoff owner"
                    time.sleep(.1)
                wait_probes[index].stdin.close()
                wait_probes[index].wait(timeout=10)
            report["uninstallHandoffWaitedForBothOwners"] = True
            window = page(native, uninstaller_process, timer, "Удалить только приложение")
            app_only = native.control(window, "Удалить только приложение")
            assert native.send(app_only, 0xF0) == 1, "Uninstaller did not default to retaining personal data"
            capture(window, "uninstall-choices")
            # First preview the destructive option, then actually remove only
            # the app. A second isolated install below exercises full cleanup.
            native.click(app_only)
            full = native.control(window, "Удалить приложение и все локальные данные")
            # The group must move in both directions and wrap at either end;
            # descriptive labels must not intercept native dialog navigation.
            for source, key, selected, other in (
                    (app_only, 0x28, full, app_only),  # Down
                    (full, 0x26, app_only, full),      # Up
                    (app_only, 0x26, full, app_only),  # Up wraps to the last radio
                    (full, 0x28, app_only, full),      # Down wraps to the first radio
                    (app_only, 0x28, full, app_only)):
                native.key(window, source, key)
                timer.wait(lambda: native.send(selected, 0xF0) == 1 and native.send(other, 0xF0) == 0
                           and native.input_state(window)["focusHwnd"] == selected,
                           "Themed radio group did not respond to arrow navigation", 3)
            native.key(window, full, 0x20)
            assert native.send(full, 0xF0) == 1, "Radio state changed incorrectly on Space"
            capture(window, "uninstall-full-selection")
            check_full_choices(window, "uninstall-full-selection")
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, uninstaller_process, timer, "ВСЕ локальные данные")
            check_rounded_path(capture(window, "uninstall-full-confirmation"), 1000)
            assert native.control(window, remote_notice), "Full removal confirmation lost the remote-retention disclosure"
            check_disclosure(window, purge_notice, "uninstall-full-confirmation")
            native.click(native.user.GetDlgItem(window, 3))
            window = page(native, uninstaller_process, timer, "Удалить только приложение")
            native.check(native.control(window, "Удалить только приложение"), True)
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, uninstaller_process, timer, "Будут удалены приложение BlockHarbor и его ярлыки")
            uninstall_edit = next(row["hwnd"] for row in native.controls(window)
                                  if row["id"] == 1000 and row["class"] == "Edit")
            assert native.user.GetWindowLongPtrW(uninstall_edit, -16) & 0x0800, "Uninstall path lost its read-only semantics"
            native.send(uninstall_edit, 0x000D, len(directory_text), ctypes.addressof(directory_text))
            assert Path(directory_text.value).resolve() == folder.resolve(), "Uninstall field no longer identifies the installed folder"
            check_rounded_path(capture(window, "uninstall-preserve-confirmation"), 1000)
            report["roundedPathFields"] = True
            # An owned open handle reproduces the app-in-use branch without
            # starting a game. The warning must be themed and preserve files;
            # releasing the handle lets the same Retry route complete safely.
            with installed.open("rb"):
                native.click(native.user.GetDlgItem(window, 1))
                warning = page(native, uninstaller_process, timer, "BlockHarbor сейчас запущен или его файл используется")
                capture(warning, "uninstall-app-in-use", wizard=False, primary_id=4)
                assert installed.is_file(), "Busy application was removed before Retry"
            native.click(native.user.GetDlgItem(warning, 4))  # IDRETRY
            window = page(native, uninstaller_process, timer, "Приложение BlockHarbor и его ярлыки удалены", 90)
            capture(window, "uninstall-finish")
            native.click(native.user.GetDlgItem(window, 1))
            timer.wait(lambda: uninstaller_process.poll() is not None, "Uninstaller finish did not exit", 20)
            assert uninstaller_process.returncode == 0
            timer.wait(lambda: not tuple(wizard_temp.rglob("BlockHarborTheme.dll")), "Uninstaller retained its loaded theme DLL in the private temp directory", 10)
            report["uninstallerThemeDllReleased"] = True
            assert not installed.exists()
            assert (root / "data" / "settings.sqlite3").is_file(), "Application-only uninstall removed data"
            assert vault.read(fixture_origin, fixture_name) == [fixture_key], "Application-only uninstall removed or changed its protected skin key"
            assert shared_skin_credential_targets(vault, _Credential) == {fixture_target}
            assert not os.path.lexists(actual_data), "Application-only flow unexpectedly created the default data root"
            ensure_ci()  # Confirms install registration was removed too.
            report["appOnlyProtectedSkinKeyRetained"] = True

            # Reinstall only the same temporary app. The helper will operate on
            # the real KnownFolder, so create it exclusively and verify every
            # entry immediately before clicking the destructive Remove button.
            reinstall_process = subprocess.Popen(subprocess.list2cmdline([str(args.setup.resolve()), "/S", "/LANG=ru"])
                + " /D=" + str(folder), env=wizard_environment)
            timer.wait(lambda: reinstall_process.poll() is not None, "Silent reinstall for full removal did not finish", 150)
            assert reinstall_process.returncode == 0
            assert installed.is_file() and uninstaller.is_file()
            assert digest(installed) == digest(args.portable)
            check_registry(folder, args.version)
            if os.path.lexists(actual_data) or shared_skin_credential_targets(vault, _Credential) != {fixture_target}:
                raise RuntimeError("Full-uninstall fixture environment changed before creating its data root")
            actual_data.mkdir()  # Never reuse an existing directory, link or junction.
            marker_name = "native-full-uninstall-" + secrets.token_hex(12) + ".fixture"
            marker_content = secrets.token_bytes(48)
            with (actual_data / marker_name).open("xb") as marker:
                marker.write(marker_content)
            root_stamp = full_uninstall_root_stamp(actual_data)
            require_owned_full_uninstall_root(actual_data, marker_name, marker_content, root_stamp)
            report["actualFullUninstallFixtureOwned"] = True

            uninstaller_process = subprocess.Popen(subprocess.list2cmdline([str(uninstaller)])
                + " _?=" + str(folder), env=wizard_environment)
            window = page(native, uninstaller_process, timer, "Удалить только приложение")
            assert native.send(native.control(window, "Удалить только приложение"), 0xF0) == 1
            native.check(native.control(window, "Удалить приложение и все локальные данные"), True)
            capture(window, "uninstall-full-actual-selection")
            check_full_choices(window, "uninstall-full-actual-selection")
            native.click(native.user.GetDlgItem(window, 1))
            window = page(native, uninstaller_process, timer, "ВСЕ локальные данные")
            check_rounded_path(capture(window, "uninstall-full-actual-confirmation"), 1000)
            assert native.control(window, remote_notice)
            check_disclosure(window, purge_notice, "uninstall-full-actual-confirmation")
            check_registry(folder, args.version)
            assert known_local_app_data() / "BlockHarbor" == actual_data, "KnownFolder changed before full removal"
            require_owned_full_uninstall_root(actual_data, marker_name, marker_content, root_stamp)
            if (shared_skin_credential_targets(vault, _Credential) != {fixture_target}
                    or vault.read(fixture_origin, fixture_name) != [fixture_key]):
                raise RuntimeError("Full-uninstall fixture credential ownership changed; refuse removal")
            native.click(native.user.GetDlgItem(window, 1))
            remote_incomplete = "Удаление общей записи на сервере не подтверждено:"
            window = page(native, uninstaller_process, timer, remote_incomplete, 90)
            capture(window, "uninstall-full-remote-incomplete-finish")
            finish_text = check_disclosure(window, remote_incomplete, "uninstall-full-remote-incomplete-finish")
            assert "Приложение, локальные данные и ключи общих скинов в Windows удалены." in finish_text["text"]
            assert "Ник может оставаться занят для общего скина." in finish_text["text"]
            assert "Учётные записи Microsoft и Steam сохранены." in finish_text["text"]
            assert not os.path.lexists(actual_data), "Full uninstall left its owned default data root"
            assert vault.read(fixture_origin, fixture_name) == [], "Full uninstall left its protected skin key"
            assert shared_skin_credential_targets(vault, _Credential) == set(), "Full uninstall left shared-skin credentials"
            assert not installed.exists(), "Full uninstall left the application executable"
            ensure_ci()
            native.click(native.user.GetDlgItem(window, 1))
            timer.wait(lambda: uninstaller_process.poll() is not None, "Full-uninstall finish did not exit", 20)
            assert uninstaller_process.returncode == 0
            timer.wait(lambda: not tuple(wizard_temp.rglob("BlockHarborTheme.dll")), "Full uninstaller retained its loaded theme DLL", 10)
            report.update(status="passed", installedPayloadMatchesPortable=True, personalDataRetained=True,
                          actualFullUninstall=True, actualFullDataRootRemoved=True,
                          actualFullApplicationRemoved=True, actualFullRegistrationRemoved=True,
                          actualFullProtectedSkinKeyRemoved=True, actualFullRemoteIncompleteDisclosed=True,
                          actualFullExitCode=uninstaller_process.returncode, actualFullThemeDllReleased=True)
            print("PASS: native setup, app-only and full uninstall; protected skin key cleanup; native caption and window controls")
        except Exception:
            native.failure(setup, "Installer workflow")
            native.failure(reinstall_process, "Full-removal reinstall workflow")
            native.failure(uninstaller_process, "Uninstaller workflow")
            raise
        finally:
            try:
                for probe in wait_probes:
                    if probe.stdin and not probe.stdin.closed:
                        probe.stdin.close()
                    try:
                        probe.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        kill_owned(probe)
                kill_owned(setup)
                kill_owned(reinstall_process)
                kill_owned(uninstaller_process)
                uninstaller = folder / "Uninstall.exe"
                if (folder / "BlockHarbor.exe").exists() and uninstaller.exists():
                    # Only this exact new temporary install. Silent uninstall
                    # defaults to app-only and must never purge the actual root.
                    command = subprocess.list2cmdline([str(uninstaller), "/S"]) + " _?=" + str(folder)
                    subprocess.run(command, check=False, timeout=90, env=wizard_environment)
            finally:
                # Never recursively clean the real data root here. A failed
                # fixture can remain on the ephemeral runner for diagnostics.
                # Delete only our unique credential, still holding exactly the
                # secret we wrote; preserve anything unexpectedly changed.
                if fixture_seeded:
                    try:
                        remaining = vault.read(fixture_origin, fixture_name)
                        if remaining and remaining != [fixture_key]:
                            raise RuntimeError("Fixture credential changed; automatic cleanup refused")
                        if remaining:
                            vault.delete(fixture_origin, fixture_name)
                            assert not vault.read(fixture_origin, fixture_name)
                        report["fixtureCredentialCleanup"] = "removed" if remaining else "already-absent"
                    except Exception:
                        report["fixtureCredentialCleanup"] = "failed-or-refused"
                        if report.get("status") == "passed":
                            report["status"] = "failed"
                            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, default=Path("artifacts/windows-desktop"))
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--require-desktop", action="store_true",
                        help="Fail unless the actual native desktop checks finish with status passed")
    args = parser.parse_args()
    if not 60 <= args.timeout <= 540:
        parser.error("--timeout must be between 60 and 540 seconds")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"status": "failed", "interactiveDesktop": False, "captures": []}
    try:
        run(args, report)
        if args.require_desktop and report.get("status") != "passed":
            raise RuntimeError("Required native Windows desktop acceptance did not pass: "
                               + str(report.get("status", "missing")))
    except Exception as error:
        # No raw authenticated launch arguments or startup logs are published.
        report["error"] = type(error).__name__ + ": " + str(error)
        traceback.print_exc()
        raise
    finally:
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
