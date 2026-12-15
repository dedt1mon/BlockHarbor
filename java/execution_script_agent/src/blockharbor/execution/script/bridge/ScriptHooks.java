package blockharbor.execution.script.bridge;

/** Optional non-throwing observations around the untouched upstream methods. */
public final class ScriptHooks {
    private ScriptHooks() { }
    public static Object enter(Object receiver, int kind) {
        try { return ScriptBridge.enter(receiver, kind); }
        catch (Throwable ignored) { ScriptBridge.observerFailed(); return null; }
    }
    public static void finish(Object token, Object receiver, boolean success) {
        try { ScriptBridge.finish(token, receiver, success); }
        catch (Throwable ignored) { ScriptBridge.observerFailed(); }
    }
    public static void skipped(Object receiver, String reason) {
        try { ScriptBridge.skipped(receiver, reason); }
        catch (Throwable ignored) { ScriptBridge.observerFailed(); }
    }
}
