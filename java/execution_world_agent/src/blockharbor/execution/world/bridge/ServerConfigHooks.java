package blockharbor.execution.world.bridge;

/** Non-throwing observer callbacks around the unmodified FML acceptance method. */
public final class ServerConfigHooks {
    private ServerConfigHooks() { }
    public static Object enter(Object config) {
        try {
            ServerConfigObservation observer = WorldBridge.serverConfigObservation();
            return observer == null ? null : observer.enter(config);
        } catch (Throwable ignored) { return null; }
    }
    public static void returned(Object token, Object config, Object loaded) {
        try {
            ServerConfigObservation observer = WorldBridge.serverConfigObservation();
            if (observer != null) observer.returned(token, config, loaded);
        } catch (Throwable ignored) { }
    }
    public static void failed(Object token) {
        try {
            ServerConfigObservation observer = WorldBridge.serverConfigObservation();
            if (observer != null) observer.failed(token);
        } catch (Throwable ignored) { }
    }
}
