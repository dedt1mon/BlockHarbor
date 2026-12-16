package main

import (
	"archive/zip"
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

type targetMember struct {
	name string
	data []byte
}

func targetMetadata(t *testing.T, name string) []byte {
	t.Helper()
	data, err := json.Marshal(map[string]any{"schema": 1, "profile": name, "buildId": strings.Repeat("a", 40)})
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func targetArchive(t *testing.T, members ...targetMember) []byte {
	t.Helper()
	var buffer bytes.Buffer
	buffer.WriteString("MZ")
	buffer.Write(make([]byte, 510))
	writer := zip.NewWriter(&buffer)
	entries := append([]targetMember{{"main.py", []byte("# fixture")}}, members...)
	for _, entry := range entries {
		stream, err := writer.Create(entry.name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := stream.Write(entry.data); err != nil {
			t.Fatal(err)
		}
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	buffer.Write(make([]byte, 56)) // A launcher footer follows the ZIP.
	return buffer.Bytes()
}

func TestInstallerClassifiesBoundedMetadataWithoutRunningOrExtracting(t *testing.T) {
	for _, name := range []string{"stable", "development"} {
		data := targetArchive(t, targetMember{productMetadataPath, targetMetadata(t, name)})
		actual, err := executableProduct(bytes.NewReader(data), int64(len(data)))
		if err != nil || actual != name {
			t.Fatalf("%s metadata not classified: %s %v", name, actual, err)
		}
	}
	legacy := targetArchive(t)
	if actual, err := executableProduct(bytes.NewReader(legacy), int64(len(legacy))); err != nil || actual != "stable" {
		t.Fatal("historical package must be stable only", actual, err)
	}
}

func TestInstallerDoesNotTreatCorruptOrAmbiguousMetadataAsLegacy(t *testing.T) {
	valid := targetMetadata(t, "development")
	for _, members := range [][]targetMember{
		{{productMetadataPath, []byte("not JSON")}},
		{{productMetadataPath, valid}, {productMetadataPath, valid}},
		{{"launcher/_BUILD_PROFILE.json", valid}},
		{{`launcher\_build_profile.json`, valid}},
		{{"launcher/../launcher/_build_profile.json", valid}},
		{{productMetadataPath, bytes.Repeat([]byte(" "), maxProductMetadata+1)}},
	} {
		data := targetArchive(t, members...)
		if actual, err := executableProduct(bytes.NewReader(data), int64(len(data))); err == nil || actual != "" {
			t.Fatalf("ambiguous metadata accepted: %s %v", actual, err)
		}
	}
	if _, err := executableProduct(bytes.NewReader([]byte("damaged")), 7); err == nil {
		t.Fatal("damaged existing executable was accepted")
	}
}

func TestInstallerMetadataUsesTheStrictProductContract(t *testing.T) {
	for _, value := range []string{
		`{"schema":1,"profile":"stable","buildId":null}`,
		`{"schema":1,"profile":"development","buildId":""}`,
		`{"schema":1,"profile":"stable","buildId":"../outside"}`,
		`{"schema":1,"profile":"preview","buildId":""}`,
		`{"schema":true,"profile":"stable","buildId":""}`,
		`{"schema":1.0,"profile":"stable","buildId":""}`,
		`{"schema":1,"schema":1,"profile":"stable","buildId":""}`,
		`{"schema":1,"profile":"stable","buildId":"","path":"other"}`,
		`{"schema":1,"profile":"stable","buildId":""} {}`,
		`{"schema":1,"profile":"stable","buildId":"` + strings.Repeat("A", 40) + `"}`,
	} {
		if _, err := metadataProduct([]byte(value)); err == nil {
			t.Fatalf("invalid product metadata accepted: %s", value)
		}
	}
	if name, err := metadataProduct([]byte(`{"schema":1,"profile":"stable","buildId":""}`)); err != nil || name != "stable" {
		t.Fatal("explicit stable identity rejected", name, err)
	}
}
