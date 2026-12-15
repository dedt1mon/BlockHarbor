//go:build windows

package main

import (
	"bytes"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func noOtherInstall(string) (string, error) { return "", fs.ErrNotExist }

func TestWindowsInstallTargetRejectsOtherProductsDefaultAndRegisteredTrees(t *testing.T) {
	known := t.TempDir()
	other := otherProductDirectory()
	for _, target := range []string{
		filepath.Join(known, other),
		filepath.Join(known, other, "new", "app"),
		filepath.Join(known, "Programs", other),
		filepath.Join(known, "Programs", other, "new"),
		filepath.Join(known, "Programs"),
		known,
	} {
		if err := checkInstallTargetAt(target, known, noOtherInstall); err == nil {
			t.Fatalf("cross-product target accepted: %s", target)
		}
	}
	for _, target := range []string{
		filepath.Join(known, "Programs", productDataDirectory),
		filepath.Join(known, productDataDirectory, "application"),
		filepath.Join(known, other+"-unrelated"),
	} {
		if err := checkInstallTargetAt(target, known, noOtherInstall); err != nil {
			t.Fatalf("separate target refused: %s: %v", target, err)
		}
		if _, err := os.Lstat(target); !errors.Is(err, fs.ErrNotExist) {
			t.Fatal("read-only target check created a directory", err)
		}
	}
	custom := filepath.Join(t.TempDir(), "other-product")
	for _, key := range otherProductRegistryKeys() {
		lookup := func(candidate string) (string, error) {
			if candidate == key {
				return custom, nil
			}
			return noOtherInstall(candidate)
		}
		for _, target := range []string{custom, filepath.Dir(custom), filepath.Join(custom, "new"), strings.ToUpper(custom)} {
			if err := checkInstallTargetAt(target, known, lookup); err == nil {
				t.Fatalf("registered other-product path accepted: %s", target)
			}
		}
	}
}

func TestWindowsInstallTargetChecksUnregisteredPortableIdentity(t *testing.T) {
	known, target := t.TempDir(), t.TempDir()
	otherName := "stable"
	if productName == "stable" {
		otherName = "development"
	}
	for _, scenario := range []struct {
		name string
		data []byte
		ok   bool
	}{
		{"own", targetArchive(t, targetMember{productMetadataPath, targetMetadata(t, productName)}), true},
		{"other", targetArchive(t, targetMember{productMetadataPath, targetMetadata(t, otherName)}), false},
		{"legacy", targetArchive(t), productName == "stable"},
		{"corrupt", []byte("corrupt exe"), false},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			program := filepath.Join(target, "BlockHarbor.exe")
			if err := os.WriteFile(program, scenario.data, 0600); err != nil {
				t.Fatal(err)
			}
			if err := checkInstallTargetAt(target, known, noOtherInstall); (err == nil) != scenario.ok {
				t.Fatalf("unexpected classification: %v", err)
			}
			actual, err := os.ReadFile(program)
			if err != nil || !bytes.Equal(actual, scenario.data) {
				t.Fatal("read-only guard changed existing executable", err)
			}
		})
	}
}

func TestWindowsInstallTargetResolvesJunctionAncestorsBeforeComparison(t *testing.T) {
	known := t.TempDir()
	other := filepath.Join(known, otherProductDirectory())
	if err := os.Mkdir(other, 0700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(t.TempDir(), "other-alias")
	if output, err := exec.Command("cmd.exe", "/d", "/c", "mklink", "/J", link, other).CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %s (%v)", output, err)
	}
	for _, target := range []string{link, filepath.Join(link, "new", "application")} {
		if err := checkInstallTargetAt(target, known, noOtherInstall); err == nil {
			t.Fatalf("other-product junction bypassed path guard: %s", target)
		}
	}
	entries, err := os.ReadDir(other)
	if err != nil || len(entries) != 0 {
		t.Fatal("target guard changed the junction target", err)
	}
}

func TestWindowsInstallTargetFailsClosedWhenOtherRegistrationCannotBeChecked(t *testing.T) {
	known, target := t.TempDir(), t.TempDir()
	for _, lookup := range []func(string) (string, error){
		func(string) (string, error) { return "", fs.ErrPermission },
		func(string) (string, error) { return "relative-folder", nil },
		func(string) (string, error) { return "", nil },
	} {
		if err := checkInstallTargetAt(target, known, lookup); err == nil {
			t.Fatal("unreadable or malformed registration did not block target")
		}
	}
}

func ownTargetRegistry(folder string) func(string) (string, error) {
	return func(key string) (string, error) {
		if key == productRegistryKey || key == productUninstallRegistryKey {
			return folder, nil
		}
		return noOtherInstall(key)
	}
}

func TestWindowsInstallTargetPermitsRepairOfCorruptOwnRegisteredExecutable(t *testing.T) {
	known, target := t.TempDir(), t.TempDir()
	for _, content := range [][]byte{
		[]byte("interrupted or corrupt executable"),
		targetArchive(t, targetMember{productMetadataPath, []byte("invalid metadata")}),
	} {
		program := filepath.Join(target, "BlockHarbor.exe")
		if err := os.WriteFile(program, content, 0600); err != nil {
			t.Fatal(err)
		}
		// Equivalent spellings must be compared through canonical handles.
		lookup := ownTargetRegistry(strings.ToUpper(target) + `\.`)
		if err := checkInstallTargetAt(target, known, lookup); err != nil {
			t.Fatal("own registered application cannot be repaired or removed", err)
		}
		actual, err := os.ReadFile(program)
		if err != nil || !bytes.Equal(actual, content) {
			t.Fatal("repair permission check changed the existing file", err)
		}
	}
}

func TestWindowsInstallTargetRejectsValidForeignProductDespiteOwnRegistration(t *testing.T) {
	known, target := t.TempDir(), t.TempDir()
	other := "development"
	if productName == "development" {
		other = "stable"
	}
	content := targetArchive(t, targetMember{productMetadataPath, targetMetadata(t, other)})
	if err := os.WriteFile(filepath.Join(target, "BlockHarbor.exe"), content, 0600); err != nil {
		t.Fatal(err)
	}
	if err := checkInstallTargetAt(target, known, ownTargetRegistry(target)); err == nil {
		t.Fatal("own registry entries authorized overwriting a valid foreign product")
	}
}

func TestWindowsInstallTargetRequiresBothOwnCanonicalKeysForCorruptRepair(t *testing.T) {
	known, target, unrelated := t.TempDir(), t.TempDir(), t.TempDir()
	if err := os.WriteFile(filepath.Join(target, "BlockHarbor.exe"), []byte("corrupt"), 0600); err != nil {
		t.Fatal(err)
	}
	for _, values := range []map[string]string{
		{},
		{productRegistryKey: target},
		{productUninstallRegistryKey: target},
		{productRegistryKey: target, productUninstallRegistryKey: unrelated},
		{productRegistryKey: unrelated, productUninstallRegistryKey: target},
		{productRegistryKey: target, productUninstallRegistryKey: target, otherProductRegistryKeys()[0]: target},
	} {
		lookup := func(key string) (string, error) {
			if value, found := values[key]; found {
				return value, nil
			}
			return noOtherInstall(key)
		}
		if err := checkInstallTargetAt(target, known, lookup); err == nil {
			t.Fatal("incomplete, mismatched or cross-product registration authorized corrupt repair")
		}
	}
}

func TestWindowsInstallerDataRootCheckRejectsFileAndJunctionWithoutWriting(t *testing.T) {
	// The safety primitive is tested with either compiled identity. Production
	// calls it only for Development; stable's historical path handling stays.
	known := t.TempDir()
	root := filepath.Join(known, productDataDirectory)
	if err := ordinaryProductDataDirectory(known); err != nil {
		t.Fatal("missing product data root should be safe to create", err)
	}
	if _, err := os.Lstat(root); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("checking a missing root created it", err)
	}
	if err := os.WriteFile(root, []byte("unrelated file"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := ordinaryProductDataDirectory(known); err == nil {
		t.Fatal("file was accepted as the installer data directory")
	}
	if err := os.Remove(root); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(root, 0700); err != nil {
		t.Fatal(err)
	}
	if err := ordinaryProductDataDirectory(known); err != nil {
		t.Fatal("ordinary data directory was refused", err)
	}
	if err := os.Remove(root); err != nil {
		t.Fatal(err)
	}
	outside := t.TempDir()
	marker := filepath.Join(outside, "preferences.fixture")
	if err := os.WriteFile(marker, []byte("other product preferences"), 0600); err != nil {
		t.Fatal(err)
	}
	if output, err := exec.Command("cmd.exe", "/d", "/c", "mklink", "/J", root, outside).CombinedOutput(); err != nil {
		t.Skipf("junction creation unavailable: %s (%v)", output, err)
	}
	if err := ordinaryProductDataDirectory(known); err == nil {
		t.Fatal("installer data directory followed a junction")
	}
	data, err := os.ReadFile(marker)
	if err != nil || string(data) != "other product preferences" {
		t.Fatal("data root check changed the external preferences", err)
	}
	if productName == "development" {
		if err := checkInstallTargetAt(t.TempDir(), known, noOtherInstall); err == nil {
			t.Fatal("development installer bypassed the redirected data root guard")
		}
	}
}
