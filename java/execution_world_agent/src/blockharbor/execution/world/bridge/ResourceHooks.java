package blockharbor.execution.world.bridge;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.function.Consumer;

/** Public bytecode endpoints. Every observer operation is non-throwing. */
public final class ResourceHooks {
    private static final ThreadLocal<Scope> CURRENT = new ThreadLocal<>();
    private ResourceHooks() { }

    private record Scope(ResourceObservation owner, Object server, ResourceState.Token token, Scope previous, int depth) { }

    public static void loaded(CompletableFuture<?> future, Object manager) {
        ResourceObservation observation = WorldBridge.resourceObservation();
        if (observation == null) return;
        try { observation.loaded(future, manager); } catch (Throwable ignored) { observation.disable(); }
    }
    public static void started(Object server) {
        ResourceObservation observation = WorldBridge.resourceObservation();
        if (observation == null) return;
        try { observation.started(server); } catch (Throwable ignored) { observation.disable(); }
    }
    public static void stopped(Object server) {
        ResourceObservation observation = WorldBridge.resourceObservation();
        if (observation == null) return;
        try { observation.stopped(server); } catch (Throwable ignored) { observation.disable(); }
    }

    public static Object enter(Object server) {
        ResourceObservation observation = WorldBridge.resourceObservation();
        if (observation == null || !observation.enabled()) return null;
        try {
            if (!observation.caller(ResourcePatcher.SERVER, "reloadResources", ResourcePatcher.RELOAD_DESCRIPTOR, 1)
                    || !observation.integrated(server)) return null;
            Scope previous = CURRENT.get();
            int depth = previous == null ? 1 : previous.depth() + 1;
            if (depth > 8) { observation.disable(); return null; }
            Scope scope = new Scope(observation, server, observation.state.begin(server), previous, depth);
            CURRENT.set(scope);
            return scope;
        } catch (Throwable ignored) { observation.disable(); return null; }
    }

    public static CompletableFuture<Void> thenAccept(CompletableFuture<Object> upstream,
            Consumer<Object> consumer, Executor executor) {
        Scope scope = null;
        try {
            Scope candidate = CURRENT.get();
            if (candidate != null && candidate.owner().enabled() && executor == candidate.server()
                    && candidate.owner().caller(ResourcePatcher.SERVER, ResourcePatcher.RELOAD_DELEGATE,
                            ResourcePatcher.RELOAD_DESCRIPTOR, 28)) scope = candidate;
        } catch (Throwable ignored) {
            ResourceObservation observation = WorldBridge.resourceObservation();
            if (observation != null) observation.disable();
        }
        if (scope == null) return upstream.thenAcceptAsync(consumer, executor);
        Scope captured = scope;
        return ObservedReload.thenAccept(upstream, consumer, executor, new ObservedReload.Observer<>() {
            @Override public void before(Object value) {
                if (captured.owner().enabled()) captured.owner().state.applying(captured.token());
            }
            @Override public void after(Object value) {
                if (captured.owner().enabled()) captured.owner().after(captured.token(), captured.server(), value);
            }
            @Override public void aborted(Throwable error) {
                if (captured.owner().enabled()) captured.owner().state.applyFailed(captured.token());
            }
            @Override public void future(CompletableFuture<Void> value) {
                if (captured.owner().enabled()) captured.owner().state.future(captured.token(), value);
            }
            @Override public void completed(Throwable error) {
                if (captured.owner().enabled()) captured.owner().state.completed(captured.token(), error);
            }
            @Override public void unavailable() { captured.owner().disable(); }
        });
    }

    public static void returned(Object value, Object future) {
        if (!(value instanceof Scope scope)) return;
        try {
            if (CURRENT.get() == scope && scope.owner().enabled()
                    && scope.owner().caller(ResourcePatcher.SERVER, "reloadResources", ResourcePatcher.RELOAD_DESCRIPTOR, 13)) {
                scope.owner().state.returned(scope.token(), future);
            }
        } catch (Throwable ignored) { scope.owner().disable(); }
    }
    public static void thrown(Object value, Object error) {
        if (!(value instanceof Scope scope)) return;
        try {
            if (CURRENT.get() == scope && scope.owner().enabled() && error instanceof Throwable
                    && scope.owner().caller(ResourcePatcher.SERVER, "reloadResources", ResourcePatcher.RELOAD_DESCRIPTOR, 25)) {
                scope.owner().state.thrown(scope.token());
            }
        } catch (Throwable ignored) { scope.owner().disable(); }
    }
    public static void exit(Object value) {
        if (!(value instanceof Scope scope)) return;
        try {
            if (CURRENT.get() != scope || !scope.owner().caller(ResourcePatcher.SERVER, "reloadResources",
                    ResourcePatcher.RELOAD_DESCRIPTOR, 17, 29)) return;
            if (scope.previous() == null) CURRENT.remove(); else CURRENT.set(scope.previous());
        } catch (Throwable ignored) { scope.owner().disable(); }
    }
}
