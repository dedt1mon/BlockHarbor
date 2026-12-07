package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

func testSkinCredential(name string, keys ...string) skinCredential {
	digest := sha256.Sum256([]byte(skinOrigin))
	blob, _ := json.Marshal(map[string]any{"format": 1, "keys": keys})
	return skinCredential{Target: skinCredentialPrefix+hex.EncodeToString(digest[:])+"/"+name, Kind: 1, Blob: blob}
}

func TestSkinCredentialsKeepOriginAndNamespaceBoundaries(t *testing.T) {
	key := strings.Repeat("a", 64)
	good := testSkinCredential("ded_timon", key)
	for _, record := range []skinCredential{
		{Target: "OtherApp/"+good.Target, Kind: 1, Blob: good.Blob},
		{Target: otherProductDirectory()+"/SharedSkin/v1/"+strings.TrimPrefix(good.Target, skinCredentialPrefix), Kind: 1, Blob: good.Blob},
		{Target: good.Target+"/extra", Kind: 1, Blob: good.Blob},
		{Target: strings.Replace(good.Target, "/v1/", "/v2/", 1), Kind: 1, Blob: good.Blob},
		{Target: good.Target, Kind: 2, Blob: good.Blob},
		{Target: strings.Replace(good.Target, "ded_timon", "../other", 1), Kind: 1, Blob: good.Blob},
	} {
		owners := newSkinOwners()
		if owners.addCredential(record) || len(owners.Keys) != 0 {
			t.Fatal("accepted unrelated credential")
		}
	}
	owners := newSkinOwners()
	if !owners.addCredential(good) || owners.Keys["ded_timon"][0] != key || owners.Incomplete {
		t.Fatal("valid credential was lost")
	}
	other := good
	other.Target = skinCredentialPrefix+strings.Repeat("b", 64)+"/ded_timon"
	foreign := newSkinOwners()
	if !foreign.addCredential(other) || !foreign.Incomplete || len(foreign.Keys) != 0 {
		t.Fatal("foreign origin key could be sent to the official service")
	}
	unicodeName := newSkinOwners()
	unicodeName.add(skinOrigin, "Kelvin", key)
	if !unicodeName.Incomplete || len(unicodeName.Keys) != 0 {
		t.Fatal("Unicode nickname was folded into a different ASCII identity")
	}
	for _, malformed := range [][]byte{nil, []byte(`{"format":2,"keys":[]}`), []byte(`{"format":1,"keys":["not-a-key"]}`), []byte(strings.Repeat("a", 2049))} {
		row := good; row.Blob = malformed
		owners := newSkinOwners()
		if !owners.addCredential(row) || !owners.Incomplete || len(owners.Keys) != 0 {
			t.Fatal("malformed local key was not marked for local-only removal")
		}
	}
}

func TestSkinOwnerReleaseTriesOwnBackupsBeforeDeclaringConflict(t *testing.T) {
	owners := newSkinOwners()
	for i := 0; i < 8; i++ {
		owners.add(skinOrigin, "DED_TIMON", strings.Repeat(string(rune('0'+i)), 64))
	}
	calls := 0
	if !owners.release(context.Background(), func(_ context.Context, name, key string) (bool, error) {
		calls++
		if name != "ded_timon" {
			t.Fatal("nickname not canonical")
		}
		return key == strings.Repeat("7",64), nil
	}) || calls != 8 { t.Fatal("last valid backup key was not used") }
}

func TestSkinOwnerReleaseDoesNotRetryOfflineAndStopsAtSharedDeadline(t *testing.T) {
	owners := newSkinOwners()
	owners.add(skinOrigin, "first", strings.Repeat("a",64))
	owners.add(skinOrigin, "first", strings.Repeat("b",64))
	owners.add(skinOrigin, "second", strings.Repeat("c",64))
	calls := 0
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	started := time.Now()
	if owners.release(ctx, func(ctx context.Context, _, _ string) (bool, error) {
		calls++
		<-ctx.Done()
		return false, ctx.Err()
	}) { t.Fatal("timeout reported successful deletion") }
	if calls != 1 || time.Since(started) > time.Second {
		t.Fatal("deletion ignored the shared deadline")
	}
	calls = 0
	if owners.release(context.Background(), func(context.Context,string,string) (bool,error) { calls++; return false, errors.New("offline") }) || calls != 2 {
		t.Fatal("offline deletion retried every backup key")
	}
}

type skinRoundTrip func(*http.Request) (*http.Response, error)
func (fn skinRoundTrip) RoundTrip(request *http.Request) (*http.Response,error) { return fn(request) }

func TestSkinDeleteUsesOnlyOfficialHTTPSAndRequiresConfirmedBoundedReply(t *testing.T) {
	key := strings.Repeat("a",64)
	for _, scenario := range []struct{ status int; body string; ok, failure bool }{
		{200, `{"removed":true}`, true, false},
		{403, `{"error":"different owner"}`, false, false},
		{401, `{}`, false, false},
		{200, `{"removed":false}`, false, true},
		{200, `{"removed":true}`+strings.Repeat(" ",4096), false, true},
		{429, `{}`, false, true},
		{500, `{}`, false, true},
		{307, `{}`, false, true},
	} {
		client := skinDeleteClient()
		requests := 0
		client.Transport = skinRoundTrip(func(request *http.Request) (*http.Response,error) {
			requests++
			if request.Method != "DELETE" || request.URL.String() != skinOrigin+"/v1/skins/profile/ded_timon" || request.Header.Get("Authorization") != "Bearer "+key {
				t.Fatal("incorrect authenticated request")
			}
			return &http.Response{StatusCode: scenario.status, Header: http.Header{"Location": []string{"https://unrelated.invalid/steal"}}, Body: io.NopCloser(strings.NewReader(scenario.body)), Request:request}, nil
		})
		ok, err := removeRemoteSkin(context.Background(), client, "ded_timon", key)
		if ok != scenario.ok || (err != nil) != scenario.failure || requests != 1 {
			t.Fatalf("status %d: ok=%t error=%v requests=%d", scenario.status, ok,err,requests)
		}
		if err != nil && (strings.Contains(err.Error(), key) || strings.Contains(err.Error(), "ded_timon")) {
			t.Fatal("credential/name leaked into error")
		}
	}
}

func TestSkinDeleteRejectsInvalidSecretsBeforeAnyRequest(t *testing.T) {
	client := skinDeleteClient()
	client.Transport = skinRoundTrip(func(*http.Request)(*http.Response,error) { t.Fatal("invalid identity reached HTTP"); return nil,nil })
	for _, name := range []string{"../other", "x", "UpperCase", "player?query=1"} {
		if _, err := removeRemoteSkin(context.Background(),client,name,strings.Repeat("a",64)); err == nil {
			t.Fatal("invalid nickname accepted")
		}
	}
	if _, err := removeRemoteSkin(context.Background(),client,"player","Bearer bad"); err == nil {
		t.Fatal("invalid key accepted")
	}
}
