//go:build windows

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"path"
	"regexp"
	"strconv"
)

// Must agree with launcher/execution_lifecycle.py. These journals survive a
// launcher exit; a Python-held lock is not evidence that a JVM has finished.
const executionLeaseFormat = "BlockHarborExecutionLease/1"
const executionHandoffFormat = "BlockHarborExecutionLease/2"
const executionHandoffProtocol = "win32-suspended-job/1"
const executionRuntimeHandoffProtocol = "win32-suspended-runtime/1"
const executionModsRuntimeHandoffProtocol = "win32-suspended-runtime-mods/1"
const executionConfigsRuntimeHandoffProtocol = "win32-suspended-runtime-mods-config/1"
const executionLeaseLimit = 2048
const executionRecordLimit = 8192

var executionLeaseName = regexp.MustCompile(`^([a-f0-9]{32})\.(0|[1-9][0-9]{0,2})\.([a-f0-9]{32})\.([a-f0-9]{16})$`)
var executionRevisionHash = regexp.MustCompile(`^[a-f0-9]{64}$`)

func executionUnconfirmed() error {
	return errors.New("не удалось подтвердить завершение запуска Minecraft; файлы его ревизии сохранены")
}

// Unlike a permissive map unmarshal, duplicate keys never turn an ambiguous
// journal into proof of completion. Only the current bounded schema is read.
func executionObject(data []byte, expected ...string) (map[string]json.RawMessage, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	token, err := decoder.Token()
	if err != nil || token != json.Delim('{') {
		return nil, executionUnconfirmed()
	}
	result := make(map[string]json.RawMessage)
	for decoder.More() {
		keyToken, err := decoder.Token()
		key, ok := keyToken.(string)
		if err != nil || !ok {
			return nil, executionUnconfirmed()
		}
		if _, duplicate := result[key]; duplicate {
			return nil, executionUnconfirmed()
		}
		var value json.RawMessage
		if err := decoder.Decode(&value); err != nil {
			return nil, executionUnconfirmed()
		}
		result[key] = value
	}
	if token, err = decoder.Token(); err != nil || token != json.Delim('}') {
		return nil, executionUnconfirmed()
	}
	if err := decoder.Decode(new(any)); err != io.EOF || len(result) != len(expected) {
		return nil, executionUnconfirmed()
	}
	for _, key := range expected {
		if _, exists := result[key]; !exists {
			return nil, executionUnconfirmed()
		}
	}
	return result, nil
}

func executionIdentity(raw json.RawMessage, nullable bool) (*identity, error) {
	if bytes.Equal(bytes.TrimSpace(raw), []byte("null")) && nullable {
		return nil, nil
	}
	if _, err := executionObject(raw, "pid", "birth"); err != nil {
		return nil, err
	}
	result, err := parseIdentity(raw, false)
	if err != nil {
		return nil, executionUnconfirmed()
	}
	return result, nil
}

func checkExecutionSummary(raw json.RawMessage) error {
	if bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
		return nil
	}
	row, err := executionObject(raw, "revisionId", "fileCount", "byteCount")
	if err != nil {
		return err
	}
	var revision string
	var files, size int64
	if json.Unmarshal(row["revisionId"], &revision) != nil || !executionRevisionHash.MatchString(revision) ||
		json.Unmarshal(row["fileCount"], &files) != nil || files < 1 || files > 4096 ||
		bytes.Equal(bytes.TrimSpace(row["byteCount"]), []byte("null")) ||
		json.Unmarshal(row["byteCount"], &size) != nil || size < 0 || size > 8*1024*1024*1024 {
		return executionUnconfirmed()
	}
	return nil
}

func checkExecutionRevision(data []byte, name string, probe processProbe) error {
	match := executionLeaseName.FindStringSubmatch(name)
	if match == nil || len(data) > executionRecordLimit {
		return executionUnconfirmed()
	}
	slot, err := strconv.Atoi(match[2])
	if err != nil || slot < 0 || slot >= 128 {
		return executionUnconfirmed()
	}
	fields := []string{"format", "leaseId", "profile", "runId", "slot", "session", "owner", "state", "process", "revision"}
	row, err := executionObject(data, fields...)
	if err != nil {
		row, err = executionObject(data, append(fields, "handoff")...)
	}
	if err != nil {
		return err
	}
	var format, lease, profile, run, session, state, handoff string
	var savedSlot int
	if json.Unmarshal(row["format"], &format) != nil ||
		json.Unmarshal(row["leaseId"], &lease) != nil || lease != name ||
		json.Unmarshal(row["profile"], &profile) != nil || profile != match[1] ||
		json.Unmarshal(row["runId"], &run) != nil || run != match[3] ||
		bytes.Equal(bytes.TrimSpace(row["slot"]), []byte("null")) ||
		json.Unmarshal(row["slot"], &savedSlot) != nil || savedSlot != slot ||
		json.Unmarshal(row["session"], &session) != nil || !sessionID.MatchString(session) ||
		json.Unmarshal(row["state"], &state) != nil {
		return executionUnconfirmed()
	}
	suspended := format == executionHandoffFormat
	if suspended {
		if len(row) != len(fields)+1 || json.Unmarshal(row["handoff"], &handoff) != nil ||
			(handoff != executionHandoffProtocol && handoff != executionRuntimeHandoffProtocol && handoff != executionModsRuntimeHandoffProtocol && handoff != executionConfigsRuntimeHandoffProtocol) || state == "preparing" {
			return executionUnconfirmed()
		}
	} else if format != executionLeaseFormat || len(row) != len(fields) {
		return executionUnconfirmed()
	}
	owner, err := executionIdentity(row["owner"], false)
	if err != nil || owner == nil || owner.Birth == "unknown" {
		return executionUnconfirmed()
	}
	bound := state == "running" || (suspended && state == "bound")
	child, err := executionIdentity(row["process"], !bound)
	if err != nil || (!bound && child != nil) || (bound && (child == nil || child.Birth == "unknown")) {
		return executionUnconfirmed()
	}
	if err := checkExecutionSummary(row["revision"]); err != nil {
		return err
	}
	if state == "preparing" && !bytes.Equal(bytes.TrimSpace(row["revision"]), []byte("null")) {
		return executionUnconfirmed()
	}
	if handoff == executionConfigsRuntimeHandoffProtocol {
		// Even an exact exited child can leave a private writable config. Python
		// saves/merges that output under the operation lock, then atomically
		// publishes the established mods/finished tombstone. Native uninstall
		// never interprets TOML or discards an unreconciled result.
		return executionUnconfirmed()
	}
	var observed *identity
	switch state {
	case "preparing":
		observed = owner
	case "running":
		observed = child
	case "bound":
		if !suspended {
			return executionUnconfirmed()
		}
		// Identity was published before ResumeThread. The child may already
		// have run; only its exact PID/birth can prove completion.
		observed = child
	case "finished":
		// The owning process handle proved exit, including a very early child
		// whose birth could no longer be queried. No PID was guessed.
		return nil
	case "spawn-pending":
		if !suspended || handoff != executionHandoffProtocol {
			// Old Popen journals cannot prove that the child never ran. A
			// private runtime executable can already be mapped inside
			// CreateProcessW before bound, even though its thread is suspended.
			// Neither pending protocol permits recovery based on owner death.
			return executionUnconfirmed()
		}
		// This exact protocol never resumes before publishing bound. Once
		// its actual spawner has ended, the pending child cannot begin using
		// the files. No separate resume-helper or named-job inference exists.
		observed = owner
	default:
		return executionUnconfirmed()
	}
	alive, err := probe(*observed)
	if err != nil || alive {
		return executionUnconfirmed()
	}
	return nil
}

// Called while the existing launch/operation/registry barriers are held, before
// credentials or any payload are removed. Unknown entries are never swept as if
// they proved idle. Root-relative I/O does not follow an external redirect.
func checkExecutionRevisions(root *os.Root, probe processProbe) error {
	const directory = "execution-revisions"
	info, err := root.Lstat(directory)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil || !info.IsDir() || linkedEntry(info) {
		return executionUnconfirmed()
	}
	opened, err := root.Open(directory)
	if err != nil {
		return executionUnconfirmed()
	}
	entries, readErr := opened.ReadDir(executionLeaseLimit + 1)
	closeErr := opened.Close()
	if (readErr != nil && !errors.Is(readErr, io.EOF)) || closeErr != nil || len(entries) > executionLeaseLimit {
		return executionUnconfirmed()
	}
	for _, entry := range entries {
		name := entry.Name()
		if !executionLeaseName.MatchString(name) {
			return executionUnconfirmed()
		}
		folder := path.Join(directory, name)
		info, err := root.Lstat(folder)
		if err != nil || !info.IsDir() || linkedEntry(info) {
			return executionUnconfirmed()
		}
		data, err := readRecord(root, path.Join(folder, "owner.json"))
		if err != nil {
			return executionUnconfirmed()
		}
		if err := checkExecutionRevision(data, name, probe); err != nil {
			return err
		}
	}
	return nil
}
