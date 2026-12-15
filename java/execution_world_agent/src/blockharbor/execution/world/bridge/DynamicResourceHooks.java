package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.InputStream;

/** Optional diagnostics never add an exception to the original resource consumer. */
public final class DynamicResourceHooks {
    private DynamicResourceHooks() { }
    private static DynamicResourceObservation current() { return WorldBridge.dynamicObservation(); }
    private static void failed(DynamicResourceObservation observer) { try { if (observer != null) observer.failure(); } catch (Throwable ignored) { } }
    private static void flush(DynamicResourceObservation observer) { try { if (observer != null) observer.flushRevocations(); } catch (Throwable ignored) { } }

    public static void controlLazy(Object lazy) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.controlLazy(lazy); } catch (Throwable ignored) { failed(observer); }
        finally { flush(observer); }
    }
    public static void control(Object data) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.control(data); } catch (Throwable ignored) { failed(observer); }
        finally { flush(observer); }
    }

    public static void lookup(Object manager, Object query, Object result, int kind) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.lookup(manager, query, result, kind); } catch (Throwable ignored) { observer.rejectManager(manager); }
        finally { flush(observer); }
    }
    public static void owned(Object pack, Object type, Object location, Object data) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.owned(pack, type, location, data); } catch (Throwable ignored) { observer.rejectPack(pack); }
        finally { flush(observer); }
    }
    public static void ownedMap(Object pack, Object map) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.ownedMap(pack, map); } catch (Throwable ignored) { observer.rejectPack(pack); }
        finally { flush(observer); }
    }
    public static Object begin(Object resource) {
        DynamicResourceObservation observer = current(); if (observer == null) return null;
        try { return observer.begin(resource); } catch (Throwable ignored) { observer.rejectResource(resource); return null; }
        finally { flush(observer); }
    }
    public static InputStream generated(Object data, byte[] bytes) {
        // Keep the original constructor's null failure and the original supplier's
        // exception path. The observer never invokes that supplier a second time.
        if (bytes == null) return new ByteArrayInputStream(bytes);
        DynamicResourceObservation observer = current();
        if (observer == null) return new ByteArrayInputStream(bytes);
        try { return observer.generated(data, bytes); }
        catch (Throwable ignored) { failed(observer); return new ByteArrayInputStream(bytes); }
        finally { flush(observer); }
    }
    public static void fileRead(Object path, byte[] bytes) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.fileRead(path, bytes); } catch (Throwable ignored) { observer.rejectCurrentRead(); }
        finally { flush(observer); }
    }
    public static void returned(Object token, Object stream) {
        DynamicResourceObservation observer = DynamicResourceObservation.owner(token); if (observer == null) return;
        try { observer.returned(token, stream); } catch (Throwable ignored) { observer.rejectRead(token); }
        finally { flush(observer); }
    }
    public static void failed(Object token, Object error) {
        DynamicResourceObservation observer = DynamicResourceObservation.owner(token); if (observer == null) return;
        try { observer.failed(token, error); } catch (Throwable ignored) { observer.rejectRead(token); }
        finally { flush(observer); }
    }
    public static Object mutation(Object pack) {
        DynamicResourceObservation observer = current(); if (observer == null) return null;
        try { return observer.mutation(pack); } catch (Throwable ignored) { observer.rejectPack(pack); return null; }
        finally { flush(observer); }
    }
    public static void mutated(Object token) {
        DynamicResourceObservation observer = DynamicResourceObservation.owner(token); if (observer == null) return;
        try { observer.mutated(token); } catch (Throwable ignored) { failed(observer); }
        finally { flush(observer); }
    }
    public static void managerClosed(Object manager) {
        DynamicResourceObservation observer = current(); if (observer == null) return;
        try { observer.managerClosed(manager); } catch (Throwable ignored) { failed(observer); }
        finally { flush(observer); }
    }
}
