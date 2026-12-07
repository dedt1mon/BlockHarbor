//go:build windows

package main

import (
	"encoding/json"
	"errors"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func executionFixtureRecord() (string, map[string]any) {
	profile, run := strings.Repeat("a", 32), strings.Repeat("b", 32)
	name := profile + ".0." + run + "." + strings.Repeat("c", 16)
	return name, map[string]any{
		"format": executionLeaseFormat, "leaseId": name, "profile": profile,
		"runId": run, "slot": 0, "session": strings.Repeat("d", 24),
		"owner": identity{PID: 101, Birth: "123"}, "state": "preparing", "process": nil, "revision": nil,
	}
}

func executionBytes(t *testing.T, row map[string]any) []byte {
	t.Helper()
	data, err := json.Marshal(row)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestExecutionRevisionPreflightAcceptsOnlyKnownCompletion(t *testing.T) {
	for _, state := range []string{"preparing", "running", "finished"} {
		t.Run(state, func(t *testing.T) {
			name, row := executionFixtureRecord()
			row["state"] = state
			if state == "running" {
				row["process"] = identity{PID: 202, Birth: "456"}
			}
			calls := 0
			probe := func(id identity) (bool, error) {
				calls++
				if (state == "preparing" && id.PID != 101) || (state == "running" && id.PID != 202) {
					t.Fatal("wrong process binding", id)
				}
				return false, nil
			}
			if err := checkExecutionRevision(executionBytes(t, row), name, probe); err != nil {
				t.Fatal(err)
			}
			if state == "finished" && calls != 0 {
				t.Fatal("finished Popen proof guessed a process")
			}
		})
	}
}

func TestExecutionRevisionPreflightRejectsAmbiguousAndLiveStates(t *testing.T) {
	for _, scenario := range []string{"live-owner", "live-child", "pending", "unknown-owner", "unknown-child", "query-failed"} {
		t.Run(scenario, func(t *testing.T) {
			name, row := executionFixtureRecord()
			if scenario == "live-child" || scenario == "unknown-child" {
				row["state"], row["process"] = "running", identity{PID: 202, Birth: "456"}
			}
			switch scenario {
			case "pending":
				row["state"] = "spawn-pending"
			case "unknown-owner":
				row["owner"] = identity{PID: 101, Birth: "unknown"}
			case "unknown-child":
				row["process"] = identity{PID: 202, Birth: "unknown"}
			}
			probe := func(identity) (bool, error) {
				if scenario == "query-failed" {
					return false, errors.New("probe denied")
				}
				return strings.HasPrefix(scenario, "live-"), nil
			}
			if err := checkExecutionRevision(executionBytes(t, row), name, probe); err == nil {
				t.Fatal("ambiguous/live launch accepted", scenario)
			}
		})
	}
}

func TestExecutionRevisionPreflightRejectsCorruptionAndBindingMismatch(t *testing.T) {
	changes := map[string]func(map[string]any){
		"format":        func(row map[string]any) { row["format"] = "future" },
		"slot":          func(row map[string]any) { row["slot"] = 1 },
		"bool-slot":     func(row map[string]any) { row["slot"] = true },
		"null-slot":     func(row map[string]any) { row["slot"] = nil },
		"profile":       func(row map[string]any) { row["profile"] = strings.Repeat("f", 32) },
		"run":           func(row map[string]any) { row["runId"] = strings.Repeat("f", 32) },
		"name":          func(row map[string]any) { row["leaseId"] = "other" },
		"session":       func(row map[string]any) { row["session"] = []any{} },
		"state":         func(row map[string]any) { row["state"] = []any{} },
		"missing":       func(row map[string]any) { delete(row, "owner") },
		"extra":         func(row map[string]any) { row["command"] = "secret" },
		"null-child":    func(row map[string]any) { row["state"] = "running" },
		"invalid-child": func(row map[string]any) { row["process"] = identity{PID: 202, Birth: "456"} },
		"summary":       func(row map[string]any) { row["revision"] = map[string]any{"path": "private"} },
		"preparing-summary": func(row map[string]any) {
			row["revision"] = map[string]any{"revisionId": strings.Repeat("e", 64), "fileCount": 1, "byteCount": 1}
		},
		"summary-files-limit": func(row map[string]any) {
			row["state"] = "finished"
			row["revision"] = map[string]any{"revisionId": strings.Repeat("e", 64), "fileCount": 4097, "byteCount": 1}
		},
		"summary-bytes-limit": func(row map[string]any) {
			row["state"] = "finished"
			row["revision"] = map[string]any{"revisionId": strings.Repeat("e", 64), "fileCount": 1, "byteCount": 8*1024*1024*1024 + 1}
		},
		"summary-null-bytes": func(row map[string]any) {
			row["state"] = "finished"
			row["revision"] = map[string]any{"revisionId": strings.Repeat("e", 64), "fileCount": 1, "byteCount": nil}
		},
	}
	for name, change := range changes {
		t.Run(name, func(t *testing.T) {
			directory, row := executionFixtureRecord()
			change(row)
			if err := checkExecutionRevision(executionBytes(t, row), directory, func(identity) (bool, error) { return false, nil }); err == nil {
				t.Fatal("corrupt record accepted")
			}
		})
	}
	name, row := executionFixtureRecord()
	encoded := executionBytes(t, row)
	duplicate := append(append([]byte{}, encoded[:len(encoded)-1]...), []byte(`,"state":"finished"}`)...)
	for _, data := range [][]byte{nil, []byte(`[]`), duplicate, []byte(strings.Repeat(" ", executionRecordLimit+1))} {
		if err := checkExecutionRevision(data, name, func(identity) (bool, error) { return false, nil }); err == nil {
			t.Fatal("malformed record accepted")
		}
	}
}

func TestExecutionRevisionRegistryIsOptionalButUnknownEntriesBlockCleanup(t *testing.T) {
	root, _ := fixture(t)
	dead := func(identity) (bool, error) { return false, nil }
	if err := checkExecutionRevisions(root, dead); err != nil {
		t.Fatal("old installation without revisions", err)
	}
	name, row := executionFixtureRecord()
	marker := path.Join("execution-revisions", name, "owner.json")
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	writeFixture(t, root, path.Join("execution-revisions", name, "inputs/example.jar"), "owned private bytes")
	if err := checkExecutionRevisions(root, dead); err != nil {
		t.Fatal("known stopped preparation", err)
	}
	writeFixture(t, root, "execution-revisions/unknown/personal.txt", "preserve")
	if err := checkExecutionRevisions(root, dead); err == nil {
		t.Fatal("unknown entry permitted destructive cleanup")
	}
	if content, err := root.ReadFile("execution-revisions/unknown/personal.txt"); err != nil || string(content) != "preserve" {
		t.Fatal("preflight changed payload", err)
	}
}

func TestExecutionRevisionRegistryRejectsRedirectedMarker(t *testing.T) {
	root, dir := fixture(t)
	name, row := executionFixtureRecord()
	marker := path.Join("execution-revisions", name, "owner.json")
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	outside := filepath.Join(t.TempDir(), "owner.json")
	if err := os.WriteFile(outside, executionBytes(t, row), 0600); err != nil {
		t.Fatal(err)
	}
	if err := root.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(dir, filepath.FromSlash(marker))); err != nil {
		t.Skip("symlink creation unavailable:", err)
	}
	if err := checkExecutionRevisions(root, func(identity) (bool, error) { return false, nil }); err == nil {
		t.Fatal("redirected journal accepted")
	}
	if _, err := os.Stat(outside); err != nil {
		t.Fatal("preflight changed external file", err)
	}
}

func TestWindowsExecutionRevisionUsesNativeBirthNotOnlyPID(t *testing.T) {
	actual, err := currentIdentity(uint32(os.Getpid()))
	if err != nil || actual == nil {
		t.Fatal(actual, err)
	}
	name, row := executionFixtureRecord()
	row["state"], row["process"] = "running", actual
	if err := checkExecutionRevision(executionBytes(t, row), name, processAlive); err == nil {
		t.Fatal("live native process accepted as idle")
	}
	birth, err := strconv.ParseUint(actual.Birth, 10, 64)
	if err != nil {
		t.Fatal(err)
	}
	row["process"] = identity{PID: actual.PID, Birth: strconv.FormatUint(birth+1, 10)}
	if err := checkExecutionRevision(executionBytes(t, row), name, processAlive); err != nil {
		t.Fatal("a different creation time was treated as the same child", err)
	}
}
