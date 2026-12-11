package blockharbor.execution.world.bridge;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.function.Consumer;

/** Observes the existing apply stage; it never replaces the stage returned to gameplay. */
public final class ObservedReload {
    private ObservedReload() { }

    public interface Observer<T> {
        void before(T value);
        void after(T value);
        void aborted(Throwable error);
        void future(CompletableFuture<Void> value);
        void completed(Throwable error);
        void unavailable();
    }

    public static <T> CompletableFuture<Void> thenAccept(CompletableFuture<T> upstream,
            Consumer<? super T> consumer, Executor executor, Observer<T> observer) {
        Consumer<T> observed = value -> {
            quiet(observer, () -> observer.before(value));
            // This exception is deliberately untouched: it belongs to the genuine apply.
            try { consumer.accept(value); }
            catch (Throwable failure) {
                quiet(observer, () -> observer.aborted(failure));
                throw failure;
            }
            quiet(observer, () -> observer.after(value));
        };
        CompletableFuture<Void> actual = upstream.thenAcceptAsync(observed, executor);
        quiet(observer, () -> observer.future(actual));
        try { actual.whenComplete((unused, failure) -> quiet(observer, () -> observer.completed(failure))); }
        catch (Throwable ignored) { unavailable(observer); }
        return actual;
    }

    private static void quiet(Observer<?> observer, Runnable action) {
        try { action.run(); } catch (Throwable ignored) { unavailable(observer); }
    }
    private static void unavailable(Observer<?> observer) {
        try { observer.unavailable(); } catch (Throwable ignored) { }
    }
}
