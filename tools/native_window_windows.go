//go:build windows && amd64

// BlockHarbor's own Win32 window, hosting the supported Evergreen WebView2
// control. No foreign browser HWND is restyled or reparented. The COM ABI below
// is from the official WebView2.h pinned by webview2-lock.json; only the loader
// DLL and its redistribution notices are shipped from that SDK.
package main

import (
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"
)

const (
	windowClass     = productWindowClass
	windowTitle     = productDisplayName
	wmCreate        = 0x0001
	wmDestroy       = 0x0002
	wmMove          = 0x0003
	wmSize          = 0x0005
	wmSetFocus      = 0x0007
	wmClose         = 0x0010
	wmGetMinMaxInfo = 0x0024
	wmNCCalcSize    = 0x0083
	wmNCHitTest     = 0x0084
	wmTimer         = 0x0113
	wmDPIChanged    = 0x02E0
	wmOpenExternal  = 0x8001
	wmHostFailed    = 0x8002
	wmFrameColor    = 0x8003
	windowStyle     = 0x060F0000 // CLIPCHILDREN|CLIPSIBLINGS|THICKFRAME|SYSMENU|MINIMIZEBOX|MAXIMIZEBOX
	eNoInterface    = 0x80004002
	ePointer        = 0x80004003
)

type point struct{ x, y int32 }
type rectangle struct{ left, top, right, bottom int32 }
type monitorInfo struct {
	size          uint32
	monitor, work rectangle
	flags         uint32
}
type minMaxInfo struct{ reserved, maxSize, maxPosition, minTrack, maxTrack point }
type message struct {
	hwnd           uintptr
	id             uint32
	wparam, lparam uintptr
	time           uint32
	position       point
	private        uint32
}
type windowClassEx struct {
	size, style                                               uint32
	procedure                                                 uintptr
	classExtra, windowExtra                                   int32
	instance, icon, cursor, background, menu, name, smallIcon uintptr
}
type comGUID struct {
	data1        uint32
	data2, data3 uint16
	data4        [8]byte
}

// CI can opt into a small startup trace in its own pre-created directory.
// Records contain only internal stage names, timings, HRESULTs and ready state;
// never copy a URL, command line, profile, path or OS error string into them.
type startupDiagnostics struct {
	file          *os.File
	started       time.Time
	records, size int
}

func openStartupDiagnostics() *startupDiagnostics {
	directory := os.Getenv("BLOCKHARBOR_NATIVE_DIAGNOSTICS")
	if directory == "" || !filepath.IsAbs(directory) {
		return nil
	}
	info, err := os.Stat(directory)
	if err != nil || !info.IsDir() {
		return nil
	}
	name := "native-window-" + strconv.Itoa(os.Getpid()) + ".jsonl"
	file, err := os.OpenFile(filepath.Join(directory, name), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return nil
	}
	return &startupDiagnostics{file: file, started: time.Now()}
}

func (d *startupDiagnostics) record(stage string, result uintptr, ready bool) {
	if d == nil || d.file == nil || d.records >= 64 || len(stage) > 64 {
		return
	}
	row := struct {
		Stage     string `json:"stage"`
		ElapsedMS int64  `json:"elapsedMs"`
		HRESULT   uint32 `json:"hresult"`
		Ready     bool   `json:"ready"`
	}{stage, time.Since(d.started).Milliseconds(), uint32(result), ready}
	encoded, err := json.Marshal(row)
	if err != nil || d.size+len(encoded)+1 > 8192 {
		return
	}
	count, err := d.file.Write(append(encoded, '\n'))
	d.records++
	d.size += count
	if err != nil {
		d.close() // A diagnostic failure must never change application behavior.
	}
}

func (d *startupDiagnostics) close() {
	if d != nil && d.file != nil {
		d.file.Close()
		d.file = nil
	}
}

var (
	user              = syscall.NewLazyDLL("user32.dll")
	kernel            = syscall.NewLazyDLL("kernel32.dll")
	ole               = syscall.NewLazyDLL("ole32.dll")
	shell             = syscall.NewLazyDLL("shell32.dll")
	gdi               = syscall.NewLazyDLL("gdi32.dll")
	registerClass     = user.NewProc("RegisterClassExW")
	createWindow      = user.NewProc("CreateWindowExW")
	defWindowProc     = user.NewProc("DefWindowProcW")
	destroyWindow     = user.NewProc("DestroyWindow")
	showWindow        = user.NewProc("ShowWindow")
	getMessage        = user.NewProc("GetMessageW")
	translateMessage  = user.NewProc("TranslateMessage")
	dispatchMessage   = user.NewProc("DispatchMessageW")
	postMessage       = user.NewProc("PostMessageW")
	postQuit          = user.NewProc("PostQuitMessage")
	getClientRect     = user.NewProc("GetClientRect")
	getWindowRect     = user.NewProc("GetWindowRect")
	getWindowLong     = user.NewProc("GetWindowLongPtrW")
	setWindowLong     = user.NewProc("SetWindowLongPtrW")
	setClassLong      = user.NewProc("SetClassLongPtrW")
	invalidateRect    = user.NewProc("InvalidateRect")
	setWindowPos      = user.NewProc("SetWindowPos")
	setWindowText     = user.NewProc("SetWindowTextW")
	monitorFromWindow = user.NewProc("MonitorFromWindow")
	getMonitorInfo    = user.NewProc("GetMonitorInfoW")
	getDPI            = user.NewProc("GetDpiForWindow")
	isZoomed          = user.NewProc("IsZoomed")
	loadImage         = user.NewProc("LoadImageW")
	loadCursor        = user.NewProc("LoadCursorW")
	setTimer          = user.NewProc("SetTimer")
	killTimer         = user.NewProc("KillTimer")
	getWorkArea       = user.NewProc("SystemParametersInfoW")
	setDPIAwareness   = user.NewProc("SetProcessDpiAwarenessContext")
	getModule         = kernel.NewProc("GetModuleHandleW")
	loadLibrary       = kernel.NewProc("LoadLibraryExW")
	coInitialize      = ole.NewProc("CoInitializeEx")
	coUninitialize    = ole.NewProc("CoUninitialize")
	coTaskMemFree     = ole.NewProc("CoTaskMemFree")
	createBrush       = gdi.NewProc("CreateSolidBrush")
	deleteObject      = gdi.NewProc("DeleteObject")
	shellExecute      = shell.NewProc("ShellExecuteW")
	setAppID          = shell.NewProc("SetCurrentProcessExplicitAppUserModelID")
	activeHost        *host
	iidUnknown        = guid("00000000-0000-0000-c000-000000000046")
)

// Exact COM slots are asserted against the pinned official SDK by the builder
// tests. All HRESULT returns are signed 32-bit values, even in this x64 process.
const (
	envCreateController       = 3
	envBrowserVersion         = 5
	env7UserDataFolder        = 15
	controllerVisible         = 4
	controllerBounds          = 6
	controllerFocus           = 12
	controllerPositionChanged = 23
	controllerClose           = 24
	controllerCore            = 25
	controller2Background     = 27
	settings9NonClientRegion  = 38
	coreSettings              = 3
	coreNavigate              = 5
	coreNavigationStarting    = 7
	coreNavigationCompleted   = 15
	coreProcessFailed         = 25
	coreNewWindow             = 44
	coreTitleChanged          = 46
	coreTitle                 = 48
	coreWindowClose           = 59
)

func guid(value string) comGUID {
	data, err := hex.DecodeString(strings.ReplaceAll(value, "-", ""))
	if err != nil || len(data) != 16 {
		panic("invalid internal COM identifier")
	}
	result := comGUID{data1: binary.BigEndian.Uint32(data), data2: binary.BigEndian.Uint16(data[4:]), data3: binary.BigEndian.Uint16(data[6:])}
	copy(result.data4[:], data[8:])
	return result
}

func wide(value string) []uint16 {
	text, _ := syscall.UTF16FromString(value)
	return text
}

func wideString(pointer uintptr) string {
	if pointer == 0 {
		return ""
	}
	chars := unsafe.Slice((*uint16)(unsafe.Pointer(pointer)), 32768)
	for index, character := range chars {
		if character == 0 {
			return syscall.UTF16ToString(chars[:index])
		}
	}
	return ""
}

func failed(result uintptr) bool { return int32(uint32(result)) < 0 }

//go:uintptrescapes
func comCall(object uintptr, slot int, arguments ...uintptr) uintptr {
	if object == 0 {
		return ePointer
	}
	vtable := *(*uintptr)(unsafe.Pointer(object))
	method := *(*uintptr)(unsafe.Pointer(vtable + uintptr(slot)*unsafe.Sizeof(uintptr(0))))
	args := append([]uintptr{object}, arguments...)
	result, _, _ := syscall.SyscallN(method, args...)
	return result
}

func comQuery(object uintptr, name string) uintptr {
	iid := guid(name)
	var result uintptr
	if failed(comCall(object, 0, uintptr(unsafe.Pointer(&iid)), uintptr(unsafe.Pointer(&result)))) {
		return 0
	}
	return result
}

func comText(object uintptr, slot int) (string, bool) {
	var text uintptr
	result := comCall(object, slot, uintptr(unsafe.Pointer(&text)))
	if text != 0 {
		defer coTaskMemFree.Call(text)
	}
	return wideString(text), !failed(result)
}

type callbackVTable struct{ query, addRef, release, invoke uintptr }
type callback struct {
	vtable *callbackVTable
	refs   int32
	iid    comGUID
	action func(uintptr, uintptr) uintptr
}

var callbacksVTable = callbackVTable{
	query: syscall.NewCallback(func(this, iid, output uintptr) uintptr {
		if output == 0 {
			return ePointer
		}
		*(*uintptr)(unsafe.Pointer(output)) = 0
		if iid == 0 {
			return ePointer
		}
		object := (*callback)(unsafe.Pointer(this))
		requested := *(*comGUID)(unsafe.Pointer(iid))
		if requested != iidUnknown && requested != object.iid {
			return eNoInterface
		}
		*(*uintptr)(unsafe.Pointer(output)) = this
		atomic.AddInt32(&object.refs, 1)
		return 0
	}),
	addRef: syscall.NewCallback(func(this uintptr) uintptr {
		return uintptr(atomic.AddInt32(&(*callback)(unsafe.Pointer(this)).refs, 1))
	}),
	release: syscall.NewCallback(func(this uintptr) uintptr {
		return uintptr(atomic.AddInt32(&(*callback)(unsafe.Pointer(this)).refs, -1))
	}),
	invoke: syscall.NewCallback(func(this, first, second uintptr) uintptr {
		return (*callback)(unsafe.Pointer(this)).action(first, second)
	}),
}

type host struct {
	hwnd, controller, core, environment uintptr
	background                          windowColor
	address                             launchAddress
	profile                             string
	callbacks                           []*callback // pin COM callback objects until after COM shutdown
	external                            []string
	exitCode                            int
	closing, ready                      bool
	diagnostics                         *startupDiagnostics
}

func (h *host) record(stage string, result uintptr) {
	h.diagnostics.record(stage, result, h.ready)
}

func (h *host) callback(iid string, action func(uintptr, uintptr) uintptr) uintptr {
	object := &callback{vtable: &callbacksVTable, refs: 1, iid: guid(iid), action: action}
	h.callbacks = append(h.callbacks, object)
	return uintptr(unsafe.Pointer(object))
}

func (h *host) event(slot int, iid string, action func(uintptr, uintptr) uintptr) bool {
	var token int64
	result := comCall(h.core, slot, h.callback(iid, action), uintptr(unsafe.Pointer(&token)))
	if failed(result) {
		h.record("event-registration-failed", result)
	}
	return !failed(result)
}

func (h *host) fail(code int) {
	if h.closing || h.exitCode != 0 {
		return
	}
	h.exitCode = code
	if code == 4 {
		h.record("failure-runtime", 0)
	} else {
		h.record("failure-initialization", 0)
	}
	// Do not nest a modal/message loop inside a WebView2 COM callback. Report
	// a nonzero exit to the parent instead of opening a browser or dialog.
	postMessage.Call(h.hwnd, wmHostFailed, 0, 0)
}

func (h *host) openExternal(address string) {
	h.external = append(h.external, address)
	postMessage.Call(h.hwnd, wmOpenExternal, 0, 0)
}

func (h *host) titleChanged(_, _ uintptr) uintptr {
	if h.closing {
		return 0
	}
	title, ok := comText(h.core, coreTitle)
	if ok && (title == windowTitle || title == windowTitle+" ["+h.address.marker+"]") {
		text := wide(title)
		setWindowText.Call(h.hwnd, uintptr(unsafe.Pointer(&text[0])))
	}
	return 0
}

func (h *host) navigationStarting(_, arguments uintptr) uintptr {
	if h.closing {
		return 0
	}
	h.record("navigation-starting", 0)
	address, ok := comText(arguments, 3)
	var initiated int32
	if failed(comCall(arguments, 4, uintptr(unsafe.Pointer(&initiated)))) {
		ok = false
	}
	decision := cancelNavigation
	if ok {
		decision = decideNavigation(h.address, address, initiated != 0)
	}
	if decision != allowNavigation {
		h.record("navigation-blocked", 0)
		comCall(arguments, 8, 1)
	}
	if decision == externalNavigation && h.ready {
		h.openExternal(address)
	}
	return 0
}

func (h *host) newWindow(_, arguments uintptr) uintptr {
	// Mark handled before considering any URI: no second WebView or browser
	// popup may be created merely by script or an unsupported URI scheme.
	comCall(arguments, 6, 1)
	if h.closing {
		return 0
	}
	address, ok := comText(arguments, 3)
	var initiated int32
	if h.ready && ok && !failed(comCall(arguments, 8, uintptr(unsafe.Pointer(&initiated)))) &&
		decideNavigation(h.address, address, initiated != 0) == externalNavigation {
		h.openExternal(address)
	}
	return 0
}

func (h *host) processFailed(_, arguments uintptr) uintptr {
	var kind int32
	result := comCall(arguments, 3, uintptr(unsafe.Pointer(&kind)))
	stage := "process-failure-unavailable"
	if !failed(result) {
		switch kind {
		case 0:
			stage = "process-failed-browser"
		case 1:
			stage = "process-failed-renderer"
		default:
			stage = "process-failed-recoverable"
		}
	}
	h.record(stage, result)
	if !failed(result) && fatalProcessFailure(kind) {
		h.fail(4)
	}
	// GPU/utility failures are automatically recoverable; an unresponsive
	// renderer can simply be busy. Do not close the app for those notifications.
	return 0
}

func (h *host) resize() {
	if h.controller == 0 || h.closing {
		return
	}
	var rect rectangle
	if ok, _, _ := getClientRect.Call(h.hwnd, uintptr(unsafe.Pointer(&rect))); ok != 0 && rect.right > 0 && rect.bottom > 0 {
		// Leave the native resize border outside the child HWND. Otherwise the
		// WebView receives edge input and the parent's NCHITTEST never runs.
		border := frameBorder(h.hwnd)
		rect.left += border
		rect.top += border
		rect.right -= border
		rect.bottom -= border
		// Win64 passes a 16-byte RECT value indirectly (Microsoft x64 ABI).
		comCall(h.controller, controllerBounds, uintptr(unsafe.Pointer(&rect)))
	}
}

func (h *host) removeSystemCaption() bool {
	// CreateWindowEx can add WS_CAPTION to an overlapped top-level window.
	// Apply our frame to this process's newly created HWND before displaying it.
	// SetWindowLongPtr caches frame data; SWP_FRAMECHANGED invokes NCCALCSIZE.
	// https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-setwindowlongptrw
	// https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-setwindowpos
	const caption = uintptr(0x00C00000)
	const controls = uintptr(0x000F0000)                    // THICKFRAME|SYSMENU|MINIMIZEBOX|MAXIMIZEBOX
	style, _, _ := getWindowLong.Call(h.hwnd, ^uintptr(15)) // GWL_STYLE (-16)
	if style&controls != controls {
		return false
	}
	previous, _, _ := setWindowLong.Call(h.hwnd, ^uintptr(15), style&^caption)
	if previous == 0 { // The verified previous style is nonzero.
		return false
	}
	if ok, _, _ := setWindowPos.Call(h.hwnd, 0, 0, 0, 0, 0, 0x0037); ok == 0 {
		return false // NOMOVE|NOSIZE|NOZORDER|NOACTIVATE|FRAMECHANGED
	}
	actual, _, _ := getWindowLong.Call(h.hwnd, ^uintptr(15))
	return actual&caption == 0 && actual&controls == controls
}

func (h *host) settings() bool {
	var settings uintptr
	result := comCall(h.core, coreSettings, uintptr(unsafe.Pointer(&settings)))
	if failed(result) || settings == 0 {
		h.record("settings-get-failed", result)
		return false
	}
	defer comCall(settings, 2)
	// Product confirmations use HTML <dialog>. Suppress browser-owned dialogs
	// and error UI. Startup failures are handled by the launcher.
	for _, slot := range []int{8, 10, 12, 14, 16, 18, 20} { // script dialogs, status, devtools, context menu, host objects, zoom, error page
		result := comCall(settings, slot, 0)
		if failed(result) {
			h.record("settings-put-failed", result)
			return false
		}
	}
	// Optional interfaces are queried rather than assuming a newest Runtime.
	for _, option := range []struct {
		iid   string
		slots []int
	}{
		{"fdb5ab74-af33-4854-84f0-0a631deb5eba", []int{24}},         // Settings3 browser shortcuts
		{"183e7052-1d03-43a0-ab99-98e043b66b39", []int{26, 28, 30}}, // Settings5 autofill/password/pinch
		{"11cb3acd-9bc8-43b8-83bf-f40753714f87", []int{32}},         // Settings6 swipe navigation
	} {
		if extended := comQuery(settings, option.iid); extended != 0 {
			for _, slot := range option.slots {
				comCall(extended, slot, 0)
			}
			comCall(extended, 2)
		}
	}
	// CSS app-region is handled on the native UI thread, without a loopback
	// request or ReleaseCapture on Python's unrelated HTTP thread. It also
	// provides double-click maximize, the caption menu and Windows snapping.
	regions := comQuery(settings, "0528a73b-e92d-49f4-927a-e547dddaa37d")
	if regions == 0 {
		h.record("caption-regions-unavailable", eNoInterface)
		return false
	}
	result = comCall(regions, settings9NonClientRegion, 1)
	comCall(regions, 2)
	if failed(result) {
		h.record("caption-regions-failed", result)
		return false
	}
	h.record("settings-ready", 0)
	return true
}

func (h *host) paintWebView() {
	if h.controller == 0 {
		return
	}
	if extended := comQuery(h.controller, "c979903e-d4ca-4228-92eb-47ee3fa96eab"); extended != 0 {
		result := comCall(extended, controller2Background, h.background.webViewColor())
		comCall(extended, 2)
		h.record("controller-background-result", result)
	}
}

func (h *host) changeBackground(color windowColor) {
	if h.background == color {
		return
	}
	brush, _, _ := createBrush.Call(color.colorRef())
	if brush == 0 {
		return
	}
	// This single-window process registered its class with a non-null solid
	// brush. Delete only the displaced brush; Windows owns the active brush.
	previous, _, _ := setClassLong.Call(h.hwnd, ^uintptr(9), brush) // GCLP_HBRBACKGROUND (-10)
	if previous == 0 {
		deleteObject.Call(brush)
		return
	}
	deleteObject.Call(previous)
	h.background = color
	h.paintWebView()
	invalidateRect.Call(h.hwnd, 0, 1) // WS_CLIPCHILDREN preserves the rendered page.
	h.record("frame-color-updated", 0)
}

func (h *host) controllerCreated(result, controller uintptr) uintptr {
	h.record("controller-callback", result)
	if h.closing {
		return 0
	}
	if failed(result) || controller == 0 {
		h.fail(3)
		return 0
	}
	h.controller = controller
	comCall(controller, 1)
	result = comCall(controller, controllerCore, uintptr(unsafe.Pointer(&h.core)))
	h.record("core-result", result)
	if failed(result) || h.core == 0 {
		h.fail(3)
		return 0
	}
	h.paintWebView()
	if !h.settings() ||
		!h.event(coreTitleChanged, "f5f2b923-953e-4042-9f95-f3a118e1afd4", h.titleChanged) ||
		!h.event(coreNavigationStarting, "9adbe429-f36d-432b-9ddc-f8881fbd76e3", h.navigationStarting) ||
		!h.event(coreNewWindow, "d4c185fe-c81c-4989-97af-2d3fa7ab5651", h.newWindow) ||
		!h.event(coreWindowClose, "5c19e9e0-092f-486b-affa-ca8231913039", func(_, _ uintptr) uintptr { postMessage.Call(h.hwnd, wmClose, 0, 0); return 0 }) ||
		!h.event(coreProcessFailed, "79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1", h.processFailed) ||
		!h.event(coreNavigationCompleted, "d33a35bf-1c49-4f98-93ab-006e0533fe1c", func(_, args uintptr) uintptr {
			var success int32
			result := comCall(args, 3, uintptr(unsafe.Pointer(&success)))
			if failed(result) || success == 0 {
				h.record("navigation-failed", result)
				if !h.ready {
					h.fail(3)
				}
			} else {
				h.ready = true
				h.record("navigation-completed", result)
				killTimer.Call(h.hwnd, 1)
			}
			return 0
		}) {
		h.fail(3)
		return 0
	}
	h.resize()
	result = comCall(controller, controllerVisible, 1)
	h.record("controller-visible-result", result)
	if failed(result) {
		h.fail(3)
		return 0
	}
	address := wide(h.address.raw)
	h.record("navigate-request", 0)
	result = comCall(h.core, coreNavigate, uintptr(unsafe.Pointer(&address[0])))
	h.record("navigate-return", result)
	if failed(result) {
		h.fail(3)
	}
	return 0
}

func (h *host) environmentCreated(result, environment uintptr) uintptr {
	h.record("environment-callback", result)
	if h.closing {
		return 0
	}
	if failed(result) || environment == 0 {
		h.fail(3)
		return 0
	}
	version, ok := comText(environment, envBrowserVersion)
	if !ok || !stableRuntimeVersion(version) {
		h.record("environment-version-rejected", 0)
		h.fail(3)
		return 0
	}
	// Policies can override a requested UDF. Fail closed if the actual control
	// would use any profile other than the explicit isolated application folder.
	extended := comQuery(environment, "43c22296-3bbd-43a4-9c00-5c0df6dd29a2")
	if extended == 0 {
		h.record("profile-interface-unavailable", 0)
		h.fail(3)
		return 0
	}
	profile, ok := comText(extended, env7UserDataFolder)
	comCall(extended, 2)
	if !ok || !strings.EqualFold(filepath.Clean(profile), filepath.Clean(h.profile)) {
		h.record("profile-rejected", 0)
		h.fail(3)
		return 0
	}
	h.record("profile-validated", 0)
	h.environment = environment
	comCall(environment, 1)
	completed := h.callback("6c4819f3-c9b7-4260-8127-c9f5bde7f68c", h.controllerCreated)
	h.record("controller-request", 0)
	result = comCall(environment, envCreateController, h.hwnd, completed)
	h.record("controller-return", result)
	if failed(result) {
		h.fail(3)
	}
	return 0
}

func (h *host) close() {
	if h.closing {
		return
	}
	h.closing = true
	h.record("close", 0)
	killTimer.Call(h.hwnd, 1)
	if h.controller != 0 {
		comCall(h.controller, controllerClose)
	}
	if h.core != 0 {
		comCall(h.core, 2)
		h.core = 0
	}
	if h.controller != 0 {
		comCall(h.controller, 2)
		h.controller = 0
	}
	if h.environment != 0 {
		comCall(h.environment, 2)
		h.environment = 0
	}
}

func dpiForWindow(hwnd uintptr) int32 {
	dpi, _, _ := getDPI.Call(hwnd)
	if dpi == 0 {
		return 96
	}
	return int32(dpi)
}

func workArea(hwnd uintptr) (monitorInfo, bool) {
	info := monitorInfo{size: uint32(unsafe.Sizeof(monitorInfo{}))}
	monitor, _, _ := monitorFromWindow.Call(hwnd, 2)
	ok, _, _ := getMonitorInfo.Call(monitor, uintptr(unsafe.Pointer(&info)))
	return info, ok != 0
}

func frameBorder(hwnd uintptr) int32 {
	if maximized, _, _ := isZoomed.Call(hwnd); maximized != 0 {
		return 0
	}
	return 6 * dpiForWindow(hwnd) / 96
}

func windowProcedure(hwnd, msg, wparam, lparam uintptr) uintptr {
	h := activeHost
	switch msg {
	case wmNCCalcSize:
		return 0 // The WebView owns the entire client area, including its titlebar.
	case wmGetMinMaxInfo:
		if lparam != 0 {
			limits := (*minMaxInfo)(unsafe.Pointer(lparam))
			dpi := dpiForWindow(hwnd)
			limits.minTrack = point{640 * dpi / 96, 480 * dpi / 96}
			if info, ok := workArea(hwnd); ok {
				limits.maxPosition = point{info.work.left - info.monitor.left, info.work.top - info.monitor.top}
				limits.maxSize = point{info.work.right - info.work.left, info.work.bottom - info.work.top}
				if limits.minTrack.x > limits.maxSize.x {
					limits.minTrack.x = limits.maxSize.x
				}
				if limits.minTrack.y > limits.maxSize.y {
					limits.minTrack.y = limits.maxSize.y
				}
			}
		}
		return 0
	case wmNCHitTest:
		if border := frameBorder(hwnd); border > 0 {
			var rect rectangle
			if ok, _, _ := getWindowRect.Call(hwnd, uintptr(unsafe.Pointer(&rect))); ok != 0 {
				x, y := int32(int16(lparam&0xFFFF)), int32(int16((lparam>>16)&0xFFFF))
				left, right := x < rect.left+border, x >= rect.right-border
				top, bottom := y < rect.top+border, y >= rect.bottom-border
				switch {
				case top && left:
					return 13
				case top && right:
					return 14
				case bottom && left:
					return 16
				case bottom && right:
					return 17
				case left:
					return 10
				case right:
					return 11
				case top:
					return 12
				case bottom:
					return 15
				}
			}
		}
		return 1 // HTCLIENT; the WebView processes CSS caption regions natively.
	case wmDPIChanged:
		if lparam != 0 {
			rect := (*rectangle)(unsafe.Pointer(lparam))
			setWindowPos.Call(hwnd, 0, uintptr(rect.left), uintptr(rect.top), uintptr(rect.right-rect.left), uintptr(rect.bottom-rect.top), 0x14)
		}
		return 0
	case wmSize:
		if h != nil && h.controller != 0 && !h.closing {
			visible := uintptr(1)
			if wparam == 1 {
				visible = 0
			}
			comCall(h.controller, controllerVisible, visible)
			if visible != 0 {
				h.resize()
			}
		}
	case wmMove:
		if h != nil && h.controller != 0 && !h.closing {
			comCall(h.controller, controllerPositionChanged)
		}
	case wmSetFocus:
		if h != nil && h.controller != 0 && !h.closing {
			comCall(h.controller, controllerFocus, 0)
		}
	case wmTimer:
		if h != nil && wparam == 1 && !h.ready {
			h.record("watchdog-timeout", 0)
			h.fail(3)
		}
		return 0
	case wmFrameColor:
		if productName == "development" && h != nil && h.hwnd == hwnd && !h.closing && wparam <= 0xffffff && lparam == 0 {
			h.changeBackground(windowColor(wparam))
		}
		return 0
	case wmOpenExternal:
		if h != nil && !h.closing && len(h.external) != 0 {
			address := h.external[0]
			h.external = h.external[1:]
			verb, value := wide("open"), wide(address)
			shellExecute.Call(hwnd, uintptr(unsafe.Pointer(&verb[0])), uintptr(unsafe.Pointer(&value[0])), 0, 0, 1)
		}
		return 0
	case wmClose:
		// A manual close which wins dispatch stays terminal, even if an async
		// initialization failure has already queued its own close message.
		if h != nil {
			h.record("manual-close", 0)
			h.exitCode = 0
			h.close()
		}
		destroyWindow.Call(hwnd)
		return 0
	case wmHostFailed:
		if h != nil {
			h.record("failure-close", 0)
			h.close()
		}
		destroyWindow.Call(hwnd)
		return 0
	case wmDestroy:
		if h != nil {
			h.close()
		}
		postQuit.Call(0)
		return 0
	}
	result, _, _ := defWindowProc.Call(hwnd, msg, wparam, lparam)
	return result
}

func installedEvergreen() bool {
	// Microsoft's official per-machine (32-bit registry view) and per-user
	// WebView2 Runtime client GUID; an Edge browser install does not qualify.
	path := wide(`SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`)
	name := wide("pv")
	for _, location := range []struct {
		root   syscall.Handle
		access uint32
	}{
		{syscall.HKEY_LOCAL_MACHINE, syscall.KEY_READ | syscall.KEY_WOW64_32KEY},
		{syscall.HKEY_CURRENT_USER, syscall.KEY_READ},
	} {
		var key syscall.Handle
		if syscall.RegOpenKeyEx(location.root, &path[0], 0, location.access, &key) != nil {
			continue
		}
		var kind uint32
		buffer := make([]uint16, 128)
		size := uint32(len(buffer) * 2)
		err := syscall.RegQueryValueEx(key, &name[0], nil, &kind, (*byte)(unsafe.Pointer(&buffer[0])), &size)
		syscall.RegCloseKey(key)
		if err == nil && kind == syscall.REG_SZ && stableRuntimeVersion(syscall.UTF16ToString(buffer)) {
			return true
		}
	}
	return false
}

func hostArguments(args []string) (launchAddress, string, string, bool) {
	values := map[string]string{}
	if len(args) != 6 {
		return launchAddress{}, "", "", false
	}
	for index := 0; index < len(args); index += 2 {
		key, value := args[index], args[index+1]
		if (key != "--url" && key != "--profile" && key != "--icon") || value == "" || strings.ContainsRune(value, 0) || values[key] != "" {
			return launchAddress{}, "", "", false
		}
		values[key] = value
	}
	address, err := parseLaunchAddress(values["--url"])
	profile, icon := values["--profile"], values["--icon"]
	if err != nil || !filepath.IsAbs(profile) || !filepath.IsAbs(icon) {
		return launchAddress{}, "", "", false
	}
	return address, filepath.Clean(profile), filepath.Clean(icon), true
}

func runHost() int {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	check := len(os.Args) == 2 && os.Args[1] == "--check-runtime"
	var address launchAddress
	var profile, icon string
	if !check {
		var ok bool
		address, profile, icon, ok = hostArguments(os.Args[1:])
		if !ok {
			return 3
		}
	}
	var diagnostics *startupDiagnostics
	if !check {
		diagnostics = openStartupDiagnostics()
		defer diagnostics.close()
		diagnostics.record("start", 0, false)
	}
	background := defaultWindowColor
	if productName == "development" {
		background = openingColor(os.Getenv("BLOCKHARBOR_WINDOW_COLOR"))
	}
	if prepareRuntimeEnvironment(background) != nil {
		diagnostics.record("runtime-settings-failed", 0, false)
		return 2
	}
	diagnostics.record("background-configured", 0, false)
	if !installedEvergreen() {
		diagnostics.record("runtime-unavailable", 0, false)
		return 2
	}
	executable, err := os.Executable()
	if err != nil {
		diagnostics.record("executable-unavailable", 0, false)
		return 2
	}
	loaderPath := wide(filepath.Join(filepath.Dir(executable), "WebView2Loader.dll"))
	library, _, _ := loadLibrary.Call(uintptr(unsafe.Pointer(&loaderPath[0])), 0, 0x900) // DLL_LOAD_DIR|SYSTEM32 only
	if library == 0 {
		diagnostics.record("loader-unavailable", 0, false)
		return 2
	}
	defer syscall.FreeLibrary(syscall.Handle(library))
	getVersion, err := syscall.GetProcAddress(syscall.Handle(library), "GetAvailableCoreWebView2BrowserVersionString")
	if err != nil {
		diagnostics.record("runtime-export-unavailable", 0, false)
		return 2
	}
	var versionPointer uintptr
	result, _, _ := syscall.SyscallN(getVersion, 0, uintptr(unsafe.Pointer(&versionPointer)))
	diagnostics.record("runtime-version-return", result, false)
	version := wideString(versionPointer)
	if versionPointer != 0 {
		coTaskMemFree.Call(versionPointer)
	}
	if failed(result) || !stableRuntimeVersion(version) {
		diagnostics.record("runtime-version-rejected", result, false)
		return 2
	}
	if check {
		return 0
	}
	if os.MkdirAll(profile, 0700) != nil {
		diagnostics.record("profile-create-failed", 0, false)
		return 3
	}
	createEnvironment, err := syscall.GetProcAddress(syscall.Handle(library), "CreateCoreWebView2EnvironmentWithOptions")
	if err != nil {
		diagnostics.record("environment-export-unavailable", 0, false)
		return 3
	}
	result, _, _ = coInitialize.Call(0, 2)
	diagnostics.record("sta-initialize", result, false)
	if failed(result) {
		return 3
	} // COINIT_APARTMENTTHREADED
	defer coUninitialize.Call()
	setDPIAwareness.Call(^uintptr(3)) // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
	appID := wide(productAppUserModelID)
	setAppID.Call(uintptr(unsafe.Pointer(&appID[0])))
	h := &host{address: address, profile: profile, diagnostics: diagnostics, background: background}
	activeHost = h
	defer h.close()
	instance, _, _ := getModule.Call(0)
	className, title := wide(windowClass), wide(windowTitle)
	cursor, _, _ := loadCursor.Call(0, 32512)
	brush, _, _ := createBrush.Call(background.colorRef())
	if brush == 0 {
		h.record("background-brush-failed", 0)
		return 3
	}
	iconPath := wide(icon)
	largeIcon, _, _ := loadImage.Call(0, uintptr(unsafe.Pointer(&iconPath[0])), 1, 256, 256, 0x10)
	smallIcon, _, _ := loadImage.Call(0, uintptr(unsafe.Pointer(&iconPath[0])), 1, 32, 32, 0x10)
	definition := windowClassEx{size: uint32(unsafe.Sizeof(windowClassEx{})), style: 0x0003,
		procedure: syscall.NewCallback(windowProcedure), instance: instance, icon: largeIcon,
		smallIcon: smallIcon, cursor: cursor, background: brush, name: uintptr(unsafe.Pointer(&className[0]))}
	if atom, _, _ := registerClass.Call(uintptr(unsafe.Pointer(&definition))); atom == 0 {
		deleteObject.Call(brush)
		h.record("window-class-failed", 0)
		return 3
	}
	work := rectangle{0, 0, 1360, 840}
	getWorkArea.Call(48, 0, uintptr(unsafe.Pointer(&work)), 0)
	width, height := int32(1360), int32(840)
	if width > work.right-work.left {
		width = work.right - work.left
	}
	if height > work.bottom-work.top {
		height = work.bottom - work.top
	}
	x, y := work.left+(work.right-work.left-width)/2, work.top+(work.bottom-work.top-height)/2
	// Resolve the selected monitor again before showing the launcher window.
	// Ignore stale bounds after a disconnect or a work area change.
	if b, ok := openingBounds(os.Getenv("BLOCKHARBOR_WINDOW_BOUNDS")); productName == "development" && ok {
		centre := uint64(uint32(b[0]+b[2]/2)) | uint64(uint32(b[1]+b[3]/2))<<32
		monitor, _, _ := user.NewProc("MonitorFromPoint").Call(uintptr(centre), 0)
		info := monitorInfo{size: uint32(unsafe.Sizeof(monitorInfo{}))}
		valid, _, _ := getMonitorInfo.Call(monitor, uintptr(unsafe.Pointer(&info)))
		if valid != 0 && b[0] >= info.work.left && b[1] >= info.work.top &&
			b[0]+b[2] <= info.work.right && b[1]+b[3] <= info.work.bottom {
			x, y, width, height = b[0], b[1], b[2], b[3]
		}
	}
	h.hwnd, _, _ = createWindow.Call(0x40000, uintptr(unsafe.Pointer(&className[0])), uintptr(unsafe.Pointer(&title[0])),
		windowStyle, uintptr(x), uintptr(y), uintptr(width), uintptr(height), 0, 0, instance, 0)
	if h.hwnd == 0 {
		h.record("window-create-failed", 0)
		return 3
	}
	if !h.removeSystemCaption() {
		h.record("window-frame-failed", 0)
		h.exitCode = 3
		destroyWindow.Call(h.hwnd)
		return 3
	}
	showWindow.Call(h.hwnd, 5)
	setTimer.Call(h.hwnd, 1, 30000, 0)
	h.record("window-ready", 0)
	dataFolder := wide(profile)
	completed := h.callback("4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d", h.environmentCreated)
	h.record("environment-request", 0)
	// The explicit application user-data folder is checked again in the
	// callback. Default environment options leave Windows account SSO disabled.
	result, _, _ = syscall.SyscallN(createEnvironment, 0, uintptr(unsafe.Pointer(&dataFolder[0])), 0, completed)
	h.record("environment-return", result)
	if failed(result) {
		h.fail(3)
	}
	var msg message
	for {
		status, _, _ := getMessage.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(status) < 0 {
			h.record("message-loop-failed", 0)
			h.exitCode = 3
			break
		}
		if status == 0 {
			break
		}
		translateMessage.Call(uintptr(unsafe.Pointer(&msg)))
		dispatchMessage.Call(uintptr(unsafe.Pointer(&msg)))
	}
	h.record("message-loop-ended", 0)
	runtime.KeepAlive(h.callbacks)
	return h.exitCode
}

func main() { os.Exit(runHost()) }
