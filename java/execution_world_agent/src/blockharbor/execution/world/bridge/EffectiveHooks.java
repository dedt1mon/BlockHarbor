package blockharbor.execution.world.bridge;

/** Bootstrap entrypoints never add an exception to a real pack supplier. */
public final class EffectiveHooks {
    private EffectiveHooks() { }
    public static Object route(Object original) {
        EffectiveResourceObservation observer = WorldBridge.effectiveObservation();
        if (observer == null) return original;
        try { return observer.route(original); } catch (Throwable ignored) { return original; }
    }
    public static void opened(Object supplier, Object pack) {
        EffectiveResourceObservation observer = WorldBridge.effectiveObservation();
        if (observer == null) return;
        try { observer.opened(supplier, pack); } catch (Throwable ignored) { }
    }
}
