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
#include <windows.h>
#include <commctrl.h>
#include <uxtheme.h>
#include <dwmapi.h>
#include <stdint.h>

#define BH_BG RGB(16, 21, 22)
#define BH_PANEL RGB(25, 32, 33)
#define BH_BUTTON RGB(38, 48, 45)
#define BH_HOVER RGB(49, 63, 56)
#define BH_TEXT RGB(241, 243, 236)
#define BH_MUTED RGB(155, 169, 165)
#define BH_DISABLED RGB(101, 114, 107)
#define BH_EDGE RGB(67, 84, 74)
#define BH_ACCENT RGB(197, 244, 120)
#define BH_INK RGB(25, 37, 26)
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
static const WCHAR P_IMAGE[] = L"BlockHarbor.theme.image";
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
        COLORREF border = !enabled ? BH_EDGE : hovered ? BH_ACCENT : RGB(113, 133, 119);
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
        text.top = 0;
    } else {
        COLORREF fill = combo ? BH_PANEL : BH_BUTTON;
        if (enabled && hovered) fill = BH_HOVER;
        if (enabled && primary) fill = (state & BST_PUSHED) ? RGB(170, 216, 97) : hovered ? RGB(215, 255, 159) : BH_ACCENT;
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
    DrawTextW(target, caption, -1, &text, format);
    if ((check || radio) && GetFocus() == window && !(SendMessageW(window, WM_QUERYUISTATE, 0, 0) & UISF_HIDEFOCUS)) {
        RECT focus = text;
        InflateRect(&focus, -px(window, 2), -px(window, 2));
        SetTextColor(target, BH_MUTED);
        DrawFocusRect(target, &focus);
    }
    SelectObject(target, oldFont);
    if (saved) RestoreDC(target, saved);
}

static void paintImage(HWND window, HDC target) {
    HBITMAP bitmap = (HBITMAP)GetPropW(window, P_IMAGE);
    if (!bitmap) bitmap = (HBITMAP)SendMessageW(window, STM_GETIMAGE, IMAGE_BITMAP, 0);
    BITMAP info;
    RECT area;
    GetClientRect(window, &area);
    FillRect(target, &area, backgroundBrush);
    if (!bitmap || !GetObjectW(bitmap, sizeof(info), &info) || info.bmWidth <= 0 || info.bmHeight <= 0) return;
    HDC memory = CreateCompatibleDC(target);
    HGDIOBJ old = SelectObject(memory, bitmap);
    int width = area.right, height = MulDiv(width, info.bmHeight, info.bmWidth);
    if (height > area.bottom) {
        height = area.bottom;
        width = MulDiv(height, info.bmWidth, info.bmHeight);
    }
    int mode = SetStretchBltMode(target, HALFTONE);
    POINT oldOrigin;
    SetBrushOrgEx(target, 0, 0, &oldOrigin);
    StretchBlt(target, (area.right - width) / 2, (area.bottom - height) / 2, width, height, memory, 0, 0, info.bmWidth, info.bmHeight, SRCCOPY);
    SetBrushOrgEx(target, oldOrigin.x, oldOrigin.y, NULL);
    SetStretchBltMode(target, mode);
    SelectObject(memory, old);
    DeleteDC(memory);
}

static void paintFieldCorners(HWND window, HDC target) {
    /* Keep the actual Edit control responsible for text, selection, scrolling
     * and its caret. A window region only clips future drawing: it cannot
     * reliably repaint the old rectangular backing left by the dialog/group
     * behind an Edit. Paint the four corners explicitly, with the same smooth
     * radius as the buttons, after the native control has painted itself.
     */
    if (!target) return;
    RECT area;
    GetClientRect(window, &area);
    int width = area.right, height = area.bottom, radius = px(window, 7);
    if (width < radius * 2 || height < radius * 2) return;
    int saved = SaveDC(target);
    if (!saved) return;
    /* The native text margin is wider than the radius. Never copy over the
     * middle of the field, including selected text and the insertion caret.
     */
    ExcludeClipRect(target, radius, 0, width - radius, height);
    ExcludeClipRect(target, 0, radius, width, height - radius);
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
    SetStretchBltMode(target, HALFTONE);
    SetBrushOrgEx(target, 0, 0, NULL);
    StretchBlt(target, 0, 0, width, height, memory, 0, 0, width * BH_SCALE, height * BH_SCALE, SRCCOPY);
    SelectObject(memory, oldBitmap);
    DeleteObject(bitmap);
    DeleteDC(memory);
    RestoreDC(target, saved);
}

static void layoutWizard(HWND window) {
    if (!GetPropW(window, P_WIZARD)) return;
    RECT area;
    GetClientRect(window, &area);
    int width = px(window, 92), height = px(window, 28), gap = px(window, 10);
    int right = area.right - px(window, 16), top = area.bottom - px(window, 13) - height;
    LONG_PTR direction = GetWindowLongPtrW(window, GWL_EXSTYLE);
    BOOL manualRtl = (direction & WS_EX_RTLREADING) && !(direction & WS_EX_LAYOUTRTL);
    int left = px(window, 16);
    const int ids[] = {IDCANCEL, IDOK, 3};
    for (int i = 0; i < 3; ++i) {
        HWND button = GetDlgItem(window, ids[i]);
        if (button) SetWindowPos(button, NULL, manualRtl ? left : right - width,
            top, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
        right -= width + gap;
        left += width + gap;
    }
    const int hidden[] = {1028, 1256, 1035, 1045};
    for (int i = 0; i < 4; ++i) ShowWindow(GetDlgItem(window, hidden[i]), SW_HIDE);
}

static LRESULT CALLBACK controlProc(HWND window, UINT message, WPARAM wparam, LPARAM lparam, UINT_PTR subclass, DWORD_PTR data) {
    (void)subclass;
    (void)data;
    BOOL button = classIs(window, L"Button");
    BOOL edit = classIs(window, L"Edit");
    BOOL combo = classIs(window, L"ComboBox") && ((GetWindowLongPtrW(window, GWL_STYLE) & 3) == CBS_DROPDOWNLIST);
    BOOL picture = classIs(window, L"Static") && ((GetWindowLongPtrW(window, GWL_STYLE) & SS_TYPEMASK) == SS_BITMAP);
    BOOL messageDialog = GetPropW(window, P_MESSAGE) != NULL;
    if (edit && (message == WM_PAINT || message == WM_PRINTCLIENT)) {
        LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        BOOL suppliedDC = message == WM_PRINTCLIENT || wparam != 0;
        HDC dc = suppliedDC ? (HDC)wparam : GetDC(window);
        paintFieldCorners(window, dc);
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
    if ((button || combo || picture) && (message == WM_PAINT || message == WM_PRINTCLIENT)) {
        PAINTSTRUCT paint;
        HDC dc = message == WM_PAINT ? BeginPaint(window, &paint) : (HDC)wparam;
        if (picture) paintImage(window, dc);
        else paintButton(window, dc, combo);
        if (message == WM_PAINT) EndPaint(window, &paint);
        return 0;
    }
    if ((button || combo || picture) && message == WM_ERASEBKGND) return 1;
    switch (message) {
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
    case WM_SIZE:
    case WM_DPICHANGED:
    case WM_DPICHANGED_AFTERPARENT:
        layoutWizard(window);
        break;
    case WM_NCDESTROY: {
        HFONT font = (HFONT)RemovePropW(window, P_FONT);
        HBITMAP bitmap = (HBITMAP)RemovePropW(window, P_IMAGE);
        RemovePropW(window, P_WIZARD);
        RemovePropW(window, P_MESSAGE);
        RemovePropW(window, P_LANGUAGE);
        RemovePropW(window, P_LANGUAGE_LIST);
        RemovePropW(window, P_LANGUAGE_POPUP);
        RemovePropW(window, P_HOVER);
        RemoveWindowSubclass(window, controlProc, BH_SUBCLASS);
        LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        if (font) DeleteObject(font);
        if (bitmap) DeleteObject(bitmap);
        return result;
    }
    default:
        break;
    }
    LRESULT result = DefSubclassProc(window, message, wparam, lparam);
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

static void fitUninstallSummary(HWND window) {
    if (!classIs(window, L"Static") || GetDlgCtrlID(window) != 1006) return;
    HWND page = GetParent(window);
    HWND controls[] = {GetDlgItem(page, 1029), GetDlgItem(page, 1000)};
    if (!classIs(controls[0], L"Static") || !classIs(controls[1], L"Edit")
            || !(GetWindowLongPtrW(controls[1], GWL_STYLE) & ES_READONLY)) return;
    RECT area, pageArea, positions[2];
    if (!GetClientRect(window, &area) || !GetClientRect(page, &pageArea)) return;
    WCHAR text[2048];
    int length = GetWindowTextLengthW(window);
    if (length <= 0 || length >= 2048 || !GetWindowTextW(window, text, 2048)) return;
    HFONT font = (HFONT)SendMessageW(window, WM_GETFONT, 0, 0);
    if (!font) return;
    HDC dc = GetDC(window);
    if (!dc) return;
    HGDIOBJ previous = SelectObject(dc, font);
    if (!previous || previous == HGDI_ERROR) {
        ReleaseDC(window, dc);
        return;
    }
    RECT measured = {0, 0, area.right - area.left, 0};
    int height = DrawTextW(dc, text, -1, &measured, DT_CALCRECT | DT_WORDBREAK | DT_NOPREFIX);
    SelectObject(dc, previous);
    ReleaseDC(window, dc);
    if (!height) return;
    height += px(window, 4);
    int delta = height - (area.bottom - area.top);
    if (delta <= 0) return;
    for (int i = 0; i < 2; ++i) {
        if (!GetWindowRect(controls[i], &positions[i])) return;
        MapWindowPoints(NULL, page, (POINT *)&positions[i], 2);
        if (positions[i].bottom + delta > pageArea.bottom) return;
    }
    // MUI reserves only three text lines here. Measure with the real font in
    // this process; preserve readable size, path alignment and the footer.
    // Only grow, so repeated theme/page callbacks cannot move the row twice.
    if (!SetWindowPos(window, NULL, 0, 0, area.right - area.left, height,
            SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)) return;
    for (int i = 0; i < 2; ++i)
        SetWindowPos(controls[i], NULL, positions[i].left, positions[i].top + delta, 0, 0,
            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
}

static BOOL CALLBACK themeChild(HWND window, LPARAM parameter) {
    (void)parameter;
    themeWindow(window);
    return TRUE;
}

static void themeWindow(HWND window) {
    if (!window || highContrast) return;
    SetWindowSubclass(window, controlProc, BH_SUBCLASS, 0);
    smoothFont(window);
    fitUninstallSummary(window);
    if (classIs(window, L"#32770")) {
        BOOL dark = TRUE;
        DwmSetWindowAttribute(window, 20, &dark, sizeof(dark));
        COLORREF caption = BH_BG, text = BH_TEXT, border = BH_EDGE;
        DwmSetWindowAttribute(window, 35, &caption, sizeof(caption));
        DwmSetWindowAttribute(window, 36, &text, sizeof(text));
        DwmSetWindowAttribute(window, 34, &border, sizeof(border));
    }
    if (classIs(window, L"Button") || classIs(window, L"ComboBox"))
        SetWindowTheme(window, L" ", L" ");
    if (classIs(window, L"Static") && ((GetWindowLongPtrW(window, GWL_STYLE) & SS_TYPEMASK) == SS_ETCHEDHORZ))
        ShowWindow(window, SW_HIDE);
    if (classIs(window, L"Edit") || classIs(window, L"ListBox") || classIs(window, L"ComboBox")) {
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
        SetWindowTheme(window, L" ", L" ");
        SendMessageW(window, PBM_SETBARCOLOR, 0, BH_ACCENT);
        SendMessageW(window, PBM_SETBKCOLOR, 0, BH_PANEL);
    }
    if (classIs(window, WC_LISTVIEWW)) {
        ListView_SetBkColor(window, BH_BG);
        ListView_SetTextBkColor(window, BH_BG);
        ListView_SetTextColor(window, BH_TEXT);
    }
    if (classIs(window, WC_TREEVIEWW)) {
        TreeView_SetBkColor(window, BH_PANEL);
        TreeView_SetTextColor(window, BH_TEXT);
        TreeView_SetLineColor(window, BH_EDGE);
    }
}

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
    // The larger field keeps the launcher's spacing at the current DPI. Move
    // the real footer controls down by the same delta; never cover the label
    // or enlarge a hidden popup over the buttons in the closed state.
    RECT closed;
    if (GetWindowRect(combo, &closed)) {
        int delta = (closed.bottom - closed.top) - (bounds.bottom - bounds.top);
        if (delta > 0) {
            for (HWND child = GetWindow(dialog, GW_CHILD); child; child = GetWindow(child, GW_HWNDNEXT)) {
                RECT row;
                if (child == combo || !GetWindowRect(child, &row)) continue;
                MapWindowPoints(NULL, dialog, (LPPOINT)&row, 2);
                if (row.top >= bounds.bottom)
                    SetWindowPos(child, NULL, row.left, row.top + delta, 0, 0,
                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
            }
            RECT frame;
            if (GetWindowRect(dialog, &frame))
                SetWindowPos(dialog, NULL, 0, 0, frame.right - frame.left,
                    frame.bottom - frame.top + delta, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
        }
    }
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
        if (language) SetPropW(window, P_LANGUAGE, (HANDLE)1);
        themeWindow(window);
        if (language) themeLanguageList(window);
        EnumChildWindows(window, themeChild, 0);
        layoutWizard(window);
        RedrawWindow(window, NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
    }
    return CallNextHookEx(dialogHook, code, wparam, lparam);
}

static void initialize(void) {
    AcquireSRWLockExclusive(&hookLock);
    if (!backgroundBrush) {
        HIGHCONTRASTW contrast = {sizeof(contrast), 0, NULL};
        if (SystemParametersInfoW(SPI_GETHIGHCONTRAST, sizeof(contrast), &contrast, 0))
            highContrast = (contrast.dwFlags & HCF_HIGHCONTRASTON) != 0;
        backgroundBrush = CreateSolidBrush(BH_BG);
        panelBrush = CreateSolidBrush(BH_PANEL);
    }
    // NSIS executes install sections on a worker thread, while its wizard uses
    // the GUI thread. Each thread needs its own hook for its own modal windows.
    if (!dialogHook && !highContrast) {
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

EXPORT void WINAPI BlockHarborThemeInit(HWND wizard) {
    initialize();
    if (!wizard || highContrast) return;
    SetPropW(wizard, P_WIZARD, (HANDLE)1);
    themeWindow(wizard);
    EnumChildWindows(wizard, themeChild, 0);
    layoutWizard(wizard);
    RedrawWindow(wizard, NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
}

// NSIS keeps its own MessageBox instruction, /SD defaults and result jumps.
// Arm only immediately before a visible call, and clear on its fallthrough.
// The thread-local hook consumes the mark before a Retry result can jump.
EXPORT void WINAPI BlockHarborThemePrepareMessage(HWND owner, BOOL enable) {
    if (enable) initialize();
    messagePending = enable && dialogHook && !highContrast;
    messageOwner = messagePending && owner ? GetAncestor(owner, GA_ROOT) : NULL;
}

// The mark is consumed only on this thread, after LangDLL has filled its
// native list. Silent installs, /LANG and /AUTOUPDATE never arm this hook.
EXPORT void WINAPI BlockHarborThemePrepareLanguage(BOOL enable) {
    if (enable) initialize();
    languagePending = enable && dialogHook && !highContrast;
}

/* NSIS may already have resized its own BMP with COLORONCOLOR. Keep a private
 * original for the custom Static painter, then resize once with HALFTONE.
 * The original is released on the native control's WM_NCDESTROY.
 */
EXPORT void WINAPI BlockHarborThemeImage(HWND control, LPCWSTR filename) {
    if (!IsWindow(control) || !classIs(control, L"Static")
            || (GetWindowLongPtrW(control, GWL_STYLE) & SS_TYPEMASK) != SS_BITMAP
            || highContrast || !filename || !*filename) return;
    HBITMAP bitmap = (HBITMAP)LoadImageW(NULL, filename, IMAGE_BITMAP, 0, 0, LR_LOADFROMFILE | LR_CREATEDIBSECTION);
    if (!bitmap) return;
    HBITMAP previous = (HBITMAP)RemovePropW(control, P_IMAGE);
    SetPropW(control, P_IMAGE, bitmap);
    if (previous) DeleteObject(previous);
    themeWindow(control);
    InvalidateRect(control, NULL, FALSE);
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
    HBITMAP bitmap = (HBITMAP)RemovePropW(window, P_IMAGE);
    RemovePropW(window, P_WIZARD);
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
    if (bitmap) DeleteObject(bitmap);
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
    }
    if (backgroundBrush) DeleteObject(backgroundBrush);
    if (panelBrush) DeleteObject(panelBrush);
    backgroundBrush = panelBrush = NULL;
}

static BOOL parseProcessID(LPCWSTR text, DWORD *value) {
    *value = 0;
    if (!text || !*text) return TRUE;
    for (const WCHAR *p = text; *p; ++p) {
        if (*p < L'0' || *p > L'9') return FALSE;
        uint64_t next = (uint64_t)*value * 10 + (DWORD)(*p - L'0');
        if (next > MAXDWORD) return FALSE;
        *value = (DWORD)next;
    }
    return *value != 0;
}

/* Optional in-app handoff only waits. It cannot end a process, choose deletion
 * scope, bypass RequireClosed or release any cleanup lock. A single timeout
 * covers both Python and its bootstrap parent, including invalid/stale PIDs.
 */
EXPORT int WINAPI BlockHarborWaitForExit(LPCWSTR launcher, LPCWSTR bootstrap) {
    DWORD pids[2];
    if (!parseProcessID(launcher, &pids[0]) || !parseProcessID(bootstrap, &pids[1])) return 1;
    HANDLE processes[2];
    DWORD count = 0;
    int result = 0;
    for (int i = 0; i < 2; ++i) {
        if (!pids[i] || (i == 1 && pids[0] == pids[1])) continue;
        HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, pids[i]);
        if (!process) {
            if (GetLastError() == ERROR_INVALID_PARAMETER) continue; // already exited
            result = 2;
            break;
        }
        processes[count++] = process;
    }
    if (!result && count) {
        DWORD waited = WaitForMultipleObjects(count, processes, TRUE, 30000);
        if (waited == WAIT_TIMEOUT) result = 3;
        else if (waited != WAIT_OBJECT_0) result = 2;
    }
    for (DWORD i = 0; i < count; ++i) CloseHandle(processes[i]);
    return result;
}

BOOL WINAPI DllMain(HINSTANCE module, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) DisableThreadLibraryCalls(module);
    return TRUE;
}
