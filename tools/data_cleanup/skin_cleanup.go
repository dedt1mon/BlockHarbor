package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"time"
)

// This is the only network destination accepted by the uninstaller. Neither a
// database row, a credential target nor a command-line flag can override it.
const skinOrigin = "https://blockharbor-community-catalog.ded8timon.chatgpt.site"
const skinCredentialPrefix = productCredentialPrefix
const skinRemovalIncomplete = 3
const maxSkinNames = 128

var skinName = regexp.MustCompile(`^[a-z0-9_]{3,16}$`)
var skinDisplayName = regexp.MustCompile(`^[A-Za-z0-9_]{3,16}$`)
var skinToken = regexp.MustCompile(`^[a-f0-9]{64}$`)
var skinTarget = regexp.MustCompile(`^` + regexp.QuoteMeta(skinCredentialPrefix) + `([a-f0-9]{64})/([a-z0-9_]{3,16})$`)

type skinCredential struct {
	Target string
	Kind   uint32
	Blob   []byte
}

type skinOwners struct {
	Keys       map[string][]string
	Incomplete bool
}

func newSkinOwners() *skinOwners { return &skinOwners{Keys: map[string][]string{}} }

func (owners *skinOwners) add(origin, name, token string) {
	if origin != skinOrigin || !skinDisplayName.MatchString(name) || !skinToken.MatchString(token) {
		owners.Incomplete = true
		return
	}
	name = strings.ToLower(name)
	keys := owners.Keys[name]
	for _, key := range keys {
		if key == token {
			return
		}
	}
	if len(keys) >= 8 || (len(keys) == 0 && len(owners.Keys) >= maxSkinNames) {
		owners.Incomplete = true
		return
	}
	owners.Keys[name] = append(keys, token)
}

func (owners *skinOwners) addCredential(record skinCredential) bool {
	match := skinTarget.FindStringSubmatch(record.Target)
	if record.Kind != 1 || match == nil {
		return false
	}
	digest := sha256.Sum256([]byte(skinOrigin))
	if match[1] != hex.EncodeToString(digest[:]) {
		owners.Incomplete = true
		return true // Remove this app's local key, but never send it to another origin.
	}
	var data struct {
		Format int      `json:"format"`
		Keys   []string `json:"keys"`
	}
	if len(record.Blob) == 0 || len(record.Blob) > 2048 || json.Unmarshal(record.Blob, &data) != nil || data.Format != 1 || len(data.Keys) == 0 || len(data.Keys) > 8 {
		owners.Incomplete = true
		return true // Malformed app-owned credentials are still part of full removal.
	}
	for _, key := range data.Keys {
		owners.add(skinOrigin, match[2], key)
	}
	return true
}

type skinDelete func(context.Context, string, string) (bool, error)

func (owners *skinOwners) release(ctx context.Context, remove skinDelete) bool {
	complete := !owners.Incomplete
	names := make([]string, 0, len(owners.Keys))
	for name := range owners.Keys {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		removed := false
		for _, key := range owners.Keys[name] {
			if ctx.Err() != nil {
				return false
			}
			ok, err := remove(ctx, name, key)
			if err != nil {
				break // Offline/rate limits do not trigger a retry queue.
			}
			if ok {
				removed = true
				break
			}
			// A rejected old key may be followed by this user's valid backup key.
		}
		complete = complete && removed
	}
	return complete
}

func skinDeleteClient() *http.Client {
	return &http.Client{
		Timeout:       3 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

func removeRemoteSkin(ctx context.Context, client *http.Client, name, key string) (bool, error) {
	if !skinName.MatchString(name) || !skinToken.MatchString(key) {
		return false, errors.New("некорректный ключ общего скина")
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodDelete, skinOrigin+"/v1/skins/profile/"+name, nil)
	if err != nil {
		return false, errors.New("не удалось подготовить удаление общего скина")
	}
	request.Header.Set("Authorization", "Bearer "+key)
	request.Header.Set("Accept", "application/json")
	request.Header.Set("User-Agent", "BlockHarbor-uninstaller")
	response, err := client.Do(request)
	if err != nil {
		return false, errors.New("сервис общих скинов недоступен")
	}
	defer response.Body.Close()
	if response.StatusCode == http.StatusForbidden || response.StatusCode == http.StatusUnauthorized {
		return false, nil
	}
	if response.StatusCode != http.StatusOK {
		return false, errors.New("сервис не подтвердил удаление общего скина")
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, 4097))
	var reply struct {
		Removed bool `json:"removed"`
	}
	if err != nil || len(data) > 4096 || json.Unmarshal(data, &reply) != nil || !reply.Removed {
		return false, errors.New("сервис не подтвердил удаление общего скина")
	}
	return true, nil
}
