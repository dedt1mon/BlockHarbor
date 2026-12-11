//go:build windows

package main

import (
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"unsafe"
)

func gateFixture(t *testing.T) (*coordinator, []byte) {
	t.Helper()
	root, dir := fixture(t)
	c := &coordinator{root: root, canonical: dir, locks: map[string]syscall.Handle{}, pins: map[string]*directoryPin{}, gate: "aaaaaaaaaaaaaaaaaaaaaaaa"}
	t.Cleanup(c.close)
	for _, name := range []string{"logs", "launcher-sessions"} {
		if err := c.pinDir(name); err != nil {
			t.Fatal(err)
		}
	}
	for _, name := range []string{"logs/startup.log", "launcher-sessions/operations.lock", "launcher-sessions/registry.lock"} {
		if err := c.acquire(name); err != nil {
			t.Fatal(err)
		}
	}
	own, err := currentIdentity(uint32(os.Getpid()))
	if err != nil || own == nil {
		t.Fatal(own, err)
	}
	data, err := json.Marshal(map[string]any{"format": 1, "session": c.gate, "helper": own, "purpose": "uninstall"})
	if err != nil {
		t.Fatal(err)
	}
	return c, data
}

func TestWindowsPublishGateKeepsDirectoryPinnedAndFlushesBeforeCleanup(t *testing.T) {
	c, data := gateFixture(t)
	writeFixture(t, c.root, "worlds/keep.txt", "personal data")
	// These exact directory sharing permissions caused the user's renameat
	// failure. Publication must work without dropping or weakening the pin.
	if err := c.publishGate(data); err != nil {
		t.Fatal("publication under pinned launcher-sessions:", err)
	}
	actual, err := readRecord(c.root, "launcher-sessions/update.json")
	if err != nil || string(actual) != string(data) || !c.gateWritten {
		t.Fatal("complete gate not published:", string(actual), err)
	}
	if err := os.Rename(filepath.Join(c.canonical, "launcher-sessions"), filepath.Join(c.canonical, "moved-sessions")); err == nil {
		t.Fatal("publication weakened parent directory pin")
	}
	if alive := checkUpdate(actual, processAlive); alive == nil {
		t.Fatal("published helper gate does not block another launch")
	}
	c.close()
	if _, err := c.root.Stat("launcher-sessions/update.json"); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("own gate left after aborted cleanup:", err)
	}
	if saved, err := c.root.ReadFile("worlds/keep.txt"); err != nil || string(saved) != "personal data" {
		t.Fatal("publication touched personal files:", err)
	}
	// An interrupted/declined uninstall must not make the next launcher fail.
	h, err := openNative(filepath.Join(c.canonical, "logs/startup.log"), syscall.GENERIC_WRITE, syscall.FILE_SHARE_READ|syscall.FILE_SHARE_WRITE, syscall.OPEN_EXISTING, 0)
	if err != nil {
		t.Fatal("bootstrap barrier leaked after abort:", err)
	}
	syscall.CloseHandle(h)
}

func TestWindowsPublishGateReplacesOnlyStaleState(t *testing.T) {
	for _, state := range []string{"missing", "stale", "live", "malformed"} {
		t.Run(state, func(t *testing.T) {
			c, data := gateFixture(t)
			previous := ""
			switch state {
			case "stale":
				// Same PID and impossible birth time is stale, never a PID-only
				// claim that could accidentally identify an unrelated process.
				previous = `{"format":1,"session":"bbbbbbbbbbbbbbbbbbbbbbbb","helper":{"pid":` + strconv.Itoa(os.Getpid()) + `,"birth":"1"}}`
			case "live":
				previous = string(data)
			case "malformed":
				previous = `{"format":1,`
			}
			if previous != "" {
				writeFixture(t, c.root, "launcher-sessions/update.json", previous)
			}
			err := c.publishGate(data)
			blocked := state == "live" || state == "malformed"
			if (err != nil) != blocked {
				t.Fatalf("state %s: %v", state, err)
			}
			if blocked {
				actual, readErr := c.root.ReadFile("launcher-sessions/update.json")
				if readErr != nil || string(actual) != previous || c.gateWritten {
					t.Fatal("live/invalid updater gate was overwritten:", readErr)
				}
			}
		})
	}
}

func TestWindowsFailedGateWriteIsRemovedAndCanRetry(t *testing.T) {
	c, data := gateFixture(t)
	writeFixture(t, c.root, "worlds/keep.txt", "personal data")
	err := c.publishGateWith(data, func(file gateWriter, data []byte) error {
		_, err := file.Write(data[:9])
		if err != nil {
			return err
		}
		return io.ErrShortWrite
	})
	if !errors.Is(err, io.ErrShortWrite) || c.gateWritten {
		t.Fatal("partial write accepted:", err)
	}
	if _, err := c.root.Stat("launcher-sessions/update.json"); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("partial gate survived failed write:", err)
	}
	if actual, err := c.root.ReadFile("worlds/keep.txt"); err != nil || string(actual) != "personal data" {
		t.Fatal("failed publication touched personal files:", err)
	}
	if err := c.publishGate(data); err != nil {
		t.Fatal("safe retry after failed publication:", err)
	}
}

func TestWindowsPinnedGateCompletesFixtureCleanupAndReleasesEveryBarrier(t *testing.T) {
	c, data := gateFixture(t)
	for _, name := range []string{"activation-v10", "activation-v10/.session"} {
		if err := c.pinDir(name); err != nil {
			t.Fatal(err)
		}
	}
	if err := c.acquire("activation-v10/.session/owner.lock"); err != nil {
		t.Fatal(err)
	}
	writeFixture(t, c.root, "instances/example/saves/world/level.dat", "fixture only")
	writeFixture(t, c.root, "settings.json", "fixture only")
	if err := c.publishGate(data); err != nil {
		t.Fatal(err)
	}
	preserve := map[string]bool{"launcher-sessions/update.json": true}
	for name := range c.locks {
		preserve[name] = true
	}
	if err := removeProtected(c.root, preserve); err != nil {
		t.Fatal("fixture data cleanup failed:", err)
	}
	if err := c.finish(); err != nil {
		t.Fatal("gate/lock teardown failed:", err)
	}
	remaining, err := readDir(c.root, ".")
	if err != nil || len(remaining) != 0 || len(c.locks) != 0 || len(c.pins) != 0 || c.gateWritten {
		t.Fatal("cleanup left entries or held barriers:", remaining, err)
	}
	// A later fresh install/launch can create its state normally after success.
	writeFixture(t, c.root, "logs/startup.log", "new launch")
}

func TestWindowsPublishGateRequiresAllBarriers(t *testing.T) {
	for _, missing := range []string{"logs/startup.log", "launcher-sessions/operations.lock", "launcher-sessions/registry.lock"} {
		t.Run(missing, func(t *testing.T) {
			c, data := gateFixture(t)
			c.releaseLock(missing)
			if err := c.publishGate(data); err == nil {
				t.Fatal("gate published without", missing)
			}
			if _, err := c.root.Stat("launcher-sessions/update.json"); !errors.Is(err, os.ErrNotExist) {
				t.Fatal("gate created despite a missing barrier:", err)
			}
		})
	}
}

// These tests use temporary fixtures only. Cross-compilation is checked on other
// platforms; executing this file requires a real Windows runner.
func TestWindowsBootstrapHandleBlocksAppend(t *testing.T) {
	root, dir := fixture(t)
	writeFixture(t, root, "logs/startup.log", "old")
	c := &coordinator{root: root, canonical: dir, locks: map[string]syscall.Handle{}, pins: map[string]*directoryPin{}}
	defer c.close()
	if err := c.acquire("logs/startup.log"); err != nil {
		t.Fatal(err)
	}
	if f, err := os.OpenFile(filepath.Join(dir, "logs/startup.log"), os.O_WRONLY|os.O_APPEND, 0600); err == nil {
		f.Close()
		t.Fatal("bootstrap can append while cleanup holds the barrier")
	}
	c.releaseLock("logs/startup.log")
	f, err := os.OpenFile(filepath.Join(dir, "logs/startup.log"), os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		t.Fatal("barrier not released:", err)
	}
	f.Close()
}

func TestWindowsLegacyByteLockMatchesLauncher(t *testing.T) {
	root, dir := fixture(t)
	name := "activation-v10/.session/owner.lock"
	writeFixture(t, root, name, "")
	c := &coordinator{root: root, canonical: dir, locks: map[string]syscall.Handle{}, pins: map[string]*directoryPin{}}
	defer c.close()
	h, err := openNative(filepath.Join(dir, filepath.FromSlash(name)), syscall.GENERIC_READ|syscall.GENERIC_WRITE, syscall.FILE_SHARE_READ|syscall.FILE_SHARE_WRITE, syscall.OPEN_EXISTING, 0)
	if err != nil {
		t.Fatal(err)
	}
	var ov syscall.Overlapped
	ok, _, nativeErr := lockFile.Call(uintptr(h), 1, 0, 1, 0, uintptr(unsafe.Pointer(&ov)))
	if ok == 0 {
		syscall.CloseHandle(h)
		t.Fatal(nativeErr)
	}
	if err := c.acquire(name); err == nil {
		syscall.CloseHandle(h)
		t.Fatal("cleanup ignored live shared launcher lock")
	}
	syscall.CloseHandle(h)
	if err := c.acquire(name); err != nil {
		t.Fatal("stale lock file blocks cleanup:", err)
	}
}

func TestWindowsRootPinsAndJunctionRemoval(t *testing.T) {
	dir := t.TempDir()
	data := filepath.Join(dir, productDataDirectory)
	outside := t.TempDir()
	if err := os.Mkdir(data, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(outside, "keep.txt"), []byte("outside"), 0600); err != nil {
		t.Fatal(err)
	}
	command := exec.Command("cmd.exe", "/d", "/c", "mklink", "/J", filepath.Join(data, "junction"), outside)
	if output, err := command.CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %s (%v)", output, err)
	}
	parent, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer parent.Close()
	pin, err := pinDirectory(data, false, true)
	if err != nil {
		t.Fatal(err)
	}
	defer pin.close()
	root, err := parent.OpenRoot(productDataDirectory)
	if err != nil {
		t.Fatal("Root's sharing is incompatible with DELETE pin:", err)
	}
	if err := removeProtected(root, map[string]bool{}); err != nil {
		root.Close()
		t.Fatal(err)
	}
	root.Close()
	if data, err := os.ReadFile(filepath.Join(outside, "keep.txt")); err != nil || string(data) != "outside" {
		t.Fatal("junction target changed", err)
	}
	if err := deletePinned(pin); err != nil {
		t.Fatal(err)
	}
	pin.close()
	if _, err := os.Stat(data); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("root not deleted", err)
	}
}

func shortPathFixture(t *testing.T, name string) string {
	t.Helper()
	pointer, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		t.Fatal(err)
	}
	buf := make([]uint16, 32768)
	n, _, nativeErr := kernel.NewProc("GetShortPathNameW").Call(uintptr(unsafe.Pointer(pointer)), uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)))
	if n == 0 || n >= uintptr(len(buf)) {
		t.Fatal("GetShortPathNameW:", nativeError(nativeErr))
	}
	short := normalizePath(syscall.UTF16ToString(buf[:n]))
	if strings.EqualFold(short, normalizePath(name)) {
		t.Skip("temporary volume does not expose DOS short-name aliases")
	}
	return short
}

func TestWindowsDirectoryPinsAcceptShortAncestorAndKeepIdentity(t *testing.T) {
	base := t.TempDir()
	parentName := filepath.Join(base, "Directory pin parent with spaces")
	data := filepath.Join(parentName, productDataDirectory)
	if err := os.MkdirAll(data, 0700); err != nil {
		t.Fatal(err)
	}
	parentName, err := canonicalDirectory(parentName)
	if err != nil {
		t.Fatal(err)
	}
	data = filepath.Join(parentName, productDataDirectory)
	shortParent := shortPathFixture(t, parentName)
	parent, err := pinDirectory(shortParent, false, false)
	if err != nil {
		t.Fatal("short ancestor rejected:", err)
	}
	defer parent.close()
	pin, err := pinDirectory(filepath.Join(shortParent, productDataDirectory), false, true)
	if err != nil {
		t.Fatal("directory under short ancestor rejected:", err)
	}
	defer pin.close()
	if err := os.Rename(parentName, parentName+"-moved"); err == nil {
		t.Fatal("parent pin allowed rename")
	}
	if err := os.Rename(data, data+"-moved"); err == nil {
		t.Fatal("directory pin allowed rename")
	}
	for _, item := range []struct {
		name string
		same bool
	}{{data, true}, {parentName, false}} {
		h, err := openNative(item.name, readAttributes, syscall.FILE_SHARE_READ|syscall.FILE_SHARE_WRITE|syscall.FILE_SHARE_DELETE, syscall.OPEN_EXISTING, backupSemantics|openReparse)
		if err != nil {
			t.Fatal(err)
		}
		err = sameFile(h, pin.info)
		syscall.CloseHandle(h)
		if (err == nil) != item.same {
			t.Fatalf("identity check for %s: %v", item.name, err)
		}
	}
	if err := deletePinned(pin); err != nil {
		t.Fatal(err)
	}
	pin.close()
	if _, err := os.Stat(data); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("short-path pin did not remove its exact directory:", err)
	}
}

func TestWindowsDirectoryPinsRejectLeafAndAncestorJunctions(t *testing.T) {
	base, err := canonicalDirectory(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	outside := t.TempDir()
	child := filepath.Join(outside, productDataDirectory)
	if err := os.Mkdir(child, 0700); err != nil {
		t.Fatal(err)
	}
	keep := filepath.Join(child, "keep.txt")
	if err := os.WriteFile(keep, []byte("outside"), 0600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(base, "Redirected parent")
	command := exec.Command("cmd.exe", "/d", "/c", "mklink", "/J", link, outside)
	if output, err := command.CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %s (%v)", output, err)
	}
	parent, err := pinDirectory(base, false, false)
	if err != nil {
		t.Fatal(err)
	}
	defer parent.close()
	for _, item := range []struct {
		name      string
		allowLink bool
	}{{link, false}, {filepath.Join(link, productDataDirectory), false}, {filepath.Join(link, productDataDirectory), true}} {
		pin, err := pinDirectory(item.name, item.allowLink, false)
		if err == nil {
			pin.close()
			t.Fatalf("redirected path accepted: %s (allowLink=%v)", item.name, item.allowLink)
		}
	}
	// The explicitly permitted final junction can still be removed as a link;
	// allowLink must never authorize traversing it to a child in another tree.
	pin, err := pinDirectory(link, true, true)
	if err != nil {
		t.Fatal("explicit link-only pin rejected:", err)
	}
	defer pin.close()
	if err := deletePinned(pin); err != nil {
		t.Fatal(err)
	}
	pin.close()
	if _, err := os.Lstat(link); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("junction itself was not removed:", err)
	}
	if data, err := os.ReadFile(keep); err != nil || string(data) != "outside" {
		t.Fatal("junction target changed:", err)
	}
}

func TestWindowsProcessBirthProtectsAgainstPIDReuse(t *testing.T) {
	id, err := currentIdentity(uint32(os.Getpid()))
	if err != nil || id == nil {
		t.Fatal(id, err)
	}
	if alive, err := processAlive(*id); err != nil || !alive {
		t.Fatal("own process not recognized", err)
	}
	birth, _ := strconv.ParseUint(id.Birth, 10, 64)
	id.Birth = strconv.FormatUint(birth+1, 10)
	if alive, err := processAlive(*id); err != nil || alive {
		t.Fatal("PID reused identity considered alive", err)
	}
}
