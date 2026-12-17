// BlockHarbor native Windows entry point. Build with tools/build_windows.py.
package main

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

var kernel = syscall.NewLazyDLL("kernel32.dll")

func wide(s string) *uint16 { p, _ := syscall.UTF16PtrFromString(s); return p }
func showError(msg string) {
	syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(wide(msg))), uintptr(unsafe.Pointer(wide(productDisplayName))), 0x10)
}

func prepare(data string, source payload, log io.Writer) (string, bool, error) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	name, _ := syscall.UTF16PtrFromString(productBootstrapMutexPrefix + source.digest[:16])
	handle, _, err := kernel.NewProc("CreateMutexW").Call(0, 0, uintptr(unsafe.Pointer(name)))
	if handle == 0 {
		return "", false, err
	}
	defer syscall.CloseHandle(syscall.Handle(handle))
	wait, _, err := kernel.NewProc("WaitForSingleObject").Call(handle, 0xffffffff)
	if wait != 0 && wait != 0x80 {
		return "", false, err
	}
	defer kernel.NewProc("ReleaseMutex").Call(handle)
	// The first UI does not exist until these bundled files are ready. Keep the
	// stages in startup.log and pass completion only to this child window; no
	// terminal or persistent cross-window status file is needed.
	return provisionLogged(filepath.Join(data, "app"), source, log)
}

func openBootstrapLog(path string, isolated bool) (*os.File, error) {
	log, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600)
	if err != nil || !isolated {
		return log, err
	}
	var info syscall.ByHandleFileInformation
	buffer := make([]uint16, 32768)
	length, _, pathErr := kernel.NewProc("GetFinalPathNameByHandleW").Call(
		log.Fd(), uintptr(unsafe.Pointer(&buffer[0])), uintptr(len(buffer)), 0)
	actual := ""
	if length > 0 && length < uintptr(len(buffer)) {
		actual = syscall.UTF16ToString(buffer[:length])
		if strings.HasPrefix(actual, `\\?\UNC\`) {
			actual = `\\` + actual[8:]
		} else {
			actual = strings.TrimPrefix(actual, `\\?\`)
		}
	}
	if err := syscall.GetFileInformationByHandle(syscall.Handle(log.Fd()), &info); err != nil {
		log.Close()
		return nil, err
	}
	if actual == "" {
		log.Close()
		return nil, fmt.Errorf("Не удалось проверить файл журнала Development: %v", pathErr)
	}
	if info.NumberOfLinks != 1 || info.FileAttributes&syscall.FILE_ATTRIBUTE_REPARSE_POINT != 0 ||
		!strings.EqualFold(filepath.Clean(actual), filepath.Clean(path)) {
		log.Close()
		return nil, fmt.Errorf("Журнал BlockHarbor Development перенаправлен или используется другим файлом.")
	}
	return log, nil
}

// The launcher owns this transient overlay. It never accepts input or enters
// Alt+Tab. Render from the EXE's own icon resource before touching the payload.
func showSplash(args []string) bool {
	for _, arg := range args {
		switch arg {
		case "--no-browser", "--prepare-legacy-acceptance", "--desktop-host", "--help", "-h":
			return false
		}
	}
	return true
}

// GDI returns an antialiased white glyph mask. Convert it to premultiplied
// BGRA, adding a narrow dark edge for legibility on a light desktop.
func splashText(pixels []uint32, width, height int) {
	mask := make([]byte, len(pixels))
	for i, px := range pixels {
		mask[i] = byte(px)
	}
	for i, ink := range mask {
		a := uint32(ink)
		if i >= width+1 && i < width*(height-1)-1 {
			var edge byte
			for _, off := range []int{-width - 1, -width, -width + 1, -1, 1, width} {
				if mask[i+off] > edge {
					edge = mask[i+off]
				}
			}
			a += (255 - a) * uint32(edge) * 3 / (255 * 4)
		}
		pixels[i] = a<<24 | uint32(ink)*0x10101
	}
}

// The native loading indicator precedes the launcher database. Keep its
// cube neutral until the selected seasonal palette takes over, without
// opening SQLite or launching a second settings reader in the bootstrap.
func neutralSplash(pixels []uint32) {
	for i, px := range pixels {
		y := (77*(px>>16&255) + 150*(px>>8&255) + 29*(px&255) + 128) >> 8
		pixels[i] = px&0xff000000 | y*0x10101
	}
}

func runSplash(done <-chan struct{}) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	user := syscall.NewLazyDLL("user32.dll")
	gdi := syscall.NewLazyDLL("gdi32.dll")
	var cursor uint64 // two signed LONGs passed as one POINT on Win64
	user.NewProc("GetCursorPos").Call(uintptr(unsafe.Pointer(&cursor)))
	monitor, _, _ := user.NewProc("MonitorFromPoint").Call(uintptr(cursor), 2)
	var screen [10]int32
	screen[0] = 40 // sizeof(MONITORINFO)
	if ok, _, _ := user.NewProc("GetMonitorInfoW").Call(monitor, uintptr(unsafe.Pointer(&screen))); ok == 0 {
		return
	}
	const width, height, size = 320, 166, 100
	x := (screen[5] + screen[7] - width) / 2
	y := (screen[6] + screen[8] - height) / 2
	module, _, _ := kernel.NewProc("GetModuleHandleW").Call(0)
	// WS_EX_LAYERED | NOACTIVATE | TRANSPARENT | TOOLWINDOW, WS_POPUP.
	win, _, _ := user.NewProc("CreateWindowExW").Call(0x080800A0, uintptr(unsafe.Pointer(wide("STATIC"))), 0, 0x80000000,
		uintptr(x), uintptr(y), width, height, 0, 0, module, 0)
	if win == 0 {
		return
	}
	defer user.NewProc("DestroyWindow").Call(win)
	dc, _, _ := gdi.NewProc("CreateCompatibleDC").Call(0)
	if dc == 0 {
		return
	}
	defer gdi.NewProc("DeleteDC").Call(dc)
	info := [11]int32{40, width, -height, 32<<16 | 1}
	var bits unsafe.Pointer
	bitmap, _, _ := gdi.NewProc("CreateDIBSection").Call(dc, uintptr(unsafe.Pointer(&info)), 0,
		uintptr(unsafe.Pointer(&bits)), 0, 0)
	if bitmap == 0 || bits == nil {
		return
	}
	defer gdi.NewProc("DeleteObject").Call(bitmap)
	selectObject := gdi.NewProc("SelectObject")
	old, _, _ := selectObject.Call(dc, bitmap)
	if old == 0 {
		return
	}
	defer selectObject.Call(dc, old)
	font, _, _ := gdi.NewProc("CreateFontW").Call(38, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 4, 0,
		uintptr(unsafe.Pointer(wide("Segoe UI"))))
	if font == 0 {
		return
	}
	defer gdi.NewProc("DeleteObject").Call(font)
	prev, _, _ := selectObject.Call(dc, font)
	defer selectObject.Call(dc, prev)
	gdi.NewProc("SetBkMode").Call(dc, 1)
	gdi.NewProc("SetTextColor").Call(dc, 0xFFFFFF)
	label := [4]int32{0, size + 5, width, height}
	user.NewProc("DrawTextW").Call(dc, uintptr(unsafe.Pointer(wide("BlockHarbor"))), 11,
		uintptr(unsafe.Pointer(&label)), 0x25) // center, vcenter, single line
	gdi.NewProc("GdiFlush").Call()
	splashText(unsafe.Slice((*uint32)(bits), width*height), width, height)
	icon, _, _ := user.NewProc("LoadImageW").Call(module, 1, 1, size, size, 0)
	if icon != 0 {
		defer user.NewProc("DestroyIcon").Call(icon)
		user.NewProc("DrawIconEx").Call(dc, (width-size)/2, 4, icon, size, size, 0, 0, 3)
		if productName == "development" {
			gdi.NewProc("GdiFlush").Call()
			neutralSplash(unsafe.Slice((*uint32)(bits), width*(size+4)))
		}
	}
	var origin [2]int32
	extent := [2]int32{width, height}
	blend := [4]byte{0, 0, 255, 1}
	if ok, _, _ := user.NewProc("UpdateLayeredWindow").Call(win, 0, 0, uintptr(unsafe.Pointer(&extent)),
		dc, uintptr(unsafe.Pointer(&origin)), 0, uintptr(unsafe.Pointer(&blend)), 2); ok == 0 {
		return
	}
	readyName := fmt.Sprintf(`Local\BlockHarbor.BootstrapReady.%d`, os.Getpid())
	ready, _, _ := kernel.NewProc("CreateEventW").Call(0, 1, 0, uintptr(unsafe.Pointer(wide(readyName))))
	if ready == 0 {
		return
	}
	defer syscall.CloseHandle(syscall.Handle(ready))
	user.NewProc("ShowWindow").Call(win, 4) // SW_SHOWNOACTIVATE
	peek := user.NewProc("PeekMessageW")
	dispatch := user.NewProc("DispatchMessageW")
	wait := kernel.NewProc("WaitForSingleObject")
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		select {
		case <-done:
			return
		default:
		}
		var msg [8]uintptr
		for i := 0; i < 32; i++ {
			if found, _, _ := peek.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0, 1); found == 0 {
				break
			}
			dispatch.Call(uintptr(unsafe.Pointer(&msg)))
		}
		if result, _, _ := wait.Call(ready, 40); result != 258 { // WAIT_TIMEOUT
			return
		}
	}
}

func run() error {
	if showSplash(os.Args[1:]) {
		done := make(chan struct{})
		defer close(done)
		go runSplash(done)
	}
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	f, err := os.Open(executable)
	if err != nil {
		return err
	}
	defer f.Close()
	source, err := readPayload(f)
	if err != nil {
		return err
	}
	if err := verifyProductIdentity(source, productName); err != nil {
		return err
	}
	base, err := os.UserCacheDir()
	if err != nil {
		return err
	}
	if productName == "development" {
		// Resolve the user's base once, then reject aliases beneath our own
		// product directory rather than following them into another product.
		base, err = filepath.EvalSymlinks(base)
		if err != nil {
			return err
		}
	}
	data := filepath.Join(base, productDataDirectory)
	if productName == "development" {
		if err := validateBootstrapPaths(data, source.digest); err != nil {
			return err
		}
	}
	logs := filepath.Join(data, "logs")
	if err = os.MkdirAll(logs, 0700); err != nil {
		return err
	}
	logPath := filepath.Join(logs, "startup.log")
	log, err := openBootstrapLog(logPath, productName == "development")
	if err != nil {
		return err
	}
	defer log.Close()
	root, prepared, err := prepare(data, source, log)
	if err != nil {
		fmt.Fprintln(log, err)
		return fmt.Errorf("Не удалось подготовить BlockHarbor — %w\nЖурнал %s", err, logPath)
	}
	arguments := []string{"-B", "-X", "utf8", filepath.Join(root, "main.py")}
	arguments = append(arguments, os.Args[1:]...)
	cmd := exec.Command(filepath.Join(root, "runtime", "pythonw.exe"), arguments...)
	cmd.Env = bootstrapEnvironment(os.Environ(), executable, os.Getpid(), prepared)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000} // CREATE_NO_WINDOW; pythonw remains a GUI host.
	cmd.Dir, cmd.Stdout, cmd.Stderr = root, log, log
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("Ошибка запуска BlockHarbor (%v). Журнал %s", err, logPath)
	}
	return nil
}
func main() {
	if err := run(); err != nil {
		showError(err.Error())
		os.Exit(1)
	}
}
