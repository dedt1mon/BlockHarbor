//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestDevelopmentBootstrapRejectsJunctionsBeforeCreatingFiles(t *testing.T) {
	for _, relative := range []string{".", "logs", "app", filepath.Join("app", "2.0-"+strings.Repeat("a", 16))} {
		t.Run(relative, func(t *testing.T) {
			base := t.TempDir()
			stable, development := filepath.Join(base, "stable"), filepath.Join(base, "development")
			if err := os.Mkdir(stable, 0700); err != nil {
				t.Fatal(err)
			}
			link := filepath.Join(development, relative)
			if err := os.MkdirAll(filepath.Dir(link), 0700); err != nil {
				t.Fatal(err)
			}
			if err := exec.Command("cmd.exe", "/d", "/c", "mklink", "/J", link, stable).Run(); err != nil {
				t.Fatal("cannot create owned junction fixture:", err)
			}
			if err := validateBootstrapPaths(development, strings.Repeat("a", 64)); err == nil {
				t.Fatal("accepted a development junction into the stable root")
			}
			entries, err := os.ReadDir(stable)
			if err != nil || len(entries) != 0 {
				t.Fatal("bootstrap preflight wrote to stable data")
			}
		})
	}
}

func TestDevelopmentLogRejectsHardLinksWithoutChangingStableBytes(t *testing.T) {
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	stable, development := filepath.Join(base, "stable.log"), filepath.Join(base, "startup.log")
	if err := os.WriteFile(stable, []byte("stable log"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(stable, development); err != nil {
		t.Fatal("cannot create owned hard-link fixture:", err)
	}
	if log, err := openBootstrapLog(development, true); err == nil {
		log.Close()
		t.Fatal("accepted a startup log shared with the stable product")
	}
	data, err := os.ReadFile(stable)
	if err != nil || string(data) != "stable log" {
		t.Fatal("opening the development log changed the stable file")
	}
	if err := os.Remove(development); err != nil {
		t.Fatal(err)
	}
	log, err := openBootstrapLog(development, true)
	if err != nil {
		t.Fatal("fresh development log rejected:", err)
	}
	defer log.Close()
	if _, err := log.WriteString("development log"); err != nil {
		t.Fatal(err)
	}
}
