package blockharbor.execution.world;

import blockharbor.execution.world.bridge.ObservedReload;
import blockharbor.execution.world.bridge.EffectiveResources;
import blockharbor.execution.world.bridge.ResourceHooks;
import blockharbor.execution.world.bridge.ResourceState;
import blockharbor.execution.world.bridge.SelectedInputs;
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
        valueContracts(); initialAndLifetime(); reloadContracts(); interleavings(); futures(); selectedInputContracts();
        effectiveRevocationContracts();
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
        complete(state, token, pair, SelectedInputs.UNAVAILABLE);
    }

    private static void complete(ResourceState state, ResourceState.Token token, Parts pair, SelectedInputs inputs) {
        CompletableFuture<Void> actual = new CompletableFuture<>(); state.future(token, actual);
        state.loaded(pair.manager, pair.managers, inputs, 10); state.applying(token);
        state.applied(token, pair.bundle, pair.manager, pair.managers, 11);
        state.completed(token, null); state.returned(token, actual);
    }

    private static void selectedInputContracts() {
        SelectedInputs first = new SelectedInputs("observed", List.of(-1, 1, 0, 1, -1));
        SelectedInputs second = new SelectedInputs("observed", List.of(0, 1));
        for (SelectedInputs value : List.of(SelectedInputs.UNAVAILABLE, first, second,
                new SelectedInputs("observed", List.of()),
                new SelectedInputs("observed", java.util.Collections.nCopies(128, 31)))) {
            check(SelectedInputs.valid(value), "Valid ordered retained-input snapshot rejected");
            check(ResourceState.valid(new ResourceState.Snapshot("applied", 1L, value)), "Applied snapshot lost valid input proof");
        }
        for (SelectedInputs value : new SelectedInputs[] {null, new SelectedInputs(null, null),
                new SelectedInputs("complete", List.of(0)), new SelectedInputs("observed", null),
                new SelectedInputs("unavailable", List.of()), new SelectedInputs("observed", List.of(-2)),
                new SelectedInputs("observed", List.of(32)), new SelectedInputs("observed", java.util.Collections.nCopies(129, 0))}) {
            check(!SelectedInputs.valid(value), "Malformed or unbounded retained inputs accepted");
            check(!ResourceState.valid(new ResourceState.Snapshot("applied", 1L, value)), "Malformed input proof entered resource schema");
        }
        for (String status : List.of("pending", "failed", "unavailable")) {
            check(!ResourceState.valid(new ResourceState.Snapshot(status, status.equals("unavailable") ? null : 1L, first)),
                    "A non-applied generation acquired input proof");
        }
        List<Integer> mutable = new ArrayList<>(List.of(-1, 0, 0));
        SelectedInputs frozen = new SelectedInputs("observed", mutable); mutable.set(1, 31);
        check(frozen.indices().equals(List.of(-1, 0, 0)), "Caller list mutated a captured input snapshot");
        immutable(() -> frozen.indices().add(1), "Captured input indices remained mutable");
        immutable(() -> frozen.diagnostic().put("status", "changed"), "Read-only diagnostic remained mutable");
        check(SelectedInputs.UNAVAILABLE.diagnostic().containsKey("indices")
                && SelectedInputs.UNAVAILABLE.diagnostic().get("indices") == null, "Unavailable input diagnostics lost explicit null");

        ResourceState state = new ResourceState(); Object server = new Object(); Parts pair = new Parts();
        state.loaded(pair.manager, pair.managers, first, 1);
        check(state.diagnostics(true).get("lastSuccessfulLoadSelectedInputs").equals(first.diagnostic()),
                "Successful-load diagnostic did not describe the exact captured snapshot");
        state.loadFailed(false); state.loadFailed(true);
        check(state.diagnostics(true).get("lastSuccessfulLoadSelectedInputs").equals(first.diagnostic()),
                "Failed or cancelled load minted another input snapshot");
        inputs(state, SelectedInputs.UNAVAILABLE);
        state.started(server, pair.bundle, pair.manager, pair.managers, 2);
        inputs(state, SelectedInputs.UNAVAILABLE);
        state.bind(binding(server, 1), 3); expect(state, "applied", 1L); inputs(state, first);
        state.loaded(pair.manager, pair.managers, second, 4); inputs(state, first);
        state.loaded(new Object(), pair.managers, second, 5); inputs(state, first);
        ResourceState.Token next = state.begin(server); expect(state, "pending", 2L); inputs(state, SelectedInputs.UNAVAILABLE);
        Parts nextPair = new Parts(); state.loaded(nextPair.manager, nextPair.managers, second, 6);
        inputs(state, SelectedInputs.UNAVAILABLE);
        complete(state, next, nextPair, second); expect(state, "applied", 2L); inputs(state, second);
        state.loaded(nextPair.manager, nextPair.managers, SelectedInputs.UNAVAILABLE, 12); inputs(state, second);
        ResourceState.Token failure = state.begin(server); inputs(state, SelectedInputs.UNAVAILABLE);
        state.thrown(failure); expect(state, "failed", 3L); inputs(state, SelectedInputs.UNAVAILABLE);
        state.loaded(pair.manager, pair.managers, first, 13); inputs(state, SelectedInputs.UNAVAILABLE);
        ResourceState.Token recovered = state.begin(server); complete(state, recovered, new Parts(), first);
        expect(state, "applied", 4L); inputs(state, first);
        state.originsUnavailable(); expect(state, "applied", 4L); inputs(state, SelectedInputs.UNAVAILABLE);
        state.loaded(pair.manager, pair.managers, first, 14); inputs(state, SelectedInputs.UNAVAILABLE);
        check(state.diagnostics(true).get("lastSuccessfulLoadSelectedInputs").equals(SelectedInputs.UNAVAILABLE.diagnostic()),
                "Lost authority resurrected a successful-load input diagnostic");
        ResourceState.Token afterLoss = state.begin(server); complete(state, afterLoss, new Parts(), second);
        expect(state, "applied", 5L); inputs(state, SelectedInputs.UNAVAILABLE);

        ResourceState absent = new ResourceState(); Object absentServer = new Object(); Parts absentPair = new Parts();
        absent.loaded(absentPair.manager, absentPair.managers, 1);
        absent.started(absentServer, absentPair.bundle, absentPair.manager, absentPair.managers, 2);
        absent.bind(binding(absentServer, 1), 3); expect(absent, "applied", 1L); inputs(absent, SelectedInputs.UNAVAILABLE);
        absent.loaded(absentPair.manager, absentPair.managers, first, 4); inputs(absent, SelectedInputs.UNAVAILABLE);
        ResourceState.Token later = absent.begin(absentServer); complete(absent, later, new Parts(), first);
        expect(absent, "applied", 2L); inputs(absent, first);
        absent.bind(new WorldState.Binding(null, null), 5); inputs(absent, SelectedInputs.UNAVAILABLE);
        absent.bind(binding(absentServer, 2), 6); inputs(absent, SelectedInputs.UNAVAILABLE);
        ResourceState.Token newSession = absent.begin(absentServer); complete(absent, newSession, new Parts(), second);
        expect(absent, "applied", 1L); inputs(absent, second);
        absent.stopped(absentServer); inputs(absent, SelectedInputs.UNAVAILABLE);

        ResourceState nested = new ResourceState(); Object nestedServer = new Object(); nested.bind(binding(nestedServer, 1), 1);
        ResourceState.Token old = nested.begin(nestedServer); nested.applying(old);
        ResourceState.Token recent = nested.begin(nestedServer); complete(nested, recent, new Parts(), first);
        inputs(nested, first); nested.applyFailed(old); expect(nested, "unavailable", null); inputs(nested, SelectedInputs.UNAVAILABLE);

        ResourceState wrongPair = new ResourceState(); Object wrongServer = new Object(); Parts actual = new Parts();
        wrongPair.loaded(actual.manager, new Object(), first, 1);
        wrongPair.loaded(new Object(), actual.managers, first, 2);
        wrongPair.started(wrongServer, actual.bundle, actual.manager, actual.managers, 3);
        wrongPair.bind(binding(wrongServer, 1), 4); expect(wrongPair, "unavailable", null); inputs(wrongPair, SelectedInputs.UNAVAILABLE);
    }

    private static void inputs(ResourceState state, SelectedInputs expected) {
        check(state.snapshot().selectedInputs().equals(expected), "Captured inputs changed generation, ordering, identity, or authority");
    }

    private static void effectiveRevocationContracts() {
        EffectiveResources observed = new EffectiveResources("observed", "a".repeat(64), 1, 1, 1, 0);
        SelectedInputs selected = new SelectedInputs("observed", List.of(0));
        ResourceState state = new ResourceState(); Object server = new Object(); Parts first = new Parts();
        state.loaded(first.manager, first.managers, selected, observed, 1);
        state.started(server, first.bundle, first.manager, first.managers, 2);
        state.bind(binding(server, 1), 3);
        effective(state, observed); expect(state, "applied", 1L); inputs(state, selected);
        state.revokeEffective(new Object()); state.revokeEffective(null);
        effective(state, observed);
        state.revokeEffective(first.manager);
        effective(state, EffectiveResources.UNAVAILABLE); expect(state, "applied", 1L); inputs(state, selected);
        state.loaded(first.manager, first.managers, selected, observed, 4);
        effective(state, EffectiveResources.UNAVAILABLE);
        check(((Map<?, ?>) state.diagnostics(true).get("lastSuccessfulLoadEffectiveResources")).get("status").equals("unavailable"),
                "A late capture restored a revoked manager's diagnostic");

        // A genuine new manager may recover, while delayed old callbacks are isolated.
        Parts second = new Parts(); ResourceState.Token next = state.begin(server);
        completeEffective(state, next, second, selected, observed);
        effective(state, observed); expect(state, "applied", 2L); inputs(state, selected);
        state.revokeEffective(first.manager);
        state.loaded(first.manager, first.managers, selected, observed, 20);
        effective(state, observed); expect(state, "applied", 2L);

        ResourceState.Token reused = state.begin(server);
        completeEffective(state, reused, first, selected, observed);
        effective(state, EffectiveResources.UNAVAILABLE); expect(state, "applied", 3L); inputs(state, selected);

        // Revocation between capture and loaded() must defeat publication too.
        Parts raced = new Parts(); ResourceState.Token race = state.begin(server);
        state.revokeEffective(raced.manager);
        completeEffective(state, race, raced, selected, observed);
        effective(state, EffectiveResources.UNAVAILABLE); expect(state, "applied", 4L); inputs(state, selected);
        Parts fresh = new Parts(); ResourceState.Token recovered = state.begin(server);
        completeEffective(state, recovered, fresh, selected, observed);
        effective(state, observed); expect(state, "applied", 5L);

        // A stored successful load cannot acquire proof after revocation and initial binding.
        ResourceState initial = new ResourceState(); Parts beforeBind = new Parts(); Object initialServer = new Object();
        initial.loaded(beforeBind.manager, beforeBind.managers, selected, observed, 1);
        initial.revokeEffective(beforeBind.manager);
        initial.started(initialServer, beforeBind.bundle, beforeBind.manager, beforeBind.managers, 2);
        initial.bind(binding(initialServer, 2), 3);
        effective(initial, EffectiveResources.UNAVAILABLE); expect(initial, "applied", 1L); inputs(initial, selected);

        // Bounded exhaustion may lose optional authority, but cannot evict a live tombstone.
        ResourceState bounded = new ResourceState(); Object boundedServer = new Object();
        bounded.bind(binding(boundedServer, 3), 1);
        List<Object> liveManagers = new ArrayList<>();
        for (int i = 0; i < 129; i++) {
            Object manager = new Object(); liveManagers.add(manager); bounded.revokeEffective(manager);
        }
        Parts afterBound = new Parts(); ResourceState.Token afterOverflow = bounded.begin(boundedServer);
        completeEffective(bounded, afterOverflow, afterBound, selected, observed);
        effective(bounded, EffectiveResources.UNAVAILABLE); expect(bounded, "applied", 1L); inputs(bounded, selected);
        java.lang.ref.Reference.reachabilityFence(liveManagers);
    }

    private static void completeEffective(ResourceState state, ResourceState.Token token, Parts pair,
                                          SelectedInputs selected, EffectiveResources effective) {
        CompletableFuture<Void> future = new CompletableFuture<>();
        state.future(token, future); state.returned(token, future);
        state.loaded(pair.manager, pair.managers, selected, effective, 10);
        state.applying(token); state.applied(token, pair.bundle, pair.manager, pair.managers, 11);
        state.completed(token, null);
    }

    private static void effective(ResourceState state, EffectiveResources expected) {
        check(state.snapshot().effectiveResources().equals(expected), "Revoked effective proof changed manager or was resurrected");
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
        ResourceState.Snapshot value = state.snapshot();
        check(ResourceState.valid(value) && value.status().equals(status) && java.util.Objects.equals(value.generation(), generation),
                "Unexpected resources: " + state.snapshot() + ", expected " + status + "/" + generation);
    }
    private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); checks++; }
    private static void rejects(Runnable action, String message) {
        try { action.run(); } catch (IllegalArgumentException | IllegalStateException expected) { checks++; return; }
        throw new AssertionError(message);
    }
    private static void immutable(Runnable action, String message) {
        try { action.run(); } catch (UnsupportedOperationException expected) { checks++; return; }
        throw new AssertionError(message);
    }
}
