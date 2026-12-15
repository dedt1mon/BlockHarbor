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

func executionHandoffFixtureRecord() (string, map[string]any) {
	name, row := executionFixtureRecord()
	row["format"], row["handoff"], row["state"] = executionHandoffFormat, executionHandoffProtocol, "spawn-pending"
	return name, row
}

// Both readers consume these exact wire bytes, including duplicate-key and
// oversized records. A fixture cannot silently turn an invalid row into a
// different valid object by decoding/re-encoding it before the real reader.
func TestExecutionHandoffSharedPythonGoDecisions(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "tests", "fixtures", "execution-handoff.json"))
	if err != nil {
		t.Fatal(err)
	}
	var corpus struct {
		Format string `json:"format"`
		Cases  []struct {
			Name          string  `json:"name"`
			Directory     string  `json:"directory"`
			Wire          string  `json:"wire"`
			OwnerProbe    string  `json:"ownerProbe"`
			ProcessProbe  string  `json:"processProbe"`
			ExpectedIdle  bool    `json:"expectedIdle"`
			ExpectedProbe *string `json:"expectedProbe"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(data, &corpus); err != nil {
		t.Fatal(err)
	}
	if corpus.Format != "BlockHarborExecutionHandoffCases/1" || len(corpus.Cases) < 96 {
		t.Fatal("unexpected or truncated parity corpus")
	}
	seen := map[string]bool{}
	runtimeCases := 0
	modsRuntimeCases := 0
	configsRuntimeCases := 0
	for _, row := range corpus.Cases {
		if row.Name == "" || seen[row.Name] {
			t.Fatal("missing or duplicate parity case", row.Name)
		}
		seen[row.Name] = true
		if strings.HasPrefix(row.Name, "runtime-") {
			runtimeCases++
		}
		if strings.HasPrefix(row.Name, "mods-runtime-") {
			modsRuntimeCases++
		}
		if strings.HasPrefix(row.Name, "configs-runtime-") {
			configsRuntimeCases++
		}
		t.Run(row.Name, func(t *testing.T) {
			calls := []string{}
			probe := func(id identity) (bool, error) {
				var role, outcome string
				switch id.PID {
				case 101:
					role, outcome = "owner", row.OwnerProbe
				case 202:
					role, outcome = "process", row.ProcessProbe
				default:
					t.Fatalf("probe used an unbound PID: %d", id.PID)
				}
				calls = append(calls, role)
				switch outcome {
				case "alive":
					return true, nil
				case "dead", "reused":
					return false, nil
				case "unknown":
					return false, errors.New("query denied or unavailable")
				default:
					t.Fatalf("unknown fixture probe outcome %q", outcome)
					return false, nil
				}
			}
			err := checkExecutionRevision([]byte(row.Wire), row.Directory, probe)
			if (err == nil) != row.ExpectedIdle {
				t.Fatalf("idle = %v, wanted %v: %v", err == nil, row.ExpectedIdle, err)
			}
			if row.ExpectedProbe == nil {
				if len(calls) != 0 {
					t.Fatal("unnecessary identity probe", calls)
				}
			} else if len(calls) != 1 || calls[0] != *row.ExpectedProbe {
				t.Fatalf("probed %v, wanted exactly %s", calls, *row.ExpectedProbe)
			}
		})
	}
	if runtimeCases < 32 {
		t.Fatal("missing or truncated runtime handoff corpus")
	}
	if modsRuntimeCases < 32 {
		t.Fatal("missing or truncated mod runtime handoff corpus")
	}
	if configsRuntimeCases < 32 {
		t.Fatal("missing or truncated config output handoff corpus")
	}
}

func TestConfigOutputRetainedUntilPythonPublishesDisposableTombstone(t *testing.T) {
	name, row := executionHandoffFixtureRecord()
	row["handoff"] = executionConfigsRuntimeHandoffProtocol
	row["state"] = "finished"
	probe := func(identity) (bool, error) {
		t.Fatal("finished output does not need a process probe")
		return false, nil
	}
	if err := checkExecutionRevision(executionBytes(t, row), name, probe); err == nil {
		t.Fatal("unfinalized config result was allowed to disappear")
	}
	// Python publishes this existing terminal protocol only after its result is
	// durable. The normal native data-removal flow is then unblocked.
	row["handoff"] = executionModsRuntimeHandoffProtocol
	if err := checkExecutionRevision(executionBytes(t, row), name, probe); err != nil {
		t.Fatal("durable output still prevents normal uninstall", err)
	}
}

func TestExecutionRuntimePendingDoesNotUseOwnerDeathAsCleanupProof(t *testing.T) {
	root, _ := fixture(t)
	name, row := executionHandoffFixtureRecord()
	row["handoff"] = executionRuntimeHandoffProtocol
	marker := path.Join("execution-revisions", name, "owner.json")
	image := path.Join("execution-revisions", name, "inputs/r/bin/java.exe")
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	writeFixture(t, root, image, "private runtime fixture")
	called := false
	if err := checkExecutionRevisions(root, func(identity) (bool, error) {
		called = true
		return false, nil
	}); err == nil {
		t.Fatal("unknown runtime creation was accepted as idle")
	}
	if called {
		t.Fatal("runtime pending guessed an identity from owner death")
	}
	if content, err := root.ReadFile(image); err != nil || string(content) != "private runtime fixture" {
		t.Fatal("preflight changed private executable", err)
	}
	for _, state := range []string{"bound", "running"} {
		row["state"], row["process"] = state, identity{PID: 202, Birth: "456"}
		writeFixture(t, root, marker, string(executionBytes(t, row)))
		if err := checkExecutionRevisions(root, func(id identity) (bool, error) {
			if id.PID != 202 {
				t.Fatal("runtime completion probed spawner instead of bound child")
			}
			return true, nil
		}); err == nil {
			t.Fatal("live runtime child was accepted as idle")
		}
		if err := checkExecutionRevisions(root, func(id identity) (bool, error) {
			if id.PID != 202 {
				t.Fatal("runtime completion guessed a process")
			}
			return false, nil
		}); err != nil {
			t.Fatal("confirmed runtime child exit was not accepted", err)
		}
	}
	row["state"], row["process"] = "finished", nil
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	if err := checkExecutionRevisions(root, func(identity) (bool, error) {
		t.Fatal("finished owned handle proof reopened a PID")
		return false, nil
	}); err != nil {
		t.Fatal("confirmed local rollback was not accepted", err)
	}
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

func TestExecutionHandoffRegistryDistinguishesOldPendingAndBoundChild(t *testing.T) {
	root, _ := fixture(t)
	name, row := executionHandoffFixtureRecord()
	marker := path.Join("execution-revisions", name, "owner.json")
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	writeFixture(t, root, path.Join("execution-revisions", name, "inputs/keep.jar"), "owned bytes")
	dead := func(identity) (bool, error) { return false, nil }
	if err := checkExecutionRevisions(root, dead); err != nil {
		t.Fatal("confirmed dead native spawner still blocked never-resumed pending", err)
	}
	row["state"], row["process"] = "bound", identity{PID: 202, Birth: "456"}
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	if err := checkExecutionRevisions(root, func(id identity) (bool, error) { return id.PID == 202, nil }); err == nil {
		t.Fatal("dead owner hid a bound live child")
	}
	row["format"], row["state"], row["process"] = executionLeaseFormat, "spawn-pending", nil
	delete(row, "handoff")
	writeFixture(t, root, marker, string(executionBytes(t, row)))
	if err := checkExecutionRevisions(root, dead); err == nil {
		t.Fatal("legacy Popen pending acquired native non-use semantics")
	}
	if content, err := root.ReadFile(path.Join("execution-revisions", name, "inputs/keep.jar")); err != nil || string(content) != "owned bytes" {
		t.Fatal("preflight changed the retained payload", err)
	}
}

func TestWindowsExecutionRevisionUsesNativeBirthNotOnlyPID(t *testing.T) {
	actual, err := currentIdentity(uint32(os.Getpid()))
	if err != nil || actual == nil {
		t.Fatal(actual, err)
	}
	birth, err := strconv.ParseUint(actual.Birth, 10, 64)
	if err != nil {
		t.Fatal(err)
	}
	for _, scenario := range []string{"v1-running", "v2-spawn-pending", "v2-bound", "v2-running", "runtime-bound", "runtime-running"} {
		t.Run(scenario, func(t *testing.T) {
			name, row := executionFixtureRecord()
			if strings.HasPrefix(scenario, "v2-") || strings.HasPrefix(scenario, "runtime-") {
				name, row = executionHandoffFixtureRecord()
			}
			if strings.HasPrefix(scenario, "runtime-") {
				row["handoff"] = executionRuntimeHandoffProtocol
			}
			state := strings.TrimPrefix(strings.TrimPrefix(strings.TrimPrefix(scenario, "v1-"), "v2-"), "runtime-")
			identityKey := "process"
			if state == "spawn-pending" {
				identityKey = "owner"
			}
			row["state"], row[identityKey] = state, actual
			if err := checkExecutionRevision(executionBytes(t, row), name, processAlive); err == nil {
				t.Fatal("live native process accepted as idle")
			}
			row[identityKey] = identity{PID: actual.PID, Birth: strconv.FormatUint(birth+1, 10)}
			if err := checkExecutionRevision(executionBytes(t, row), name, processAlive); err != nil {
				t.Fatal("a different creation time was treated as the same owner/child", err)
			}
		})
	}
}
