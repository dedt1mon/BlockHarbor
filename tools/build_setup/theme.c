/* BlockHarbor installer theme: paint real Win32 controls, keep their semantics.
 * No hooks in other processes, private UxTheme ordinals, generated screenshot
 * controls, window injection or alteration of the user's Windows appearance.
 */
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#define COBJMACROS
#include <windows.h>
#include <objbase.h>
#include <shobjidl.h>
#include <shlguid.h>
#include <propsys.h>
#include "wizard_layout.h"
#include <commctrl.h>
#include <uxtheme.h>
#include <dwmapi.h>
#include <stdint.h>

#include "wizard_palette.h"
#include "season_pref.h"
static int season;
static HICON smallIcon, largeIcon;
#define BH_BG PALETTES[season].background
#define BH_PANEL PALETTES[season].panel
#define BH_BUTTON PALETTES[season].button
#define BH_HOVER PALETTES[season].hover
#define BH_TEXT PALETTES[season].text
#define BH_MUTED PALETTES[season].muted
#define BH_DISABLED PALETTES[season].disabled
#define BH_EDGE PALETTES[season].edge
#define BH_ACCENT PALETTES[season].accent
#define BH_INK PALETTES[season].ink
#define BH_SUBCLASS 0x42485448u
#define BH_SCALE 3
#define EXPORT __declspec(dllexport)

static const WCHAR P_WIZARD[] = L"BlockHarbor.theme.wizard";
static const WCHAR P_MESSAGE[] = L"BlockHarbor.theme.message";
static const WCHAR P_LANGUAGE[] = L"BlockHarbor.theme.language";
static const WCHAR P_LANGUAGE_LIST[] = L"BlockHarbor.theme.language-list";
static const WCHAR P_LANGUAGE_POPUP[] = L"BlockHarbor.theme.language-popup";
static const WCHAR P_HOVER[] = L"BlockHarbor.theme.hover";
static const WCHAR P_FONT[] = L"BlockHarbor.theme.font";
static HBRUSH backgroundBrush, panelBrush;
static _Thread_local HHOOK dialogHook;
static _Thread_local BOOL messagePending;
static _Thread_local HWND messageOwner;
static _Thread_local BOOL languagePending;
static BOOL highContrast;
static SRWLOCK hookLock = SRWLOCK_INIT;
typedef struct HookRegistration {
    HHOOK hook;
    struct HookRegistration *next;
} HookRegistration;
static HookRegistration *hooks;

static void themeWindow(HWND window);
static LRESULT CALLBACK controlProc(HWND, UINT, WPARAM, LPARAM, UINT_PTR, DWORD_PTR);

static int px(HWND window, int value) {
    UINT dpi = GetDpiForWindow(window);
    return MulDiv(value, dpi ? (int)dpi : 96, 96);
}

static BOOL classIs(HWND window, LPCWSTR expected) {
    WCHAR name[64];
    return GetClassNameW(window, name, 64) && lstrcmpiW(name, expected) == 0;
}

static BOOL rtlText(LPCWSTR text) {
    // Language names may have their own reading direction in an LTR picker.
    // DrawTextW shapes the original Unicode text; never reverse characters.
    for (const WCHAR *p = text; p && *p; ++p) {
        if ((*p >= 0x0590 && *p <= 0x08ff) || (*p >= 0xfb1d && *p <= 0xfdff)
                || (*p >= 0xfe70 && *p <= 0xfeff)) return TRUE;
        if ((*p >= L'A' && *p <= L'Z') || (*p >= L'a' && *p <= L'z')
                || (*p >= 0x00c0 && *p <= 0x052f) || (*p >= 0x3040 && *p <= 0x9fff)) return FALSE;
    }
    return FALSE;
}

static UINT textDirection(HWND window, HDC dc, LPCWSTR text) {
    LONG_PTR style = GetWindowLongPtrW(window, GWL_EXSTYLE);
    if (!(style & (WS_EX_LAYOUTRTL | WS_EX_RTLREADING)) && !rtlText(text)) return 0;
    // Mirrored DCs already place the leading edge on the right. An ordinary
    // LTR language picker still right-aligns its Arabic row explicitly.
    return DT_RTLREADING | ((GetLayout(dc) & LAYOUT_RTL) ? 0 : DT_RIGHT);
}

static BOOL launcherIcon(LPCWSTR target, LPCWSTR icon) {
    if (!icon[0] || CompareStringOrdinal(target, -1, icon, -1, TRUE) == CSTR_EQUAL) return TRUE;
    /* The executable is BlockHarbor.exe, but all installed ICO names
     * start with BlockHarbor-4. Keep these in sync with seasonal.rs. */
    static const WCHAR *const suffixes[] = {
        L"-4.ico", L"-4.winter.ico", L"-4.spring.ico", L"-4.summer.ico", L"-4.autumn.ico"
    };
    WCHAR shared[2048];
    int stem = lstrlenW(target) - 4;
    if (stem <= 0 || stem + (int)ARRAYSIZE(L"-4.winter.ico") > (int)ARRAYSIZE(shared)) return FALSE;
    CopyMemory(shared, target, (size_t)stem * sizeof(WCHAR));
    for (size_t i = 0; i < ARRAYSIZE(suffixes); ++i) {
        CopyMemory(shared + stem, suffixes[i], (size_t)(lstrlenW(suffixes[i]) + 1) * sizeof(WCHAR));
        if (CompareStringOrdinal(shared, -1, icon, -1, TRUE) == CSTR_EQUAL) return TRUE;
    }
    return FALSE;
}

/* Set a new launcher's identity before the user pins it. Otherwise the
 * pin made at the end of the wizard may refer to the original EXE group
 * while the running window and subsequent links use the explicit ID. */
static int identifyLink(IShellLinkW *link, IPersistFile *writer, LPCWSTR file) {
    static const PROPERTYKEY appId = {
        {0x9f4c2855, 0x9f79, 0x4b39, {0xa8,0xd0,0xe1,0xd4,0x2d,0xe1,0xd5,0xf3}}, 5
    }; /* PKEY_AppUserModel_ID */
    static WCHAR launcherId[] = L"dev.dedtimon.blockharbor.v4";
    IPropertyStore *store = NULL;
    if (FAILED(IShellLinkW_QueryInterface(link, &IID_IPropertyStore, (void **)&store))) return 0;
    PROPVARIANT current = {0};
    int result = 0;
    if (SUCCEEDED(IPropertyStore_GetValue(store, &appId, &current)) && current.vt == VT_EMPTY) {
        PROPVARIANT value = {0};
        value.vt = VT_LPWSTR;
        value.pwszVal = launcherId;
        result = SUCCEEDED(IPropertyStore_SetValue(store, &appId, &value)) &&
                 SUCCEEDED(IPersistFile_Save(writer, file, TRUE));
    }
    PropVariantClear(&current);
    IPropertyStore_Release(store);
    return result;
}

/* Validate before updating the identity of a freshly created link or
 * removing one owned by an earlier installation. Never resolve the target. */
static int launcherLink(LPCWSTR file, LPCWSTR target, BOOL created) {
    if (!file || !target || !*target) return 0;
    DWORD attributes = GetFileAttributesW(file);
    if (attributes == INVALID_FILE_ATTRIBUTES ||
            (attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) return 0;
    HRESULT init = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    if (FAILED(init) && init != RPC_E_CHANGED_MODE) return 0;
    IShellLinkW *link = NULL;
    IPersistFile *reader = NULL;
    int own = 0;
    if (SUCCEEDED(CoCreateInstance(&CLSID_ShellLink, NULL, CLSCTX_INPROC_SERVER,
            &IID_IShellLinkW, (void **)&link)) &&
        SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IPersistFile, (void **)&reader)) &&
        SUCCEEDED(IPersistFile_Load(reader, file, STGM_READ))) {
        WCHAR path[2048] = {0}, arguments[2048] = {0};
        WCHAR icon[2048] = {0};
        int index = 0;
        own = IShellLinkW_GetPath(link, path, ARRAYSIZE(path), NULL, SLGP_RAWPATH) == S_OK
            && CompareStringOrdinal(target, -1, path, -1, TRUE) == CSTR_EQUAL
            && SUCCEEDED(IShellLinkW_GetArguments(link, arguments, ARRAYSIZE(arguments)))
            && !arguments[0]
            && SUCCEEDED(IShellLinkW_GetIconLocation(link, icon, ARRAYSIZE(icon), &index))
            && index == 0 && launcherIcon(target, icon);
        if (own && created) own = identifyLink(link, reader, file);
    }
    if (reader) IPersistFile_Release(reader);
    if (link) IShellLinkW_Release(link);
    if (SUCCEEDED(init)) CoUninitialize();
    return own;
}

EXPORT int WINAPI BlockHarborThemeOwnLink(LPCWSTR file, LPCWSTR target) {
    return launcherLink(file, target, FALSE);
}

EXPORT int WINAPI BlockHarborThemeIdentifyLink(LPCWSTR file, LPCWSTR target) {
    return launcherLink(file, target, TRUE);
}

/* Static controls do their own painting, selection and accessibility. Measure
 * with the same GDI font they use, including CJK and Arabic wrapping. */
static SIZE measureCopy(HWND control, LPCWSTR copy, int width) {
    SIZE result = {0, 0};
    if (!control || !copy || !*copy || width <= 0) return result;
    HDC dc = GetDC(control);
    if (!dc) return result;
    HFONT font = (HFONT)SendMessageW(control, WM_GETFONT, 0, 0);
    HGDIOBJ previous = font ? SelectObject(dc, font) : NULL;
    RECT rect = {0, 0, width, 0};
    UINT flags = DT_CALCRECT | DT_WORDBREAK | DT_NOPREFIX;
    if (rtlText(copy)) flags |= DT_RTLREADING;
    if (DrawTextW(dc, copy, -1, &rect, flags)) {
        result.cx = rect.right - rect.left;
        result.cy = rect.bottom - rect.top;
    }
    if (previous && previous != HGDI_ERROR) SelectObject(dc, previous);
    ReleaseDC(control, dc);
    return result;
}

static void pageFont(HWND control, int size, int weight) {
    if (!control || highContrast) return;
    HFONT current = (HFONT)SendMessageW(control, WM_GETFONT, 0, 0);
    LOGFONTW spec;
    if (!current || GetObjectW(current, sizeof(spec), &spec) != sizeof(spec)) return;
    HFONT old = (HFONT)GetPropW(control, P_FONT);
    if (old == current && spec.lfHeight == -px(control, size) && spec.lfWeight == weight) return;
    spec.lfHeight = -px(control, size);
    spec.lfWeight = weight;
    spec.lfQuality = CLEARTYPE_QUALITY;
    HFONT next = CreateFontIndirectW(&spec);
    if (!next) return;
    if (!SetPropW(control, P_FONT, next)) {
        DeleteObject(next);
        return;
    }
    SendMessageW(control, WM_SETFONT, (WPARAM)next, FALSE);
    if (old) DeleteObject(old);
}

#include "wizard_pages.h"

static BOOL paintLanguageItem(const DRAWITEMSTRUCT *item) {
    if (!item || item->CtlType != ODT_COMBOBOX || !GetPropW(item->hwndItem, P_LANGUAGE_LIST)) return FALSE;
    int saved = SaveDC(item->hDC);
    if (!saved) return FALSE;
    BOOL selected = (item->itemState & ODS_SELECTED) != 0;
    HBRUSH brush = CreateSolidBrush(selected ? BH_ACCENT : BH_PANEL);
    FillRect(item->hDC, &item->rcItem, brush);
    DeleteObject(brush);
    if (item->itemID != (UINT)-1) {
        WCHAR text[512];
        LRESULT length = SendMessageW(item->hwndItem, CB_GETLBTEXTLEN, item->itemID, 0);
        if (length >= 0 && length < 512
                && SendMessageW(item->hwndItem, CB_GETLBTEXT, item->itemID, (LPARAM)text) != CB_ERR) {
            HFONT font = (HFONT)SendMessageW(item->hwndItem, WM_GETFONT, 0, 0);
            if (font) SelectObject(item->hDC, font);
            SetBkMode(item->hDC, TRANSPARENT);
            SetTextColor(item->hDC, selected ? BH_INK : BH_TEXT);
            RECT label = item->rcItem;
            label.left += px(item->hwndItem, 12);
            label.right -= px(item->hwndItem, 12);
            DrawTextW(item->hDC, text, -1, &label, DT_SINGLELINE | DT_VCENTER
                | DT_NOPREFIX | DT_END_ELLIPSIS | textDirection(item->hwndItem, item->hDC, text));
        }
    }
    if ((item->itemState & ODS_FOCUS) && !(item->itemState & ODS_NOFOCUSRECT)) {
        RECT focus = item->rcItem;
        InflateRect(&focus, -px(item->hwndItem, 3), -px(item->hwndItem, 3));
        SetTextColor(item->hDC, selected ? BH_INK : BH_ACCENT);
        SetBkColor(item->hDC, selected ? BH_ACCENT : BH_PANEL);
        DrawFocusRect(item->hDC, &focus);
    }
    RestoreDC(item->hDC, saved);
    return TRUE;
}

static void rounded(HDC dc, int x, int y, int width, int height, int radius, COLORREF fill) {
    HBRUSH brush = CreateSolidBrush(fill);
    HGDIOBJ oldBrush = SelectObject(dc, brush);
    HGDIOBJ oldPen = SelectObject(dc, GetStockObject(NULL_PEN));
    RoundRect(dc, x * BH_SCALE, y * BH_SCALE, (x + width) * BH_SCALE,
              (y + height) * BH_SCALE, radius * 2 * BH_SCALE, radius * 2 * BH_SCALE);
    SelectObject(dc, oldPen);
    SelectObject(dc, oldBrush);
    DeleteObject(brush);
}

static void ellipse(HDC dc, int x, int y, int size, COLORREF fill) {
    HBRUSH brush = CreateSolidBrush(fill);
    HGDIOBJ oldBrush = SelectObject(dc, brush);
    HGDIOBJ oldPen = SelectObject(dc, GetStockObject(NULL_PEN));
    Ellipse(dc, x * BH_SCALE, y * BH_SCALE, (x + size) * BH_SCALE, (y + size) * BH_SCALE);
    SelectObject(dc, oldPen);
    SelectObject(dc, oldBrush);
    DeleteObject(brush);
}

static void line(HDC dc, int x1, int y1, int x2, int y2, COLORREF color, int width) {
    HPEN pen = CreatePen(PS_SOLID, width * BH_SCALE, color);
    HGDIOBJ old = SelectObject(dc, pen);
    MoveToEx(dc, x1 * BH_SCALE, y1 * BH_SCALE, NULL);
    LineTo(dc, x2 * BH_SCALE, y2 * BH_SCALE);
    SelectObject(dc, old);
    DeleteObject(pen);
}

static void clipGroupControls(HWND group, HDC dc) {
    /* A Win32 group box is a sibling of the controls it surrounds, not their
     * parent. Its opaque backing bitmap must never repaint those controls,
     * including when the group receives WM_PRINTCLIENT or a late WM_PAINT.
     */
    HWND parent = GetParent(group);
    for (HWND sibling = GetWindow(parent, GW_CHILD); sibling;
            sibling = GetWindow(sibling, GW_HWNDNEXT)) {
        if (sibling == group || !IsWindowVisible(sibling)) continue;
        RECT bounds;
        if (!GetWindowRect(sibling, &bounds)) continue;
        MapWindowPoints(NULL, group, (LPPOINT)&bounds, 2);
        ExcludeClipRect(dc, bounds.left, bounds.top, bounds.right, bounds.bottom);
    }
}

static void paintMessageBackground(HWND window, HDC dc) {
    if (!dc) return;
    int saved = SaveDC(dc);
    if (!saved) return;
    // MessageBox paints a separate light button band during WM_PAINT even
    // after our WM_ERASEBKGND. Paint only this explicitly marked dialog's
    // background; its real icon, text and buttons remain separate HWNDs.
    for (HWND child = GetWindow(window, GW_CHILD); child;
            child = GetWindow(child, GW_HWNDNEXT)) {
        if (!IsWindowVisible(child)) continue;
        RECT bounds;
        if (!GetWindowRect(child, &bounds)) continue;
        MapWindowPoints(NULL, window, (LPPOINT)&bounds, 2);
        ExcludeClipRect(dc, bounds.left, bounds.top, bounds.right, bounds.bottom);
    }
    RECT area;
    GetClientRect(window, &area);
    FillRect(dc, &area, backgroundBrush);
    RestoreDC(dc, saved);
}

/* Only the shapes are supersampled. Native text uses the control's Segoe UI
 * font and ClearType at the actual monitor DPI, not a rasterized text label.
 */
static void paintButton(HWND window, HDC target, BOOL combo) {
    RECT area;
    GetClientRect(window, &area);
    int width = area.right, height = area.bottom;
    if (width <= 0 || height <= 0) return;
    DWORD kind = (DWORD)GetWindowLongPtrW(window, GWL_STYLE) & BS_TYPEMASK;
    BOOL group = !combo && kind == BS_GROUPBOX;
    int saved = 0;
    if (group) {
        saved = SaveDC(target);
        if (!saved) return;
        clipGroupControls(window, target);
    }
    HDC memory = CreateCompatibleDC(target);
    HBITMAP bitmap = CreateCompatibleBitmap(target, width * BH_SCALE, height * BH_SCALE);
    if (!memory || !bitmap) {
        if (bitmap) DeleteObject(bitmap);
        if (memory) DeleteDC(memory);
        if (saved) RestoreDC(target, saved);
        return;
    }
    HGDIOBJ oldBitmap = SelectObject(memory, bitmap);
    RECT scaled = {0, 0, width * BH_SCALE, height * BH_SCALE};
    FillRect(memory, &scaled, backgroundBrush);
    BOOL enabled = IsWindowEnabled(window);
    BOOL hovered = GetPropW(window, P_HOVER) != NULL;
    LRESULT state = combo ? 0 : SendMessageW(window, BM_GETSTATE, 0, 0);
    BOOL check = !combo && (kind == BS_CHECKBOX || kind == BS_AUTOCHECKBOX || kind == BS_3STATE || kind == BS_AUTO3STATE);
    BOOL radio = !combo && (kind == BS_RADIOBUTTON || kind == BS_AUTORADIOBUTTON);
    int controlID = GetDlgCtrlID(window);
    BOOL messageButton = GetPropW(GetParent(window), P_MESSAGE) != NULL;
    BOOL primary = !combo && (kind == BS_DEFPUSHBUTTON || (!messageButton &&
        (controlID == IDOK || controlID == IDYES || controlID == IDRETRY)));
    COLORREF foreground = enabled ? BH_TEXT : BH_DISABLED;
    RECT text = area;
    int inset = px(window, 1), radius = px(window, 7);

    if (check || radio) {
        int size = px(window, 16);
        int left = px(window, 1), top = (height - size) / 2;
        // NSIS mirrors RTL templates/control positions itself and expresses
        // the indicator side with BS_LEFTTEXT, without a mirrored window DC.
        BOOL rightIndicator = (GetWindowLongPtrW(window, GWL_STYLE) & BS_LEFTTEXT)
            && !(GetLayout(target) & LAYOUT_RTL);
        if (rightIndicator) left = width - size - px(window, 1);
        COLORREF border = !enabled ? BH_EDGE : hovered ? BH_ACCENT : PALETTES[season].outline;
        LRESULT checked = SendMessageW(window, BM_GETCHECK, 0, 0);
        if (radio) {
            ellipse(memory, left, top, size, border);
            ellipse(memory, left + inset, top + inset, size - inset * 2, BH_PANEL);
            if (checked == BST_CHECKED)
                ellipse(memory, left + px(window, 4), top + px(window, 4), size - px(window, 8), enabled ? BH_ACCENT : BH_DISABLED);
        } else {
            rounded(memory, left, top, size, size, px(window, 4), border);
            rounded(memory, left + inset, top + inset, size - inset * 2, size - inset * 2, px(window, 3), checked ? (enabled ? BH_ACCENT : BH_DISABLED) : BH_PANEL);
            if (checked == BST_CHECKED) {
                line(memory, left + px(window, 4), top + px(window, 8), left + px(window, 7), top + px(window, 11), BH_INK, px(window, 2));
                line(memory, left + px(window, 7), top + px(window, 11), left + px(window, 13), top + px(window, 5), BH_INK, px(window, 2));
            } else if (checked == BST_INDETERMINATE) {
                line(memory, left + px(window, 4), top + size / 2, left + size - px(window, 4), top + size / 2, BH_INK, px(window, 2));
            }
        }
        if (rightIndicator) text.right = left - px(window, 9);
        else text.left = left + size + px(window, 9);
    } else if (group) {
        rounded(memory, 0, px(window, 7), width, height - px(window, 7), radius, BH_EDGE);
        rounded(memory, inset, px(window, 7) + inset, width - inset * 2, height - px(window, 7) - inset * 2, radius, BH_BG);
        text.left = px(window, 10);
        text.right -= px(window, 10);
        text.top = 0;
    } else {
        COLORREF fill = combo ? BH_PANEL : BH_BUTTON;
        if (enabled && hovered) fill = BH_HOVER;
        if (enabled && primary) fill = (state & BST_PUSHED) ? PALETTES[season].pressed :
            hovered ? PALETTES[season].highlight : BH_ACCENT;
        if (enabled && primary) foreground = BH_INK;
        rounded(memory, 0, 0, width, height, radius, fill);
        if (GetFocus() == window && !(SendMessageW(window, WM_QUERYUISTATE, 0, 0) & UISF_HIDEFOCUS)) {
            COLORREF ring = primary && enabled ? BH_INK : BH_ACCENT;
            rounded(memory, px(window, 3), px(window, 3), width - px(window, 6), height - px(window, 6), px(window, 5), ring);
            rounded(memory, px(window, 4), px(window, 4), width - px(window, 8), height - px(window, 8), px(window, 4), fill);
        }
        text.left += px(window, 8);
        text.right -= px(window, combo ? 30 : 8);
        if (combo) {
            int x = width - px(window, 15), y = height / 2;
            line(memory, x - px(window, 4), y - px(window, 2), x, y + px(window, 2), foreground, px(window, 1));
            line(memory, x, y + px(window, 2), x + px(window, 4), y - px(window, 2), foreground, px(window, 1));
        }
    }
    int oldMode = SetStretchBltMode(target, HALFTONE);
    POINT oldOrigin;
    SetBrushOrgEx(target, 0, 0, &oldOrigin);
    StretchBlt(target, 0, 0, width, height, memory, 0, 0, width * BH_SCALE, height * BH_SCALE, SRCCOPY);
    SetBrushOrgEx(target, oldOrigin.x, oldOrigin.y, NULL);
    SetStretchBltMode(target, oldMode);
    SelectObject(memory, oldBitmap);
    DeleteObject(bitmap);
    DeleteDC(memory);

    WCHAR caption[2048];
    GetWindowTextW(window, caption, 2048);
    HGDIOBJ oldFont = SelectObject(target, (HFONT)SendMessageW(window, WM_GETFONT, 0, 0));
    SetBkMode(target, TRANSPARENT);
    SetTextColor(target, foreground);
    UINT format = DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS;
    if (!check && !radio && !combo && !group) format |= DT_CENTER;
    if (SendMessageW(window, WM_QUERYUISTATE, 0, 0) & UISF_HIDEACCEL) format |= DT_HIDEPREFIX;
    if (group) format = DT_SINGLELINE | DT_LEFT;
    UINT direction = textDirection(window, target, caption);
    // Preserve the deliberate centering of action buttons, including Arabic.
    if (format & DT_CENTER) direction &= ~DT_RIGHT;
    format |= direction;
    if (group && *caption) {
        // The frame crosses the baseline of the native group-box caption.
        // Clear its full measured span, including padding on both sides.
        RECT label = text;
        DrawTextW(target, caption, -1, &label, format | DT_CALCRECT);
        int length = min(text.right - text.left, label.right - label.left);
        int x = (format & DT_RIGHT) ? text.right - length : text.left;
        int pad = px(window, 5);
        RECT backing = {x - pad, 0, x + length + pad, label.bottom};
        FillRect(target, &backing, backgroundBrush);
    }
    if (check || radio) {
        RECT wrapped = text;
        UINT multi = (format & ~(DT_SINGLELINE | DT_VCENTER)) | DT_WORDBREAK;
        int lines = DrawTextW(target, caption, -1, &wrapped, multi | DT_CALCRECT);
        if (lines > 0 && lines <= text.bottom - text.top) {
            text.top += (text.bottom - text.top - lines) / 2;
            format = multi;
        }
    }
    DrawTextW(target, caption, -1, &text, format);
    if ((check || radio) && GetFocus() == window && !(SendMessageW(window, WM_QUERYUISTATE, 0, 0) & UISF_HIDEFOCUS)) {
        // The text box starts at the first glyph. Insetting its edges puts
        // the focus dots through that glyph. Pad the measured caption
        // outwards on either reading direction and clip at the control.
        RECT bounds = text;
        int lines = DrawTextW(target, caption, -1, &bounds, format | DT_CALCRECT);
        int span = min(bounds.right - bounds.left, text.right - text.left);
        int x = (format & DT_RIGHT) ? text.right - span : text.left;
        int y = (height - lines) / 2;
        RECT focus = {x, y, x + span, y + lines};
        InflateRect(&focus, px(window, 3), px(window, 1));
        IntersectRect(&focus, &focus, &area);
        SetTextColor(target, BH_MUTED);
        DrawFocusRect(target, &focus);
    }
    SelectObject(target, oldFont);
    if (saved) RestoreDC(target, saved);
}

static BOOL horizontalProgress(HWND window) {
    return classIs(window, PROGRESS_CLASSW)
        && !(GetWindowLongPtrW(window, GWL_STYLE) & (PBS_VERTICAL | PBS_MARQUEE));
}

static int progressWidth(int width, int low, int high, int position) {
    if (high <= low || position <= low) return 0;
    if (position >= high) return width;
    int64_t span = (int64_t)high - low;
    return (int)(((int64_t)position - low) * width / span);
}

static void paintProgressFill(HWND window, HDC memory, int width, int height, int radius) {
    PBRANGE range = {0, 0};
    SendMessageW(window, PBM_GETRANGE, FALSE, (LPARAM)&range);
    int position = (int)SendMessageW(window, PBM_GETPOS, 0, 0);
    int fill = progressWidth(width, range.iLow, range.iHigh, position);
    if (!fill) return;
    LRESULT state = SendMessageW(window, PBM_GETSTATE, 0, 0);
    COLORREF color = state == PBST_ERROR ? RGB(245, 128, 117)
        : state == PBST_PAUSED ? RGB(242, 202, 105) : BH_ACCENT;
    LONG_PTR direction = GetWindowLongPtrW(GetAncestor(window, GA_ROOT), GWL_EXSTYLE);
    BOOL manualRtl = (direction & WS_EX_RTLREADING) && !(direction & WS_EX_LAYOUTRTL);
    // At very low percentages keep the short fill inside the curved track.
    if (fill < radius * 2) {
        int diameter = radius * 2 * BH_SCALE;
        HRGN track = CreateRoundRectRgn(0, 0, width * BH_SCALE + 1, height * BH_SCALE + 1,
                                       diameter, diameter);
        if (track) {
            SelectClipRgn(memory, track);
            DeleteObject(track);
        }
    }
    rounded(memory, manualRtl ? width - fill : 0, 0, fill, height, radius, color);
}

static void paintRoundedPanel(HWND window, HDC target, BOOL progress) {
    if (!target) return;
    RECT area;
    GetClientRect(window, &area);
    int width = area.right, height = area.bottom, radius = px(window, 7);
    if (width <= 0 || height <= 0) return;
    if (progress) radius = min(radius, min(width, height) / 2);
    else if (width < radius * 2 || height < radius * 2) return;
    int saved = SaveDC(target);
    if (!saved) return;
    if (!progress) {
        // The native Edit owns its text, selection and caret. Only repaint
        // the corners left by its rectangular backing, outside the margins.
        ExcludeClipRect(target, radius, 0, width - radius, height);
        ExcludeClipRect(target, 0, radius, width, height - radius);
    }
    HDC memory = CreateCompatibleDC(target);
    HBITMAP bitmap = CreateCompatibleBitmap(target, width * BH_SCALE, height * BH_SCALE);
    if (!memory || !bitmap) {
        if (bitmap) DeleteObject(bitmap);
        if (memory) DeleteDC(memory);
        RestoreDC(target, saved);
        return;
    }
    HGDIOBJ oldBitmap = SelectObject(memory, bitmap);
    RECT scaled = {0, 0, width * BH_SCALE, height * BH_SCALE};
    FillRect(memory, &scaled, backgroundBrush);
    rounded(memory, 0, 0, width, height, radius, BH_PANEL);
    if (progress) paintProgressFill(window, memory, width, height, radius);
    SetStretchBltMode(target, HALFTONE);
    SetBrushOrgEx(target, 0, 0, NULL);
    StretchBlt(target, 0, 0, width, height, memory, 0, 0, width * BH_SCALE, height * BH_SCALE, SRCCOPY);
    SelectObject(memory, oldBitmap);
    DeleteObject(bitmap);
    DeleteDC(memory);
    RestoreDC(target, saved);
}

/* All controls belong to the wizard process. Preserve the native list
 * and its copy, keyboard, mouse-wheel and accessibility behavior. */
static const WCHAR P_LIST[] = L"BlockHarbor.theme.list";
static const WCHAR P_RAIL[] = L"BlockHarbor.theme.rail";
static const WCHAR P_DETAILS[] = L"BlockHarbor.theme.details";
static const WCHAR P_GRIP[] = L"BlockHarbor.theme.grip";
static const WCHAR P_SYNC[] = L"BlockHarbor.theme.sync";

static int panelInset(HWND window) { return px(window, 6); }

static void paintListPanel(HWND page, HDC dc) {
    HWND list = (HWND)GetPropW(page, P_LIST);
    HWND rail = list ? (HWND)GetPropW(list, P_RAIL) : NULL;
    RECT a, b, panel;
    if (!rail || !(GetWindowLongPtrW(list, GWL_STYLE) & WS_VISIBLE) ||
            !GetWindowRect(list, &a) || !GetWindowRect(rail, &b)) return;
    MapWindowPoints(NULL, page, (POINT *)&a, 2);
    MapWindowPoints(NULL, page, (POINT *)&b, 2);
    UnionRect(&panel, &a, &b);
    InflateRect(&panel, panelInset(page), panelInset(page));
    int saved = SaveDC(dc);
    if (!saved) return;
    RECT content;
    if (GetClientRect(list, &content)) {
        MapWindowPoints(list, page, (POINT *)&content, 2);
        ExcludeClipRect(dc, content.left, content.top, content.right, content.bottom);
    }
    ExcludeClipRect(dc, b.left, b.top, b.right, b.bottom);
    int diameter = px(page, 14);
    SelectObject(dc, GetStockObject(DC_PEN));
    SetDCPenColor(dc, BH_EDGE);
    SelectObject(dc, panelBrush);
    RoundRect(dc, panel.left, panel.top, panel.right, panel.bottom, diameter, diameter);
    RestoreDC(dc, saved);
}

static void paintThumb(HWND rail, HDC dc, WizardThumb thumb, BOOL dragging) {
    RECT area;
    GetClientRect(rail, &area);
    if (!dc) return;
    FillRect(dc, &area, panelBrush);
    if (!thumb.range) return;
    BOOL active = dragging || GetPropW(rail, P_HOVER);
    int gap = px(rail, active ? 3 : 4), diameter = area.right - 2 * gap;
    if (diameter <= 0) return;
    int saved = SaveDC(dc);
    if (!saved) return;
    SelectObject(dc, GetStockObject(NULL_PEN));
    SelectObject(dc, GetStockObject(DC_BRUSH));
    SetDCBrushColor(dc, dragging ? PALETTES[season].pressed :
                        active ? PALETTES[season].highlight : BH_ACCENT);
    RoundRect(dc, gap, thumb.top, area.right - gap, thumb.top + thumb.size, diameter, diameter);
    RestoreDC(dc, saved);
}

static void trackThumb(HWND rail, UINT message) {
    if (message == WM_MOUSEMOVE && !GetPropW(rail, P_HOVER)) {
        TRACKMOUSEEVENT tracking = {sizeof(tracking), TME_LEAVE, rail, 0};
        if (TrackMouseEvent(&tracking)) SetPropW(rail, P_HOVER, (HANDLE)1);
        InvalidateRect(rail, NULL, FALSE);
    } else if (message == WM_MOUSELEAVE) {
        RemovePropW(rail, P_HOVER);
        InvalidateRect(rail, NULL, FALSE);
    }
}

/* Clip only the non-client parts of NSIS's report control. Its own range
 * and native top index continue to follow growing log contents. */
static void syncDetails(HWND list) {
    HWND rail = (HWND)GetPropW(list, P_RAIL);
    if (!rail || !GetPropW(rail, P_DETAILS) || GetPropW(list, P_SYNC)) return;
    RECT client;
    if (!GetClientRect(list, &client) || IsRectEmpty(&client) ||
            !SetPropW(list, P_SYNC, (HANDLE)1)) return;
    HWND header = ListView_GetHeader(list);
    if (header && Header_GetItemCount(header) == 1 && client.right > 2 &&
            ListView_GetColumnWidth(list, 0) != client.right - 1)
        ListView_SetColumnWidth(list, 0, client.right - 1);
    RECT bounds, existing;
    if (GetClientRect(list, &client) && GetWindowRect(list, &bounds) && !IsRectEmpty(&client)) {
        MapWindowPoints(list, NULL, (POINT *)&client, 2);
        if (GetWindowLongPtrW(list, GWL_EXSTYLE) & WS_EX_LAYOUTRTL) {
            LONG left = bounds.right - client.right;
            client.right = bounds.right - client.left;
            client.left = left;
        } else OffsetRect(&client, -bounds.left, 0);
        OffsetRect(&client, 0, -bounds.top);
        if (GetWindowRgnBox(list, &existing) == ERROR || !EqualRect(&existing, &client)) {
            HRGN region = CreateRectRgnIndirect(&client);
            if (region && !SetWindowRgn(list, region, TRUE)) DeleteObject(region);
        }
    }
    RemovePropW(list, P_SYNC);
    InvalidateRect(rail, NULL, FALSE);
}

static void layoutDetails(HWND page, HWND list, int y, int width, int height, BOOL expanded) {
    HWND rail = (HWND)GetPropW(list, P_RAIL);
    if (!rail && expanded && classIs(list, WC_LISTVIEWW) && !highContrast) {
        rail = CreateWindowExW(0, L"Static", NULL, WS_CHILD | SS_NOTIFY,
                               0, 0, 0, 0, page, NULL, GetModuleHandleW(NULL), NULL);
        if (rail && (!SetPropW(rail, P_DETAILS, list) || !SetPropW(list, P_RAIL, rail)
                || !SetPropW(page, P_LIST, list)
                || !SetWindowSubclass(rail, controlProc, BH_SUBCLASS, 0))) {
            RemovePropW(page, P_LIST);
            RemovePropW(list, P_RAIL);
            DestroyWindow(rail);
            rail = NULL;
        }
    }
    if (!rail) {
        place(list, 0, y, width, height);
        return;
    }
    int pad = panelInset(page), track = px(page, 16);
    BOOL rtl = wizardRtl(GetParent(page));
    place(list, pad + (rtl ? track : 0), y + pad, width - 2 * pad - track, height - 2 * pad);
    place(rail, rtl ? pad : width - pad - track, y + pad, track, height - 2 * pad);
    ShowWindow(rail, expanded ? SW_SHOWNA : SW_HIDE);
    syncDetails(list);
    InvalidateRect(page, NULL, TRUE);
}

static LRESULT detailsRail(HWND rail, HWND list, UINT msg, WPARAM wp, LPARAM lp) {
    int grip = (int)(INT_PTR)GetPropW(rail, P_GRIP) - 1;
    trackThumb(rail, msg);
    switch (msg) {
    case WM_ERASEBKGND: return 1;
    case WM_MOUSEWHEEL: return SendMessageW(list, msg, wp, lp);
    case WM_LBUTTONUP: case WM_CAPTURECHANGED: case WM_CANCELMODE:
        RemovePropW(rail, P_GRIP);
        if (GetCapture() == rail) ReleaseCapture();
        InvalidateRect(rail, NULL, FALSE);
        return 0;
    case WM_PAINT: case WM_PRINTCLIENT: case WM_LBUTTONDOWN: break;
    case WM_MOUSEMOVE: if (grip < 0) return 0; break;
    default: return DefSubclassProc(rail, msg, wp, lp);
    }
    RECT area;
    GetClientRect(rail, &area);
    int first = ListView_GetTopIndex(list);
    WizardThumb thumb = wizardThumb(area.bottom, px(rail, 24), ListView_GetItemCount(list),
                                     ListView_GetCountPerPage(list), first);
    if (msg == WM_PAINT || msg == WM_PRINTCLIENT) {
        PAINTSTRUCT paint;
        HDC dc = msg == WM_PAINT ? BeginPaint(rail, &paint) : (HDC)wp;
        paintThumb(rail, dc, thumb, grip >= 0);
        if (msg == WM_PAINT) EndPaint(rail, &paint);
    } else if (thumb.range) {
        int y = (short)HIWORD(lp);
        if (msg == WM_LBUTTONDOWN) {
            grip = y >= thumb.top && y < thumb.top + thumb.size ? y - thumb.top : thumb.size / 2;
            if (!SetPropW(rail, P_GRIP, (HANDLE)(INT_PTR)(grip + 1))) return 0;
            SetCapture(rail);
        }
        int target = wizardScrollTo(thumb, area.bottom, y - grip);
        RECT row;
        if (target != first && ListView_GetItemRect(list, first, &row, LVIR_BOUNDS))
            ListView_Scroll(list, 0, (target - first) * (row.bottom - row.top));
        InvalidateRect(rail, NULL, FALSE);
    }
    return 0;
}

static void forgetList(HWND window) {
    RemovePropW(window, P_LIST);
    RemovePropW(window, P_RAIL);
    RemovePropW(window, P_DETAILS);
    RemovePropW(window, P_GRIP);
    RemovePropW(window, P_SYNC);
}

static void layoutWizard(HWND window) {
    if (!GetPropW(window, P_WIZARD)) return;
    RECT area;
    GetClientRect(window, &area);
    int margin = px(window, 16), height = px(window, 31), gap = px(window, 10);
    int footer = footerHeight(window);
    int top = area.bottom - footer + (footer - height) / 2;
    if (top < 0) return;
    LONG_PTR direction = GetWindowLongPtrW(window, GWL_EXSTYLE);
    BOOL manualRtl = (direction & WS_EX_RTLREADING) && !(direction & WS_EX_LAYOUTRTL);
    const int ids[] = {3, IDOK, IDCANCEL}; // Back, Next/Install/Finish, Cancel.
    HWND buttons[3];
    int count = 0;
    for (int i = 0; i < 3; ++i) {
        HWND button = GetDlgItem(window, ids[i]);
        // NSIS can configure the page while its parent is still hidden.
        if (!button || !(GetWindowLongPtrW(button, GWL_STYLE) & WS_VISIBLE)) continue;
        if (IsWindowEnabled(button)) buttons[count++] = button;
        // Leave visibility, enablement and tab order under NSIS control.
        // A disabled Back or Cancel must not reserve a slot on the last page.
        else SetWindowPos(button, NULL, margin, top, 0, 0, SWP_NOZORDER | SWP_NOACTIVATE);
    }
    int available = area.right - 2 * margin - (count - 1) * gap;
    if (available >= count) for (int i = 0; i < count; ++i) {
        int left = margin + i * gap + available * i / count;
        int right = margin + i * gap + available * (i + 1) / count;
        SetWindowPos(buttons[i], NULL, manualRtl ? area.right - right : left, top,
            right - left, height, SWP_NOZORDER | SWP_NOACTIVATE);
    }
    const int hidden[] = {1028, 1256, 1034, 1035, 1036, 1039, 1045, 1046};
    for (size_t i = 0; i < ARRAYSIZE(hidden); ++i) ShowWindow(GetDlgItem(window, hidden[i]), SW_HIDE);
}

static LRESULT CALLBACK controlProc(HWND window, UINT message, WPARAM wparam, LPARAM lparam, UINT_PTR subclass, DWORD_PTR data) {
    (void)subclass;
    (void)data;
    HWND details = (HWND)GetPropW(window, P_DETAILS);
    if (details && message != WM_NCDESTROY)
        return detailsRail(window, details, message, wparam, lparam);
    BOOL button = classIs(window, L"Button");
    BOOL edit = classIs(window, L"Edit");
    BOOL progress = horizontalProgress(window);
    BOOL combo = classIs(window, L"ComboBox") && ((GetWindowLongPtrW(window, GWL_STYLE) & 3) == CBS_DROPDOWNLIST);
    BOOL messageDialog = GetPropW(window, P_MESSAGE) != NULL;
    if (edit && (message == WM_PAINT || message == WM_PRINTCLIENT)) {
        LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        BOOL suppliedDC = message == WM_PRINTCLIENT || wparam != 0;
        HDC dc = suppliedDC ? (HDC)wparam : GetDC(window);
        paintRoundedPanel(window, dc, FALSE);
        if (!suppliedDC && dc) ReleaseDC(window, dc);
        return result;
    }
    if (messageDialog && (message == WM_PAINT || message == WM_PRINTCLIENT)) {
        PAINTSTRUCT paint;
        HDC dc = message == WM_PAINT ? BeginPaint(window, &paint) : (HDC)wparam;
        paintMessageBackground(window, dc);
        if (message == WM_PAINT) EndPaint(window, &paint);
        return 0;
    }
    if ((button || combo || progress) && (message == WM_PAINT || message == WM_PRINTCLIENT)) {
        PAINTSTRUCT paint;
        HDC dc = message == WM_PAINT ? BeginPaint(window, &paint) : (HDC)wparam;
        if (progress) paintRoundedPanel(window, dc, TRUE);
        else paintButton(window, dc, combo);
        if (message == WM_PAINT) EndPaint(window, &paint);
        return 0;
    }
    if ((button || combo || progress) && message == WM_ERASEBKGND) return 1;
    switch (message) {
    case WM_NOTIFY: {
        // Keep the log's native font, focus indication, selection model
        // and NSIS context menu. Only override its system-blue selection.
        NMHDR *hdr = (NMHDR *)lparam;
        if (!hdr || hdr->code != NM_CUSTOMDRAW || !hdr->hwndFrom ||
                hdr->hwndFrom != (HWND)GetPropW(window, P_LIST) ||
                !classIs(hdr->hwndFrom, WC_LISTVIEWW)) break;
        NMLVCUSTOMDRAW *draw = (NMLVCUSTOMDRAW *)lparam;
        if (draw->nmcd.dwDrawStage == CDDS_PREPAINT) return CDRF_NOTIFYITEMDRAW;
        if (draw->nmcd.dwDrawStage == CDDS_ITEMPREPAINT) {
            BOOL selected = (draw->nmcd.uItemState & CDIS_SELECTED) != 0;
            draw->nmcd.uItemState &= ~(CDIS_SELECTED | CDIS_HOT);
            draw->clrText = selected ? BH_ACCENT : BH_TEXT;
            draw->clrTextBk = selected ? BH_HOVER : BH_PANEL;
            return CDRF_NEWFONT;
        }
        break;
    }
    case WM_MEASUREITEM:
        if (GetPropW(window, P_LANGUAGE) && lparam) {
            MEASUREITEMSTRUCT *item = (MEASUREITEMSTRUCT *)lparam;
            if (item->CtlType == ODT_COMBOBOX) {
                item->itemHeight = (UINT)px(window, 30);
                return TRUE;
            }
        }
        break;
    case WM_DRAWITEM:
        if (paintLanguageItem((const DRAWITEMSTRUCT *)lparam)) return TRUE;
        break;
    case WM_NCPAINT:
        if (GetPropW(window, P_LANGUAGE_POPUP)) {
            // Keep native scrollbars usable when a high-DPI list cannot fit
            // all rows on the monitor. Repaint only its ordinary outer edge.
            LRESULT result = DefSubclassProc(window, message, wparam, lparam);
            HDC dc = GetWindowDC(window);
            if (dc) {
                RECT border;
                GetWindowRect(window, &border);
                OffsetRect(&border, -border.left, -border.top);
                HBRUSH brush = CreateSolidBrush(BH_EDGE);
                FrameRect(dc, &border, brush);
                DeleteObject(brush);
                ReleaseDC(window, dc);
            }
            return result;
        }
        break;
    case WM_CTLCOLORDLG:
    case WM_CTLCOLORSTATIC:
    case WM_CTLCOLORBTN:
        SetTextColor((HDC)wparam, IsWindowEnabled((HWND)lparam) ? BH_TEXT : BH_MUTED);
        if (classIs((HWND)lparam, L"Edit")) {
            SetBkColor((HDC)wparam, BH_PANEL);
            return (LRESULT)panelBrush;
        }
        SetBkColor((HDC)wparam, BH_BG);
        return (LRESULT)backgroundBrush;
    case WM_CTLCOLOREDIT:
    case WM_CTLCOLORLISTBOX:
        SetTextColor((HDC)wparam, BH_TEXT);
        SetBkColor((HDC)wparam, BH_PANEL);
        return (LRESULT)panelBrush;
    case WM_ERASEBKGND:
        if (messageDialog) {
            paintMessageBackground(window, (HDC)wparam);
            return 1;
        }
        if (classIs(window, L"#32770")) {
            RECT area;
            GetClientRect(window, &area);
            FillRect((HDC)wparam, &area, backgroundBrush);
            paintHarbor(window, (HDC)wparam, area.right);
            paintListPanel(window, (HDC)wparam);
            return 1;
        }
        break;
    case WM_MOUSEMOVE:
        if ((button || combo) && !GetPropW(window, P_HOVER)) {
            TRACKMOUSEEVENT tracking = {sizeof(tracking), TME_LEAVE, window, 0};
            SetPropW(window, P_HOVER, (HANDLE)1);
            TrackMouseEvent(&tracking);
            InvalidateRect(window, NULL, FALSE);
        }
        break;
    case WM_MOUSELEAVE:
        RemovePropW(window, P_HOVER);
        InvalidateRect(window, NULL, FALSE);
        break;
    case WM_SETTEXT:
        if ((GetDlgCtrlID(window) == 1037 || GetDlgCtrlID(window) == 1038)
                && GetPropW(GetParent(window), P_WIZARD)) {
            LRESULT value = DefSubclassProc(window, message, wparam, lparam);
            // MUI can change the progress title and subtitle after completion.
            relayoutPage(GetParent(window));
            return value;
        }
        break;
    case WM_SIZE:
    case WM_DPICHANGED:
    case WM_DPICHANGED_AFTERPARENT:
    case WM_SHOWWINDOW:
    case WM_BH_RELAYOUT:
        if (inLayout || (message == WM_SHOWWINDOW && !wparam)) break;
        if (GetPropW(window, P_WIZARD)) {
            layoutWizard(window);
            if (message == WM_DPICHANGED || message == WM_SHOWWINDOW)
                relayoutPage(window);
        } else if (GetPropW(window, P_KIND)) customPage(window);
        else if (classIs(window, L"#32770") && GetPropW(GetParent(window), P_WIZARD))
            standardPage(window);
        else if (message == WM_SHOWWINDOW && (GetDlgCtrlID(window) == 1016 ||
                GetDlgCtrlID(window) == 1027) && GetPropW(GetParent(GetParent(window)), P_WIZARD)
                && classIs(GetDlgItem(GetParent(window), 1004), PROGRESS_CLASSW))
            PostMessageW(GetParent(window), WM_BH_RELAYOUT, 0, 0);
        if (message == WM_BH_RELAYOUT) return 0;
        break;
    case WM_NCDESTROY: {
        HFONT font = (HFONT)RemovePropW(window, P_FONT);
        RemovePropW(window, P_KIND);
        RemovePropW(window, P_ROW);
        forgetList(window);
        RemovePropW(window, P_WIZARD);
        RemovePropW(window, P_BANNER);
        RemovePropW(window, P_CENTERED);
        RemovePropW(window, P_MESSAGE);
        RemovePropW(window, P_LANGUAGE);
        RemovePropW(window, P_LANGUAGE_LIST);
        RemovePropW(window, P_LANGUAGE_POPUP);
        RemovePropW(window, P_HOVER);
        RemoveWindowSubclass(window, controlProc, BH_SUBCLASS);
        LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        if (font) DeleteObject(font);
        return result;
    }
    default:
        break;
    }
    LRESULT result = DefSubclassProc(window, message, wparam, lparam);
    if (GetPropW(window, P_RAIL) && classIs(window, WC_LISTVIEWW)) {
        switch (message) {
        case WM_SIZE: case WM_DPICHANGED_AFTERPARENT: case LVM_SETCOLUMNWIDTH:
            syncDetails(window);
            break;
        case WM_PAINT: case WM_VSCROLL: case WM_MOUSEWHEEL: case WM_KEYDOWN:
        case LVM_ENSUREVISIBLE: case LVM_SCROLL: case LVM_INSERTITEMW: case LVM_INSERTITEMA:
        case LVM_DELETEITEM: case LVM_DELETEALLITEMS: case LVM_SETITEMCOUNT:
            InvalidateRect((HWND)GetPropW(window, P_RAIL), NULL, FALSE);
            break;
        default: break;
        }
    }
    if (progress) {
        // The native control owns its range, step, position and accessibility.
        // Refresh both rounded caps even if it invalidated just a narrow strip.
        switch (message) {
        case PBM_SETRANGE: case PBM_SETRANGE32: case PBM_SETPOS:
        case PBM_DELTAPOS: case PBM_STEPIT: case PBM_SETSTATE:
            InvalidateRect(window, NULL, FALSE);
            break;
        default: break;
        }
    }
    if (button && (message == WM_ENABLE || (message == WM_WINDOWPOSCHANGED && lparam
            && (((WINDOWPOS *)lparam)->flags & (SWP_SHOWWINDOW | SWP_HIDEWINDOW))))) {
        layoutWizard(GetParent(window));
    }
    if (edit) {
        switch (message) {
        case WM_SIZE: case WM_DPICHANGED: case WM_DPICHANGED_AFTERPARENT:
            SendMessageW(window, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN,
                MAKELPARAM(px(window, 8), px(window, 8)));
            InvalidateRect(window, NULL, FALSE);
            break;
        case WM_SETFOCUS: case WM_KILLFOCUS: case WM_ENABLE: case WM_SETTEXT:
        case EM_SETSEL: case EM_SETREADONLY: case EM_REPLACESEL:
            /* These native messages may repaint synchronously without a
             * WM_PAINT. Restore the corners in the next ordinary paint. */
            InvalidateRect(window, NULL, FALSE);
            break;
        default: break;
        }
    }
    if (button || combo) {
        switch (message) {
        case WM_SETFOCUS: case WM_KILLFOCUS: case WM_ENABLE: case WM_SETTEXT:
        case WM_LBUTTONDOWN: case WM_LBUTTONUP: case WM_KEYDOWN: case WM_KEYUP:
        case BM_SETCHECK: case BM_SETSTATE: case BM_SETSTYLE: case WM_UPDATEUISTATE: case CB_SETCURSEL:
            InvalidateRect(window, NULL, FALSE);
            break;
        default: break;
        }
    }
    return result;
}

static void smoothFont(HWND window) {
    HFONT current = (HFONT)SendMessageW(window, WM_GETFONT, 0, 0);
    HFONT previous = (HFONT)GetPropW(window, P_FONT);
    if (!current || current == previous) return;
    LOGFONTW info;
    if (GetObjectW(current, sizeof(info), &info) != sizeof(info)) return;
    info.lfQuality = CLEARTYPE_QUALITY;
    HFONT next = CreateFontIndirectW(&info);
    if (!next) return;
    SetPropW(window, P_FONT, next);
    SendMessageW(window, WM_SETFONT, (WPARAM)next, FALSE);
    if (previous) DeleteObject(previous);
}

static BOOL CALLBACK themeChild(HWND window, LPARAM parameter) {
    (void)parameter;
    themeWindow(window);
    return TRUE;
}

static void setWindowIcons(HWND window) {
    if (smallIcon) SendMessageW(window, WM_SETICON, ICON_SMALL, (LPARAM)smallIcon);
    if (largeIcon) SendMessageW(window, WM_SETICON, ICON_BIG, (LPARAM)largeIcon);
}

static void themeWindow(HWND window) {
    if (!window || highContrast) return;
    SetWindowSubclass(window, controlProc, BH_SUBCLASS, 0);
    smoothFont(window);
    if (classIs(window, L"#32770") && GetPropW(GetParent(window), P_WIZARD))
        standardPage(window);
    if (classIs(window, L"#32770")) {
        BOOL dark = TRUE;
        DwmSetWindowAttribute(window, 20, &dark, sizeof(dark));
        if (!(GetWindowLongPtrW(window, GWL_STYLE) & WS_CHILD)) {
            DWORD corners = 2; // DWMWCP_ROUND, ignored by older builds of Windows.
            DwmSetWindowAttribute(window, 33, &corners, sizeof(corners));
        }
        COLORREF caption = BH_BG, text = BH_TEXT, border = BH_EDGE;
        DwmSetWindowAttribute(window, 35, &caption, sizeof(caption));
        DwmSetWindowAttribute(window, 36, &text, sizeof(text));
        DwmSetWindowAttribute(window, 34, &border, sizeof(border));
    }
    if (classIs(window, L"Button") || classIs(window, L"ComboBox") || classIs(window, PROGRESS_CLASSW))
        SetWindowTheme(window, L" ", L" ");
    if (classIs(window, L"Static") && ((GetWindowLongPtrW(window, GWL_STYLE) & SS_TYPEMASK) == SS_ETCHEDHORZ))
        ShowWindow(window, SW_HIDE);
    if (classIs(window, L"Edit") || classIs(window, L"ListBox") || classIs(window, L"ComboBox")
            || classIs(window, WC_LISTVIEWW) || horizontalProgress(window)) {
        LONG_PTR style = GetWindowLongPtrW(window, GWL_STYLE);
        LONG_PTR exStyle = GetWindowLongPtrW(window, GWL_EXSTYLE);
        SetWindowLongPtrW(window, GWL_STYLE, style & ~(LONG_PTR)WS_BORDER);
        SetWindowLongPtrW(window, GWL_EXSTYLE, exStyle & ~((LONG_PTR)WS_EX_CLIENTEDGE | WS_EX_STATICEDGE | WS_EX_DLGMODALFRAME));
        SetWindowPos(window, NULL, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
        if (classIs(window, L"Edit")) {
            SendMessageW(window, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN, MAKELPARAM(px(window, 8), px(window, 8)));
            InvalidateRect(window, NULL, FALSE);
        }
    }
    if (classIs(window, PROGRESS_CLASSW)) {
        SendMessageW(window, PBM_SETBARCOLOR, 0, BH_ACCENT);
        SendMessageW(window, PBM_SETBKCOLOR, 0, BH_PANEL);
    }
    if (classIs(window, WC_LISTVIEWW)) {
        DWORD styles = LVS_EX_DOUBLEBUFFER | LVS_EX_LABELTIP | LVS_EX_FULLROWSELECT;
        ListView_SetExtendedListViewStyleEx(window, styles, styles);
        ListView_SetBkColor(window, BH_PANEL);
        ListView_SetTextBkColor(window, BH_PANEL);
        ListView_SetTextColor(window, BH_TEXT);
    }
    if (classIs(window, WC_TREEVIEWW)) {
        TreeView_SetBkColor(window, BH_PANEL);
        TreeView_SetTextColor(window, BH_TEXT);
        TreeView_SetLineColor(window, BH_EDGE);
    }
}

#include "folders.h"

static BOOL themeLanguageList(HWND dialog) {
    HWND original = FindWindowExW(dialog, NULL, L"ComboBox", NULL);
    if (!original || GetPropW(original, P_LANGUAGE_LIST)) return FALSE;
    LONG_PTR style = GetWindowLongPtrW(original, GWL_STYLE);
    if ((style & 3) != CBS_DROPDOWNLIST) return FALSE;
    int count = (int)SendMessageW(original, CB_GETCOUNT, 0, 0);
    int id = GetDlgCtrlID(original);
    RECT bounds;
    if (count < 1 || count > 64 || id <= 0 || !GetWindowRect(original, &bounds)) return FALSE;
    MapWindowPoints(NULL, dialog, (LPPOINT)&bounds, 2);
    typedef struct LanguageItem {
        WCHAR text[512];
        LPARAM data;
    } LanguageItem;
    LanguageItem *items = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, (SIZE_T)count * sizeof(*items));
    if (!items) return FALSE;
    BOOL copied = TRUE;
    for (int i = 0; i < count; ++i) {
        LRESULT length = SendMessageW(original, CB_GETLBTEXTLEN, (WPARAM)i, 0);
        items[i].data = SendMessageW(original, CB_GETITEMDATA, (WPARAM)i, 0);
        if (length < 1 || length >= 512 || items[i].data == CB_ERR
                || SendMessageW(original, CB_GETLBTEXT, (WPARAM)i, (LPARAM)items[i].text) != length) {
            copied = FALSE;
            break;
        }
    }
    if (!copied) {
        HeapFree(GetProcessHeap(), 0, items);
        return FALSE;
    }
    int selected = (int)SendMessageW(original, CB_GETCURSEL, 0, 0);
    HFONT font = (HFONT)SendMessageW(original, WM_GETFONT, 0, 0);
    HWND previous = GetWindow(original, GW_HWNDPREV);
    BOOL focused = GetFocus() == original;
    // LangDLL always addresses IDC_LANGUAGE with SendDlgItemMessage; it never
    // caches this HWND. Its item data is an owned pointer to an ID string,
    // not the integer LANGID: copy it opaquely, without freeing or changing it.
    // Preserve its exact order, locale, ID, native typeahead and accessible
    // strings. CBS_HASSTRINGS is required for the standard IAccessible object.
    LONG_PTR ownerStyle = (style & ~(LONG_PTR)(WS_VISIBLE | CBS_OWNERDRAWVARIABLE))
        | CBS_OWNERDRAWFIXED | CBS_HASSTRINGS;
    HWND combo = CreateWindowExW((DWORD)GetWindowLongPtrW(original, GWL_EXSTYLE), L"ComboBox", L"",
        (DWORD)ownerStyle, bounds.left, bounds.top, bounds.right - bounds.left,
        px(dialog, 34) + count * px(dialog, 30), dialog, NULL,
        (HINSTANCE)GetWindowLongPtrW(original, GWLP_HINSTANCE), NULL);
    if (!combo) {
        HeapFree(GetProcessHeap(), 0, items);
        return FALSE;
    }
    if (!SetPropW(combo, P_LANGUAGE_LIST, (HANDLE)1)) {
        DestroyWindow(combo);
        HeapFree(GetProcessHeap(), 0, items);
        return FALSE;
    }
    SendMessageW(combo, CB_SETLOCALE, (WPARAM)SendMessageW(original, CB_GETLOCALE, 0, 0), 0);
    SendMessageW(combo, WM_SETFONT, (WPARAM)font, FALSE);
    for (int i = 0; i < count; ++i) {
        // INSERTSTRING deliberately retains the original order, even if
        // LangDLL's resource has CBS_SORT. Keep the style for future changes.
        if (SendMessageW(combo, CB_INSERTSTRING, (WPARAM)i, (LPARAM)items[i].text) != i
                || SendMessageW(combo, CB_SETITEMDATA, (WPARAM)i, items[i].data) == CB_ERR) {
            copied = FALSE;
            break;
        }
    }
    HeapFree(GetProcessHeap(), 0, items);
    if (!copied) {
        RemovePropW(combo, P_LANGUAGE_LIST);
        DestroyWindow(combo);
        return FALSE;
    }
    SendMessageW(combo, CB_SETCURSEL, (WPARAM)selected, 0);
    SendMessageW(combo, CB_SETMINVISIBLE, (WPARAM)count, 0);
    themeWindow(combo);
    SendMessageW(combo, CB_SETITEMHEIGHT, 0, px(dialog, 30));
    SendMessageW(combo, CB_SETITEMHEIGHT, (WPARAM)-1, px(dialog, 26));
    SetWindowLongPtrW(original, GWLP_ID, 0);
    SetWindowLongPtrW(combo, GWLP_ID, id);
    if (GetDlgItem(dialog, id) != combo) {
        SetWindowLongPtrW(combo, GWLP_ID, 0);
        SetWindowLongPtrW(original, GWLP_ID, id);
        DestroyWindow(combo);
        return FALSE;
    }
    SetWindowPos(combo, previous ? previous : HWND_TOP, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    ShowWindow(original, SW_HIDE);
    DestroyWindow(original);
    COMBOBOXINFO info = {0};
    info.cbSize = sizeof(info);
    if (GetComboBoxInfo(combo, &info) && info.hwndList) {
        SetPropW(info.hwndList, P_LANGUAGE_POPUP, (HANDLE)1);
        SetWindowTheme(info.hwndList, L" ", L" ");
        themeWindow(info.hwndList);
    }
    if (style & WS_VISIBLE) ShowWindow(combo, SW_SHOW);
    if (focused) SetFocus(combo);
    return TRUE;
}

// LangDLL's dialog resource supplies hard-coded English buttons. Resolve the
// current accessible string, never the private item-data pointer or list order.
// The window title already identifies the product, including Development.
typedef struct LanguageCopy {
    LPCWSTR name, prompt, ok, cancel;
} LanguageCopy;
static const LanguageCopy languageCopies[] = {
    {L"Русский", L"Выбери язык установки и первого запуска.", L"ОК", L"Отмена"},
    {L"English", L"Choose a language for setup and the first launch.", L"OK", L"Cancel"},
    {L"Deutsch", L"Sprache für Installation und ersten Start wählen.", L"OK", L"Abbrechen"},
    {L"Español", L"Elige el idioma de instalación y del primer inicio.", L"Aceptar", L"Cancelar"},
    {L"Français", L"Choisis la langue de l’installation et du premier démarrage.", L"OK", L"Annuler"},
    {L"Português Brasileiro", L"Escolha o idioma da instalação e da primeira abertura.", L"OK", L"Cancelar"},
    {L"Polski", L"Wybierz język instalacji i pierwszego uruchomienia.", L"OK", L"Anuluj"},
    {L"中文(简体)", L"选择安装和首次启动时使用的语言。", L"确定", L"取消"},
    {L"日本語", L"インストールと初回起動時の言語を選んでください。", L"OK", L"キャンセル"},
    {L"العربية", L"اختر لغة التثبيت والتشغيل الأول.", L"موافق", L"إلغاء"},
};

static const LanguageCopy *languageCopy(HWND combo) {
    WCHAR name[512];
    LRESULT index = SendMessageW(combo, CB_GETCURSEL, 0, 0);
    if (index == CB_ERR) return NULL;
    LRESULT n = SendMessageW(combo, CB_GETLBTEXTLEN, index, 0);
    if (n < 1 || n >= 512 || SendMessageW(combo, CB_GETLBTEXT, index, (LPARAM)name) != n) return NULL;
    for (size_t i = 0; i < ARRAYSIZE(languageCopies); ++i)
        if (lstrcmpW(name, languageCopies[i].name) == 0) return &languageCopies[i];
    return NULL;
}

static void layoutLanguage(HWND dialog, BOOL resize, BOOL grow) {
    HWND combo = FindWindowExW(dialog, NULL, L"ComboBox", NULL);
    HWND ok = GetDlgItem(dialog, IDOK), cancel = GetDlgItem(dialog, IDCANCEL);
    if (!combo || !ok || !cancel) return;
    HWND label = NULL, icon = NULL;
    for (HWND item = GetWindow(dialog, GW_CHILD); item; item = GetWindow(item, GW_HWNDNEXT)) {
        if (!classIs(item, L"Static")) continue;
        if ((GetWindowLongPtrW(item, GWL_STYLE) & SS_TYPEMASK) == SS_ICON) icon = item;
        else label = item;
    }
    RECT client, field;
    if (!GetClientRect(dialog, &client) || !GetWindowRect(combo, &field)) return;
    int margin = px(dialog, 16), gap = px(dialog, 10), top = px(dialog, 12);
    int height = px(dialog, 32), bottom = px(dialog, 13), closed = field.bottom - field.top;
    if (icon) ShowWindow(icon, SW_HIDE);
    int targetWidth = max(client.right, px(dialog, 374));
    int maxCopy = targetWidth - margin * 2;
    int header = px(dialog, 25);
    // Size once for the longest localized copy, then keep the popup still
    // while navigating the language list with Up and Down.
    if (label && grow) {
        for (size_t i = 0; i < ARRAYSIZE(languageCopies); ++i) {
            SIZE bounds = measureCopy(label, languageCopies[i].prompt, maxCopy);
            header = max(header, bounds.cy + px(dialog, 4));
        }
    }
    int need = top + header + gap + closed + gap + height + bottom;
    UINT flags = SWP_NOZORDER | SWP_NOACTIVATE;
    if (grow) {
        // Fit to the tallest translated prompt and the native closed field.
        // WM_SIZE may synchronously re-enter, so it never grows the frame.
        int dx = max(0, targetWidth - client.right);
        int dy = need - client.bottom;
        RECT frame;
        if (GetWindowRect(dialog, &frame)) {
            RECT work = wizardWork(dialog);
            int h = frame.bottom - frame.top + dy;
            int strip = reserveHarbor(dialog, targetWidth, work.bottom - work.top - h);
            centerFrame(dialog, frame, frame.right - frame.left + dx, h + strip, work);
            if (!GetClientRect(dialog, &client)) return;
        }
    }
    top += (int)(INT_PTR)GetPropW(dialog, P_BANNER);
    int full = client.right - margin * 2;
    int buttonsY = client.bottom - bottom - height;
    int fieldY = buttonsY - gap - closed;
    if (full < gap + 2 || fieldY <= top + gap) return;
    const LanguageCopy *copy = languageCopy(combo);
    BOOL rtl = copy ? rtlText(copy->name) : FALSE;
    BOOL reverse = rtl != !!(GetWindowLongPtrW(dialog, GWL_EXSTYLE) & WS_EX_LAYOUTRTL);
    if (copy) {
        SetWindowTextW(ok, copy->ok);
        SetWindowTextW(cancel, copy->cancel);
        if (label) SetWindowTextW(label, copy->prompt);
    }
    int rowHeight = fieldY - gap - top;
    int room = full;
    if (room <= 0) return;
    WCHAR prompt[512] = {0};
    if (label) GetWindowTextW(label, prompt, ARRAYSIZE(prompt));
    SIZE measured = measureCopy(label, prompt, room);
    int labelWidth = measured.cx > 0 ? min(room, measured.cx + px(dialog, 2)) : room;
    int labelHeight = measured.cy > 0 ? min(rowHeight, measured.cy + px(dialog, 2)) : rowHeight;
    PromptLayout group = promptLayout(client.right, top, rowHeight, margin,
                                      labelWidth, labelHeight);
    if (label) {
        LONG_PTR style = GetWindowLongPtrW(label, GWL_STYLE);
        SetWindowLongPtrW(label, GWL_STYLE, (style & ~(LONG_PTR)(SS_TYPEMASK | SS_CENTERIMAGE))
                           | SS_CENTER | SS_NOPREFIX);
        LONG_PTR ex = GetWindowLongPtrW(label, GWL_EXSTYLE);
        SetWindowLongPtrW(label, GWL_EXSTYLE, rtl ? ex | WS_EX_RTLREADING : ex & ~(LONG_PTR)WS_EX_RTLREADING);
        SetWindowPos(label, NULL, group.labelX, group.labelY, group.labelWidth, labelHeight, flags);
        InvalidateRect(label, NULL, TRUE);
    }
    // Moving/resizing an expanded native combo may dismiss its popup. Changing
    // the selection itself needs only new captions and RTL footer placement.
    if (resize) {
        int count = (int)SendMessageW(combo, CB_GETCOUNT, 0, 0);
        if (count > 0 && count <= 64) {
            SetWindowPos(combo, NULL, margin, fieldY, full, closed + count * px(dialog, 30), flags);
            SendMessageW(combo, CB_SETDROPPEDWIDTH, (WPARAM)full, 0);
        }
    }
    int split = (full - gap) / 2;
    SetWindowPos(reverse ? cancel : ok, NULL, margin, buttonsY, split, height, flags);
    SetWindowPos(reverse ? ok : cancel, NULL, margin + split + gap, buttonsY, full - gap - split, height, flags);
    InvalidateRect(dialog, NULL, TRUE);
}

static LRESULT CALLBACK languageProc(HWND dialog, UINT msg, WPARAM wp, LPARAM lp,
                                     UINT_PTR subclass, DWORD_PTR data) {
    (void)data;
    if (msg == WM_NCDESTROY) RemoveWindowSubclass(dialog, languageProc, subclass);
    LRESULT result = DefSubclassProc(dialog, msg, wp, lp);
    if (msg == WM_SIZE || msg == WM_DPICHANGED) {
        if (msg == WM_DPICHANGED) {
            HWND combo = FindWindowExW(dialog, NULL, L"ComboBox", NULL);
            if (combo && GetPropW(combo, P_LANGUAGE_LIST)) {
                SendMessageW(combo, CB_SETITEMHEIGHT, 0, px(dialog, 30));
                SendMessageW(combo, CB_SETITEMHEIGHT, (WPARAM)-1, px(dialog, 26));
            }
        }
        layoutLanguage(dialog, TRUE, msg == WM_DPICHANGED);
    } else if (msg == WM_COMMAND && (HIWORD(wp) == CBN_SELCHANGE || HIWORD(wp) == CBN_CLOSEUP)
            && (HWND)lp == FindWindowExW(dialog, NULL, L"ComboBox", NULL)) {
        layoutLanguage(dialog, FALSE, FALSE);
    }
    return result;
}

static LRESULT CALLBACK activationHook(int code, WPARAM wparam, LPARAM lparam) {
    if (code == HCBT_ACTIVATE && classIs((HWND)wparam, L"#32770")) {
        HWND window = (HWND)wparam;
        if (messagePending) {
            HWND owner = messageOwner;
            messagePending = FALSE;
            messageOwner = NULL;
            if (GetWindow(window, GW_OWNER) == owner)
                SetPropW(window, P_MESSAGE, (HANDLE)1);
        }
        BOOL language = languagePending;
        languagePending = FALSE;
        if (language) {
            SetPropW(window, P_LANGUAGE, (HANDLE)1);
            setWindowIcons(window);
        }
        themeWindow(window);
        if (language && !highContrast) themeLanguageList(window);
        EnumChildWindows(window, themeChild, 0);
        if (language) {
            SetWindowSubclass(window, languageProc, BH_SUBCLASS, 0);
            layoutLanguage(window, TRUE, TRUE);
        } else if (GetPropW(window, P_MESSAGE) || GetPropW(window, P_WIZARD)) {
            centerCurrentFrame(window);
        }
        layoutWizard(window);
        RedrawWindow(window, NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
    }
    return CallNextHookEx(dialogHook, code, wparam, lparam);
}

static void initialize(int preference) {
    AcquireSRWLockExclusive(&hookLock);
    if (!backgroundBrush) {
        // Hold one coherent palette for this run, even across midnight.
        // Both wizards honour the saved choice, falling back to local time.
        POINT cursor;
        if (GetCursorPos(&cursor)) startupMonitor = MonitorFromPoint(cursor, MONITOR_DEFAULTTONEAREST);
        SYSTEMTIME now;
        GetLocalTime(&now);
        season = (preference >= 21 && preference <= 24) ? preference - 21 :
            ((now.wMonth >= 1 && now.wMonth <= 12) ? CALENDAR[now.wMonth - 1] : 0);
        HIGHCONTRASTW contrast = {sizeof(contrast), 0, NULL};
        if (SystemParametersInfoW(SPI_GETHIGHCONTRAST, sizeof(contrast), &contrast, 0))
            highContrast = (contrast.dwFlags & HCF_HIGHCONTRASTON) != 0;
        backgroundBrush = CreateSolidBrush(BH_BG);
        panelBrush = CreateSolidBrush(BH_PANEL);
    }
    // NSIS executes install sections on a worker thread, while its wizard uses
    // the GUI thread. Each thread needs its own hook for its own modal windows.
    if (!dialogHook && (!highContrast || languagePending)) {
        HookRegistration *registration = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*registration));
        if (registration) {
            dialogHook = SetWindowsHookExW(WH_CBT, activationHook, NULL, GetCurrentThreadId());
            if (dialogHook) {
                registration->hook = dialogHook;
                registration->next = hooks;
                hooks = registration;
            } else HeapFree(GetProcessHeap(), 0, registration);
        }
    }
    ReleaseSRWLockExclusive(&hookLock);
}

// Read the one selected icon from NSIS's private extraction directory.
// Window and taskbar choose independent images at the current system DPI.
EXPORT void WINAPI BlockHarborThemeIcon(LPCWSTR path, LPCWSTR strip) {
    if (!path || !*path || smallIcon || largeIcon) return;
    if (!highContrast && !harbor && strip && *strip)
        harbor = (HBITMAP)LoadImageW(NULL, strip, IMAGE_BITMAP, 0, 0, LR_LOADFROMFILE | LR_CREATEDIBSECTION);
    smallIcon = (HICON)LoadImageW(NULL, path, IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                                 GetSystemMetrics(SM_CYSMICON), LR_LOADFROMFILE);
    largeIcon = (HICON)LoadImageW(NULL, path, IMAGE_ICON, GetSystemMetrics(SM_CXICON),
                                 GetSystemMetrics(SM_CYICON), LR_LOADFROMFILE);
}

EXPORT int WINAPI BlockHarborThemeInit(HWND wizard, int preference) {
    initialize(preference == -1 ? wizardSeason() : preference);
    if (!wizard) return season;
    setWindowIcons(wizard);
    centerCurrentFrame(wizard);
    ShowWindow(GetDlgItem(wizard, 1039), SW_HIDE);
    ShowWindow(GetDlgItem(wizard, 1046), SW_HIDE);
    if (highContrast) return season;
    SetPropW(wizard, P_WIZARD, (HANDLE)1);
    themeWindow(wizard);
    EnumChildWindows(wizard, themeChild, 0);
    layoutWizard(wizard);
    RedrawWindow(wizard, NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
    return season;
}

// NSIS keeps its own MessageBox instruction, /SD defaults and result jumps.
// Arm only immediately before a visible call, and clear on its fallthrough.
// The thread-local hook consumes the mark before a Retry result can jump.
EXPORT void WINAPI BlockHarborThemePrepareMessage(HWND owner, BOOL enable) {
    if (enable) initialize(0);
    messagePending = enable && dialogHook && !highContrast;
    messageOwner = messagePending && owner ? GetAncestor(owner, GA_ROOT) : NULL;
}

// The mark is consumed only on this thread, after LangDLL has filled its
// native list. Silent installs, /LANG and /AUTOUPDATE never arm this hook.
EXPORT void WINAPI BlockHarborThemePrepareLanguage(BOOL enable) {
    // High contrast keeps stock painting while retaining localized captions.
    languagePending = enable;
    if (enable) initialize(0);
    if (!dialogHook) languagePending = FALSE;
}

EXPORT int WINAPI BlockHarborThemeMessage(HWND owner, LPCWSTR text, LPCWSTR title, UINT flags) {
    BlockHarborThemePrepareMessage(owner, TRUE);
    // A real MessageBox retains Narrator text, screen-reader roles, default
    // buttons, Escape and keyboard navigation. Our thread-only CBT hook applies
    // exactly the same control painting before the modal dialog becomes visible.
    int result = MessageBoxW(owner, text, title, flags);
    BlockHarborThemePrepareMessage(NULL, FALSE);
    return result;
}

static BOOL CALLBACK detachChild(HWND window, LPARAM parameter) {
    (void)parameter;
    HFONT font = (HFONT)RemovePropW(window, P_FONT);
    RemovePropW(window, P_KIND);
    RemovePropW(window, P_ROW);
    forgetList(window);
    RemovePropW(window, P_WIZARD);
    RemovePropW(window, P_BANNER);
    RemovePropW(window, P_CENTERED);
    RemovePropW(window, P_MESSAGE);
    RemovePropW(window, P_LANGUAGE);
    RemovePropW(window, P_LANGUAGE_LIST);
    RemovePropW(window, P_LANGUAGE_POPUP);
    RemovePropW(window, P_HOVER);
    RemoveWindowSubclass(window, controlProc, BH_SUBCLASS);
    if (font) {
        // GUI end is imminent. Leave a valid system-owned font selected while
        // NSIS destroys its last HWNDs and frees its own original resources.
        SendMessageW(window, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT), FALSE);
        DeleteObject(font);
    }
    return TRUE;
}

EXPORT void WINAPI BlockHarborThemeShutdown(HWND wizard) {
    // NSIS calls this only after its installation worker has completed, or on
    // an onInit/silent exit without a wizard. Never unload under a live callback.
    AcquireSRWLockExclusive(&hookLock);
    while (hooks) {
        HookRegistration *registration = hooks;
        hooks = registration->next;
        UnhookWindowsHookEx(registration->hook);
        HeapFree(GetProcessHeap(), 0, registration);
    }
    dialogHook = NULL;
    messagePending = FALSE;
    messageOwner = NULL;
    languagePending = FALSE;
    ReleaseSRWLockExclusive(&hookLock);
    if (IsWindow(wizard)) {
        EnumChildWindows(wizard, detachChild, 0);
        detachChild(wizard, 0);
        if (smallIcon && (HICON)SendMessageW(wizard, WM_GETICON, ICON_SMALL, 0) == smallIcon)
            SendMessageW(wizard, WM_SETICON, ICON_SMALL, 0);
        if (largeIcon && (HICON)SendMessageW(wizard, WM_GETICON, ICON_BIG, 0) == largeIcon)
            SendMessageW(wizard, WM_SETICON, ICON_BIG, 0);
    }
    if (harbor) DeleteObject(harbor);
    harbor = NULL;
    if (smallIcon) DestroyIcon(smallIcon);
    if (largeIcon) DestroyIcon(largeIcon);
    smallIcon = largeIcon = NULL;
    if (backgroundBrush) DeleteObject(backgroundBrush);
    if (panelBrush) DeleteObject(panelBrush);
    backgroundBrush = panelBrush = NULL;
}

