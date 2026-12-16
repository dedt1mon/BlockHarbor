package blockharbor.execution.world.bridge;

import java.lang.ref.WeakReference;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.CompletableFuture;

/** Bounded object-identity evidence. This class never reads a game object or a file. */
public final class ResourceState {
    public static final long MAX_GENERATION = 9_007_199_254_740_991L;
    public static final long INITIAL_AGE_NANOS = 30_000_000_000L;
    private static final long LOAD_AGE_NANOS = 300_000_000_000L;
    private static final int MAX_SERVERS = 4, MAX_LOADS = 16, MAX_REVOKED_MANAGERS = 128;
    public static final Snapshot UNAVAILABLE = new Snapshot("unavailable", null);
    private final List<Server> servers = new ArrayList<>();
    private final List<Load> loads = new ArrayList<>();
    private final List<WeakReference<Object>> revokedEffective = new ArrayList<>();
    private Server active;
    private boolean disabled;
    private long successfulLoads, failedLoads, cancelledLoads, reloadStarts;
    private long appliedReloads, failedReloads, initialCandidates;
    private SelectedInputs lastSuccessfulInputs = SelectedInputs.UNAVAILABLE;
    private boolean originsDisabled, effectiveDisabled;
    private EffectiveResources lastSuccessfulEffective = EffectiveResources.UNAVAILABLE;
    private WeakReference<Object> lastEffectiveManager = new WeakReference<>(null);

    public record Snapshot(String status, Long generation, SelectedInputs selectedInputs, EffectiveResources effectiveResources) {
        public Snapshot(String status, Long generation) { this(status, generation, SelectedInputs.UNAVAILABLE, EffectiveResources.UNAVAILABLE); }
        public Snapshot(String status, Long generation, SelectedInputs selectedInputs) {
            this(status, generation, selectedInputs, EffectiveResources.UNAVAILABLE);
        }
    }

    public static boolean valid(Snapshot value) {
        return value != null && value.status() != null && Set.of("unavailable", "pending", "applied", "failed").contains(value.status())
                && SelectedInputs.valid(value.selectedInputs()) && EffectiveResources.valid(value.effectiveResources())
                && (value.status().equals("applied") || value.effectiveResources().equals(EffectiveResources.UNAVAILABLE))
                && (value.status().equals("applied") || value.selectedInputs().equals(SelectedInputs.UNAVAILABLE))
                && (value.status().equals("unavailable") ? value.generation() == null
                    : value.generation() != null && value.generation() > 0 && value.generation() <= MAX_GENERATION);
    }

    /** A token belongs to one entry call, even when completions arrive out of order. */
    public static final class Token {
        private final ResourceState owner;
        private final Server server;
        private final String session;
        private final long generation;
        private CompletableFuture<?> future;
        private Candidate tail;
        private long applyEpoch;
        private boolean returned, completed, failed, failureCounted, committed, applyEnded, invalidated;
        private Token(ResourceState owner, Server server) {
            this.owner = owner; this.server = server;
            session = server.live ? server.session : null; generation = server.generation;
        }
    }

    private static final class Server {
        private final WeakReference<Object> identity;
        private String session, status = "unavailable";
        private long generation, applyEpoch;
        private boolean live, everBound, initialAllowed = true;
        private Candidate initial, proof;
        private Token current;
        private SelectedInputs selectedInputs = SelectedInputs.UNAVAILABLE;
        private EffectiveResources effective = EffectiveResources.UNAVAILABLE;
        private Server(Object value) { identity = new WeakReference<>(value); }
    }

    private record Load(WeakReference<Object> manager, WeakReference<Object> managers, long when, SelectedInputs selectedInputs, EffectiveResources effective) {
        boolean matches(Candidate candidate) {
            return manager.get() != null && manager.get() == candidate.manager().get()
                    && managers.get() != null && managers.get() == candidate.managers().get();
        }
    }

    private record Candidate(WeakReference<Object> bundle, WeakReference<Object> manager,
                             WeakReference<Object> managers, long epoch, long when) {
        static Candidate of(Object bundle, Object manager, Object managers, long epoch, long now) {
            if (bundle == null || manager == null || managers == null) throw invalid();
            return new Candidate(new WeakReference<>(bundle), new WeakReference<>(manager),
                    new WeakReference<>(managers), epoch, now);
        }
        boolean alive() { return bundle.get() != null && manager.get() != null && managers.get() != null; }
    }

    public synchronized void bind(WorldState.Binding binding, long now) {
        if (disabled) return;
        if (binding == null || (binding.server() == null) != (binding.worldSessionId() == null)
                || binding.worldSessionId() != null && !binding.worldSessionId().matches("[0-9a-f]{32}")) throw invalid();
        if (binding.server() == null) {
            if (active != null) unbind(active);
            active = null;
            return;
        }
        Server next = server(binding.server());
        if (active != next || !Objects.equals(next.session, binding.worldSessionId())) {
            if (active != null) unbind(active);
            if (next.everBound && !Objects.equals(next.session, binding.worldSessionId())) {
                next.generation = 0;
                next.initialAllowed = false; next.initial = null;
            }
            if (next.current != null) {
                // A reload entered without this live session cannot be adopted later.
                next.current = null;
                if (!next.everBound) next.generation = 0;
            }
            next.status = "unavailable"; next.proof = null;
            next.session = binding.worldSessionId(); next.live = true; next.everBound = true;
            active = next;
        }
        initial(next, now);
    }

    private static void unbind(Server server) {
        server.live = false; server.status = "unavailable"; server.proof = null;
        server.current = null; server.initialAllowed = false; server.initial = null;
    }

    public synchronized void loaded(Object manager, Object managers, long now) {
        loaded(manager, managers, SelectedInputs.UNAVAILABLE, now);
    }

    public synchronized void loaded(Object manager, Object managers, SelectedInputs selectedInputs, long now) {
        loaded(manager, managers, selectedInputs, EffectiveResources.UNAVAILABLE, now);
    }

    public synchronized void loaded(Object manager, Object managers, SelectedInputs selectedInputs, EffectiveResources effective, long now) {
        if (disabled) return;
        if (manager == null || managers == null || !SelectedInputs.valid(selectedInputs) || !EffectiveResources.valid(effective)) throw invalid();
        if (originsDisabled) selectedInputs = SelectedInputs.UNAVAILABLE;
        if (effectiveDisabled || effectiveRevoked(manager)) effective = EffectiveResources.UNAVAILABLE;
        lastSuccessfulEffective = effective;
        lastEffectiveManager = new WeakReference<>(manager);
        lastSuccessfulInputs = selectedInputs;
        successfulLoads = increment(successfulLoads);
        loads.removeIf(value -> value.manager().get() == null || value.managers().get() == null
                || now - value.when() < 0 || now - value.when() > LOAD_AGE_NANOS
                || value.manager().get() == manager && value.managers().get() == managers);
        if (loads.size() == MAX_LOADS) loads.removeFirst();
        loads.add(new Load(new WeakReference<>(manager), new WeakReference<>(managers), now, selectedInputs, effective));
        for (Server server : servers) {
            initial(server, now);
            commit(server.current);
        }
    }

    public synchronized void loadFailed(boolean cancelled) {
        if (disabled) return;
        if (cancelled) cancelledLoads = increment(cancelledLoads);
        else failedLoads = increment(failedLoads);
    }

    public synchronized void started(Object identity, Object bundle, Object manager, Object managers, long now) {
        if (disabled) return;
        Server server = server(identity);
        initialCandidates = increment(initialCandidates);
        if (!server.initialAllowed || server.everBound || server.current != null || server.initial != null) {
            server.initialAllowed = false; server.initial = null;
            return;
        }
        server.initial = Candidate.of(bundle, manager, managers, server.applyEpoch, now);
    }

    private void initial(Server server, long now) {
        Candidate value = server.initial;
        if (value == null || !server.initialAllowed) return;
        if (!value.alive() || now - value.when() < 0 || now - value.when() > INITIAL_AGE_NANOS
                || server.applyEpoch != value.epoch()) {
            server.initialAllowed = false; server.initial = null;
            return;
        }
        Load loaded = loaded(value);
        if (active == server && server.live && server.generation == 0 && server.current == null && loaded != null) {
            server.generation = 1; server.status = "applied"; server.proof = value;
            server.selectedInputs = loaded.selectedInputs(); server.effective = loaded.effective();
            server.initialAllowed = false; server.initial = null;
        }
    }

    public synchronized Token begin(Object identity) {
        if (disabled) return null;
        Server server = server(identity);
        server.initialAllowed = false; server.initial = null;
        server.generation = increment(server.generation);
        server.proof = null; server.status = server.live ? "pending" : "unavailable";
        Token token = new Token(this, server);
        server.current = token; reloadStarts = increment(reloadStarts);
        return token;
    }

    public synchronized void applying(Token token) {
        if (disabled || !owned(token)) return;
        Object identity = token.server.identity.get();
        if (identity == null) return;
        Server current = server(identity);
        current.applyEpoch = increment(current.applyEpoch);
        // An older apply can physically replace a newer bundle. Never keep its receipt.
        if (current.status.equals("applied")) {
            current.status = "unavailable"; current.proof = null;
        }
        current.initialAllowed = false; current.initial = null;
        token.applyEpoch = current == token.server ? current.applyEpoch : -1;
    }

    public synchronized void applied(Token token, Object bundle, Object manager, Object managers, long now) {
        if (disabled || !owned(token)) return;
        token.applyEnded = true;
        if (oldTail(token)) return;
        if (!current(token) || token.applyEpoch <= 0 || token.applyEpoch != token.server.applyEpoch) return;
        token.tail = Candidate.of(bundle, manager, managers, token.applyEpoch, now);
        commit(token);
    }

    /** A nested/older consumer can mutate after a newer consumer has already returned. */
    private boolean oldTail(Token token) {
        // Zero never entered the consumer; minus one entered after its bounded
        // Server record was recreated, and must still invalidate its real tail.
        if (token.applyEpoch == 0) return false;
        Object identity = token.server.identity.get();
        if (identity == null) return true;
        Server actual = server(identity);
        if (actual == token.server && current(token) && token.applyEpoch == actual.applyEpoch) return false;
        invalidateTail(actual);
        token.invalidated = true;
        return true;
    }

    private static void invalidateTail(Server server) {
        server.applyEpoch = increment(server.applyEpoch);
        server.status = "unavailable"; server.proof = null;
        server.initialAllowed = false; server.initial = null;
        if (server.current != null) server.current.invalidated = true;
    }

    public synchronized void tailMismatch(Token token) {
        if (disabled || !owned(token)) return;
        token.applyEnded = true; token.invalidated = true;
        Object identity = token.server.identity.get();
        if (identity != null) invalidateTail(server(identity));
    }

    public synchronized void applyFailed(Token token) {
        if (disabled || !owned(token)) return;
        token.applyEnded = true;
        oldTail(token);
        failure(token);
    }

    public synchronized void future(Token token, CompletableFuture<?> future) {
        if (disabled || !owned(token)) return;
        if (future == null || token.future != null) throw invalid();
        token.future = future;
    }

    public synchronized void returned(Token token, Object future) {
        if (disabled || !owned(token)) return;
        if (token.future == null || token.future != future || token.returned) throw invalid();
        token.returned = true;
        commit(token);
    }

    public synchronized void completed(Token token, Throwable error) {
        if (disabled || !owned(token)) return;
        token.completed = true;
        if (error != null) failure(token);
        else commit(token);
    }

    public synchronized void thrown(Token token) {
        if (!disabled && owned(token)) failure(token);
    }

    private void failure(Token token) {
        token.failed = true;
        // A cancelled future does not stop a consumer already executing. Its
        // actual later tail must still be allowed to invalidate another apply.
        if (!token.applyEnded) oldTail(token);
        if (!token.failureCounted) {
            failedReloads = increment(failedReloads); token.failureCounted = true;
        }
        if (current(token) && !token.committed && !token.invalidated) {
            token.server.status = "failed"; token.server.proof = null;
        }
    }

    private void commit(Token token) {
        if (!current(token) || token.committed || token.failed || token.invalidated || !token.returned || !token.completed
                || token.tail == null || !token.tail.alive() || token.tail.epoch() != token.server.applyEpoch) return;
        Load loaded = loaded(token.tail);
        if (loaded == null) return;
        token.committed = true; token.server.status = "applied"; token.server.proof = token.tail;
        token.server.selectedInputs = loaded.selectedInputs(); token.server.effective = loaded.effective();
        appliedReloads = increment(appliedReloads);
    }

    private boolean owned(Token token) { return token != null && token.owner == this; }
    private boolean current(Token token) {
        return owned(token) && active == token.server && token.server.live && token.server.current == token
                && token.generation == token.server.generation && token.session != null
                && token.session.equals(token.server.session);
    }
    private Load loaded(Candidate candidate) { return loads.stream().filter(value -> value.matches(candidate)).findFirst().orElse(null); }

    public synchronized void stopped(Object identity) {
        for (Server server : servers) if (server.identity.get() == identity) {
            unbind(server);
            if (active == server) active = null;
        }
    }

    public synchronized Snapshot snapshot() {
        if (disabled || active == null || !active.live || active.status.equals("unavailable")) return UNAVAILABLE;
        if (active.status.equals("applied") && (active.proof == null || !active.proof.alive())) {
            active.status = "unavailable"; active.proof = null;
            return UNAVAILABLE;
        }
        return new Snapshot(active.status, active.generation,
                active.status.equals("applied") && !originsDisabled ? active.selectedInputs : SelectedInputs.UNAVAILABLE,
                active.status.equals("applied") && !effectiveDisabled && !effectiveRevoked(active.proof.manager().get())
                    ? active.effective : EffectiveResources.UNAVAILABLE);
    }

    record AppliedIdentity(Object server, String session, Object managers, long generation) { }

    /** The optional script bridge receives only the exact current applied tuple. */
    synchronized AppliedIdentity appliedIdentity(Snapshot expected) {
        Snapshot actual = snapshot();
        if (!actual.equals(expected) || !actual.status().equals("applied") || active == null || active.proof == null) return null;
        Object server = active.identity.get(), managers = active.proof.managers().get();
        return server == null || managers == null ? null : new AppliedIdentity(server, active.session, managers, active.generation);
    }

    /** Losing this optional authority cannot change the prior applied-world state. */
    public synchronized void originsUnavailable() {
        originsDisabled = true; lastSuccessfulInputs = SelectedInputs.UNAVAILABLE;
        for (Server server : servers) server.selectedInputs = SelectedInputs.UNAVAILABLE;
    }

    public synchronized void effectiveUnavailable() {
        effectiveDisabled = true; lastSuccessfulEffective = EffectiveResources.UNAVAILABLE;
        for (Server server : servers) server.effective = EffectiveResources.UNAVAILABLE;
    }

    /** A changed provider cannot restore an older proof for this exact manager. */
    public synchronized void revokeEffective(Object manager) {
        if (disabled || effectiveDisabled || manager == null) return;
        revokedEffective.removeIf(reference -> reference.get() == null);
        if (!effectiveRevoked(manager)) {
            // Never evict a live tombstone: a delayed load could otherwise
            // resurrect it. Exhaustion loses only this optional authority.
            if (revokedEffective.size() >= MAX_REVOKED_MANAGERS) {
                effectiveUnavailable();
                return;
            }
            revokedEffective.add(new WeakReference<>(manager));
        }
        for (int i = 0; i < loads.size(); i++) {
            Load load = loads.get(i);
            if (load.manager().get() == manager) loads.set(i, new Load(load.manager(), load.managers(),
                    load.when(), load.selectedInputs(), EffectiveResources.UNAVAILABLE));
        }
        for (Server server : servers) if (server.proof != null && server.proof.manager().get() == manager)
            server.effective = EffectiveResources.UNAVAILABLE;
        if (lastEffectiveManager.get() == manager) lastSuccessfulEffective = EffectiveResources.UNAVAILABLE;
    }

    private boolean effectiveRevoked(Object manager) {
        return manager != null && revokedEffective.stream().anyMatch(reference -> reference.get() == manager);
    }

    public synchronized void disable() {
        disabled = true;
        for (Server server : servers) unbind(server);
        active = null; loads.clear(); revokedEffective.clear();
    }

    public synchronized Map<String, Object> diagnostics(boolean enabled) {
        Snapshot value = snapshot();
        Map<String, Object> observation = new LinkedHashMap<>();
        observation.put("status", value.status()); observation.put("generation", value.generation());
        Map<String, Object> result = new LinkedHashMap<>(Map.of("resourcesEnabled", enabled && !disabled, "successfulLoads", successfulLoads,
                "failedLoads", failedLoads, "cancelledLoads", cancelledLoads, "reloadStarts", reloadStarts,
                "appliedReloads", appliedReloads, "failedReloads", failedReloads, "initialCandidates", initialCandidates,
                "appliedResources", java.util.Collections.unmodifiableMap(observation),
                "lastSuccessfulLoadSelectedInputs", lastSuccessfulInputs.diagnostic()));
        result.put("lastSuccessfulLoadEffectiveResources", lastSuccessfulEffective.diagnostic());
        return java.util.Collections.unmodifiableMap(result);
    }

    private Server server(Object identity) {
        if (identity == null) throw invalid();
        servers.removeIf(server -> server != active && server.identity.get() == null);
        for (Server server : servers) if (server.identity.get() == identity) return server;
        if (servers.size() == MAX_SERVERS) {
            Server oldest = servers.stream().filter(server -> server != active).findFirst().orElseThrow(ResourceState::invalid);
            unbind(oldest); servers.remove(oldest);
        }
        Server result = new Server(identity); servers.add(result); return result;
    }

    private static long increment(long value) {
        if (value < 0 || value >= MAX_GENERATION) throw invalid();
        return value + 1;
    }
    private static IllegalStateException invalid() { return new IllegalStateException("Resource observation unavailable"); }
}
