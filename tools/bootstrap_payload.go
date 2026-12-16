// A release carries a ZIP and footer before an optional Authenticode certificate.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
)

const trailerMagic = "BlockHarborPKG18"
const trailerLen = int64(8 + sha256.Size + len(trailerMagic))
const maxCertificateTable = int64(16 * 1024 * 1024)

type payload struct {
	data   *io.SectionReader
	digest string
}
type entry struct {
	Name string
	Size int64
	Hash string
}

// Development may never follow an existing directory alias into stable data.
// Check the writable bootstrap route before creating logs or repairing a cache.
func validateBootstrapPaths(data, digest string) error {
	if !filepath.IsAbs(data) || len(digest) != 64 {
		return errors.New("Некорректная папка подготовки приложения.")
	}
	paths := []struct {
		name string
		dir  bool
	}{
		{data, true},
		{filepath.Join(data, "logs"), true},
		{filepath.Join(data, "logs", "startup.log"), false},
		{filepath.Join(data, "app"), true},
		{filepath.Join(data, "app", "2.0-"+digest[:16]), true},
	}
	for _, path := range paths {
		info, err := os.Lstat(path.name)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return err
		}
		if info.Mode()&(os.ModeSymlink|os.ModeIrregular) != 0 ||
			(path.dir && !info.IsDir()) || (!path.dir && !info.Mode().IsRegular()) {
			return errors.New("Папки BlockHarbor Development перенаправлены или повреждены. Выбери отдельную тестовую установку.")
		}
	}
	return nil
}

// The compiled bootstrap chooses the writable product root. Refuse a mixed
// payload before opening that root, even when its ZIP/footer are otherwise valid.
func verifyProductIdentity(source payload, expected string) error {
	invalid := errors.New("Профиль встроенного пакета не совпадает с приложением.")
	if expected != "stable" && expected != "development" {
		return invalid
	}
	archive, err := zip.NewReader(source.data, source.data.Size())
	if err != nil {
		return err
	}
	var found *zip.File
	for _, file := range archive.File {
		if strings.EqualFold(file.Name, "launcher/_build_profile.json") {
			if found != nil || file.Name != "launcher/_build_profile.json" || file.UncompressedSize64 > 4096 {
				return invalid
			}
			found = file
		}
	}
	if found == nil {
		if expected == "stable" { // Legacy stable packages have no identity file.
			return nil
		}
		return invalid
	}
	stream, err := found.Open()
	if err != nil {
		return err
	}
	data, err := io.ReadAll(io.LimitReader(stream, 4097))
	stream.Close()
	if err != nil || len(data) > 4096 {
		return invalid
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') {
		return invalid
	}
	values := map[string]json.RawMessage{}
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		if err != nil || !ok || (key != "schema" && key != "profile" && key != "buildId") {
			return invalid
		}
		if _, duplicate := values[key]; duplicate {
			return invalid
		}
		var value json.RawMessage
		if decoder.Decode(&value) != nil {
			return invalid
		}
		values[key] = value
	}
	if end, err := decoder.Token(); err != nil || end != json.Delim('}') || len(values) != 3 {
		return invalid
	}
	var extra any
	if decoder.Decode(&extra) != io.EOF {
		return invalid
	}
	var schema int
	var name, buildID *string
	if json.Unmarshal(values["schema"], &schema) != nil || schema != 1 ||
		json.Unmarshal(values["profile"], &name) != nil || name == nil || *name != expected ||
		json.Unmarshal(values["buildId"], &buildID) != nil || buildID == nil {
		return invalid
	}
	if *buildID == "" && expected == "stable" {
		return nil
	}
	digest, err := hex.DecodeString(*buildID)
	if err != nil || len(digest) != 20 || hex.EncodeToString(digest) != *buildID {
		return invalid
	}
	return nil
}

// A completion notice is per bootstrap child, not a shared status file. Explicit
// zero on a warm start prevents a restarted launcher inheriting an old notice.
func bootstrapEnvironment(inherited []string, executable string, pid int, prepared bool) []string {
	environment := make([]string, 0, len(inherited)+3)
	for _, value := range inherited {
		key, _, _ := strings.Cut(value, "=")
		if strings.EqualFold(key, "BLOCKHARBOR_LAUNCHER_EXE") || strings.EqualFold(key, "BLOCKHARBOR_BOOTSTRAP_PID") || strings.EqualFold(key, "BLOCKHARBOR_BOOTSTRAP_PREPARED") {
			continue
		}
		environment = append(environment, value)
	}
	complete := "0"
	if prepared {
		complete = "1"
	}
	return append(environment, "BLOCKHARBOR_LAUNCHER_EXE="+executable, "BLOCKHARBOR_BOOTSTRAP_PID="+strconv.Itoa(pid), "BLOCKHARBOR_BOOTSTRAP_PREPARED="+complete)
}

func provisionLogged(base string, p payload, log io.Writer) (string, bool, error) {
	prepared := false
	dir, err := provision(base, p, func(line string) {
		prepared = true
		fmt.Fprintln(log, line)
	})
	return dir, prepared && err == nil, err
}

func packageBoundary(file *os.File, length int64) (int64, int64, bool, error) {
	invalid := errors.New("Некорректная структура PE или таблица подписи BlockHarbor.")
	var dos [64]byte
	if length < int64(len(dos)) {
		return 0, 0, false, invalid
	}
	if _, err := file.ReadAt(dos[:], 0); err != nil {
		return 0, 0, false, err
	}
	pe := int64(binary.LittleEndian.Uint32(dos[0x3c:]))
	if string(dos[:2]) != "MZ" || pe < 64 || pe > length-24 {
		return 0, 0, false, invalid
	}
	var coff [24]byte
	if _, err := file.ReadAt(coff[:], pe); err != nil {
		return 0, 0, false, err
	}
	if string(coff[:6]) != "PE\x00\x00\x64\x86" {
		return 0, 0, false, invalid
	}
	sections := int64(binary.LittleEndian.Uint16(coff[6:]))
	optionalSize := int64(binary.LittleEndian.Uint16(coff[20:]))
	sectionTable := pe + 24 + optionalSize
	headersEnd := sectionTable + sections*40
	if optionalSize < 112 || headersEnd > length {
		return 0, 0, false, invalid
	}
	optional := make([]byte, optionalSize)
	if _, err := file.ReadAt(optional, pe+24); err != nil {
		return 0, 0, false, err
	}
	directories := int64(binary.LittleEndian.Uint32(optional[108:]))
	if binary.LittleEndian.Uint16(optional) != 0x20b || directories > (optionalSize-112)/8 {
		return 0, 0, false, invalid
	}
	imageEnd := int64(binary.LittleEndian.Uint32(optional[60:]))
	if headersEnd > imageEnd {
		imageEnd = headersEnd
	}
	for i := int64(0); i < sections; i++ {
		var section [40]byte
		if _, err := file.ReadAt(section[:], sectionTable+i*40); err != nil {
			return 0, 0, false, err
		}
		size := int64(binary.LittleEndian.Uint32(section[16:]))
		start := int64(binary.LittleEndian.Uint32(section[20:]))
		if size > 0 {
			if start < headersEnd || start > length-size {
				return 0, 0, false, invalid
			}
			if start+size > imageEnd {
				imageEnd = start + size
			}
		}
	}
	if imageEnd > length {
		return 0, 0, false, invalid
	}
	offset, size := int64(0), int64(0)
	if directories >= 5 {
		offset = int64(binary.LittleEndian.Uint32(optional[144:]))
		size = int64(binary.LittleEndian.Uint32(optional[148:]))
	}
	if offset == 0 && size == 0 {
		return length, imageEnd, false, nil
	}
	if offset < imageEnd || offset%8 != 0 || size < 8 || size > maxCertificateTable || offset > length-size || offset+size != length {
		return 0, 0, false, invalid
	}
	// Only inspect declared WIN_CERTIFICATE entries; this is structural checking,
	// not a substitute for Windows certificate-chain/signature verification.
	for cursor, entries := offset, 0; cursor < length; entries++ {
		var certificate [8]byte
		if entries >= 1024 || cursor > length-8 {
			return 0, 0, false, invalid
		}
		if _, err := file.ReadAt(certificate[:], cursor); err != nil {
			return 0, 0, false, err
		}
		entrySize := int64(binary.LittleEndian.Uint32(certificate[:4]))
		padded := (entrySize + 7) &^ 7
		revision := binary.LittleEndian.Uint16(certificate[4:6])
		kind := binary.LittleEndian.Uint16(certificate[6:8])
		if entrySize < 8 || padded > length-cursor || (revision != 0x100 && revision != 0x200) || kind != 2 {
			return 0, 0, false, invalid
		}
		var padding [7]byte
		if _, err := file.ReadAt(padding[:padded-entrySize], cursor+entrySize); err != nil {
			return 0, 0, false, err
		}
		for _, value := range padding {
			if value != 0 {
				return 0, 0, false, invalid
			}
		}
		cursor += padded
	}
	return offset, imageEnd, true, nil
}

func readPayload(file *os.File) (payload, error) {
	info, err := file.Stat()
	if err != nil {
		return payload{}, err
	}
	boundary, imageEnd, signed, err := packageBoundary(file, info.Size())
	if err != nil {
		return payload{}, err
	}
	paddingLimit := int64(0)
	if signed {
		paddingLimit = 7
	}
	for padding := int64(0); padding <= paddingLimit; padding++ {
		end := boundary - padding
		if end-trailerLen < imageEnd {
			continue
		}
		var zeros [7]byte
		if _, err = file.ReadAt(zeros[:padding], end); err != nil {
			return payload{}, err
		}
		validPadding := true
		for _, value := range zeros {
			validPadding = validPadding && value == 0
		}
		if !validPadding {
			continue
		}
		var footer [trailerLen]byte
		if _, err = file.ReadAt(footer[:], end-trailerLen); err != nil {
			return payload{}, err
		}
		size := binary.LittleEndian.Uint64(footer[:8])
		if string(footer[40:]) != trailerMagic || size == 0 || size > uint64(end-trailerLen-imageEnd) {
			continue
		}
		return payload{io.NewSectionReader(file, end-trailerLen-int64(size), int64(size)), hex.EncodeToString(footer[8:40])}, nil
	}
	return payload{}, errors.New("Файл BlockHarbor повреждён или передан не полностью. Скопируйте EXE повторно.")
}

func localPath(name string) bool {
	return name != "" && !strings.ContainsAny(name, "\\:") && filepath.IsLocal(filepath.FromSlash(name)) && filepath.ToSlash(filepath.Clean(filepath.FromSlash(name))) == name && name != "."
}

// Cache verification and extraction touch hundreds of small files. Keep the
// work bounded, serialise progress and wait for every worker even on failure
// so that no goroutine races cleanup or publication of a new generation.
func parallelFiles(count int, visit func(int) error, progress func(int)) error {
	workers := runtime.GOMAXPROCS(0)
	if workers > 4 {
		workers = 4
	}
	if workers > count {
		workers = count
	}
	var group sync.WaitGroup
	var lock sync.Mutex
	var firstErr error
	next, finished := 0, 0
	for w := 0; w < workers; w++ {
		group.Add(1)
		go func() {
			defer group.Done()
			for {
				lock.Lock()
				if next == count || firstErr != nil {
					lock.Unlock()
					return
				}
				i := next
				next++
				lock.Unlock()
				err := visit(i)
				lock.Lock()
				if firstErr == nil {
					firstErr = err
					if err == nil && progress != nil {
						finished++
						progress(finished)
					}
				}
				lock.Unlock()
			}
		}()
	}
	group.Wait()
	return firstErr
}

func verifiedFile(file string, e entry, archiveCRC uint32) bool {
	info, err := os.Lstat(file)
	if err != nil || !info.Mode().IsRegular() || info.Size() != e.Size {
		return false
	}
	f, err := os.Open(file)
	if err != nil {
		return false
	}
	defer f.Close()
	actual, err := f.Stat()
	if err != nil || !os.SameFile(info, actual) {
		return false
	}
	h := sha256.New()
	check := crc32.NewIEEE()
	n, err := io.Copy(io.MultiWriter(h, check), f)
	return err == nil && n == e.Size && check.Sum32() == archiveCRC && hex.EncodeToString(h.Sum(nil)) == e.Hash
}

func cached(root string, p payload) string {
	pointer, err := os.ReadFile(filepath.Join(root, "current"))
	if err != nil {
		return ""
	}
	gen := string(pointer)
	if !strings.HasPrefix(gen, "files-") || filepath.Base(gen) != gen || !localPath(gen) {
		return ""
	}
	dir := filepath.Join(root, gen)
	if info, err := os.Lstat(dir); err != nil || !info.IsDir() || info.Mode()&(os.ModeSymlink|os.ModeIrregular) != 0 {
		return ""
	}
	raw, err := os.ReadFile(filepath.Join(dir, ".installed.json"))
	if err != nil {
		return ""
	}
	var receipt struct {
		Package string
		Entries []entry
	}
	if json.Unmarshal(raw, &receipt) != nil || receipt.Package != p.digest || len(receipt.Entries) == 0 {
		return ""
	}
	archive, err := zip.NewReader(p.data, p.data.Size())
	if err != nil || len(archive.File) != len(receipt.Entries) {
		return ""
	}
	err = parallelFiles(len(receipt.Entries), func(i int) error {
		e := receipt.Entries[i]
		if !localPath(e.Name) || e.Name != archive.File[i].Name || uint64(e.Size) != archive.File[i].UncompressedSize64 {
			return errors.New("invalid cache receipt")
		}
		name := filepath.Join(dir, filepath.FromSlash(e.Name))
		if !verifiedFile(name, e, archive.File[i].CRC32) {
			return errors.New("invalid cached file")
		}
		return nil
	}, nil)
	if err != nil {
		return ""
	}
	return dir
}

func unpackMember(f *zip.File, dir string) (entry, error) {
	if !localPath(f.Name) || !f.Mode().IsRegular() || f.Name == ".installed.json" {
		return entry{}, errors.New("Некорректный путь во встроенном архиве.")
	}
	name := filepath.Join(dir, filepath.FromSlash(f.Name))
	if err := os.MkdirAll(filepath.Dir(name), 0700); err != nil {
		return entry{}, err
	}
	src, err := f.Open()
	if err != nil {
		return entry{}, err
	}
	defer src.Close()
	dst, err := os.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return entry{}, err
	}
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(dst, h), src)
	closeErr := dst.Close()
	if err != nil {
		return entry{}, err
	}
	if closeErr != nil {
		return entry{}, closeErr
	}
	if uint64(n) != f.UncompressedSize64 {
		return entry{}, io.ErrUnexpectedEOF
	}
	return entry{f.Name, n, hex.EncodeToString(h.Sum(nil))}, nil
}

// The Windows caller holds a per-release mutex across this operation. New code
// lives in a new directory, so a repair never replaces a DLL of a running game.
func provision(base string, p payload, progress func(string)) (string, error) {
	root := filepath.Join(base, "2.0-"+p.digest[:16])
	if err := os.MkdirAll(root, 0700); err != nil {
		return "", err
	}
	if dir := cached(root, p); dir != "" {
		return dir, nil
	}
	progress("Проверяем встроенный пакет BlockHarbor…")
	h := sha256.New()
	if _, err := io.Copy(h, io.NewSectionReader(p.data, 0, p.data.Size())); err != nil {
		return "", err
	}
	if hex.EncodeToString(h.Sum(nil)) != p.digest {
		return "", errors.New("Проверка SHA-256 не пройдена. Скопируйте исходный EXE повторно.")
	}
	archive, err := zip.NewReader(p.data, p.data.Size())
	if err != nil {
		return "", err
	}
	if len(archive.File) == 0 {
		return "", errors.New("Пакет BlockHarbor пуст.")
	}
	dir, err := os.MkdirTemp(root, "files-")
	if err != nil {
		return "", err
	}
	committed := false
	defer func() {
		if !committed {
			os.RemoveAll(dir)
		}
	}()
	entries := make([]entry, len(archive.File))
	step := -1
	err = parallelFiles(len(archive.File), func(i int) error {
		f := archive.File[i]
		e, err := unpackMember(f, dir)
		if err != nil {
			return fmt.Errorf("%s: %w", f.Name, err)
		}
		entries[i] = e
		return nil
	}, func(done int) {
		pct := done * 100 / len(archive.File)
		if pct/10 != step {
			step = pct / 10
			progress(fmt.Sprintf("Подготовка файлов лаунчера · %d%%", pct))
		}
	})
	if err != nil {
		return "", err
	}
	receipt, err := json.Marshal(struct {
		Package string
		Entries []entry
	}{p.digest, entries})
	if err != nil {
		return "", err
	}
	if err = os.WriteFile(filepath.Join(dir, ".installed.json"), receipt, 0600); err != nil {
		return "", err
	}
	pointer, err := os.CreateTemp(root, ".current-")
	if err != nil {
		return "", err
	}
	defer os.Remove(pointer.Name())
	_, err = pointer.WriteString(filepath.Base(dir))
	closeErr := pointer.Close()
	if err != nil {
		return "", err
	}
	if closeErr != nil {
		return "", closeErr
	}
	if err = os.Rename(pointer.Name(), filepath.Join(root, "current")); err != nil {
		return "", err
	}
	committed = true
	progress("Компоненты готовы. Открываем BlockHarbor.")
	return dir, nil
}
