package main

import (
	"os"
	"strings"
	"testing"
)

func TestFirstFrameUsesMatchingOpaqueNativeAndWebViewColors(t *testing.T) {
	for _, tc := range []struct {
		input, argb       string
		colorRef, webView uintptr
	}{
		{"#0D1520", "ff0d1520", 0x20150d, 0x20150dff},
		{"#18151e", "ff18151e", 0x1e1518, 0x1e1518ff},
		{"#101516", "ff101516", 0x161510, 0x161510ff},
		{"#191411", "ff191411", 0x111419, 0x111419ff},
		{"#B103e0", "ffb103e0", 0xe003b1, 0xe003b1ff},
		{"#000000", "ff000000", 0, 0xff},
		{"#ffffff", "ffffffff", 0xffffff, 0xffffffff},
	} {
		color := openingColor(tc.input)
		if color.argb() != tc.argb || color.colorRef() != tc.colorRef || color.webViewColor() != tc.webView {
			t.Errorf("inconsistent Windows colors for %s: %s %x %x", tc.input, color.argb(), color.colorRef(), color.webViewColor())
		}
	}
	for _, raw := range []string{"", "123456", "#123", "#1234567", "#aabbcc00", "#-12345", "#zz1000", "#123456\n", "0x12345"} {
		if openingColor(raw) != defaultWindowColor {
			t.Errorf("accepted invalid frame color %q", raw)
		}
	}
}

func TestRuntimeIgnoresBrowserAndProfileOverridesBeforeFirstPaint(t *testing.T) {
	// Restore any pre-existing settings in this test process when done.
	for _, item := range os.Environ() {
		key, value, _ := strings.Cut(item, "=")
		if strings.HasPrefix(strings.ToUpper(key), "WEBVIEW2_") {
			t.Setenv(key, value)
		}
	}
	redirects := []string{"WEBVIEW2_BROWSER_EXECUTABLE_FOLDER", "WEBVIEW2_USER_DATA_FOLDER",
		"WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "WebView2_Wait_For_Script_Debugger", "WEBVIEW2_CHANNEL_SEARCH_KIND"}
	for _, key := range redirects {
		t.Setenv(key, "unrelated")
	}
	t.Setenv("WEBVIEW2_RELEASE_CHANNELS", "1,2,3")
	t.Setenv("WEBVIEW2_DEFAULT_BACKGROUND_COLOR", "ffffffff")
	t.Setenv("BLOCKHARBOR_WINDOW_BOUNDS", "0,40,1280,680")
	if err := prepareRuntimeEnvironment(openingColor("#0d1520")); err != nil {
		t.Fatal(err)
	}
	for _, key := range redirects {
		if _, present := os.LookupEnv(key); present {
			t.Errorf("runtime inherited %s", key)
		}
	}
	if os.Getenv("WEBVIEW2_RELEASE_CHANNELS") != "0" ||
		os.Getenv("WEBVIEW2_DEFAULT_BACKGROUND_COLOR") != "ff0d1520" ||
		os.Getenv("BLOCKHARBOR_WINDOW_BOUNDS") != "0,40,1280,680" {
		t.Fatal("unexpected runtime channel, initial background or window placement")
	}
}

func TestOpeningBounds(t *testing.T) {
	want := [4]int32{-2300, 90, 2040, 1260}
	if got, ok := openingBounds("-2300,90,2040,1260"); !ok || got != want {
		t.Fatalf("negative monitor: %v", got)
	}
	for _, raw := range []string{"", "-8,9,0,1", "0,0,5,-1", "0,2,3,4,5", "0,0,999999,4", "2147483647,0,1,1"} {
		if _, ok := openingBounds(raw); ok {
			t.Errorf("accepted malformed window bounds %q", raw)
		}
	}
}

func testLaunchAddress(t *testing.T) launchAddress {
	t.Helper()
	address, err := parseLaunchAddress("http://127.0.0.1:32123/?window=" + strings.Repeat("a", 24) + "#" + strings.Repeat("T", 64))
	if err != nil {
		t.Fatal(err)
	}
	return address
}

func TestLaunchAddressRequiresExactLocalOriginAndPrivateMarker(t *testing.T) {
	address := testLaunchAddress(t)
	if address.origin != "http://127.0.0.1:32123" || address.marker != strings.Repeat("a", 24) {
		t.Fatal("wrong launch origin/marker")
	}
	for _, invalid := range []string{
		strings.Replace(address.raw, "127.0.0.1", "localhost", 1),
		strings.Replace(address.raw, "127.0.0.1", "example.com", 1),
		strings.Replace(address.raw, "http:", "https:", 1),
		strings.Replace(address.raw, ":32123/", ":0/", 1),
		strings.Replace(address.raw, ":32123/", ":65536/", 1),
		strings.Replace(address.raw, ":32123/", ":032123/", 1),
		strings.Replace(address.raw, "127.0.0.1", "user@127.0.0.1", 1),
		strings.Replace(address.raw, "/?", "/api/action?", 1),
		strings.Replace(address.raw, "/?", "/%2F?", 1),
		strings.Replace(address.raw, "#", "&other=1#", 1),
		strings.Replace(address.raw, "window=", "window=b", 1),
		strings.Split(address.raw, "#")[0],
		strings.Split(address.raw, "#")[0] + "#short",
		address.raw + "\n", "file:///C:/Windows/win.ini", "http://[::1]:32123/",
	} {
		if _, err := parseLaunchAddress(invalid); err == nil {
			t.Error("accepted invalid launch address")
		}
	}
}

func TestNavigationPreservesLocalDocumentAndRequiresUserForExternalHTTP(t *testing.T) {
	address := testLaunchAddress(t)
	for _, test := range []struct {
		url      string
		user     bool
		expected navigation
	}{
		{address.raw, false, allowNavigation},
		{address.origin + "/", false, allowNavigation},
		{address.origin + "/#gallery", true, allowNavigation},
		{address.origin + "/api/state", true, cancelNavigation},
		{address.origin + "/?window=" + strings.Repeat("b", 24), true, cancelNavigation},
		{"https://www.minecraft.net/msaprofile/mygames", true, externalNavigation},
		{"https://github.com/dedt1mon/BlockHarbor/releases", false, cancelNavigation},
		{"http://example.com/help", true, externalNavigation},
		{"javascript:alert(1)", true, cancelNavigation},
		{"file:///C:/Windows/win.ini", true, cancelNavigation},
		{"steam://run/123", true, cancelNavigation},
		{"https://user:password@example.com/", true, cancelNavigation},
		{"https://example.com/\n", true, cancelNavigation},
		{"https://example.com/\\x", true, cancelNavigation},
	} {
		if actual := decideNavigation(address, test.url, test.user); actual != test.expected {
			t.Errorf("navigation decision=%d expected=%d", actual, test.expected)
		}
	}
}

func TestRuntimeProbeCannotAcceptAPreviewBrowserVersion(t *testing.T) {
	for _, test := range []struct {
		value string
		valid bool
	}{
		{"151.0.4314.35", true}, {"0.0.0.0", false}, {"", false},
		{"151.0.4314.35 beta", false}, {"151.0.4314.35 dev", false},
		{"151.0.4314.35 canary", false}, {"151.0.4314.35\n", false},
	} {
		if stableRuntimeVersion(test.value) != test.valid {
			t.Errorf("wrong runtime classification for %q", test.value)
		}
	}
}

func TestRecoverableWebViewProcessesDoNotCloseLauncher(t *testing.T) {
	for kind := int32(-1); kind <= 12; kind++ {
		if fatalProcessFailure(kind) != (kind == 0 || kind == 1) {
			t.Errorf("unexpected fatal process kind %d", kind)
		}
	}
}
