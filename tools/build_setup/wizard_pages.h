/* All pages use the same parent, header and actions. NSIS's 1018 is a
 * sizing template, not the current content height. A short page should
 * reserve just as much room as its labels and controls need. */
#pragma once

static const WCHAR P_KIND[] = L"BlockHarbor.theme.kind";
static const WCHAR P_ROW[] = L"BlockHarbor.theme.row";
enum { MESSAGE_PAGE = 1, SHORTCUTS = 2, REMOVE_OPTIONS = 4 };
enum { WM_BH_RELAYOUT = WM_APP + 0x4ab };
static _Thread_local BOOL inLayout;

static void layoutWizard(HWND window);
static void layoutDetails(HWND page, HWND list, int y, int width, int height, BOOL expanded);

static HBITMAP harbor;
static HMONITOR startupMonitor;
static const WCHAR P_BANNER[] = L"BlockHarbor.theme.banner";
static const WCHAR P_CENTERED[] = L"BlockHarbor.theme.centered";

/* LangDLL and the first wizard frame must use the same display, even if
 * Windows chose two different default coordinates for these dialogs. Once
 * moved by hand, follow the wizard onto its new monitor. */
static RECT wizardWork(HWND dialog) {
    MONITORINFO info = { .cbSize = sizeof(info) };
    HWND owner = GetWindow(dialog, GW_OWNER);
    HMONITOR screen = startupMonitor;
    if (GetPropW(dialog, P_CENTERED))
        screen = MonitorFromWindow(dialog, MONITOR_DEFAULTTONEAREST);
    else if (owner && GetPropW(owner, P_WIZARD))
        screen = MonitorFromWindow(owner, MONITOR_DEFAULTTONEAREST);
    if (!screen || !GetMonitorInfoW(screen, &info)) {
        if (!GetMonitorInfoW(MonitorFromWindow(dialog, MONITOR_DEFAULTTONEAREST), &info))
            SystemParametersInfoW(SPI_GETWORKAREA, 0, &info.rcWork, 0);
    }
    return info.rcWork;
}

static void centerFrame(HWND dialog, RECT frame, int width, int height, RECT work) {
    int x = wizardCenter(work.left, work.right, width);
    int y = wizardCenter(work.top, work.bottom, height);
    SetPropW(dialog, P_CENTERED, (HANDLE)1);
    if (x != frame.left || y != frame.top ||
            width != frame.right - frame.left || height != frame.bottom - frame.top)
        SetWindowPos(dialog, NULL, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
}

static void centerCurrentFrame(HWND dialog) {
    RECT frame;
    if (GetWindowRect(dialog, &frame))
        centerFrame(dialog, frame, frame.right - frame.left, frame.bottom - frame.top, wizardWork(dialog));
}

static int reserveHarbor(HWND dialog, int width, int room) {
    int old = (int)(INT_PTR)GetPropW(dialog, P_BANNER);
    int height = harbor && !highContrast ? wizardStrip(width, room) : 0;
    if (height != old) {
        if (!height) RemovePropW(dialog, P_BANNER);
        else if (!SetPropW(dialog, P_BANNER, (HANDLE)(INT_PTR)height)) return old;
        InvalidateRect(dialog, NULL, TRUE);
    }
    return height;
}

static void paintHarbor(HWND dialog, HDC dc, int width) {
    int height = (int)(INT_PTR)GetPropW(dialog, P_BANNER);
    if (!height || !harbor) return;
    BITMAP bitmap;
    if (!GetObjectW(harbor, sizeof(bitmap), &bitmap)) return;
    HDC image = CreateCompatibleDC(dc);
    if (!image) return;
    HGDIOBJ old = SelectObject(image, harbor);
    int saved = SaveDC(dc);
    if (saved && old && old != HGDI_ERROR) {
        SetStretchBltMode(dc, HALFTONE);
        SetBrushOrgEx(dc, 0, 0, NULL);
        StretchBlt(dc, 0, 0, width, height, image, 0, 0, bitmap.bmWidth, bitmap.bmHeight, SRCCOPY);
    }
    if (saved) RestoreDC(dc, saved);
    if (old && old != HGDI_ERROR) SelectObject(image, old);
    DeleteDC(image);
}

static void relayoutPage(HWND wizard) {
    for (HWND page = GetWindow(wizard, GW_CHILD); page; page = GetWindow(page, GW_HWNDNEXT))
        if (classIs(page, L"#32770") && (GetWindowLongPtrW(page, GWL_STYLE) & WS_VISIBLE))
            PostMessageW(page, WM_BH_RELAYOUT, 0, 0);
}

static void place(HWND child, int x, int y, int width, int height) {
    if (!child || width <= 0 || height <= 0) return;
    SetWindowPos(child, NULL, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
}

static int copyHeight(HWND label, int width, int font, int weight) {
    WCHAR copy[2048];
    pageFont(label, font, weight);
    if (!GetWindowTextW(label, copy, ARRAYSIZE(copy))) return 0;
    SIZE measured = measureCopy(label, copy, width);
    return measured.cy + px(label, 3);
}

static BOOL wizardRtl(HWND wizard) {
    LONG_PTR ex = GetWindowLongPtrW(wizard, GWL_EXSTYLE);
    return !(ex & WS_EX_LAYOUTRTL) && ((ex & WS_EX_RTLREADING) ||
            (GetWindowLongPtrW(GetDlgItem(wizard, 1037), GWL_STYLE) & SS_TYPEMASK) == SS_RIGHT);
}

static int footerHeight(HWND wizard) {
    return px(wizard, 56);
}

static int rowWidth(HWND page) {
    RECT area;
    HWND wizard = GetParent(page);
    if (inLayout || !GetPropW(wizard, P_WIZARD) || !GetClientRect(wizard, &area)) return 0;
    int margin = px(wizard, 16);
    return area.right < margin * 4 ? 0 : area.right - 2 * margin;
}

static void fitPage(HWND page, int width, int contentHeight) {
    HWND wizard = GetParent(page);
    HWND title = GetDlgItem(wizard, 1037), subtitle = GetDlgItem(wizard, 1038);
    RECT client, frame;
    if (inLayout || !title || !subtitle || !GetClientRect(wizard, &client) ||
        !GetWindowRect(wizard, &frame)) return;
    inLayout = TRUE;
    int margin = px(wizard, 16);
    int titleH = copyHeight(title, width, 19, FW_SEMIBOLD);
    int subH = copyHeight(subtitle, width, 14, FW_NORMAL);
    WizardLayout layout = wizardLayout(margin, titleH, subH, px(wizard, 3),
                                       contentHeight, footerHeight(wizard));
    int frameHeight = layout.clientHeight + frame.bottom - frame.top - client.bottom;
    RECT work = wizardWork(wizard);
    int banner = reserveHarbor(wizard, client.right, work.bottom - work.top - frameHeight);
    centerFrame(wizard, frame, frame.right - frame.left, frameHeight + banner, work);
    layout.titleY += banner;
    layout.subtitleY += banner;
    layout.pageY += banner;
    place(title, margin, layout.titleY, width, titleH);
    // Keep an empty subtitle at zero height, including when returning from
    // a page whose explanatory text occupied several lines.
    SetWindowPos(subtitle, NULL, margin, layout.subtitleY, width, subH,
                 SWP_NOZORDER | SWP_NOACTIVATE);
    HWND anchor = GetDlgItem(wizard, 1018);
    if (anchor && anchor != page) place(anchor, margin, layout.pageY, width, contentHeight);
    place(page, margin, layout.pageY, width, contentHeight);
    layoutWizard(wizard);
    inLayout = FALSE;
}

static void customPage(HWND page) {
    int kind = (int)(INT_PTR)GetPropW(page, P_KIND);
    int width = rowWidth(page);
    if (!kind || width < px(page, 140)) return;
    HWND rows[5] = {0};
    for (HWND item = GetWindow(page, GW_CHILD); item; item = GetWindow(item, GW_HWNDNEXT)) {
        INT_PTR index = (INT_PTR)GetPropW(item, P_ROW);
        if (index >= 1 && index <= 5) rows[index - 1] = item;
    }
    BOOL rtl = wizardRtl(GetParent(page));
    int count = kind == SHORTCUTS ? 3 : kind == REMOVE_OPTIONS ? 5 : (rows[1] ? 2 : 1);
    int sizes[5], gaps[5], tops[5], indents[5];
    for (int i = 0; i < count; ++i) {
        if (!rows[i]) return;
        BOOL option = kind == SHORTCUTS || (kind == MESSAGE_PAGE && i == 1) ||
                      (kind == REMOVE_OPTIONS && (i == 0 || i == 2));
        BOOL note = kind == REMOVE_OPTIONS && (i == 1 || i == 3);
        indents[i] = note ? px(page, 26) : 0;
        int room = width - indents[i] - (option ? px(page, 30) : 0);
        int size = copyHeight(rows[i], room, (option || kind == MESSAGE_PAGE ? 15 : 14),
                              option ? FW_MEDIUM : FW_NORMAL);
        sizes[i] = max(size, px(page, option ? 28 : 18));
        gaps[i] = px(page, note ? 1 : kind == SHORTCUTS ? 4 : 9);
    }
    int height = wizardStack(px(page, 5), count, sizes, gaps, tops);
    fitPage(page, width, height);
    for (int i = 0; i < count; ++i)
        place(rows[i], rtl ? 0 : indents[i], tops[i], width - indents[i], sizes[i]);
}

/* Rows are properties of the current native controls. Going Back destroys
 * their HWNDs, so do not store them across page transitions. */
EXPORT void WINAPI BlockHarborThemeCompact(int kind, HWND a, HWND b, HWND c, HWND d, HWND e) {
    HWND page = GetParent(a);
    HWND items[] = {a, b, c, d, e};
    if (highContrast || !page || (kind != MESSAGE_PAGE && kind != SHORTCUTS && kind != REMOVE_OPTIONS)) return;
    for (size_t i = 0; i < ARRAYSIZE(items); ++i)
        if (items[i] && GetParent(items[i]) != page) return;
    for (size_t i = 0; i < ARRAYSIZE(items); ++i)
        if (items[i]) SetPropW(items[i], P_ROW, (HANDLE)(INT_PTR)(i + 1));
    SetPropW(page, P_KIND, (HANDLE)(INT_PTR)kind);
    customPage(page);
    RedrawWindow(GetParent(page), NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
}

static void standardPage(HWND page) {
    int width = rowWidth(page);
    if (width < px(page, 140) || GetPropW(page, P_KIND)) return;
    HWND intro = GetDlgItem(page, 1006);
    if (!classIs(intro, L"Static")) return;
    int pad = px(page, 5), gap = px(page, 9);
    BOOL rtl = wizardRtl(GetParent(page));
    HWND box = GetDlgItem(page, 1020), path = GetDlgItem(page, 1019), browse = GetDlgItem(page, 1001);
    if (classIs(path, L"Edit") && classIs(box, L"Button") && classIs(browse, L"Button")) {
        int lineH = px(page, 21), fieldH = px(page, 30), boxH = px(page, 65);
        int descH = copyHeight(intro, width, 15, FW_NORMAL);
        if (!descH) return;
        int boxY = pad + descH + gap;
        fitPage(page, width, boxY + boxH + gap + 2 * lineH + pad);
        int inset = px(page, 11), button = min(width / 3, px(page, 134));
        int edit = width - 3 * inset - button;
        int rowY = boxY + px(page, 24);
        place(intro, 0, pad, width, descH);
        place(box, 0, boxY, width, boxH);
        place(path, inset + (rtl ? button + inset : 0), rowY + px(page, 3), edit, fieldH - px(page, 6));
        place(browse, inset + (rtl ? 0 : edit + inset), rowY, button, fieldH);
        for (int i = 0; i < 2; ++i)
            place(GetDlgItem(page, 1023 + i), 0, boxY + boxH + gap + i * lineH, width, lineH);
    } else if (classIs(GetDlgItem(page, 1004), PROGRESS_CLASSW)) {
        HWND list = GetDlgItem(page, 1016);
        HWND button = GetDlgItem(page, 1027);
        BOOL expanded = list && (GetWindowLongPtrW(list, GWL_STYLE) & WS_VISIBLE);
        int status = px(page, 27), bar = px(page, 13);
        int barY = pad + status + gap, after = barY + bar;
        int details = expanded ? px(page, 130) :
            (button && (GetWindowLongPtrW(button, GWL_STYLE) & WS_VISIBLE) ? px(page, 33) : 0);
        fitPage(page, width, after + (details ? gap + details : 0) + pad);
        place(intro, 0, pad, width, status);
        place(GetDlgItem(page, 1004), 0, barY, width, bar);
        place(button, 0, after + gap, width, px(page, 33));
        layoutDetails(page, list, after + gap, width, px(page, 130), expanded);
    }
}

