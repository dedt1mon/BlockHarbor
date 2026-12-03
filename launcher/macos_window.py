"""Native Apple Silicon desktop host. Imported only in its dedicated child process.

The backend owns the account and game data. WebKit receives only the authenticated
loopback page; its native dialogs grant access to files explicitly selected by the
player. No Objective-C framework is imported on Windows or Linux.
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import uuid
from urllib.parse import urlsplit


COMMANDS = frozenset({"focus", "hide", "close", "minimize", "maximize"})
# Incoming Objective-C blocks need their callable ABI in addition to a method's
# @? type. These match the pinned WebKit 13.1 bridge metadata and Apple headers.
BLOCK_CALLBACKS = {
    "webView:decidePolicyForNavigationAction:decisionHandler:": (4, b"q"),
    "webView:decidePolicyForNavigationResponse:decisionHandler:": (4, b"q"),
    "download:decideDestinationUsingResponse:suggestedFilename:completionHandler:": (5, b"@"),
    "webView:runOpenPanelWithParameters:initiatedByFrame:completionHandler:": (5, b"@"),
    "webView:runJavaScriptAlertPanelWithMessage:initiatedByFrame:completionHandler:": (5, None),
    "webView:runJavaScriptConfirmPanelWithMessage:initiatedByFrame:completionHandler:": (5, b"Z"),
    "webView:runJavaScriptTextInputPanelWithPrompt:defaultText:initiatedByFrame:completionHandler:": (6, b"@"),
}


def block_metadata(argument, value_type):
    arguments = {0: {"type": b"^v"}}  # The block itself is an implicit argument.
    if value_type is not None:
        arguments[1] = {"type": value_type}
    return {"arguments": {argument: {"type": b"@?", "callable": {
        "retval": {"type": b"v"}, "arguments": arguments,
    }}}}


def store_identifier(profile):
    """Keep each private launcher window's WebKit store stable across updates."""
    return str(uuid.UUID(bytes=hashlib.sha256(str(profile).encode("utf-8")).digest()[:16]))


def external_https(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname)
                and not parsed.username and not parsed.password
                and parsed.port in {None, 443} and not any(c.isspace() for c in url))
    except (TypeError, ValueError):
        return False


def read_commands(stream, dispatch):
    """An EOF means the owning backend has gone away; close this window too."""
    try:
        while True:
            line = stream.readline(4097)
            if not line or len(line) > 4096 or not line.endswith("\n"):
                break
            try:
                value = json.loads(line)
            except (ValueError, TypeError):
                continue
            if (isinstance(value, dict) and isinstance(value.get("command"), str)
                    and value["command"] in COMMANDS):
                dispatch(value["command"])
    finally:
        dispatch("close")


def protocol_signature(protocol, selector):
    """Use the installed OS protocol's ABI, including BOOL and block encodings.

    PyObjC 13 validates formal conformance exactly. With several protocols on one
    class, relying on NSObject's fallback metadata can infer a different signature.
    Explicit runtime signatures retain that validation instead of bypassing it.
    """
    encoded = selector.encode("ascii")
    description = protocol.descriptionForInstanceMethod_(encoded)
    if (not description or description[0] != encoded
            or not isinstance(description[1], bytes) or not description[1]):
        raise RuntimeError("Required native delegate selector is unavailable.")
    return description[1]


def run(config):
    if sys.platform != "darwin":
        raise RuntimeError("The Cocoa desktop host requires macOS.")

    import objc
    from AppKit import (
        NSAlert, NSAlertFirstButtonReturn, NSApplication,
        NSApplicationActivationPolicyRegular, NSBackingStoreBuffered,
        NSMakeRect, NSMenu, NSMenuItem, NSModalResponseOK, NSOpenPanel, NSSavePanel, NSTextField, NSWindow,
        NSWindowStyleMaskClosable, NSWindowStyleMaskMiniaturizable,
        NSWindowStyleMaskResizable, NSWindowStyleMaskTitled, NSWorkspace,
    )
    from Foundation import NSObject, NSURL, NSURLRequest, NSUUID
    from PyObjCTools import AppHelper
    from WebKit import (
        WKNavigationActionPolicyAllow, WKNavigationActionPolicyCancel, WKNavigationActionPolicyDownload,
        WKNavigationResponsePolicyAllow, WKNavigationResponsePolicyCancel, WKNavigationResponsePolicyDownload,
        WKNavigationTypeLinkActivated, WKWebView, WKWebViewConfiguration,
        WKWebsiteDataStore,
    )
    from .desktop_host import allowed_navigation, ready

    parsed = urlsplit(config["url"])
    origin = parsed.scheme + "://" + parsed.netloc
    if not allowed_navigation(config["url"], origin):
        raise ValueError("Invalid launcher origin.")
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
    menu = NSMenu.alloc().init()
    app_item = NSMenuItem.alloc().init()
    app_menu = NSMenu.alloc().initWithTitle_("BlockHarbor")
    app_menu.addItemWithTitle_action_keyEquivalent_("Завершить BlockHarbor", "terminate:", "q")
    app_item.setSubmenu_(app_menu)
    menu.addItem_(app_item)
    edit_item = NSMenuItem.alloc().init()
    edit_menu = NSMenu.alloc().initWithTitle_("Правка")
    for title, action, key in (("Вырезать", "cut:", "x"), ("Копировать", "copy:", "c"),
                               ("Вставить", "paste:", "v"), ("Выделить всё", "selectAll:", "a")):
        edit_menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
    edit_item.setSubmenu_(edit_menu)
    menu.addItem_(edit_item)
    app.setMainMenu_(menu)
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, config["width"], config["height"]),
        NSWindowStyleMaskTitled | NSWindowStyleMaskClosable
        | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable,
        NSBackingStoreBuffered, False,
    )
    window.setTitle_(config["title"])
    window.setMinSize_((640, 480))
    window.center()
    configuration = WKWebViewConfiguration.alloc().init()
    identity = NSUUID.alloc().initWithUUIDString_(store_identifier(config["profile"]))
    configuration.setWebsiteDataStore_(WKWebsiteDataStore.dataStoreForIdentifier_(identity))
    view = WKWebView.alloc().initWithFrame_configuration_(window.contentView().bounds(), configuration)
    view.setAutoresizingMask_(18)  # NSViewWidthSizable | NSViewHeightSizable.
    window.contentView().addSubview_(view)

    def open_external(address):
        if external_https(address):
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(address))

    def same_frame(frame):
        try:
            address = str(frame.request().URL().absoluteString())
            return allowed_navigation(address, origin)
        except (AttributeError, TypeError, ValueError):
            return False

    protocols = {name: objc.protocolNamed(name) for name in (
        "WKNavigationDelegate", "WKUIDelegate", "NSWindowDelegate",
        "NSApplicationDelegate", "WKDownloadDelegate",
    )}

    def native_method(protocol, selector):
        return objc.signature(protocol_signature(protocols[protocol], selector))

    # PyObjC 13 validates formal protocols before binding new methods to their
    # class. Reading a selector's signature there caches metadata without its
    # class, losing the ABI of incoming blocks. Bind the typed implementation
    # first, then validate its inherited methods in the final delegate class.
    # The metadata owner must already exist in the Objective-C runtime when the
    # implementation's native trampolines are created.
    class BlockHarborMacHostMetadata(NSObject):
        pass

    for selector, (argument, value_type) in BLOCK_CALLBACKS.items():
        objc.registerMetaDataForSelector(b"BlockHarborMacHostMetadata", selector.encode("ascii"),
                                         block_metadata(argument, value_type))

    class BlockHarborMacHostCallbacks(BlockHarborMacHostMetadata):
        @native_method("NSApplicationDelegate", "applicationShouldTerminateAfterLastWindowClosed:")
        def applicationShouldTerminateAfterLastWindowClosed_(self, application):
            return True

        @native_method("NSWindowDelegate", "windowWillClose:")
        def windowWillClose_(self, notification):
            app.terminate_(None)

        @native_method("WKNavigationDelegate", "webView:didFailProvisionalNavigation:withError:")
        def webView_didFailProvisionalNavigation_withError_(self, webview, navigation, error):
            # NSError.localizedDescription/userInfo can contain the authenticated
            # URL. Only the domain/code are diagnostic, never credentials.
            print(json.dumps({"event": "navigation-error", "phase": "provisional",
                              "domain": str(error.domain()), "code": int(error.code())}), flush=True)

        @native_method("WKNavigationDelegate", "webView:didFailNavigation:withError:")
        def webView_didFailNavigation_withError_(self, webview, navigation, error):
            print(json.dumps({"event": "navigation-error", "phase": "navigation",
                              "domain": str(error.domain()), "code": int(error.code())}), flush=True)

        @native_method("WKNavigationDelegate", "webView:decidePolicyForNavigationAction:decisionHandler:")
        def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview, action, decision):
            address = str(action.request().URL().absoluteString())
            download_url = address.removeprefix("blob:")
            if (action.shouldPerformDownload() and same_frame(action.sourceFrame())
                    and allowed_navigation(download_url, origin)):
                decision(WKNavigationActionPolicyDownload)
                return
            if allowed_navigation(address, origin):
                decision(WKNavigationActionPolicyAllow)
                return
            decision(WKNavigationActionPolicyCancel)
            if action.navigationType() == WKNavigationTypeLinkActivated:
                open_external(address)

        @native_method("WKNavigationDelegate", "webView:decidePolicyForNavigationResponse:decisionHandler:")
        def webView_decidePolicyForNavigationResponse_decisionHandler_(self, webview, response, decision):
            address = str(response.response().URL().absoluteString())
            if not allowed_navigation(address.removeprefix("blob:"), origin):
                decision(WKNavigationResponsePolicyCancel)
                return
            decision(WKNavigationResponsePolicyAllow if response.canShowMIMEType()
                     else WKNavigationResponsePolicyDownload)

        @native_method("WKNavigationDelegate", "webView:navigationAction:didBecomeDownload:")
        def webView_navigationAction_didBecomeDownload_(self, webview, action, download):
            download.setDelegate_(self)

        @native_method("WKNavigationDelegate", "webView:navigationResponse:didBecomeDownload:")
        def webView_navigationResponse_didBecomeDownload_(self, webview, response, download):
            download.setDelegate_(self)

        @native_method("WKDownloadDelegate", "download:decideDestinationUsingResponse:suggestedFilename:completionHandler:")
        def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
                self, download, response, filename, completion):
            panel = NSSavePanel.savePanel()
            # The server suggests a basename; choosing the destination remains a
            # native user action, including the OS's existing-file confirmation.
            name = str(filename or "BlockHarbor-export").replace("\\", "/").rsplit("/", 1)[-1]
            panel.setNameFieldStringValue_(name[:180] or "BlockHarbor-export")
            panel.beginSheetModalForWindow_completionHandler_(
                window, lambda result: completion(panel.URL() if result == NSModalResponseOK else None))

        @native_method("WKUIDelegate", "webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:")
        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
                self, webview, web_configuration, action, features):
            address = str(action.request().URL().absoluteString())
            if allowed_navigation(address, origin):
                webview.loadRequest_(action.request())
            elif action.sourceFrame() and same_frame(action.sourceFrame()):
                open_external(address)
            return None

        @native_method("WKUIDelegate", "webView:runOpenPanelWithParameters:initiatedByFrame:completionHandler:")
        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
                self, webview, parameters, frame, completion):
            if not same_frame(frame):
                completion(None)
                return
            panel = NSOpenPanel.openPanel()
            panel.setCanChooseFiles_(True)
            panel.setCanChooseDirectories_(False)
            panel.setAllowsMultipleSelection_(parameters.allowsMultipleSelection())
            panel.setResolvesAliases_(True)
            panel.beginSheetModalForWindow_completionHandler_(
                window, lambda response: completion(panel.URLs() if response == NSModalResponseOK else None))

        @native_method("WKUIDelegate", "webView:runJavaScriptAlertPanelWithMessage:initiatedByFrame:completionHandler:")
        def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
                self, webview, message, frame, completion):
            if same_frame(frame):
                alert = NSAlert.alloc().init()
                alert.setMessageText_("BlockHarbor")
                alert.setInformativeText_(str(message)[:65536])
                alert.addButtonWithTitle_("OK")
                alert.runModal()
            completion()

        @native_method("WKUIDelegate", "webView:runJavaScriptConfirmPanelWithMessage:initiatedByFrame:completionHandler:")
        def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
                self, webview, message, frame, completion):
            if not same_frame(frame):
                completion(False)
                return
            alert = NSAlert.alloc().init()
            alert.setMessageText_("BlockHarbor")
            alert.setInformativeText_(str(message)[:65536])
            alert.addButtonWithTitle_("Продолжить")
            alert.addButtonWithTitle_("Отмена")
            completion(alert.runModal() == NSAlertFirstButtonReturn)

        @native_method("WKUIDelegate", "webView:runJavaScriptTextInputPanelWithPrompt:defaultText:initiatedByFrame:completionHandler:")
        def webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
                self, webview, prompt, default, frame, completion):
            if not same_frame(frame):
                completion(None)
                return
            alert = NSAlert.alloc().init()
            alert.setMessageText_("BlockHarbor")
            alert.setInformativeText_(str(prompt)[:65536])
            field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 360, 24))
            field.setStringValue_(str(default or ""))
            alert.setAccessoryView_(field)
            alert.addButtonWithTitle_("OK")
            alert.addButtonWithTitle_("Отмена")
            completion(str(field.stringValue()) if alert.runModal() == NSAlertFirstButtonReturn else None)

    class BlockHarborMacHostDelegate(BlockHarborMacHostCallbacks, protocols=list(protocols.values())):
        pass

    delegate = BlockHarborMacHostDelegate.alloc().init()
    window.setDelegate_(delegate)
    app.setDelegate_(delegate)
    view.setNavigationDelegate_(delegate)
    view.setUIDelegate_(delegate)

    def command(name):
        if name == "close":
            window.close()
        elif name == "hide":
            window.orderOut_(None)
        elif name == "focus":
            if window.isMiniaturized():
                window.deminiaturize_(None)
            window.makeKeyAndOrderFront_(None)
            app.activateIgnoringOtherApps_(True)
        elif name == "minimize":
            window.miniaturize_(None)
        elif name == "maximize":
            window.zoom_(None)

    reader = threading.Thread(target=read_commands,
                              args=(sys.stdin, lambda name: AppHelper.callAfter(command, name)),
                              daemon=True, name="blockharbor-window-commands")
    reader.start()
    view.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(config["url"])))
    command("focus")
    ready()
    app.run()
    return 0
