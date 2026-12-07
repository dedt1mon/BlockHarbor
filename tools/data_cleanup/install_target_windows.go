//go:build windows

package main

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// Resolve an existing ancestor by handle before adding any not-yet-created
// path components. This also catches junctions and DOS aliases on the route to
// the requested install directory, without creating a directory during checks.
func potentialDirectory(name string) (string, error) {
	name = normalizePath(name)
	if !filepath.IsAbs(name) {
		return "", errors.New("путь установки должен быть абсолютным")
	}
	var suffix []string
	for {
		actual, err := canonicalDirectory(name)
		if err == nil {
			if actual == filepath.VolumeName(actual) {
				actual += `\`
			}
			for i := len(suffix) - 1; i >= 0; i-- {
				actual = filepath.Join(actual, suffix[i])
			}
			return actual, nil
		}
		if !errors.Is(err, fs.ErrNotExist) && !errors.Is(err, syscall.ERROR_PATH_NOT_FOUND) {
			return "", err
		}
		part := filepath.Base(name)
		parent := filepath.Dir(name)
		if parent == name || part == "." || strings.ContainsAny(part, ":\x00") || strings.HasSuffix(part, ".") || strings.HasSuffix(part, " ") {
			return "", errors.New("неоднозначный путь установки")
		}
		suffix = append(suffix, part)
		name = parent
	}
}

func checkInstallTarget(requested string) error {
	known, err := localAppData()
	if err != nil {
		return err
	}
	return checkInstallTargetAt(requested, known, readRegistry)
}

func ordinaryProductDataDirectory(known string) error {
	info, err := os.Lstat(filepath.Join(known, productDataDirectory))
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ERROR_PATH_NOT_FOUND) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.IsDir() || linkedEntry(info) {
		return errors.New("папка данных Development перенаправлена или заменена файлом; установка остановлена до изменения настроек")
	}
	return nil
}

func ownsRegisteredTarget(target string, registry func(string) (string, error)) bool {
	for _, key := range []string{productRegistryKey, productUninstallRegistryKey} {
		registered, err := registry(key)
		if err != nil {
			return false
		}
		actual, err := canonicalDirectory(registered)
		if err != nil || !strings.EqualFold(target, actual) {
			return false
		}
	}
	return true
}

// Injected roots/registry reads are internal test seams. The production CLI
// accepts only the install directory and always calls SHGetKnownFolderPath.
func checkInstallTargetAt(requested, known string, registry func(string) (string, error)) error {
	known, err := canonicalDirectory(known)
	if err != nil {
		return err
	}
	if productName == "development" {
		// NSIS later seeds language/privacy in this root, even when the app
		// itself is installed elsewhere. Do not let a pre-existing junction
		// send those writes into the stable profile before bootstrap starts.
		if err := ordinaryProductDataDirectory(known); err != nil {
			return err
		}
	}
	target, err := potentialDirectory(requested)
	if err != nil {
		return err
	}
	other := otherProductDirectory()
	protected := []string{filepath.Join(known, other), filepath.Join(known, "Programs", other)}
	for _, key := range otherProductRegistryKeys() {
		value, err := registry(key)
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ERROR_PATH_NOT_FOUND) {
			continue
		}
		if err != nil || value == "" {
			return errors.New("не удалось проверить регистрацию другой версии BlockHarbor; установка остановлена")
		}
		protected = append(protected, value)
	}
	for _, name := range protected {
		actual, err := potentialDirectory(name)
		if err != nil {
			return fmt.Errorf("не удалось проверить папку другой версии BlockHarbor: %w", err)
		}
		if within(actual, target) || within(target, actual) {
			return errors.New("папка относится к другой версии BlockHarbor или пересекается с её данными; выбери отдельную папку установки")
		}
	}
	program, err := os.Open(filepath.Join(target, "BlockHarbor.exe"))
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ERROR_PATH_NOT_FOUND) {
		return nil
	}
	if err != nil {
		return err
	}
	defer program.Close()
	info, err := program.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return errors.New("путь BlockHarbor.exe не является обычным файлом")
	}
	name, err := executableProduct(program, info.Size())
	if err != nil {
		// A broken registered app must remain repairable/removable. This
		// fallback comes after every other-product boundary check and needs
		// both own registry keys to resolve to this exact directory. A valid
		// foreign profile below never enters this fallback.
		if ownsRegisteredTarget(target, registry) {
			return nil
		}
		return err
	}
	if name != productName {
		return errors.New("существующий BlockHarbor.exe относится к другому продукту; выбери отдельную папку установки")
	}
	return nil
}
