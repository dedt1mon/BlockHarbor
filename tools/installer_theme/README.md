# Native installer theme

`theme.c` paints the existing NSIS/Win32 controls. It does not replace them with
images, web views, or buttons with different accessibility roles. Captions,
`Button` styles, default-button IDs, `BM_GETCHECK`, arrow/Space navigation,
tab order, disabled states, and Windows dialog ownership remain native.

The DLL supplies rounded, supersampled shapes and monitor-DPI text. Original
three-times-resolution brand BMPs are scaled with `HALFTONE`; the wordmark uses
Pillow's bundled scalable font instead of a 5×7 pixel font. The footer is laid
out with explicit button gaps on each page and DPI/size change. Legacy NSIS
branding and etched separator controls are hidden. System high-contrast mode
retains native control painting.

Group boxes clip every visible sibling control out of their paint DC. Their
rounded backing bitmap cannot cover the installation path or Browse button:
Win32 group boxes surround sibling controls instead of owning child controls.
The same exclusion applies to a late repaint and to `WM_PRINTCLIENT`.

## Seasons in Development

The builder uses Playwright and Chrome offline to render the same four harbor
panoramas as the launcher. Pillow packages the resulting high-resolution
bitmaps in the NSIS installer and uninstaller. The installed program needs no
browser for the wizard.

Before the first interactive dialog, a private helper can read the existing
Development database in read-only mode. It returns a numeric season code for
the saved choice. Only regular pinned databases without open sidecars qualify.
Automatic, absent, invalid and inaccessible choices all defer to the same
local calendar as the launcher. The theme DLL picks native colors and returns
the matching artwork code to NSIS. The selection remains fixed for the whole
wizard, including cleanup notices after the data directory is gone.

## Directory picker

`folders.h` adds a native modal dialog to the MUI directory page. It filters
folder names in the current directory with a case-insensitive Unicode search.
Enumeration yields to the GUI after each 128 entries. The list uses a native
selection and keyboard model, a wheel handler and a draggable thumb. High
contrast keeps the system list and scrollbar. Folder browsing does not launch
shell extensions or write to the filesystem. Confirming updates the MUI
directory edit, leaving the existing destination checks in place. Cancelling
keeps the original selection. If the picker cannot be created, the original
NSIS command remains available.

## Build

`tools/build_installer.py --cc <compiler>` builds the x64 DLL, validates its PE
architecture and DLL characteristic, and applies the same configured signer as
the cleanup helper and setup executable. The Windows workflows install
`mingw-w64-clang-x86_64-clang` and supply its `clang64/bin/clang.exe`. The result
depends only on Windows system DLLs and the Windows Universal CRT.

## Callback and module lifetime

The GUI thread and NSIS's installation worker thread have separate CBT hooks.
`BHMessageBox` attaches the calling thread before invoking a real NSIS
`MessageBox`; its `/SD` defaults and Retry/Cancel control flow are preserved.
Cleanup errors use the same theme from the helper process and an owned modal
window. The generic duplicate error popup has been removed.

Immediately before a visible message box, `BlockHarborThemePrepareMessage`
arms one thread-local owner check. The CBT hook consumes it at activation and
marks only that dialog for background painting. Its `WM_PAINT`,
`WM_PRINTCLIENT`, and `WM_ERASEBKGND` use the dark background while excluding
the real child icon, text, and button HWNDs from the paint DC. This also
replaces Windows' separate light button band. Other dialogs retain their
normal `WM_PAINT` processing. Silent `/SD` calls never arm the check, and
fallthrough clears it if no window was created. In marked message boxes,
only the native default push button receives the primary color, including
when Windows gives a one-button OK dialog the `IDCANCEL` ID. The ID, style
and return value are unchanged.
The installer's cancellation confirmation uses `MUI_CUSTOMFUNCTION_ABORT`
and the same `BHMessageBox` path. Choosing No calls `Abort` to return to the
current wizard page; only Yes allows the existing installer shutdown to proceed.

NSIS holds exactly one explicit module reference and calls exports through
`GetProcAddress` pointers. This prevents extra `System` plugin library
references. `BlockHarborThemeShutdown` removes registered hooks and HWND
subclasses before the script releases that reference. Each control also frees
its private font/bitmap on `WM_NCDESTROY`.

GUI shutdown runs from `.onGUIEnd`, which NSIS invokes after `DialogBox`
returns; no theme window procedure remains on its call stack. Silent success
and failure callbacks run after the installer thread function returns.
Pre-GUI abort paths close the theme after their notice has returned. The
cleanup helper retains its own DLL reference until process exit, which
`ExecWait` observes before NSIS deletes its private temporary directory.

## In-app uninstall handoff

Successful install/update writes the DWORD
`HKCU\Software\BlockHarbor\UninstallWaitProtocol=1`.

`Uninstall.exe /WAITPID=<python> /WAITBOOTSTRAP=<bootstrap>` waits for both
processes with `SYNCHRONIZE` access and one 30-second deadline. It neither
terminates a process nor changes deletion scope. All existing running-game,
registered-installation and cleanup safeguards still execute. No option
authorizes full data deletion; `/S` always preserves personal data.

## Verification

The real Windows desktop smoke uses physical mouse and keyboard input to check
checkbox/radio state, each footer's bounds and gaps, and a genuine
`RequireClosed` warning caused by an owned open application-file handle. It
captures that warning before releasing the handle and clicking Retry. Two
temporary child processes verify the wait protocol. The smoke supplies a
private `TEMP`/`TMP` and checks that its theme DLL is removed after both wizards
exit, without inspecting or deleting unrelated temporary files.
The warning capture also checks the actual lower button band for pale pixels
and verifies the native Retry button's accent color.

Relevant platform contracts:

- [SetWindowSubclass](https://learn.microsoft.com/windows/win32/api/commctrl/nf-commctrl-setwindowsubclass)
- [WM_PAINT](https://learn.microsoft.com/windows/win32/gdi/wm-paint)
- [Window paint regions](https://learn.microsoft.com/windows/win32/gdi/window-regions)
- [NSIS System plugin](https://nsis.sourceforge.io/Docs/System/System.html)
- [MUI custom callbacks](https://nsis.sourceforge.io/Docs/Modern%20UI%202/Readme.html#customfunctions)
- [NSIS GUI callback order](https://github.com/nsis-dev/nsis/blob/master/Source/exehead/Ui.c)
- [WaitForMultipleObjects](https://learn.microsoft.com/windows/win32/api/synchapi/nf-synchapi-waitformultipleobjects)
