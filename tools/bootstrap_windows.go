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

func run() error {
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
