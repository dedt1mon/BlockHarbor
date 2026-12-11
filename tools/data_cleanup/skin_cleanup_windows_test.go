//go:build windows

package main

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"unsafe"
)

func writeNativeSkinCredential(t *testing.T, target string, blob []byte) {
	t.Helper()
	name, _ := syscall.UTF16PtrFromString(target)
	user, _ := syscall.UTF16PtrFromString("BlockHarbor isolated cleanup test")
	record := nativeCredential{Kind: 1, Target:name, User:user, Persist:2, BlobSize:uint32(len(blob))}
	if len(blob) > 0 {
		record.Blob = &blob[0]
	}
	ok, _, err := credentialAPI.NewProc("CredWriteW").Call(uintptr(unsafe.Pointer(&record)), 0)
	if ok == 0 {
		t.Fatal("test credential write:", nativeError(err))
	}
}

func nativeCredentialExists(target string) bool {
	name, _ := syscall.UTF16PtrFromString(target)
	var record *nativeCredential
	ok, _, _ := credentialAPI.NewProc("CredReadW").Call(uintptr(unsafe.Pointer(name)), 1, 0, uintptr(unsafe.Pointer(&record)))
	if ok != 0 {
		credentialAPI.NewProc("CredFree").Call(uintptr(unsafe.Pointer(record)))
	}
	return ok != 0
}

func TestWindowsNativeSkinCredentialsDeleteOnlyExactUnchangedFixture(t *testing.T) {
	nonce := make([]byte,16)
	if _, err := rand.Read(nonce); err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(nonce)
	prefix := skinCredentialPrefix+hex.EncodeToString(digest[:])+"/"
	owned, foreign := prefix+"fixture", prefix+"fixture/extra"
	for _, target := range []string{owned,foreign} {
		writeNativeSkinCredential(t,target,[]byte(`{"format":1,"keys":["`+strings.Repeat("a",64)+`"]}`))
		t.Cleanup(func() {
			name, _ := syscall.UTF16PtrFromString(target)
			credentialAPI.NewProc("CredDeleteW").Call(uintptr(unsafe.Pointer(name)),1,0)
		})
	}
	// A unique target prefix never enumerates or removes a player's credentials.
	rows, err := enumerateSkinCredentials(prefix+"*")
	if err != nil || len(rows) != 1 || rows[0].Target != owned {
		t.Fatal("namespace filter:",len(rows),err)
	}
	wrongType := rows[0]; wrongType.Kind = 2
	if deleteSkinCredential(wrongType) == nil || !nativeCredentialExists(owned) {
		t.Fatal("foreign credential type was deleted")
	}
	writeNativeSkinCredential(t,owned,[]byte(`{"format":1,"keys":["`+strings.Repeat("b",64)+`"]}`))
	if deleteSkinCredential(rows[0]) == nil || !nativeCredentialExists(owned) {
		t.Fatal("replacement credential was deleted")
	}
	rows, err = enumerateSkinCredentials(prefix+"*")
	if err != nil || len(rows) != 1 {
		t.Fatal("refresh fixture:", err)
	}
	if err := deleteSkinCredential(rows[0]); err != nil {
		t.Fatal(err)
	}
	if nativeCredentialExists(owned) || !nativeCredentialExists(foreign) {
		t.Fatal("wrong credential removal scope")
	}
	if err := deleteSkinCredential(rows[0]); err != nil {
		t.Fatal("repeat deletion must be idempotent",err)
	}
}

func TestWindowsSkinCleanupHasNoSideEffectsWithoutEveryBarrier(t *testing.T) {
	for _, missing := range []string{"gate", "directory", "logs/startup.log", "launcher-sessions/operations.lock", "launcher-sessions/registry.lock"} {
		t.Run(missing,func(t *testing.T) {
			c, data := gateFixture(t)
			if err := c.publishGate(data); err != nil {
				t.Fatal(err)
			}
			switch missing {
			case "gate": c.gateWritten = false
			case "directory": c.pins["launcher-sessions"].close(); delete(c.pins,"launcher-sessions")
			default: c.releaseLock(missing)
			}
			touched := false
			ops := skinCleanupOperations{
				Enumerate: func()([]skinCredential,error){ touched=true; return nil,nil },
				Collect: func(*skinOwners){touched=true},
				Release: func(context.Context,string,string)(bool,error){touched=true;return true,nil},
				Delete: func(skinCredential)error{touched=true;return nil},
			}
			if _, err := c.removeSkinIdentitiesWith(ops); err == nil || touched {
				t.Fatal("credential/network operation escaped guards")
			}
		})
	}
}

func TestWindowsFullSkinCleanupAttemptsRemoteBeforeDeletingLocalKeysAndContinuesOffline(t *testing.T) {
	for _, scenario := range []string{"online", "offline", "vault-error"} {
		t.Run(scenario,func(t *testing.T){
			c,data := gateFixture(t)
			if err := c.publishGate(data); err != nil {
				t.Fatal(err)
			}
			good := testSkinCredential("player",strings.Repeat("a",64))
			foreign := good; foreign.Target += "/unrelated"
			var order []string
			ops := skinCleanupOperations{
				Enumerate: func()([]skinCredential,error){order=append(order,"enumerate");return []skinCredential{good,foreign},nil},
				Collect: func(*skinOwners){order=append(order,"read-only-db")},
				Release: func(ctx context.Context,_,_ string)(bool,error){
					if _, ok := ctx.Deadline(); !ok {
						t.Fatal("unbounded network operation")
					}
					order=append(order,"remote")
					if scenario=="offline" {return false,errors.New("offline")};return true,nil
				},
				Delete: func(row skinCredential)error{
					if row.Target != good.Target {t.Fatal("foreign key was deleted")};order=append(order,"delete-key")
					if scenario=="vault-error" {return errors.New("denied")};return nil
				},
			}
			report,err := c.removeSkinIdentitiesWith(ops)
			if !reflect.DeepEqual(order,[]string{"enumerate","read-only-db","remote","delete-key"}) {
				t.Fatal("cleanup order",order)
			}
			if (err!=nil)!=(scenario=="vault-error") || report.RemoteComplete!=(scenario!="offline") {
				t.Fatal("incorrect cleanup outcome",report,err)
			}
			if scenario!="vault-error" && report.CredentialsRemoved!=1 {t.Fatal("local removal failed offline")}
		})
	}
}

func TestWindowsUnknownSkinOriginIsClearedLocallyWithoutAnyHTTP(t *testing.T) {
	c,data := gateFixture(t)
	if err := c.publishGate(data); err != nil {t.Fatal(err)}
	row := testSkinCredential("player",strings.Repeat("a",64))
	row.Target = skinCredentialPrefix+strings.Repeat("c",64)+"/player"
	deleted := false
	report,err := c.removeSkinIdentitiesWith(skinCleanupOperations{
		Enumerate: func()([]skinCredential,error){return []skinCredential{row},nil},
		Collect: func(*skinOwners){},
		Release: func(context.Context,string,string)(bool,error){t.Fatal("unknown origin reached HTTP");return false,nil},
		Delete: func(skinCredential)error{deleted=true;return nil},
	})
	if err!=nil || report.RemoteComplete || report.RemoteAttempted || !deleted {
		t.Fatal("local-only cleanup outcome",report,err)
	}
}

func createSkinDatabaseFixture(t *testing.T, filename, schema string) {
	t.Helper()
	api,err := openSkinSQLite()
	if err!=nil {t.Fatal("system SQLite missing on Windows runner",err)}
	defer api.close()
	name,err := syscall.BytePtrFromString(filename)
	if err!=nil {t.Fatal(err)}
	var db uintptr
	result, _, _ := syscall.SyscallN(api.functions["sqlite3_open_v2"],uintptr(unsafe.Pointer(name)),uintptr(unsafe.Pointer(&db)),6,0)
	if db!=0 {defer api.call("sqlite3_close",db)}
	if result!=0 {t.Fatal("fixture open",result)}
	for _,sql := range []string{schema, "INSERT INTO skin_network_identity VALUES ('"+skinOrigin+"','ded_timon','Ded_Timon','"+strings.Repeat("a",64)+"')"} {
		if err:=api.rows(db,sql,nil,func([]string)error{return nil});err!=nil {t.Fatal("fixture SQL",err)}
	}
}

func TestWindowsSQLiteSkinKeysAreReadOnlyBoundedAndSupportCyrillicPaths(t *testing.T) {
	dir := filepath.Join(t.TempDir(),"Проверка старых ключей")
	if err:=os.Mkdir(dir,0700);err!=nil {t.Fatal(err)}
	root,err:=os.OpenRoot(dir)
	if err!=nil {t.Fatal(err)}
	defer root.Close()
	c:=&coordinator{root:root,canonical:dir,pins:map[string]*directoryPin{},locks:map[string]syscall.Handle{}}
	defer c.close()
	filename:=filepath.Join(dir,"settings.sqlite3")
	createSkinDatabaseFixture(t,filename,"CREATE TABLE skin_network_identity(origin TEXT,profile TEXT,username TEXT,token TEXT)")
	before,err:=os.ReadFile(filename)
	if err!=nil {t.Fatal(err)}
	api, err := openSkinSQLite()
	if err != nil {
		t.Fatal("open read-only system SQLite", err)
	}
	if err := c.collectSkinDatabase(api, "settings.sqlite3", newSkinOwners()); err != nil {
		api.close()
		t.Fatal("read-only SQLite collection", err)
	}
	api.close()
	owners:=newSkinOwners()
	c.collectDatabaseSkinOwners(owners)
	if owners.Incomplete || !reflect.DeepEqual(owners.Keys["ded_timon"],[]string{strings.Repeat("a",64)}) {t.Fatal("old SQLite owner not read",owners.Incomplete,len(owners.Keys))}
	after,err:=os.ReadFile(filename)
	entries,readErr:=os.ReadDir(dir)
	if err!=nil || readErr!=nil || string(before)!=string(after) || len(entries)!=1 {t.Fatal("reading old key changed SQLite/files",err,readErr)}
	t.Run("short ancestor", func(t *testing.T) {
		longDir, err := canonicalDirectory(dir)
		if err != nil {
			t.Fatal(err)
		}
		shortDir := shortPathFixture(t, longDir)
		shortRoot, err := os.OpenRoot(shortDir)
		if err != nil {
			t.Fatal(err)
		}
		defer shortRoot.Close()
		short := &coordinator{root: shortRoot, canonical: shortDir, pins: map[string]*directoryPin{}, locks: map[string]syscall.Handle{}}
		defer short.close()
		api, err := openSkinSQLite()
		if err != nil {
			t.Fatal(err)
		}
		defer api.close()
		owners := newSkinOwners()
		if err := short.collectSkinDatabase(api, "settings.sqlite3", owners); err != nil {
			t.Fatal("SQLite under short ancestor rejected", err)
		}
		if owners.Incomplete || !reflect.DeepEqual(owners.Keys["ded_timon"], []string{strings.Repeat("a", 64)}) {
			t.Fatal("SQLite owner under short ancestor not read", owners.Incomplete, len(owners.Keys))
		}
		after, err := os.ReadFile(filename)
		entries, readErr := os.ReadDir(dir)
		if err != nil || readErr != nil || string(before) != string(after) || len(entries) != 1 {
			t.Fatal("reading through short ancestor changed SQLite/files", err, readErr)
		}
	})
	for _,suffix:=range []string{"-wal","-shm","-journal"} {
		if err:=os.WriteFile(filename+suffix,[]byte("active or abandoned"),0600);err!=nil {t.Fatal(err)}
		owners:=newSkinOwners();c.collectDatabaseSkinOwners(owners)
		if !owners.Incomplete || len(owners.Keys)!=0 {t.Fatal("database with sidecar was trusted",suffix)}
		if err:=os.Remove(filename+suffix);err!=nil {t.Fatal(err)}
	}
}

func TestWindowsSQLiteSkinBackupsNeverFollowRollbackJunction(t *testing.T) {
	root,dir:=fixture(t)
	outside:=t.TempDir()
	filename:=filepath.Join(outside,"settings-before-old.sqlite3")
	createSkinDatabaseFixture(t,filename,"CREATE TABLE skin_network_identity(origin TEXT,profile TEXT,username TEXT,token TEXT)")
	before,err:=os.ReadFile(filename)
	if err!=nil {t.Fatal(err)}
	command:=exec.Command("cmd.exe","/d","/c","mklink","/J",filepath.Join(dir,"rollback"),outside)
	if output,err:=command.CombinedOutput();err!=nil {t.Skipf("junction unavailable: %s (%v)",output,err)}
	c:=&coordinator{root:root,canonical:dir,pins:map[string]*directoryPin{},locks:map[string]syscall.Handle{}}
	defer c.close()
	owners:=newSkinOwners();c.collectDatabaseSkinOwners(owners)
	if !owners.Incomplete || len(owners.Keys)!=0 {t.Fatal("rollback junction followed")}
	after,err:=os.ReadFile(filename)
	if err!=nil || string(before)!=string(after) {t.Fatal("external database changed",err)}
}

func TestWindowsMissingDataRootStillTakesGuardsAndRemovesCredentials(t *testing.T) {
	parent,dir:=fixture(t)
	canonical:=filepath.Join(dir,productDataDirectory)
	pin,err:=pinCleanupDataRoot(parent,canonical)
	if err!=nil {t.Fatal("missing root preflight",err)}
	defer pin.close()
	root,err:=parent.OpenRoot(productDataDirectory)
	if err!=nil {t.Fatal(err)}
	defer root.Close()
	c:=&coordinator{root:root,canonical:canonical,pins:map[string]*directoryPin{},locks:map[string]syscall.Handle{}}
	defer c.close()
	if err:=c.prepare();err!=nil {t.Fatal("empty-root launch guards",err)}
	row:=testSkinCredential("fixture",strings.Repeat("a",64))
	row.Target=skinCredentialPrefix+strings.Repeat("d",64)+"/fixture"
	deleted:=false
	report,err:=c.removeSkinIdentitiesWith(skinCleanupOperations{
		Enumerate:func()([]skinCredential,error){return []skinCredential{row},nil},
		Collect:func(*skinOwners){},
		Release:func(context.Context,string,string)(bool,error){t.Fatal("unknown origin must not reach HTTP");return false,nil},
		Delete:func(skinCredential)error{deleted=true;return nil},
	})
	if err!=nil || report.RemoteComplete || !deleted {t.Fatal("missing-root key cleanup",report,err)}
	preserve:=map[string]bool{"launcher-sessions/update.json":true}
	for name:=range c.locks {preserve[name]=true}
	if err:=removeProtected(root,preserve);err!=nil {t.Fatal(err)}
	if err:=c.finish();err!=nil {t.Fatal(err)}
	root.Close()
	if err:=deletePinned(pin);err!=nil {t.Fatal(err)}
	pin.close()
	if _,err:=os.Lstat(canonical);!errors.Is(err,fs.ErrNotExist) {t.Fatal("temporary coordination root survived",err)}
}

func TestWindowsRootJunctionAndCreateRaceRefuseFullCleanupWithoutChangingTarget(t *testing.T) {
	for _,race:=range []bool{false,true} {
		t.Run(map[bool]string{false:"existing",true:"appeared-during-create"}[race],func(t *testing.T){
			parent,dir:=fixture(t)
			canonical:=filepath.Join(dir,productDataDirectory)
			outside:=t.TempDir()
			marker:=filepath.Join(outside,"keep.txt")
			if err:=os.WriteFile(marker,[]byte("external data"),0600);err!=nil {t.Fatal(err)}
			junction:=func(){
				command:=exec.Command("cmd.exe","/d","/c","mklink","/J",canonical,outside)
				if output,err:=command.CombinedOutput();err!=nil {t.Skipf("junction unavailable: %s (%v)",output,err)}
			}
			if !race {junction()}
			pin,err:=pinCleanupDataRootWith(parent,canonical,func(name string,_ fs.FileMode)error{
				if name!=productDataDirectory || !race {t.Fatal("unexpected directory creation")}
				junction()
				return fs.ErrExist
			})
			if pin!=nil {pin.close();t.Fatal("redirected root was accepted")}
			if err==nil {t.Fatal("full removal followed a root junction")}
			data,err:=os.ReadFile(marker)
			if err!=nil || string(data)!="external data" {t.Fatal("external data changed",err)}
			if _,err:=os.Lstat(canonical);err!=nil {t.Fatal("refused root was modified",err)}
		})
	}
}
