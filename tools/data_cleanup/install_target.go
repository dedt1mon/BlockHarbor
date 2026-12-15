package main

import (
	"archive/zip"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"path"
	"regexp"
	"strings"
	"unicode/utf8"
)

const productMetadataPath = "launcher/_build_profile.json"
const maxProductMetadata = 4096

var productBuildID = regexp.MustCompile(`^[a-f0-9]{40}$`)

// This is classification for the installer path guard, not publisher trust.
// Never run an existing EXE or unpack its files to discover its product. The
// ZIP reader accepts the normal PE prefix and small overlay/signature suffix;
// a damaged or otherwise unreadable package is rejected conservatively.
func executableProduct(reader io.ReaderAt, size int64) (string, error) {
	archive, err := zip.NewReader(reader, size)
	if err != nil {
		return "", errors.New("не удалось определить продукт существующего BlockHarbor.exe; выбери отдельную папку установки")
	}
	var metadata *zip.File
	for _, member := range archive.File {
		name := path.Clean(strings.ReplaceAll(member.Name, `\`, "/"))
		if !strings.EqualFold(name, productMetadataPath) {
			continue
		}
		if metadata != nil || member.Name != productMetadataPath || !member.Mode().IsRegular() || member.UncompressedSize64 > maxProductMetadata {
			return "", errors.New("неоднозначный профиль существующего BlockHarbor.exe")
		}
		metadata = member
	}
	if metadata == nil {
		// Historical stable releases predate the product identity. They can
		// never become a development installation merely by choosing its setup.
		return "stable", nil
	}
	stream, err := metadata.Open()
	if err != nil {
		return "", err
	}
	defer stream.Close()
	data, err := io.ReadAll(io.LimitReader(stream, maxProductMetadata+1))
	if err != nil {
		return "", err
	}
	return metadataProduct(data)
}

func metadataProduct(data []byte) (string, error) {
	invalid := errors.New("повреждён профиль существующего BlockHarbor.exe")
	if len(data) == 0 || len(data) > maxProductMetadata || !utf8.Valid(data) {
		return "", invalid
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	first, err := decoder.Token()
	if err != nil || first != json.Delim('{') {
		return "", invalid
	}
	fields := make(map[string]json.RawMessage)
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		if err != nil || !ok || fields[key] != nil {
			return "", invalid
		}
		var value json.RawMessage
		if decoder.Decode(&value) != nil {
			return "", invalid
		}
		fields[key] = value
	}
	last, err := decoder.Token()
	if err != nil || last != json.Delim('}') || decoder.Decode(new(any)) != io.EOF || len(fields) != 3 {
		return "", invalid
	}
	var schema int
	var name, buildID string
	if json.Unmarshal(fields["schema"], &schema) != nil || schema != 1 ||
		json.Unmarshal(fields["profile"], &name) != nil ||
		json.Unmarshal(fields["buildId"], &buildID) != nil ||
		(name != "stable" && name != "development") ||
		(buildID != "" && !productBuildID.MatchString(buildID)) || (name == "development" && buildID == "") {
		return "", invalid
	}
	// JSON null into a Go string would otherwise become a valid empty stable
	// build ID, while the shared Python identity contract rejects null.
	if bytes.Equal(bytes.TrimSpace(fields["buildId"]), []byte("null")) {
		return "", invalid
	}
	return name, nil
}

func otherProductDirectory() string {
	if productName == "development" {
		return "BlockHarbor"
	}
	return "BlockHarbor-Dev"
}

func otherProductRegistryKeys() []string {
	directory := otherProductDirectory()
	return []string{`Software\` + directory, `Software\Microsoft\Windows\CurrentVersion\Uninstall\` + directory}
}
