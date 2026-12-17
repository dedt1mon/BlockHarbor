//go:build windows

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"unsafe"
)

func createSettingsFixture(t *testing.T, path string, statements ...string) {
	t.Helper()
	api, err := openSkinSQLite()
	if err != nil {
		t.Fatal(err)
	}
	defer api.close()
	name, err := syscall.BytePtrFromString(path)
	if err != nil {
		t.Fatal(err)
	}
	var db uintptr
	result, _, _ := syscall.SyscallN(api.functions["sqlite3_open_v2"], uintptr(unsafe.Pointer(name)), uintptr(unsafe.Pointer(&db)), 6, 0)
	if db != 0 {
		defer api.call("sqlite3_close", db)
	}
	if result != 0 {
		t.Fatal("fixture open", result)
	}
	for _, sql := range statements {
		if err := api.rows(db, sql, nil, func([]string) error { return nil }); err != nil {
			t.Fatal("fixture SQL", err)
		}
	}
}

func TestWindowsWizardSeason(t *testing.T) {
	const table = "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
	const insert = "INSERT INTO settings VALUES ('uiSeason', '"
	for _, test := range []struct {
		value string
		want  int
	}{
		{"winter", 81}, {"spring", 82}, {"summer", 83}, {"autumn", 84},
		{"auto", 0}, {"WiNtEr", 0}, {"", 0}, {"winter/../", 0},
	} {
		t.Run(test.value, func(t *testing.T) {
			dir := filepath.Join(t.TempDir(), "Мои настройки")
			if err := os.Mkdir(dir, 0700); err != nil {
				t.Fatal(err)
			}
			path := filepath.Join(dir, "settings.sqlite3")
			if wizardSeason(dir) != 0 {
				t.Fatal("empty directory did not use the calendar")
			}
			createSettingsFixture(t, path, table, insert+test.value+"')", "INSERT INTO settings VALUES ('theme', 'dark')")
			before, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if got := wizardSeason(dir); got != test.want {
				t.Fatalf("wizardSeason(%q) = %d, want %d", test.value, got, test.want)
			}
			after, err := os.ReadFile(path)
			files, listErr := os.ReadDir(dir)
			if err != nil || listErr != nil || len(files) != 1 || !bytes.Equal(before, after) {
				t.Fatal("wizard changed settings")
			}
			if err := os.WriteFile(path+"-wal", []byte("busy"), 0600); err != nil {
				t.Fatal(err)
			}
			if wizardSeason(dir) != 0 {
				t.Fatal("wizard trusted a busy database")
			}
		})
	}
	for _, sql := range [][]string{
		{table},
		{"CREATE VIEW settings AS SELECT 'uiSeason' AS key, 'winter' AS value"},
		{"CREATE TABLE settings(key TEXT, value TEXT)", insert + "winter')", insert + "spring')"},
	} {
		dir := t.TempDir()
		createSettingsFixture(t, filepath.Join(dir, "settings.sqlite3"), sql...)
		if wizardSeason(dir) != 0 {
			t.Fatal("noncanonical or missing setting did not fall back to calendar")
		}
	}
}
