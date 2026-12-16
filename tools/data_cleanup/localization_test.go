package main

import (
	"strings"
	"testing"
)

func TestCleanupLocaleKeepsPartialRemovalDistinct(t *testing.T) {
	for _, locale := range []string{"ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar"} {
		messages, ok := cleanupTranslations[locale]
		if !ok || messages.title == "" || messages.invalid == "" || messages.guidance == "" || messages.details == "" {
			t.Fatalf("incomplete cleanup presentation for %s", locale)
		}
		if messages.notStarted == "" || messages.partial == "" || messages.notStarted == messages.partial {
			t.Fatalf("partial cleanup must not claim that no removal started: %s", locale)
		}
		selected := cleanupLanguage(locale)
		if selected.details != messages.details || selected.notStarted != messages.notStarted ||
			selected.title != strings.ReplaceAll(messages.title, "BlockHarbor", productDisplayName) ||
			!strings.Contains(selected.title, productDisplayName) {
			t.Fatalf("supported locale did not select its presentation: %s", locale)
		}
	}
	for _, unknown := range []string{"", "../ru", "RU", "en\x00", "unsupported"} {
		if cleanupLanguage(unknown) != cleanupLanguage("en") {
			t.Fatalf("unknown language must have a fixed fallback: %q", unknown)
		}
	}
}

func TestCleanupMessageReadingDirectionPreservesSeverity(t *testing.T) {
	for _, locale := range []string{"ru", "en", "ja", "ar", "ar-SA", "unknown"} {
		for _, failure := range []bool{false, true} {
			flags := cleanupMessageFlags(failure, locale)
			icon := uintptr(0x40)
			if failure {
				icon = 0x10
			}
			if flags&0xff != icon {
				t.Fatalf("language changed message severity: %s", locale)
			}
			if (flags&(0x00080000|0x00100000) != 0) != (locale == "ar") {
				t.Fatalf("incorrect native reading direction: %s", locale)
			}
		}
	}
}
