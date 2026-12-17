//go:build windows

package main

import (
	"errors"
	"io/fs"
	"net/url"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

// Use Windows' SQLite, never a library supplied by the folder being deleted.
// The API remains read-only and is also used for pre-WinCred launcher versions.
type skinSQLite struct {
	module    syscall.Handle
	functions map[string]uintptr
	progress  uintptr
	deadline  time.Time
}

var ordinarySkinTable = regexp.MustCompile(`(?i)^CREATE[ \t\r\n]+TABLE[ \t\r\n]`)

func openSkinSQLite() (*skinSQLite, error) {
	name, _ := syscall.UTF16PtrFromString("winsqlite3.dll")
	handle, _, err := kernel.NewProc("LoadLibraryExW").Call(uintptr(unsafe.Pointer(name)), 0, 0x800)
	if handle == 0 {
		return nil, nativeError(err)
	}
	api := &skinSQLite{module: syscall.Handle(handle), functions: map[string]uintptr{}, deadline: time.Now().Add(2*time.Second)}
	for _, name := range []string{"sqlite3_open_v2", "sqlite3_close", "sqlite3_prepare_v2", "sqlite3_step", "sqlite3_finalize", "sqlite3_column_text", "sqlite3_column_bytes", "sqlite3_column_type", "sqlite3_progress_handler", "sqlite3_limit", "sqlite3_enable_load_extension"} {
		address, err := syscall.GetProcAddress(api.module, name)
		if err != nil {
			api.close()
			return nil, err
		}
		api.functions[name] = address
	}
	api.progress = syscall.NewCallback(func(_ uintptr) uintptr {
		if time.Now().After(api.deadline) {
			return 1
		}
		return 0
	})
	return api, nil
}

func (api *skinSQLite) close() { syscall.FreeLibrary(api.module) }
func (api *skinSQLite) call(name string, args ...uintptr) uintptr {
	value, _, _ := syscall.SyscallN(api.functions[name], args...)
	return value
}

func (api *skinSQLite) rows(db uintptr, sql string, limits []int, consume func([]string) error) error {
	text, _ := syscall.BytePtrFromString(sql)
	var statement uintptr
	// Keep Go-pointer conversions in the annotated syscall itself: an ordinary
	// variadic uintptr wrapper would lose stack/liveness guarantees.
	result, _, _ := syscall.SyscallN(api.functions["sqlite3_prepare_v2"], db, uintptr(unsafe.Pointer(text)), uintptr(len(sql)+1), uintptr(unsafe.Pointer(&statement)), 0)
	if result != 0 {
		return errors.New("не удалось прочитать таблицу ключей")
	}
	defer api.call("sqlite3_finalize", statement)
	for {
		if time.Now().After(api.deadline) {
			return errors.New("истекло время чтения ключей")
		}
		state := api.call("sqlite3_step", statement)
		if state == 101 {
			return nil // SQLITE_DONE
		}
		if state != 100 {
			return errors.New("повреждена таблица ключей")
		}
		row := make([]string, len(limits))
		for column, limit := range limits {
			kind := api.call("sqlite3_column_type", statement, uintptr(column))
			if kind != 3 {
				return errors.New("неверный тип записи ключа")
			}
			pointer := api.call("sqlite3_column_text", statement, uintptr(column))
			size := api.call("sqlite3_column_bytes", statement, uintptr(column))
			if size > uintptr(limit) || (size > 0 && pointer == 0) {
				return errors.New("неверный размер записи ключа")
			}
			if size > 0 {
				row[column] = string(unsafe.Slice((*byte)(unsafe.Pointer(pointer)), size))
			}
		}
		if err := consume(row); err != nil {
			return err
		}
	}
}

func (api *skinSQLite) readDatabase(filename string, read func(uintptr) error) error {
	uri := (&url.URL{Scheme: "file", Path: "/"+filepath.ToSlash(filename), RawQuery: "mode=ro&immutable=1"}).String()
	name, err := syscall.BytePtrFromString(uri)
	if err != nil {
		return err
	}
	var db uintptr
	result, _, _ := syscall.SyscallN(api.functions["sqlite3_open_v2"], uintptr(unsafe.Pointer(name)), uintptr(unsafe.Pointer(&db)), 1|0x40, 0)
	if db != 0 {
		defer api.call("sqlite3_close", db)
	}
	if result != 0 || db == 0 {
		return errors.New("не удалось открыть резервную базу ключей")
	}
	api.call("sqlite3_enable_load_extension", db, 0)
	api.call("sqlite3_progress_handler", db, 1000, api.progress, 0)
	for category, limit := range map[int]int{0: 1024*1024, 1: 16384, 2: 32, 3: 64, 4: 8, 7: 0, 9: 4} {
		api.call("sqlite3_limit", db, uintptr(category), uintptr(limit))
	}
	for _, sql := range []string{"PRAGMA query_only=ON", "PRAGMA trusted_schema=OFF"} {
		if err := api.rows(db, sql, nil, func([]string) error { return nil }); err != nil {
			return err
		}
	}
	return read(db)
}

func (api *skinSQLite) collectSkinOwners(db uintptr, owners *skinOwners) error {
	present := false
	err := api.rows(db, "SELECT type,sql FROM sqlite_master WHERE name='skin_network_identity'", []int{16, 8192}, func(row []string) error {
		if present || row[0] != "table" || !ordinarySkinTable.MatchString(strings.TrimSpace(row[1])) {
			return errors.New("неверный тип таблицы ключей")
		}
		present = true
		return nil
	})
	if err != nil || !present {
		return err
	}
	count := 0
	return api.rows(db, "SELECT origin,profile,username,token FROM skin_network_identity LIMIT 129", []int{512, 128, 128, 256}, func(row []string) error {
		count++
		if count > maxSkinNames {
			return errors.New("слишком много записей ключей")
		}
		name := row[2]
		if name == "" {
			name = row[1]
		}
		owners.add(row[0], name, row[3])
		return nil
	})
}

// Parent directory pins are held by removeData / coordinator. The native leaf
// pin denies writes and replacement until immutable SQLite closes. Every
// sidecar (including an abandoned journal) is rejected; we never repair a DB.
func (c *coordinator) readPinnedDatabase(api *skinSQLite, name string, read func(uintptr) error) error {
	info, err := c.root.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || linkedEntry(info) || info.Size() <= 0 || info.Size() > 64*1024*1024 {
		return errors.New("база ключей перенаправлена или повреждена")
	}
	for _, suffix := range []string{"-journal", "-wal", "-shm"} {
		if _, err := c.root.Lstat(name+suffix); !errors.Is(err, fs.ErrNotExist) {
			return errors.New("база ключей имеет незавершённый журнал")
		}
	}
	filename := filepath.Join(c.canonical, filepath.FromSlash(name))
	handle, err := openNative(filename, syscall.GENERIC_READ, syscall.FILE_SHARE_READ, syscall.OPEN_EXISTING, openReparse)
	if err != nil {
		return err
	}
	defer syscall.CloseHandle(handle)
	var native syscall.ByHandleFileInformation
	if err = syscall.GetFileInformationByHandle(handle, &native); err != nil {
		return err
	}
	if native.FileAttributes&(reparsePoint|syscall.FILE_ATTRIBUTE_DIRECTORY) != 0 || native.FileSizeHigh != 0 || native.FileSizeLow > 64*1024*1024 {
		return errors.New("база ключей изменена")
	}
	actual, err := finalPath(handle)
	expected := normalizePath(filename)
	if err == nil && !strings.EqualFold(actual, expected) {
		// Expand DOS 8.3 components without resolving reparse targets. Keep
		// the original read-only leaf handle pinned, as pinDirectory does.
		expected, err = longNamePath(filename)
	}
	if err != nil || !strings.EqualFold(actual, expected) {
		return errors.New("путь базы ключей изменён")
	}
	file, err := c.root.Open(name)
	if err != nil {
		return err
	}
	err = sameFile(syscall.Handle(file.Fd()), native)
	file.Close()
	if err != nil {
		return err
	}
	// A sidecar may have appeared between the first check and the leaf pin.
	for _, suffix := range []string{"-journal", "-wal", "-shm"} {
		if _, err := c.root.Lstat(name+suffix); !errors.Is(err, fs.ErrNotExist) {
			return errors.New("журнал базы ключей изменён")
		}
	}
	return api.readDatabase(filename, read)
}

func (c *coordinator) collectSkinDatabase(api *skinSQLite, name string, owners *skinOwners) error {
	return c.readPinnedDatabase(api, name, func(db uintptr) error {
		return api.collectSkinOwners(db, owners)
	})
}

func (c *coordinator) collectDatabaseSkinOwners(owners *skinOwners) {
	names := []string{"settings.sqlite3"}
	if info, err := c.root.Lstat("rollback"); err == nil {
		if !info.IsDir() || linkedEntry(info) { owners.Incomplete = true } else if err := c.pinDir("rollback"); err != nil {
			owners.Incomplete = true
		} else {
			defer func() { c.pins["rollback"].close(); delete(c.pins, "rollback") }()
			entries, err := readDir(c.root, "rollback")
			if err != nil { owners.Incomplete = true } else {
				var backups []string
				for _, entry := range entries {
					if strings.HasPrefix(entry.Name(), "settings-before-") && strings.HasSuffix(entry.Name(), ".sqlite3") {
						backups = append(backups, "rollback/"+entry.Name())
					}
				}
				sort.Sort(sort.Reverse(sort.StringSlice(backups)))
				if len(backups) > 24 {
					owners.Incomplete = true
					backups = backups[:24]
				}
				names = append(names, backups...)
			}
		}
	} else if !errors.Is(err, fs.ErrNotExist) { owners.Incomplete = true }
	api, err := openSkinSQLite()
	if err != nil {
		// No database is normal for a never-launched installation; lack of the
		// optional system SQLite cannot prevent clearing its Windows credentials.
		for _, name := range names {
			if _, err := c.root.Lstat(name); !errors.Is(err, fs.ErrNotExist) {
				owners.Incomplete = true
			}
		}
		return
	}
	defer api.close()
	for _, name := range names {
		if err := c.collectSkinDatabase(api, name, owners); err != nil {
			owners.Incomplete = true
		}
	}
}
