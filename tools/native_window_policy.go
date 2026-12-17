package main

// This policy is shared with the Windows host and can be tested without Win32.
import (
	"errors"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
)

var windowMarkerPattern = regexp.MustCompile(`^[a-f0-9]{24}$`)
var windowTokenPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{32,128}$`)
var runtimeVersionPattern = regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$`)

// Keep the native resize border, the WebView surface and its initial background
// in sync. The launcher sends CSS RGB, but each Windows API uses a different
// color layout. No path, CSS expression or pointer is accepted in a theme update.
type windowColor uint32

const defaultWindowColor windowColor = 0x101516

func openingColor(raw string) windowColor {
	if len(raw) == 7 && raw[0] == '#' {
		if value, err := strconv.ParseUint(raw[1:], 16, 24); err == nil {
			return windowColor(value)
		}
	}
	return defaultWindowColor
}

func (rgb windowColor) colorRef() uintptr {
	return uintptr(rgb>>16 | rgb&0x00FF00 | (rgb&255)<<16) // Win32 COLORREF: 0x00BBGGRR
}

func (rgb windowColor) webViewColor() uintptr {
	return rgb.colorRef()<<8 | 0xff // COREWEBVIEW2_COLOR in memory: A,R,G,B
}

func (rgb windowColor) argb() string {
	return strconv.FormatUint(uint64(rgb)|0xff000000, 16)
}

func prepareRuntimeEnvironment(background windowColor) error {
	// Only the window helper's environment changes. Ignore debugger, profile,
	// command-line and runtime overrides inherited from unrelated applications.
	for _, variable := range os.Environ() {
		key, _, _ := strings.Cut(variable, "=")
		if strings.HasPrefix(strings.ToUpper(key), "WEBVIEW2_") {
			if err := os.Unsetenv(key); err != nil {
				return err
			}
		}
	}
	// The loader accepts a comma-separated list. Channel 0 is the Evergreen
	// Runtime alone, excluding Edge Beta, Dev and Canary even during an update.
	if err := os.Setenv("WEBVIEW2_RELEASE_CHANNELS", "0"); err != nil {
		return err
	}
	// Setting the controller property alone is too late for its first paint.
	// https://learn.microsoft.com/microsoft-edge/webview2/reference/win32/icorewebview2controller2
	return os.Setenv("WEBVIEW2_DEFAULT_BACKGROUND_COLOR", background.argb())
}

func openingBounds(raw string) (b [4]int32, ok bool) {
	if len(raw) > 48 {
		return b, false
	}
	fields := strings.Split(raw, ",")
	if len(fields) != len(b) {
		return b, false
	}
	for i, v := range fields {
		n, err := strconv.ParseInt(v, 10, 32)
		if err != nil || n < -1000000 || n > 1000000 {
			return b, false
		}
		b[i] = int32(n)
	}
	return b, b[2] > 0 && b[3] > 0 && b[2] <= 1360*8 && b[3] <= 840*8
}

type launchAddress struct {
	raw, origin, marker string
}

func parseLaunchAddress(raw string) (launchAddress, error) {
	u, err := url.Parse(raw)
	if err != nil || len(raw) > 2048 || strings.ContainsAny(raw, "\x00\r\n\\") ||
		u.Scheme != "http" || u.User != nil || u.Opaque != "" || u.Hostname() != "127.0.0.1" ||
		u.Path != "/" || u.RawPath != "" || !windowTokenPattern.MatchString(u.Fragment) {
		return launchAddress{}, errors.New("invalid local application address")
	}
	port, err := strconv.Atoi(u.Port())
	if err != nil || port < 1 || port > 65535 || u.Host != "127.0.0.1:"+strconv.Itoa(port) {
		return launchAddress{}, errors.New("invalid local application port")
	}
	marker := u.Query().Get("window")
	if !windowMarkerPattern.MatchString(marker) || u.RawQuery != "window="+marker {
		return launchAddress{}, errors.New("invalid local window marker")
	}
	return launchAddress{raw: raw, origin: "http://" + u.Host, marker: marker}, nil
}

type navigation uint8

const (
	cancelNavigation navigation = iota
	allowNavigation
	externalNavigation
)

func decideNavigation(address launchAddress, raw string, userInitiated bool) navigation {
	u, err := url.Parse(raw)
	if err != nil || len(raw) > 8192 || strings.ContainsAny(raw, "\x00\r\n\\") ||
		u.User != nil || u.Opaque != "" || u.Hostname() == "" ||
		(u.Scheme != "http" && u.Scheme != "https") {
		return cancelNavigation
	}
	if u.Scheme+"://"+u.Host == address.origin {
		// The launcher is one local document. Its JSON API must never become a
		// top-level page or an OS-browser destination carrying the launch token.
		if u.Path == "/" && u.RawPath == "" && (u.RawQuery == "" || u.RawQuery == "window="+address.marker) {
			return allowNavigation
		}
		return cancelNavigation
	}
	if userInitiated {
		return externalNavigation
	}
	return cancelNavigation
}

func stableRuntimeVersion(version string) bool {
	// Microsoft appends Beta/Dev/Canary to preview browser version strings.
	return runtimeVersionPattern.MatchString(version) && version != "0.0.0.0"
}

func fatalProcessFailure(kind int32) bool {
	// COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED / RENDER_PROCESS_EXITED.
	// https://learn.microsoft.com/microsoft-edge/webview2/concepts/process-related-events
	return kind == 0 || kind == 1
}
