/* Folder picker for the NSIS directory page. The path edit and NSIS still
 * own validation. No shell extensions, current-directory changes or writes.
 * Included in theme.c so the modal window shares its controls and lifetime. */
#include <wchar.h>

enum {
    BH_PATH = 2110, BH_UP, BH_DRIVES, BH_QUERY, BH_FOLDERS, BH_SCROLL, BH_TARGET, BH_HINT
};
#define BH_FOLDER_SUBCLASS 0x42484644u
#define BH_FOLDER_LIMIT 1024

typedef struct {
    HWND wizard, edit;
    WCHAR product[96], title[128], search[128], drives[64], up[64], choose[64], cancel[64];
    WCHAR empty[128], unavailable[128];
} FolderStrings;

typedef struct {
    const FolderStrings *strings;
    HWND list, rail, filter;
    WCHAR current[BH_FOLDER_LIMIT], destination[BH_FOLDER_LIMIT];
    int rowHeight, grip, wheel;
    BOOL dragging, changing;
    HANDLE scan;
} FolderView;

static BOOL folderJoin(WCHAR *result, LPCWSTR parent, LPCWSTR name) {
    size_t length = wcslen(parent);
    BOOL slash = length && parent[length-1] != L'\\';
    if (length + slash + wcslen(name) >= BH_FOLDER_LIMIT) return FALSE;
    wcscpy(result, parent);
    if (slash) wcscat(result, L"\\");
    wcscat(result, name);
    return TRUE;
}

static BOOL folderParent(WCHAR *path) {
    if (wcslen(path) <= 3) return FALSE;
    WCHAR *end = wcsrchr(path, L'\\');
    if (!end || end < path + 2) return FALSE;
    end[end == path + 2 ? 1 : 0] = 0;
    return TRUE;
}

static BOOL folderLocal(LPCWSTR path) {
    if (!((path[0] >= L'A' && path[0] <= L'Z') || (path[0] >= L'a' && path[0] <= L'z'))
            || path[1] != L':' || path[2] != L'\\') return FALSE;
    WCHAR root[] = {path[0], L':', L'\\', 0};
    UINT kind = GetDriveTypeW(root);
    return kind == DRIVE_FIXED || kind == DRIVE_REMOVABLE || kind == DRIVE_RAMDISK;
}

static BOOL folderExists(LPCWSTR path) {
    DWORD attributes = GetFileAttributesW(path);
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY)
            && !(attributes & FILE_ATTRIBUTE_REPARSE_POINT);
}

/* The list is a real single-select list box. Preserve its keyboard and
 * accessibility behavior; derive the themed thumb from its actual top row. */
static int folderRange(FolderView *view, int *top, int *thumb) {
    RECT rect;
    GetClientRect(view->list, &rect);
    int count = (int)SendMessageW(view->list, LB_GETCOUNT, 0, 0);
    int visible = max(1, (int)rect.bottom / view->rowHeight);
    int range = max(0, count - visible);
    *thumb = range ? min(rect.bottom, max(px(view->list, 24), MulDiv(rect.bottom, visible, count))) : 0;
    int first = (int)SendMessageW(view->list, LB_GETTOPINDEX, 0, 0);
    *top = range ? MulDiv(min(first, range), rect.bottom - *thumb, range) : 0;
    return range;
}

static LRESULT CALLBACK folderScrollProc(HWND window, UINT msg, WPARAM wp, LPARAM lp, UINT_PTR id, DWORD_PTR data) {
    FolderView *view = (FolderView *)data;
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(window, folderScrollProc, id);
        return DefSubclassProc(window, msg, wp, lp);
    }
    if (msg == WM_MOUSEWHEEL) {
        view->wheel += GET_WHEEL_DELTA_WPARAM(wp);
        int lines = view->wheel / WHEEL_DELTA;
        view->wheel %= WHEEL_DELTA;
        int top, thumb, range = folderRange(view, &top, &thumb);
        int first = (int)SendMessageW(view->list, LB_GETTOPINDEX, 0, 0);
        SendMessageW(view->list, LB_SETTOPINDEX, max(0, min(range, first - lines * 3)), 0);
        InvalidateRect(view->rail, NULL, FALSE);
        return 0;
    }
    if (window == view->rail) {
        if (msg == WM_ERASEBKGND) return 1;
        if (msg == WM_CAPTURECHANGED || msg == WM_LBUTTONUP) {
            view->dragging = FALSE;
            if (GetCapture() == window) ReleaseCapture();
            InvalidateRect(window, NULL, FALSE);
            return 0;
        }
        // Do not query the sibling list on unrelated messages or during teardown.
        if (msg != WM_PAINT && msg != WM_LBUTTONDOWN && !(msg == WM_MOUSEMOVE && view->dragging))
            return DefSubclassProc(window, msg, wp, lp);
        RECT area;
        GetClientRect(window, &area);
        int top, thumb, range = folderRange(view, &top, &thumb);
        if (msg == WM_PAINT) {
            PAINTSTRUCT paint;
            HDC dc = BeginPaint(window, &paint);
            FillRect(dc, &area, panelBrush);
            if (range) {
                HBRUSH fill = CreateSolidBrush(view->dragging ? BH_ACCENT : BH_MUTED);
                HGDIOBJ brush = SelectObject(dc, fill), pen = SelectObject(dc, GetStockObject(NULL_PEN));
                int gap = px(window, 4), diameter = area.right - gap * 2;
                RoundRect(dc, gap, top, area.right - gap, top + thumb, diameter, diameter);
                SelectObject(dc, pen);
                SelectObject(dc, brush);
                DeleteObject(fill);
            }
            EndPaint(window, &paint);
            return 0;
        }
        if (range && area.bottom > thumb) {
            int y = (short)HIWORD(lp);
            if (msg == WM_LBUTTONDOWN) {
                view->grip = y >= top && y < top + thumb ? y - top : thumb / 2;
                view->dragging = TRUE;
                SetCapture(window);
            }
            int span = area.bottom - thumb;
            int first = MulDiv(max(0, min(span, y - view->grip)), range, span);
            SendMessageW(view->list, LB_SETTOPINDEX, first, 0);
            InvalidateRect(window, NULL, FALSE);
            return 0;
        }
    }
    LRESULT result = DefSubclassProc(window, msg, wp, lp);
    if (window == view->list && (msg == WM_KEYDOWN || msg == WM_CHAR || msg == WM_VSCROLL ||
            msg == LB_SETTOPINDEX || msg == LB_SETCURSEL || msg == WM_LBUTTONUP))
        InvalidateRect(view->rail, NULL, FALSE);
    return result;
}

static BOOL selectedFolder(FolderView *view, WCHAR *path) {
    HWND list = view->list;
    int index = (int)SendMessageW(list, LB_GETCURSEL, 0, 0);
    if (index == LB_ERR) {
        if (!view->current[0] || GetWindowTextLengthW(view->filter)) return FALSE;
        wcscpy(path, view->current);
        return TRUE;
    }
    WCHAR name[MAX_PATH];
    LRESULT length = SendMessageW(list, LB_GETTEXTLEN, index, 0);
    if (length <= 0 || length >= MAX_PATH || SendMessageW(list, LB_GETTEXT, index, (LPARAM)name) == LB_ERR)
        return FALSE;
    return folderJoin(path, view->current, name);
}

static void updateFolderTarget(HWND dialog, FolderView *view) {
    WCHAR target[BH_FOLDER_LIMIT];
    const FolderStrings *s = view->strings;
    BOOL valid = selectedFolder(view, target);
    if (valid) {
        LPCWSTR leaf = wcsrchr(target, L'\\');
        valid = folderJoin(view->destination, target, leaf && !lstrcmpiW(leaf + 1, s->product) ? L"" : s->product);
        size_t len = wcslen(view->destination);
        if (len > 3 && view->destination[len - 1] == L'\\') view->destination[len - 1] = 0;
    }
    if (!valid) view->destination[0] = 0;
    EnableWindow(GetDlgItem(dialog, IDOK), valid);
    SetDlgItemTextW(dialog, BH_TARGET, valid ? view->destination : s->empty);
    if (view->rail) InvalidateRect(view->rail, NULL, FALSE);
}

static void stopFolderScan(HWND dialog, FolderView *view) {
    KillTimer(dialog, 1);
    if (view->scan != INVALID_HANDLE_VALUE) FindClose(view->scan);
    view->scan = INVALID_HANDLE_VALUE;
}

static BOOL folderMatch(LPCWSTR name, LPCWSTR query) {
    return !*query || FindStringOrdinal(FIND_FROMSTART, name, -1, query, -1, TRUE) >= 0;
}

static void readFolders(HWND dialog, FolderView *view, BOOL restart) {
    WCHAR filter[MAX_PATH];
    GetWindowTextW(view->filter, filter, MAX_PATH);
    HWND list = view->list;
    if (restart) {
        stopFolderScan(dialog, view);
        SendMessageW(list, LB_RESETCONTENT, 0, 0);
        SetDlgItemTextW(dialog, BH_PATH, view->current[0] ? view->current : view->strings->drives);
        EnableWindow(GetDlgItem(dialog, BH_UP), !!view->current[0]);
    }
    WIN32_FIND_DATAW item;
    if (!view->current[0]) {
        DWORD drives = GetLogicalDrives();
        for (int i = 0; i < 26; ++i) {
            WCHAR root[] = {(WCHAR)(L'A' + i), L':', L'\\', 0};
            if ((drives & (1u << i)) && folderLocal(root) && folderMatch(root, filter))
                SendMessageW(list, LB_ADDSTRING, 0, (LPARAM)root);
        }
    } else {
        BOOL more;
        if (restart) {
            WCHAR pattern[BH_FOLDER_LIMIT];
            if (folderJoin(pattern, view->current, L"*"))
                view->scan = FindFirstFileExW(pattern, FindExInfoBasic, &item, FindExSearchNameMatch, NULL, 0);
            more = view->scan != INVALID_HANDLE_VALUE;
        } else {
            if (view->scan == INVALID_HANDLE_VALUE) return;
            more = FindNextFileW(view->scan, &item);
        }
        // Never recurse into subfolders. Yield between batches on large directories.
        int count = 0;
        while (more) {
            if ((item.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
                    && !(item.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_SYSTEM))
                    && wcscmp(item.cFileName, L".") && wcscmp(item.cFileName, L"..")
                    && folderMatch(item.cFileName, filter))
                SendMessageW(list, LB_ADDSTRING, 0, (LPARAM)item.cFileName);
            if (++count == 128 && SetTimer(dialog, 1, 16, NULL)) break;
            more = FindNextFileW(view->scan, &item);
        }
        if (!more) stopFolderScan(dialog, view);
    }
    if (*filter && SendMessageW(list, LB_GETCURSEL, 0, 0) == LB_ERR
            && SendMessageW(list, LB_GETCOUNT, 0, 0) > 0)
        SendMessageW(list, LB_SETCURSEL, 0, 0);
    updateFolderTarget(dialog, view);
}

static void visitFolder(HWND dialog, FolderView *view, LPCWSTR path) {
    if (path[0] && !folderExists(path)) {
        SetDlgItemTextW(dialog, BH_TARGET, view->strings->unavailable);
        return;
    }
    wcscpy(view->current, path);
    view->changing = TRUE;
    SetWindowTextW(view->filter, L"");
    view->changing = FALSE;
    readFolders(dialog, view, TRUE);
}

static void drawFolder(const DRAWITEMSTRUCT *item) {
    if (item->itemID == (UINT)-1) return;
    HWND list = item->hwndItem;
    WCHAR name[MAX_PATH];
    LRESULT len = SendMessageW(list, LB_GETTEXTLEN, item->itemID, 0);
    if (len <= 0 || len >= MAX_PATH || SendMessageW(list, LB_GETTEXT, item->itemID, (LPARAM)name) == LB_ERR) return;
    HDC dc = item->hDC;
    RECT label = item->rcItem;
    BOOL selected = (item->itemState & ODS_SELECTED) != 0;
    FillRect(dc, &label, panelBrush);
    if (selected) {
        HBRUSH fill = CreateSolidBrush(BH_HOVER);
        HGDIOBJ brush = SelectObject(dc, fill), pen = SelectObject(dc, GetStockObject(NULL_PEN));
        int diameter = px(list, 12);
        RoundRect(dc, label.left + 2, label.top + 1, label.right - 2, label.bottom - 1, diameter, diameter);
        SelectObject(dc, pen);
        SelectObject(dc, brush);
        DeleteObject(fill);
    }
    InflateRect(&label, -px(list, 12), 0);
    SetBkMode(dc, TRANSPARENT);
    SetTextColor(dc, selected ? BH_ACCENT : BH_TEXT);
    DrawTextW(dc, name, -1, &label, DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | DT_NOPREFIX | textDirection(list, dc, name));
    if ((item->itemState & ODS_FOCUS) && !(item->itemState & ODS_NOFOCUSRECT)) DrawFocusRect(dc, &label);
}

static HWND folderControl(HWND owner, int id, LPCWSTR type, LPCWSTR text, DWORD style,
                          int x, int y, int w, int h) {
    const FolderView *view = (const FolderView *)GetWindowLongPtrW(owner, DWLP_USER);
    HWND child = CreateWindowExW(0, type, text, WS_CHILD | WS_VISIBLE | style, x, y, w, h, owner,
                               (HMENU)(INT_PTR)id, GetModuleHandleW(NULL), NULL);
    // Empty dialog templates lack DS_SETFONT. Inherit the wizard's real font
    // directly instead of the default bitmap font returned by that template.
    SendMessageW(child, WM_SETFONT, SendMessageW(view->strings->edit, WM_GETFONT, 0, 0), FALSE);
    themeWindow(child);
    return child;
}

static BOOL setupFolders(HWND dialog, FolderView *view) {
    const FolderStrings *s = view->strings;
    RECT parent, work, bounds = {0};
    MONITORINFO info = {0};
    info.cbSize = sizeof(info);
    GetWindowRect(s->wizard, &parent);
    if (!GetMonitorInfoW(MonitorFromWindow(s->wizard, MONITOR_DEFAULTTONEAREST), &info)) return FALSE;
    work = info.rcWork;
    int margin = px(dialog, 16), gap = px(dialog, 8), button = px(dialog, 34), lineHeight = px(dialog, 23);
    int width = min(px(dialog, 556), (int)(work.right - work.left) - 2 * margin);
    int height = min(px(dialog, 474), (int)(work.bottom - work.top) - px(dialog, 72));
    if (width < px(dialog, 350) || height < px(dialog, 290)) return FALSE;
    bounds.right = width;
    bounds.bottom = height;
    AdjustWindowRectEx(&bounds, (DWORD)GetWindowLongPtrW(dialog, GWL_STYLE), FALSE,
                      (DWORD)GetWindowLongPtrW(dialog, GWL_EXSTYLE));
    int w = bounds.right - bounds.left, h = bounds.bottom - bounds.top;
    int x = max(work.left, min(work.right - w, (parent.left + parent.right - w) / 2));
    int y = max(work.top, min(work.bottom - h, (parent.top + parent.bottom - h) / 2));
    SetWindowPos(dialog, NULL, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE);
    SetWindowTextW(dialog, s->title);
    SendMessageW(dialog, WM_SETFONT, SendMessageW(s->edit, WM_GETFONT, 0, 0), FALSE);
    themeWindow(dialog);
    GetClientRect(dialog, &bounds);
    width = bounds.right - 2 * margin;
    height = bounds.bottom;
    int nav = min(px(dialog, 108), width / 4), footer = height - margin - button;
    int top = margin + button + gap, listY = top + lineHeight + button + gap;
    int listH = footer - lineHeight - 2*gap - listY, rail = highContrast ? 0 : px(dialog, 16);
    int half = (width - gap) / 2;
    view->rowHeight = px(dialog, 29);
    folderControl(dialog, BH_DRIVES, L"Button", s->drives, WS_TABSTOP, margin, margin, nav, button);
    folderControl(dialog, BH_UP, L"Button", s->up, WS_TABSTOP, margin + gap + nav, margin, nav, button);
    folderControl(dialog, BH_PATH, L"Static", L"", SS_CENTERIMAGE | SS_PATHELLIPSIS | SS_NOPREFIX,
                  margin + 2 * (nav + gap), margin, width - 2 * (nav + gap), button);
    folderControl(dialog, BH_HINT, L"Static", s->search, SS_NOPREFIX, margin, top, width, lineHeight);
    // A single-line Edit aligns text to the top of the client rectangle.
    // Fit it to the same line box as the wizard and center it in the row.
    int queryHeight = lineHeight;
    view->filter = folderControl(dialog, BH_QUERY, L"Edit", L"", WS_TABSTOP | ES_AUTOHSCROLL |
                                 (highContrast ? WS_BORDER : 0), margin, top + lineHeight + (button - queryHeight) / 2,
                                 width, queryHeight);
    SendMessageW(view->filter, EM_SETLIMITTEXT, MAX_PATH - 1, 0);
    DWORD listStyle = WS_TABSTOP | LBS_NOTIFY | LBS_SORT | LBS_NOINTEGRALHEIGHT | LBS_HASSTRINGS;
    listStyle |= highContrast ? WS_BORDER | WS_VSCROLL : LBS_OWNERDRAWFIXED;
    view->list = folderControl(dialog, BH_FOLDERS, L"ListBox", L"", listStyle, margin, listY, width - rail, listH);
    if (!highContrast) {
        SendMessageW(view->list, LB_SETITEMHEIGHT, 0, view->rowHeight);
        view->rail = folderControl(dialog, BH_SCROLL, L"Static", L"", SS_NOTIFY, margin + width - rail, listY, rail, listH);
        if (!view->rail || !SetWindowSubclass(view->rail, folderScrollProc, BH_FOLDER_SUBCLASS, (DWORD_PTR)view)
                || !SetWindowSubclass(view->list, folderScrollProc, BH_FOLDER_SUBCLASS, (DWORD_PTR)view)) return FALSE;
    }
    folderControl(dialog, BH_TARGET, L"Static", L"", SS_CENTERIMAGE | SS_PATHELLIPSIS | SS_NOPREFIX,
                  margin, footer - gap - lineHeight, width, lineHeight);
    HWND cancel = folderControl(dialog, IDCANCEL, L"Button", s->cancel, WS_TABSTOP, margin, footer, half, button);
    HWND ok = folderControl(dialog, IDOK, L"Button", s->choose, WS_TABSTOP | BS_DEFPUSHBUTTON,
                            margin + half + gap, footer, width - half - gap, button);
    if (!view->list || !view->filter || !cancel || !ok) return FALSE;
    SendMessageW(dialog, DM_SETDEFID, IDOK, 0);
    if (GetWindowTextLengthW(s->edit) < BH_FOLDER_LIMIT)
        GetWindowTextW(s->edit, view->current, BH_FOLDER_LIMIT);
    if (!folderLocal(view->current) || wcspbrk(view->current + 2, L"*?:/")) view->current[0] = 0;
    while (view->current[0] && !folderExists(view->current)) {
        if (!folderParent(view->current)) view->current[0] = 0;
    }
    readFolders(dialog, view, TRUE);
    SetFocus(view->filter);
    return TRUE;
}

static INT_PTR CALLBACK folderDialog(HWND dialog, UINT msg, WPARAM wp, LPARAM lp) {
    FolderView *view = (FolderView *)GetWindowLongPtrW(dialog, DWLP_USER);
    if (msg == WM_INITDIALOG) {
        view = (FolderView *)lp;
        SetWindowLongPtrW(dialog, DWLP_USER, lp);
        if (!setupFolders(dialog, view)) EndDialog(dialog, -1);
        return FALSE; // setupFolders chose the initial focus.
    }
    if (!view) return FALSE;
    switch (msg) {
    case WM_DESTROY:
        stopFolderScan(dialog, view);
        break;
    case WM_MEASUREITEM:
        if (wp == BH_FOLDERS) {
            ((MEASUREITEMSTRUCT *)lp)->itemHeight = (UINT)view->rowHeight;
            return TRUE;
        }
        break;
    case WM_DRAWITEM:
        if (wp == BH_FOLDERS) {
            drawFolder((const DRAWITEMSTRUCT *)lp);
            return TRUE;
        }
        break;
    case WM_TIMER:
        if (wp == 1) readFolders(dialog, view, FALSE);
        return TRUE;
    case WM_COMMAND:
        switch (LOWORD(wp)) {
        case BH_QUERY:
            if (HIWORD(wp) == EN_CHANGE && !view->changing && view->list) readFolders(dialog, view, TRUE);
            break;
        case BH_DRIVES:
            visitFolder(dialog, view, L"");
            break;
        case BH_UP: {
            WCHAR path[BH_FOLDER_LIMIT];
            wcscpy(path, view->current);
            visitFolder(dialog, view, folderParent(path) ? path : L"");
            break;
        }
        case BH_FOLDERS:
            if (HIWORD(wp) == LBN_SELCHANGE) updateFolderTarget(dialog, view);
            if (HIWORD(wp) == LBN_DBLCLK) {
                WCHAR path[BH_FOLDER_LIMIT];
                if (selectedFolder(view, path)) visitFolder(dialog, view, path);
            }
            break;
        case IDOK: {
            WCHAR path[BH_FOLDER_LIMIT];
            if (!view->destination[0] || !selectedFolder(view, path) || !folderExists(path)) {
                SetDlgItemTextW(dialog, BH_TARGET, view->strings->unavailable);
                break;
            }
            EndDialog(dialog, IDOK);
            break;
        }
        case IDCANCEL:
            EndDialog(dialog, IDCANCEL);
            break;
        default: return FALSE;
        }
        return TRUE;
    }
    return FALSE;
}

static LRESULT CALLBACK folderPage(HWND page, UINT msg, WPARAM wp, LPARAM lp, UINT_PTR id, DWORD_PTR data) {
    FolderStrings *strings = (FolderStrings *)data;
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(page, folderPage, id);
        HeapFree(GetProcessHeap(), 0, strings);
    } else if (msg == WM_COMMAND && LOWORD(wp) == 1001 && HIWORD(wp) == BN_CLICKED
               && (HWND)lp == GetDlgItem(page, 1001)) {
        // Empty standard dialog template. Native child HWNDs are laid out in
        // device pixels after the monitor, font and language are known.
        struct {
            DLGTEMPLATE dialog;
            WORD menu, className, title;
        } layout = {0};
        layout.dialog.style = WS_POPUP | WS_CAPTION | WS_SYSMENU | DS_MODALFRAME | DS_NOIDLEMSG;
        if (rtlText(strings->title)) layout.dialog.dwExtendedStyle = WS_EX_LAYOUTRTL | WS_EX_RTLREADING;
        FolderView view = {0};
        view.strings = strings;
        view.scan = INVALID_HANDLE_VALUE;
        INT_PTR chosen = DialogBoxIndirectParamW(GetModuleHandleW(NULL), &layout.dialog, strings->wizard,
                                                 folderDialog, (LPARAM)&view);
        if (chosen == IDOK) SetWindowTextW(strings->edit, view.destination);
        if (chosen != -1) return 0;
        // Leave the original NSIS browser available on native creation failure.
    }
    return DefSubclassProc(page, msg, wp, lp);
}

EXPORT void WINAPI BlockHarborThemeFolders(HWND wizard, LPCWSTR product, LPCWSTR title, LPCWSTR search,
                                              LPCWSTR drives, LPCWSTR up, LPCWSTR choose, LPCWSTR cancel,
                                              LPCWSTR empty, LPCWSTR unavailable) {
    HWND page = NULL;
    while ((page = FindWindowExW(wizard, page, L"#32770", NULL)) != NULL) {
        HWND edit = GetDlgItem(page, 1019);
        if (!classIs(edit, L"Edit") || !classIs(GetDlgItem(page, 1001), L"Button")) continue;
        DWORD_PTR previous;
        if (GetWindowSubclass(page, folderPage, BH_FOLDER_SUBCLASS, &previous)) return;
        FolderStrings *strings = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(*strings));
        if (!strings) return;
        strings->wizard = wizard;
        strings->edit = edit;
        // System::Call owns the temporary arguments. Retain only bounded copies.
#define FOLDER_LABEL(field) lstrcpynW(strings->field, field, ARRAYSIZE(strings->field))
        FOLDER_LABEL(product);
        FOLDER_LABEL(title);
        FOLDER_LABEL(search);
        FOLDER_LABEL(drives);
        FOLDER_LABEL(up);
        FOLDER_LABEL(choose);
        FOLDER_LABEL(cancel);
        FOLDER_LABEL(empty);
        FOLDER_LABEL(unavailable);
#undef FOLDER_LABEL
        if (!SetWindowSubclass(page, folderPage, BH_FOLDER_SUBCLASS, (DWORD_PTR)strings))
            HeapFree(GetProcessHeap(), 0, strings);
        return;
    }
}
