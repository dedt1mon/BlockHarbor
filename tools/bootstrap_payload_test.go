// Run on any build host with: go test bootstrap_payload.go bootstrap_payload_test.go
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func identityPayload(t *testing.T, names []string, contents []string) payload {
	t.Helper()
	buffer := new(bytes.Buffer)
	archive := zip.NewWriter(buffer)
	for i, name := range names {
		file, err := archive.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := file.Write([]byte(contents[i])); err != nil {
			t.Fatal(err)
		}
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	return payload{data: io.NewSectionReader(bytes.NewReader(buffer.Bytes()), 0, int64(buffer.Len()))}
}

func TestProductIdentityRejectsMixedOrAmbiguousPackages(t *testing.T) {
	const name = "launcher/_build_profile.json"
	dev := `{"schema":1,"profile":"development","buildId":"0123456789abcdef0123456789abcdef01234567"}`
	stable := `{"schema":1,"profile":"stable","buildId":""}`
	for _, item := range []struct {
		label, expected string
		names, values   []string
		accept          bool
	}{
		{"development", "development", []string{name}, []string{dev}, true},
		{"stable", "stable", []string{name}, []string{stable}, true},
		{"legacy-stable", "stable", nil, nil, true},
		{"legacy-is-not-dev", "development", nil, nil, false},
		{"dev-in-stable", "stable", []string{name}, []string{dev}, false},
		{"stable-in-dev", "development", []string{name}, []string{stable}, false},
		{"duplicate-member", "development", []string{name, name}, []string{dev, dev}, false},
		{"wrong-case", "development", []string{"launcher/_BUILD_PROFILE.json"}, []string{dev}, false},
		{"duplicate-key", "development", []string{name}, []string{strings.Replace(dev, `"schema":1`, `"schema":1,"schema":1`, 1)}, false},
		{"extra-key", "development", []string{name}, []string{strings.Replace(dev, `"schema":1`, `"schema":1,"root":"other"`, 1)}, false},
		{"missing-build", "development", []string{name}, []string{strings.Replace(dev, "0123456789abcdef0123456789abcdef01234567", "", 1)}, false},
		{"null-build", "stable", []string{name}, []string{`{"schema":1,"profile":"stable","buildId":null}`}, false},
		{"oversized", "development", []string{name}, []string{dev + strings.Repeat(" ", 4097)}, false},
		{"trailing-json", "development", []string{name}, []string{dev + `{}`}, false},
	} {
		t.Run(item.label, func(t *testing.T) {
			err := verifyProductIdentity(identityPayload(t, item.names, item.values), item.expected)
			if (err == nil) != item.accept {
				t.Fatalf("accept=%v, error=%v", item.accept, err)
			}
		})
	}
}

func TestDevelopmentBootstrapRejectsRedirectedWritablePaths(t *testing.T) {
	digest := strings.Repeat("a", 64)
	for _, relative := range []string{".", "logs", filepath.Join("logs", "startup.log"), "app", filepath.Join("app", "2.0-"+digest[:16])} {
		t.Run(relative, func(t *testing.T) {
			base := t.TempDir()
			stable, development := filepath.Join(base, "stable"), filepath.Join(base, "development")
			if err := os.Mkdir(stable, 0700); err != nil {
				t.Fatal(err)
			}
			target := stable
			if strings.HasSuffix(relative, "startup.log") {
				target = filepath.Join(stable, "log")
				if err := os.WriteFile(target, []byte("stable log"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			link := filepath.Join(development, relative)
			if err := os.MkdirAll(filepath.Dir(link), 0700); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(target, link); err != nil {
				t.Skip("Symlinks unavailable; Windows junction and hard-link checks run separately")
			}
			if err := validateBootstrapPaths(development, digest); err == nil {
				t.Fatal("accepted a redirected writable development path")
			}
		})
	}
	if err := validateBootstrapPaths(filepath.Join(t.TempDir(), "fresh-development"), digest); err != nil {
		t.Fatal("fresh isolated data root was rejected:", err)
	}
}

func nativeHeader() []byte {
	b := make([]byte, 512)
	copy(b, "MZ")
	binary.LittleEndian.PutUint32(b[0x3c:], 0x80)
	copy(b[0x80:], "PE\x00\x00\x64\x86")
	binary.LittleEndian.PutUint16(b[0x80+20:], 240)
	binary.LittleEndian.PutUint16(b[0x80+24:], 0x20b)
	binary.LittleEndian.PutUint32(b[0x80+24+60:], 512)
	binary.LittleEndian.PutUint32(b[0x80+24+108:], 16)
	return b
}

func example(t *testing.T, name string) []byte {
	t.Helper()
	buf := new(bytes.Buffer)
	z := zip.NewWriter(buf)
	w, err := z.Create(name)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = w.Write([]byte("launcher code")); err != nil {
		t.Fatal(err)
	}
	if err = z.Close(); err != nil {
		t.Fatal(err)
	}
	payload := buf.Bytes()
	out := new(bytes.Buffer)
	out.Write(nativeHeader())
	out.Write(payload)
	if err = binary.Write(out, binary.LittleEndian, uint64(len(payload))); err != nil {
		t.Fatal(err)
	}
	h := sha256.Sum256(payload)
	out.Write(h[:])
	out.WriteString(trailerMagic)
	return out.Bytes()
}
func openBytes(t *testing.T, b []byte) (payload, error) {
	t.Helper()
	name := filepath.Join(t.TempDir(), "BlockHarbor.exe")
	if err := os.WriteFile(name, b, 0600); err != nil {
		t.Fatal(err)
	}
	return openExample(t, name)
}
func openExample(t *testing.T, name string) (payload, error) {
	t.Helper()
	f, err := os.Open(name)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { f.Close() })
	return readPayload(f)
}
func TestSetupAndRepair(t *testing.T) {
	p, err := openBytes(t, example(t, "main.py"))
	if err != nil {
		t.Fatal(err)
	}
	user := t.TempDir()
	world := filepath.Join(user, "world-data")
	os.WriteFile(world, []byte("world"), 0600)
	base := filepath.Join(user, "app")
	var lines []string
	report := func(s string) { lines = append(lines, s) }
	first, err := provision(base, p, report)
	if err != nil || len(lines) == 0 {
		t.Fatalf("fresh: %v %v", err, lines)
	}
	lines = nil
	next, err := provision(base, p, report)
	if err != nil || first != next || len(lines) != 0 {
		t.Fatalf("warm: %v %v", err, lines)
	}
	file := filepath.Join(next, "main.py")
	if err = os.WriteFile(file, []byte("altered code!"), 0600); err != nil {
		t.Fatal(err)
	}
	past := time.Now().Add(-time.Hour)
	if err = os.Chtimes(file, past, past); err != nil {
		t.Fatal(err)
	}
	next, err = provision(base, p, report)
	if err != nil || first == next {
		t.Fatalf("repair: %v", err)
	}
	data, err := os.ReadFile(filepath.Join(next, "main.py"))
	if err != nil || string(data) != "launcher code" {
		t.Fatalf("restored code: %q %v", data, err)
	}

	// Some copies and corruption preserve both size and file timestamps.
	// The content digest must still trigger a new, intact generation.
	previous := next
	file = filepath.Join(previous, "main.py")
	stat, err := os.Stat(file)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(file, []byte("altered code!"), 0600); err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(file, stat.ModTime(), stat.ModTime()); err != nil {
		t.Fatal(err)
	}
	next, err = provision(base, p, report)
	if err != nil || next == previous {
		t.Fatalf("same-timestamp repair: %v", err)
	}
	data, err = os.ReadFile(filepath.Join(next, "main.py"))
	if err != nil || string(data) != "launcher code" {
		t.Fatalf("digest restoration: %q %v", data, err)
	}
	if err = os.Remove(filepath.Join(next, "main.py")); err != nil {
		t.Fatal(err)
	}
	next, err = provision(base, p, report)
	if err != nil {
		t.Fatal(err)
	}
	// A dangling pointer represents a previously interrupted or externally cleaned installation.
	if err = os.WriteFile(filepath.Join(filepath.Dir(next), "current"), []byte("files-missing"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = provision(base, p, report); err != nil {
		t.Fatal(err)
	}
	if kept, err := os.ReadFile(world); err != nil || string(kept) != "world" {
		t.Fatalf("world: %q %v", kept, err)
	}
}
func TestIncompleteAndInvalidArchive(t *testing.T) {
	b := example(t, "main.py")
	if _, err := openBytes(t, b[:len(b)-1]); err == nil {
		t.Fatal("accepted incomplete footer")
	}
	b[530] ^= 8
	p, err := openBytes(t, b)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = provision(t.TempDir(), p, func(string) {}); err == nil || !strings.Contains(err.Error(), "SHA-256") {
		t.Fatalf("damaged bytes: %v", err)
	}
	p, err = openBytes(t, example(t, "../outside"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err = provision(t.TempDir(), p, func(string) {}); err == nil {
		t.Fatal("accepted path outside install")
	}
}

// Synthetic WIN_CERTIFICATE data only exercises parsing. It is deliberately
// not a real signature and must never pass the Windows Authenticode gate.
func signedExample(t *testing.T, padding int) ([]byte, int) {
	b := example(t, "main.py")
	extra := (8 - padding - len(b)%8 + 8) % 8
	b = append(append(append([]byte{}, b[:512]...), make([]byte, extra)...), b[512:]...)
	b = append(b, make([]byte, padding)...)
	offset := len(b)
	certificate := make([]byte, 24)
	binary.LittleEndian.PutUint32(certificate, 17)
	binary.LittleEndian.PutUint16(certificate[4:], 0x200)
	binary.LittleEndian.PutUint16(certificate[6:], 2)
	copy(certificate[8:], "test-only")
	b = append(b, certificate...)
	binary.LittleEndian.PutUint32(b[0x80+24+144:], uint32(offset))
	binary.LittleEndian.PutUint32(b[0x80+24+148:], uint32(len(certificate)))
	return b, offset
}

func TestAuthenticodeLayoutKeepsTheSameVerifiedPayload(t *testing.T) {
	for padding := 0; padding < 8; padding++ {
		t.Run(fmt.Sprint(padding), func(t *testing.T) {
			b, offset := signedExample(t, padding)
			if offset%8 != 0 {
				t.Fatal("test certificate is not aligned")
			}
			p, err := openBytes(t, b)
			if err != nil {
				t.Fatal(err)
			}
			dir, err := provision(t.TempDir(), p, func(string) {})
			if err != nil {
				t.Fatal(err)
			}
			if got, err := os.ReadFile(filepath.Join(dir, "main.py")); err != nil || string(got) != "launcher code" {
				t.Fatalf("signed overlay did not restore the original payload: %q %v", got, err)
			}
		})
	}
}

func TestCertificateBoundsDoNotPermitSearchingOrHidingAnInvalidPackage(t *testing.T) {
	directory := 0x80 + 24 + 144
	cases := map[string]func([]byte, int) []byte{
		"half-directory": func(b []byte, offset int) []byte { binary.LittleEndian.PutUint32(b[directory:], 0); return b },
		"inside-headers": func(b []byte, offset int) []byte { binary.LittleEndian.PutUint32(b[directory:], 0x100); return b },
		"unaligned": func(b []byte, offset int) []byte {
			binary.LittleEndian.PutUint32(b[directory:], uint32(offset+1))
			return b
		},
		"out-of-file": func(b []byte, offset int) []byte {
			binary.LittleEndian.PutUint32(b[directory+4:], 0xffffffff)
			return b
		},
		"zero-entry":        func(b []byte, offset int) []byte { binary.LittleEndian.PutUint32(b[offset:], 0); return b },
		"long-entry":        func(b []byte, offset int) []byte { binary.LittleEndian.PutUint32(b[offset:], 100); return b },
		"wrong-kind":        func(b []byte, offset int) []byte { binary.LittleEndian.PutUint16(b[offset+6:], 1); return b },
		"entry-padding":     func(b []byte, offset int) []byte { b[len(b)-1] = 1; return b },
		"alignment-padding": func(b []byte, offset int) []byte { b[offset-1] = 1; return b },
		"trailing-bytes":    func(b []byte, offset int) []byte { return append(b, 0) },
		"missing-footer":    func(b []byte, offset int) []byte { b[offset-3-1] ^= 1; return b },
		"image-overlap": func(b []byte, offset int) []byte {
			binary.LittleEndian.PutUint32(b[0x80+24+60:], uint32(offset-3))
			return b
		},
	}
	for name, damage := range cases {
		t.Run(name, func(t *testing.T) {
			b, offset := signedExample(t, 3)
			if _, err := openBytes(t, damage(b, offset)); err == nil {
				t.Fatal("accepted malformed signed package")
			}
		})
	}
	if _, err := openBytes(t, append(example(t, "main.py"), make([]byte, 7)...)); err == nil {
		t.Fatal("searched backwards without a certificate table")
	}
	b, _ := signedExample(t, 3)
	b[530] ^= 8
	p, err := openBytes(t, b)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = provision(t.TempDir(), p, func(string) {}); err == nil || !strings.Contains(err.Error(), "SHA-256") {
		t.Fatalf("signed structure bypassed payload integrity: %v", err)
	}
}

func TestSilentPreparationKeepsLogsAndReportsOnlyCompletedWork(t *testing.T) {
	p, err := openBytes(t, example(t, "main.py"))
	if err != nil {
		t.Fatal(err)
	}
	base := t.TempDir()
	log := new(bytes.Buffer)
	first, prepared, err := provisionLogged(base, p, log)
	if err != nil || !prepared || !strings.Contains(log.String(), "Компоненты готовы") {
		t.Fatalf("cold preparation/log: %v %v %q", prepared, err, log.String())
	}
	log.Reset()
	again, prepared, err := provisionLogged(base, p, log)
	if err != nil || prepared || first != again || log.Len() != 0 {
		t.Fatalf("warm launch produced a stale preparation notice: %v %v %q", prepared, err, log.String())
	}
	corrupted := p
	corrupted.digest = strings.Repeat("a", 64)
	if _, prepared, err := provisionLogged(t.TempDir(), corrupted, log); err == nil || prepared {
		t.Fatalf("failed preparation reported success: %v %v", prepared, err)
	}
}

func TestBootstrapNoticeIsIsolatedToTheActualChild(t *testing.T) {
	input := []string{"PATH=kept", "blockharbor_bootstrap_prepared=1", "BLOCKHARBOR_BOOTSTRAP_PREPARED=1", "BLOCKHARBOR_BOOTSTRAP_PID=111", "BLOCKHARBOR_LAUNCHER_EXE=old.exe"}
	for _, prepared := range []bool{false, true} {
		output := bootstrapEnvironment(input, `C:\BlockHarbor.exe`, 222, prepared)
		if len(output) != 4 || output[0] != "PATH=kept" {
			t.Fatalf("environment was not deduplicated/preserved: %q", output)
		}
		flag := "0"
		if prepared {
			flag = "1"
		}
		if output[1] != `BLOCKHARBOR_LAUNCHER_EXE=C:\BlockHarbor.exe` || output[2] != "BLOCKHARBOR_BOOTSTRAP_PID=222" || output[3] != "BLOCKHARBOR_BOOTSTRAP_PREPARED="+flag {
			t.Fatalf("wrong child state: %q", output)
		}
	}
	if input[1] != "blockharbor_bootstrap_prepared=1" {
		t.Fatal("modified parent environment")
	}
}
func TestShippedExecutable(t *testing.T) {
	name := os.Getenv("BLOCKHARBOR_RELEASE_EXE")
	if name == "" {
		t.Skip("set BLOCKHARBOR_RELEASE_EXE to check the release")
	}
	p, err := openExample(t, name)
	if err != nil {
		t.Fatal(err)
	}
	base := t.TempDir()
	first, err := provision(base, p, func(s string) { t.Log(s) })
	if err != nil {
		t.Fatal(err)
	}
	for _, f := range []string{"main.py", "runtime/pythonw.exe", "runtime/python.exe", "runtime/python313.dll", "ui/index.html"} {
		if _, err = os.Stat(filepath.Join(first, f)); err != nil {
			t.Fatal(err)
		}
	}
	again, err := provision(base, p, func(s string) { t.Fatalf("warm extracted again: %s", s) })
	if err != nil || again != first {
		t.Fatalf("warm: %s %v", again, err)
	}
	if err = os.Remove(filepath.Join(first, "runtime", "pythonw.exe")); err != nil {
		t.Fatal(err)
	}
	fixed, err := provision(base, p, func(s string) { t.Log(s) })
	if err != nil || fixed == first {
		t.Fatalf("runtime repair: %s %v", fixed, err)
	}
}

func TestParallelPreparationKeepsReceiptOrderAndRejectsChangedBytes(t *testing.T) {
	names, bodies := []string{}, []string{}
	for i := 0; i < 80; i++ {
		names = append(names, fmt.Sprintf("runtime/pkg/item-%d", i))
		bodies = append(bodies, strings.Repeat("x", 80-i))
	}
	p := identityPayload(t, names, bodies)
	h := sha256.New()
	if _, err := io.Copy(h, io.NewSectionReader(p.data, 0, p.data.Size())); err != nil {
		t.Fatal(err)
	}
	p.digest = fmt.Sprintf("%x", h.Sum(nil))
	base := t.TempDir()
	first, err := provision(base, p, func(string) {})
	if err != nil {
		t.Fatal(err)
	}
	if warm, err := provision(base, p, func(string) {}); err != nil || warm != first {
		t.Fatalf("parallel receipt unusable: %v", err)
	}
	path := filepath.Join(first, filepath.FromSlash(names[37]))
	if err := os.WriteFile(path, []byte(strings.Repeat("z", len(bodies[37]))), 0600); err != nil {
		t.Fatal(err)
	}
	if repaired, err := provision(base, p, func(string) {}); err != nil || repaired == first {
		t.Fatalf("broken member passed verification: %v", err)
	}
}
