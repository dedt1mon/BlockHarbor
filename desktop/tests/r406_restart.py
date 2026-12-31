"""Exercise the WebView-to-native restart handoff without opening or closing a real launcher."""
import os
from ui import setup, sync_playwright


def exercise(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(5000)
    p.wait_for_function("() => !!model && !!window.Classic")
    ev = p.evaluate
    ev("""() => {
        // Only the restart decision belongs to this test. Provide a local journal
        // for the separate news/history listener and record the native operations.
        mock.maintenance = () => ({
            version:"4.0.8", automatic:true, pending:{version:"4.0.9", rollback:false}
        });
        const bridge = window.__TAURI_INTERNALS__, original = bridge.invoke;
        window.handoff = {attempts:[], closed:0, flushes:0, result:false};
        window.close = () => handoff.closed++;
        bridge.invoke = async (cmd, args) => {
            if (cmd === "plugin:window|close" || cmd === "plugin:window|destroy") {
                handoff.closed++;
                return;
            }
            if (cmd !== "desk") return original(cmd, args);
            if (args.op.kind !== "restartUpdate") return;
            handoff.attempts.push(args.op);
            if (handoff.result === "reject") throw Error("temporary native failure");
            if (handoff.result === "hold") return new Promise(r => handoff.releaseRestart = r);
            return handoff.result;
        };
        Classic.flushAppearance = async () => {
            handoff.flushes++;
            handoff.lastFlush = performance.now();
            if (handoff.holdFlush) await new Promise(r => handoff.releaseFlush = r);
        };
        window.readyUpdate = (detail = {version:"4.0.9"}) =>
            window.dispatchEvent(new CustomEvent("bh-update-ready", {detail}));
        window.settle = () => new Promise(resolve => setTimeout(resolve, 0));
    }""")

    def attempts():
        return ev("handoff.attempts")

    ev("""async () => {
        window.__BH_DESK = false;
        readyUpdate();
        await settle();
        window.__BH_DESK = true;
        readyUpdate(null);
        readyUpdate({});
        readyUpdate({version:""});
        await settle();
    }""")
    assert not attempts(), "Only a ready desktop update can request a restart"

    for enter, leave in [
        ("job = {kind:'install', running:true}", "job = null"),
        ("job = {kind:'launch', playing:true}", "job = null"),
        ("pendingSelections++", "pendingSelections--"),
        ("editor.showModal()", "editor.close()"),
        ("saving = true", "saving = false"),
        ("savingStarter = true", "savingStarter = false"),
        ("closingWindow = true", "closingWindow = false"),
        ("playRequests.add('test')", "playRequests.clear()"),
    ]:
        ev("async () => { " + enter + "; readyUpdate(); await settle(); }")
        assert not attempts(), enter
        ev("() => { " + leave + "; }")

    # A fast download still leaves time for the start notification. If the game
    # launches during the settings flush, the native handoff must be postponed.
    ev("""() => {
        handoff.holdFlush = true;
        handoff.started = performance.now();
        window.dispatchEvent(new CustomEvent("bh-update-start", {detail:{version:"4.0.9"}}));
        readyUpdate();
    }""")
    p.wait_for_function("() => !!handoff.releaseFlush")
    assert ev("handoff.lastFlush - handoff.started") >= 1700
    ev("""async () => {
        job = {kind:"launch", playing:true};
        handoff.releaseFlush();
        await settle();
        job = null;
        delete handoff.releaseFlush;
    }""")
    assert not attempts(), "Game started during appearance flush"

    # Hold a queued write and the appearance flush separately. Neither can be
    # skipped, and repeated native ready events cannot start a second handoff.
    ev("""async () => {
        handoff.flushes = 0;
        handoff.holdFlush = true;
        sequence = new Promise(r => handoff.releaseWrite = r);
        readyUpdate();
        readyUpdate();
        await settle();
    }""")
    assert not attempts() and ev("handoff.flushes") == 0
    ev("handoff.releaseWrite()")
    p.wait_for_function("() => !!handoff.releaseFlush")
    assert not attempts() and ev("handoff.flushes") == 1
    ev("""async () => {
        readyUpdate();
        handoff.holdFlush = false;
        handoff.releaseFlush();
        await settle();
    }""")
    expected = [{"kind": "restartUpdate"}]
    assert attempts() == expected, attempts()

    # A busy native backend (false), then an IPC rejection, both permit retries.
    ev("async () => { handoff.result = 'reject'; readyUpdate(); await settle(); }")
    assert attempts() == expected * 2, attempts()
    ev("async () => { handoff.result = 'hold'; readyUpdate(); await settle(); }")
    p.wait_for_function("() => !!handoff.releaseRestart")
    ev("async () => { readyUpdate(); await settle(); }")
    assert attempts() == expected * 3, attempts()
    ev("""async () => {
        handoff.releaseRestart(true);
        await settle();
        readyUpdate();
        await settle();
    }""")
    assert attempts() == expected * 3, attempts()
    assert ev("handoff.closed") == 0 and not p.is_closed()
    assert not errors, errors
    p.close()
    print("PASS Restart: desktop only, idle checks, pending writes, deduplication, native retry and no JS close")


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        exercise(browser)
