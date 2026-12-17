//go:build windows

package main

import (
	"errors"
	"os"
	"strings"
	"time"
)

// Only these four codes cross the process boundary. No SQL text, colour, or
// path from settings can enter an NSIS expression or be used as a filename.
func wizardSeason(directory string) int {
	pin, err := pinDirectory(directory, false, false)
	if err != nil {
		return 0
	}
	defer pin.close()
	root, err := os.OpenRoot(directory)
	if err != nil {
		return 0
	}
	defer root.Close()
	api, err := openSkinSQLite()
	if err != nil {
		return 0
	}
	defer api.close()
	api.deadline = time.Now().Add(150 * time.Millisecond)
	c := coordinator{root: root, canonical: directory}
	season := 0
	err = c.readPinnedDatabase(api, "settings.sqlite3", func(db uintptr) error {
		table := false
		err := api.rows(db, "SELECT type,sql FROM sqlite_master WHERE name='settings'", []int{16, 8192}, func(row []string) error {
			if table || row[0] != "table" || !ordinarySkinTable.MatchString(strings.TrimSpace(row[1])) {
				return errors.New("unexpected settings schema")
			}
			table = true
			return nil
		})
		if err != nil || !table {
			return err
		}
		seen := false
		return api.rows(db, "SELECT value FROM settings WHERE key='uiSeason' LIMIT 2", []int{6}, func(row []string) error {
			if seen {
				return errors.New("duplicate season setting")
			}
			seen = true
			switch row[0] {
			case "winter":
				season = 81
			case "spring":
				season = 82
			case "summer":
				season = 83
			case "autumn":
				season = 84
			}
			return nil
		})
	})
	if err != nil {
		return 0
	}
	return season
}
