//go:build windows

package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"syscall"
	"time"
	"unsafe"
)

var credentialAPI = syscall.NewLazyDLL("advapi32.dll")

type nativeCredential struct {
	Flags, Kind uint32
	Target, Comment *uint16
	Written syscall.Filetime
	BlobSize uint32
	Blob *byte
	Persist, AttributeCount uint32
	Attributes uintptr
	Alias, User *uint16
}

func credentialString(pointer *uint16) (string, bool) {
	if pointer == nil {
		return "", false
	}
	// CRED_MAX_GENERIC_TARGET_NAME_LENGTH is 32767; our targets are much
	// shorter. Never turn an arbitrary pointer into an unbounded Go string.
	for size := 0; size <= 256; size++ {
		if *(*uint16)(unsafe.Add(unsafe.Pointer(pointer), size*2)) == 0 {
			return syscall.UTF16ToString(unsafe.Slice(pointer, size)), true
		}
	}
	return "", false
}

// filter is internal, used by isolated native tests to enumerate only their
// unique fixture. Production always supplies skinCredentialPrefix+"*".
func enumerateSkinCredentials(filter string) ([]skinCredential, error) {
	pointer, err := syscall.UTF16PtrFromString(filter)
	if err != nil {
		return nil, err
	}
	var count uint32
	var records **nativeCredential
	ok, _, nativeErr := credentialAPI.NewProc("CredEnumerateW").Call(uintptr(unsafe.Pointer(pointer)), 0,
		uintptr(unsafe.Pointer(&count)), uintptr(unsafe.Pointer(&records)))
	if ok == 0 {
		if errors.Is(nativeErr, syscall.Errno(1168)) {
			return nil, nil
		}
		return nil, errors.New("Windows не разрешила прочитать ключи общих скинов. Локальные данные сохранены")
	}
	defer credentialAPI.NewProc("CredFree").Call(uintptr(unsafe.Pointer(records)))
	if count > 4096 || (count > 0 && records == nil) {
		return nil, errors.New("Windows вернула некорректный список ключей общих скинов")
	}
	result := make([]skinCredential, 0, count)
	for _, pointer := range unsafe.Slice(records, count) {
		if pointer == nil {
			continue
		}
		record := *pointer
		target, valid := credentialString(record.Target)
		if !valid || record.Kind != 1 || !skinTarget.MatchString(target) {
			continue
		}
		entry := skinCredential{Target: target, Kind: record.Kind}
		if record.Blob != nil && record.BlobSize > 0 && record.BlobSize <= 2048 {
			entry.Blob = append([]byte(nil), unsafe.Slice(record.Blob, record.BlobSize)...)
		}
		result = append(result, entry)
	}
	return result, nil
}

func deleteSkinCredential(record skinCredential) error {
	if record.Kind != 1 || !skinTarget.MatchString(record.Target) {
		return errors.New("отказ от удаления посторонней записи хранилища Windows")
	}
	target, err := syscall.UTF16PtrFromString(record.Target)
	if err != nil {
		return err
	}
	// Do not knowingly erase a replacement written after enumeration. The
	// launcher barriers are still held; its ordinary writers cannot race here.
	var current *nativeCredential
	ok, _, nativeErr := credentialAPI.NewProc("CredReadW").Call(uintptr(unsafe.Pointer(target)), 1, 0, uintptr(unsafe.Pointer(&current)))
	if ok == 0 {
		if errors.Is(nativeErr, syscall.Errno(1168)) {
			return nil
		}
		return errors.New("Windows не разрешила проверить ключ перед удалением")
	}
	unchanged := false
	if current != nil {
		name, valid := credentialString(current.Target)
		var blob []byte
		if current.Blob != nil && current.BlobSize > 0 && current.BlobSize <= 2048 {
			blob = unsafe.Slice(current.Blob, current.BlobSize)
		}
		unchanged = valid && name == record.Target && current.Kind == 1 && bytes.Equal(blob, record.Blob)
	}
	credentialAPI.NewProc("CredFree").Call(uintptr(unsafe.Pointer(current)))
	if !unchanged {
		return errors.New("ключ общего скина изменился во время удаления; повтори удаление после закрытия лаунчера")
	}
	ok, _, nativeErr = credentialAPI.NewProc("CredDeleteW").Call(uintptr(unsafe.Pointer(target)), 1, 0)
	if ok == 0 && !errors.Is(nativeErr, syscall.Errno(1168)) {
		return errors.New("Windows не разрешила удалить ключ общего скина")
	}
	return nil
}

type skinCleanupReport struct {
	RemoteComplete bool
	RemoteAttempted bool
	CredentialsRemoved int
}

type skinCleanupOperations struct {
	Enumerate func() ([]skinCredential, error)
	Collect func(*skinOwners)
	Release skinDelete
	Delete func(skinCredential) error
}

// The only production caller is after coordinator.prepare and all path/EXE
// validation. No credential/network side effects occur on a declined uninstall.
func (c *coordinator) removeSkinIdentities() (skinCleanupReport, error) {
	client := skinDeleteClient()
	defer client.CloseIdleConnections()
	return c.removeSkinIdentitiesWith(skinCleanupOperations{
		Enumerate: func() ([]skinCredential, error) { return enumerateSkinCredentials(skinCredentialPrefix+"*") },
		Collect: c.collectDatabaseSkinOwners,
		Release: func(ctx context.Context, name, key string) (bool, error) { return removeRemoteSkin(ctx, client, name, key) },
		Delete: deleteSkinCredential,
	})
}

func (c *coordinator) removeSkinIdentitiesWith(operations skinCleanupOperations) (skinCleanupReport, error) {
	report := skinCleanupReport{RemoteComplete: true}
	if !c.gateWritten || c.pins["launcher-sessions"] == nil {
		return report, errors.New("очистка ключей требует активного барьера удаления")
	}
	for _, name := range []string{"logs/startup.log", "launcher-sessions/operations.lock", "launcher-sessions/registry.lock"} {
		if _, held := c.locks[name]; !held {
			return report, fmt.Errorf("очистка ключей требует барьер %s", name)
		}
	}
	records, err := operations.Enumerate()
	if err != nil {
		return report, err
	}
	owners := newSkinOwners()
	for _, record := range records {
		owners.addCredential(record)
	}
	operations.Collect(owners)
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	report.RemoteComplete = owners.release(ctx, func(ctx context.Context, name, key string) (bool, error) {
		report.RemoteAttempted = true
		return operations.Release(ctx, name, key)
	})
	cancel()
	// Remote failure never prevents the requested local full removal. We do
	// retain the registration on a local credential error, so it can be retried.
	for _, record := range records {
		if record.Kind != 1 || !skinTarget.MatchString(record.Target) {
			continue
		}
		if err := operations.Delete(record); err != nil {
			return report, err
		}
		report.CredentialsRemoved++
	}
	return report, nil
}
