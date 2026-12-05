package main

import "testing"

func TestCleanupLocaleKeepsPartialRemovalDistinct(t *testing.T) {
	for _, locale := range []string{"ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN"} {
		messages, ok := cleanupTranslations[locale]
		if !ok || messages.title == "" || messages.invalid == "" || messages.guidance == "" || messages.details == "" {
			t.Fatalf("incomplete cleanup presentation for %s", locale)
		}
		if messages.notStarted == "" || messages.partial == "" || messages.notStarted == messages.partial {
			t.Fatalf("partial cleanup must not claim that no removal started: %s", locale)
		}
		if cleanupLanguage(locale) != messages {
			t.Fatalf("supported locale did not select its presentation: %s", locale)
		}
	}
	for _, unknown := range []string{"", "../ru", "RU", "en\x00", "unsupported"} {
		if cleanupLanguage(unknown) != cleanupTranslations["en"] {
			t.Fatalf("unknown language must have a fixed fallback: %q", unknown)
		}
	}
}
