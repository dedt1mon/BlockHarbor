package blockharbor.execution.world;

import blockharbor.execution.world.bridge.ObservedReload;
import blockharbor.execution.world.bridge.ResourceHooks;
import blockharbor.execution.world.bridge.ResourceState;
import blockharbor.execution.world.bridge.WorldState;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

/** Owned opaque identities and JDK futures, never a Minecraft/server implementation. */
final class ResourceContractHarness {
    private static int checks;
    private static final List<Parts> RETAINED = new ArrayList<>();
    private ResourceContractHarness() { }

    static int run() {
        valueContracts(); initialAndLifetime(); reloadContracts(); interleavings(); futures();
        RETAINED.clear(); return checks;
    }

    private static void valueContracts() {
        check(ResourceState.valid(ResourceState.UNAVAILABLE), "Unavailable schema rejected");
        for (String status : List.of("pending", "applied", "failed")) {
            check(ResourceState.valid(new ResourceState.Snapshot(status, 1L)), "Positive generation rejected");
            check(ResourceState.valid(new ResourceState.Snapshot(status, ResourceState.MAX_GENERATION)), "Safe integer bound rejected");
            for (Long generation : new Long[] {null, -1L, 0L, ResourceState.MAX_GENERATION + 1}) {
                check(!ResourceState.valid(new ResourceState.Snapshot(status, generation)), "Invalid generation accepted");
            }
        }
        for (ResourceState.Snapshot value : new ResourceState.Snapshot[] {null,
                new ResourceState.Snapshot("unknown", 1L), new ResourceState.Snapshot("unavailable", 1L)}) {
            check(!ResourceState.valid(value), "Unknown resource status accepted");
        }
    }

    private static void initialAndLifetime() {
        ResourceState state = new ResourceState(); Object server = new Object(); Parts initial = new Parts();
        state.loaded(initial.manager, initial.managers, 10);
        expect(state, "unavailable", null);
        state.started(server, initial.bundle, initial.manager, initial.managers, 11);
        expect(state, "unavailable", null);
        state.bind(binding(server, 1), 12); expect(state, "applied", 1L);
        state.bind(binding(server, 1), 13); expect(state, "applied", 1L);
        state.bind(new WorldState.Binding(null, null), 14); expect(state, "unavailable", null);
        state.bind(binding(server, 1), 15); expect(state, "unavailable", null);
        state.started(server, initial.bundle, initial.manager, initial.managers, 16);
        expect(state, "unavailable", null);
        ResourceState.Token next = state.begin(server); expect(state, "pending", 2L);
        complete(state, next, new Parts()); expect(state, "applied", 2L);
        state.stopped(server); expect(state, "unavailable", null);
        state.bind(binding(server, 2), 20); expect(state, "unavailable", null);
        ResourceState.Token reopened = state.begin(server); expect(state, "pending", 1L);
        complete(state, reopened, new Parts()); expect(state, "applied", 1L);

        ResourceState late = new ResourceState(); Parts pair = new Parts(); Object lateServer = new Object();
        late.started(lateServer, pair.bundle, pair.manager, pair.managers, 1);
        late.bind(binding(lateServer, 3), 2); expect(late, "unavailable", null);
        late.loaded(pair.manager, pair.managers, 3); expect(late, "applied", 1L);

        ResourceState expired = new ResourceState();
        expired.loaded(pair.manager, pair.managers, 1);
        expired.started(lateServer, pair.bundle, pair.manager, pair.managers, 2);
        expired.bind(binding(lateServer, 3), ResourceState.INITIAL_AGE_NANOS + 3);
        expect(expired, "unavailable", null);

        ResourceState wrongIdentity = new ResourceState();
        wrongIdentity.loaded(new Object(), pair.managers, 1);
        wrongIdentity.started(lateServer, pair.bundle, pair.manager, pair.managers, 2);
        wrongIdentity.bind(binding(lateServer, 3), 3); expect(wrongIdentity, "unavailable", null);

        ResourceState evicted = new ResourceState(); List<Parts> retained = new ArrayList<>();
        evicted.loaded(pair.manager, pair.managers, 1);
        for (int i = 0; i < 17; i++) {
            Parts other = new Parts(); retained.add(other); evicted.loaded(other.manager, other.managers, 2 + i);
        }
        evicted.started(lateServer, pair.bundle, pair.manager, pair.managers, 30);
        evicted.bind(binding(lateServer, 3), 31); expect(evicted, "unavailable", null);
        check(retained.size() == 17, "Owned bounded-association inputs were not retained");
    }

    private static void reloadContracts() {
        ResourceState state = new ResourceState(); Object server = new Object();
        state.bind(binding(server, 1), 1);
        Parts pair = new Parts(); ResourceState.Token token = state.begin(server);
        expect(state, "pending", 1L);
        CompletableFuture<Void> actual = new CompletableFuture<>(); state.future(token, actual);
        state.applying(token); state.applied(token, pair.bundle, pair.manager, pair.managers, 2);
        state.completed(token, null); expect(state, "pending", 1L);
        state.returned(token, actual); expect(state, "pending", 1L);
        state.loaded(pair.manager, pair.managers, 3); expect(state, "applied", 1L);

        ResourceState.Token failed = state.begin(server); expect(state, "pending", 2L);
        state.thrown(failed); expect(state, "failed", 2L);
        state.started(server, pair.bundle, pair.manager, pair.managers, 4);
        state.loaded(pair.manager, pair.managers, 5); expect(state, "failed", 2L);
        state.completed(failed, null); expect(state, "failed", 2L);

        ResourceState.Token cancelled = state.begin(server); CompletableFuture<Void> cancelledFuture = new CompletableFuture<>();
        state.future(cancelled, cancelledFuture); state.returned(cancelled, cancelledFuture);
        cancelledFuture.cancel(false); state.completed(cancelled, new CancellationException());
        expect(state, "failed", 3L);
        state.applying(cancelled); state.applied(cancelled, pair.bundle, pair.manager, pair.managers, 6);
        state.completed(cancelled, null); expect(state, "failed", 3L);

        ResourceState.Token mismatch = state.begin(server);
        state.future(mismatch, new CompletableFuture<>());
        rejects(() -> state.returned(mismatch, new CompletableFuture<>()), "Unrelated returned future acquired proof");
        expect(state, "pending", 4L);
        ResourceState foreign = new ResourceState(); foreign.bind(binding(server, 7), 1);
        foreign.completed(mismatch, null); foreign.returned(mismatch, actual); foreign.applying(mismatch);
        expect(foreign, "unavailable", null);

        ResourceState beforeLogin = new ResourceState(); Parts early = new Parts();
        beforeLogin.started(server, early.bundle, early.manager, early.managers, 1);
        ResourceState.Token before = beforeLogin.begin(server);
        beforeLogin.bind(binding(server, 10), 2);
        beforeLogin.loaded(early.manager, early.managers, 3);
        complete(beforeLogin, before, early); expect(beforeLogin, "unavailable", null);
        ResourceState.Token own = beforeLogin.begin(server); expect(beforeLogin, "pending", 1L);
        complete(beforeLogin, own, new Parts()); expect(beforeLogin, "applied", 1L);
        beforeLogin.disable(); expect(beforeLogin, "unavailable", null);
        beforeLogin.completed(own, null); beforeLogin.bind(binding(server, 10), 40);
        expect(beforeLogin, "unavailable", null);
    }

    private static void interleavings() {
        for (String ending : List.of("success", "throw", "cancel-then-success", "mismatched-bundle")) {
            ResourceState state = new ResourceState(); Object server = new Object(); state.bind(binding(server, 1), 1);
            Parts old = new Parts(); ResourceState.Token first = state.begin(server); state.applying(first);
            if (ending.equals("cancel-then-success")) state.completed(first, new CancellationException());
            ResourceState.Token second = state.begin(server); complete(state, second, new Parts());
            expect(state, "applied", 2L);
            switch (ending) {
                case "throw" -> state.applyFailed(first);
                case "mismatched-bundle" -> state.tailMismatch(first);
                default -> state.applied(first, old.bundle, old.manager, old.managers, 10);
            }
            expect(state, "unavailable", null);
            state.completed(first, null); state.completed(second, null);
            state.loaded(old.manager, old.managers, 11); expect(state, "unavailable", null);
            ResourceState.Token third = state.begin(server); complete(state, third, new Parts());
            expect(state, "applied", 3L);
        }
        ResourceState oldStart = new ResourceState(); Object server = new Object(); oldStart.bind(binding(server, 1), 1);
        ResourceState.Token old = oldStart.begin(server), newer = oldStart.begin(server);
        complete(oldStart, newer, new Parts()); expect(oldStart, "applied", 2L);
        oldStart.applying(old); expect(oldStart, "unavailable", null);

        ResourceState noMutation = new ResourceState(); noMutation.bind(binding(server, 1), 1);
        ResourceState.Token failedLoad = noMutation.begin(server), good = noMutation.begin(server);
        complete(noMutation, good, new Parts()); expect(noMutation, "applied", 2L);
        noMutation.completed(failedLoad, new IllegalStateException("owned load failure"));
        expect(noMutation, "applied", 2L);

        ResourceState changed = new ResourceState(); Object firstServer = new Object(), secondServer = new Object();
        changed.bind(binding(firstServer, 1), 1); ResourceState.Token first = changed.begin(firstServer); changed.applying(first);
        changed.bind(new WorldState.Binding(null, null), 2); changed.bind(binding(secondServer, 2), 3);
        ResourceState.Token second = changed.begin(secondServer); complete(changed, second, new Parts());
        expect(changed, "applied", 1L); changed.applyFailed(first); expect(changed, "applied", 1L);

        // A still-live object may outlive its bounded server record. Its old
        // consumer must invalidate a newer nested apply even after recreation.
        for (boolean throwsAfterMutation : new boolean[] {false, true}) {
            ResourceState bounded = new ResourceState(); Object identity = new Object();
            bounded.bind(binding(identity, 1), 1); ResourceState.Token evicted = bounded.begin(identity);
            bounded.bind(new WorldState.Binding(null, null), 2);
            Object[] retainedServers = {new Object(), new Object(), new Object(), new Object()};
            for (Object other : retainedServers) bounded.begin(other);
            bounded.bind(binding(identity, 2), 3); bounded.applying(evicted);
            ResourceState.Token recreated = bounded.begin(identity); complete(bounded, recreated, new Parts());
            expect(bounded, "applied", 1L);
            Parts oldParts = new Parts();
            if (throwsAfterMutation) bounded.applyFailed(evicted);
            else bounded.applied(evicted, oldParts.bundle, oldParts.manager, oldParts.managers, 20);
            expect(bounded, "unavailable", null);
            bounded.completed(evicted, null); bounded.completed(recreated, null);
            bounded.loaded(oldParts.manager, oldParts.managers, 21); expect(bounded, "unavailable", null);
            ResourceState.Token recovery = bounded.begin(identity); complete(bounded, recovery, new Parts());
            expect(bounded, "applied", 2L);
            java.lang.ref.Reference.reachabilityFence(retainedServers);
        }
    }

    private static void complete(ResourceState state, ResourceState.Token token, Parts pair) {
        CompletableFuture<Void> actual = new CompletableFuture<>(); state.future(token, actual);
        state.loaded(pair.manager, pair.managers, 10); state.applying(token);
        state.applied(token, pair.bundle, pair.manager, pair.managers, 11);
        state.completed(token, null); state.returned(token, actual);
    }

    private static void futures() {
        TrackingFuture<String> upstream = new TrackingFuture<>(); upstream.complete("value");
        List<String> order = new ArrayList<>(); Recording observer = new Recording(order, false);
        CompletableFuture<Void> actual = ObservedReload.thenAccept(upstream, value -> order.add("consumer:" + value),
                Runnable::run, observer);
        check(actual == upstream.actual && actual.isDone() && !actual.isCompletedExceptionally(), "Returned future identity changed");
        check(order.equals(List.of("before", "consumer:value", "after", "future", "completed")), "Already-completed apply ordering changed");
        check(observer.future == actual && observer.failure == null, "Observer did not receive the exact apply future");

        TrackingFuture<String> delayed = new TrackingFuture<>(); List<Runnable> queue = new ArrayList<>();
        Recording async = new Recording(new ArrayList<>(), false); AtomicInteger applications = new AtomicInteger();
        CompletableFuture<Void> pending = ObservedReload.thenAccept(delayed, value -> applications.incrementAndGet(), queue::add, async);
        check(pending == delayed.actual && !pending.isDone(), "Pending future was replaced or completed early");
        delayed.complete("later"); check(queue.size() == 1 && applications.get() == 0, "Observer executed the apply on another thread");
        queue.removeFirst().run(); check(pending.isDone() && applications.get() == 1, "Genuine executor apply was lost");

        TrackingFuture<String> cancelled = new TrackingFuture<>(); cancelled.complete("cancel");
        queue.clear(); Recording cancelObserver = new Recording(new ArrayList<>(), false);
        CompletableFuture<Void> cancellation = ObservedReload.thenAccept(cancelled, value -> applications.incrementAndGet(), queue::add, cancelObserver);
        check(cancellation.cancel(false), "Owned cancellation did not happen"); queue.removeFirst().run();
        check(cancellation.isCancelled() && applications.get() == 1 && cancelObserver.failure instanceof CancellationException,
                "Cancellation changed gameplay apply semantics or observer completion");

        IllegalStateException failure = new IllegalStateException("owned original apply failure");
        TrackingFuture<String> bad = new TrackingFuture<>(); bad.complete("bad");
        Recording failed = new Recording(new ArrayList<>(), false);
        CompletableFuture<Void> failureFuture = ObservedReload.thenAccept(bad, value -> { throw failure; }, Runnable::run, failed);
        try { failureFuture.join(); throw new AssertionError("Original apply failure was swallowed"); }
        catch (CompletionException error) { check(error.getCause() == failure, "Original apply exception identity changed"); }
        check(!failed.order.contains("after") && failed.order.contains("aborted"), "Failed apply acquired a successful tail");

        TrackingFuture<String> quiet = new TrackingFuture<>(); quiet.complete("normal");
        Recording brokenObserver = new Recording(new ArrayList<>(), true);
        CompletableFuture<Void> continued = ObservedReload.thenAccept(quiet, value -> applications.incrementAndGet(), Runnable::run, brokenObserver);
        continued.join(); check(continued == quiet.actual && applications.get() == 2, "Observer failure interrupted gameplay");
        check(brokenObserver.unavailable.get() >= 3, "Observer failures retained a capability");

        RejectedExecutionException refused = new RejectedExecutionException("owned executor rejection");
        Executor rejection = command -> { throw refused; };
        CompletableFuture<Void> rejected = ObservedReload.thenAccept(upstream, value -> { }, rejection, observer);
        try { rejected.join(); throw new AssertionError("Executor failure swallowed"); }
        catch (CompletionException error) { check(error.getCause() == refused, "Executor rejection identity changed"); }

        CompletableFuture<Object> spoof = CompletableFuture.completedFuture(new Object()); Object result = spoof.join();
        ResourceHooks.loaded(spoof, new Object()); ResourceHooks.started(new Object()); ResourceHooks.stopped(new Object());
        ResourceHooks.returned(new Object(), spoof); ResourceHooks.thrown(new Object(), failure); ResourceHooks.exit(new Object());
        check(ResourceHooks.enter(new Object()) == null && spoof.join() == result, "Unbound callback spoof changed a future or acquired a token");
    }

    private static final class TrackingFuture<T> extends CompletableFuture<T> {
        private CompletableFuture<Void> actual;
        @Override public CompletableFuture<Void> thenAcceptAsync(Consumer<? super T> consumer, Executor executor) {
            actual = super.thenAcceptAsync(consumer, executor); return actual;
        }
    }
    private static final class Recording implements ObservedReload.Observer<String> {
        private final List<String> order;
        private final boolean broken;
        private final AtomicInteger unavailable = new AtomicInteger();
        private CompletableFuture<Void> future;
        private Throwable failure;
        private Recording(List<String> order, boolean broken) { this.order = order; this.broken = broken; }
        private void event(String name) { order.add(name); if (broken) throw new IllegalStateException("owned observer failure"); }
        @Override public void before(String value) { event("before"); }
        @Override public void after(String value) { event("after"); }
        @Override public void aborted(Throwable error) { event("aborted"); }
        @Override public void future(CompletableFuture<Void> value) { future = value; event("future"); }
        @Override public void completed(Throwable error) { failure = error; event("completed"); }
        @Override public void unavailable() { unavailable.incrementAndGet(); }
    }
    private static final class Parts {
        private final Object bundle = new Object(), manager = new Object(), managers = new Object();
        private Parts() { RETAINED.add(this); }
    }
    private static WorldState.Binding binding(Object server, int session) {
        return new WorldState.Binding(server, String.format(java.util.Locale.ROOT, "%032x", session));
    }
    private static void expect(ResourceState state, String status, Long generation) {
        check(state.snapshot().equals(new ResourceState.Snapshot(status, generation)),
                "Unexpected resources: " + state.snapshot() + ", expected " + status + "/" + generation);
    }
    private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); checks++; }
    private static void rejects(Runnable action, String message) {
        try { action.run(); } catch (IllegalArgumentException | IllegalStateException expected) { checks++; return; }
        throw new AssertionError(message);
    }
}
