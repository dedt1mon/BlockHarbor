package blockharbor.execution.datapack.bridge;

import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Read-only sealed-file authority; this class does not observe a resource load or a world. */
final class RetainedOrigins implements AutoCloseable {
    private static final int MAX_AGENT = 2 * 1024 * 1024;
    private final DatapackDescriptor descriptor;
    private final Path startupAgent;
    private final String agentSHA, configSHA;
    private final List<GuardedRead> authorityGuards, inputGuards;
    private final Map<Path, Entry> selected;

    private record Entry(int ordinal, DatapackDescriptor.Pack pack, GuardedRead guard) { }

    private RetainedOrigins(DatapackDescriptor descriptor, Path startupAgent, String agentSHA, String configSHA,
                            List<GuardedRead> authorityGuards, List<GuardedRead> inputGuards,
                            Map<Path, Entry> selected) {
        this.descriptor = descriptor; this.startupAgent = startupAgent;
        this.agentSHA = agentSHA; this.configSHA = configSHA;
        this.authorityGuards = List.copyOf(authorityGuards); this.inputGuards = List.copyOf(inputGuards);
        this.selected = Map.copyOf(selected);
    }

    static RetainedOrigins capture(DatapackDescriptor descriptor, Path agent, String option,
                                   List<GuardedRead> provenance, Map<Path, GuardedRead> packs) throws Exception {
        List<GuardedRead> authority = new ArrayList<>();
        boolean retained = false;
        try {
            if (!agent.equals(descriptor.inputs().resolve("a/datapack-route.jar"))) throw unavailable();
            GuardedRead code = GuardedRead.open(agent); authority.add(code);
            GuardedRead config = GuardedRead.open(descriptor.file()); authority.add(config);
            String agentSHA = hash(code, MAX_AGENT), configSHA = hash(config, DatapackDescriptor.MAX_CONFIG);
            // The first parse predates this persistent descriptor handle. A
            // second parse while it is held must describe exactly that route.
            if (!descriptor.equals(DatapackDescriptor.read(option))) throw unavailable();
            for (GuardedRead guard : authority) guard.verifyUnchanged();
            Map<Path, Entry> selected = new HashMap<>();
            List<GuardedRead> inputs = new ArrayList<>(provenance);
            if (packs.size() != descriptor.packs().size()) throw unavailable();
            for (int ordinal = 0; ordinal < descriptor.packs().size(); ordinal++) {
                DatapackDescriptor.Pack pack = descriptor.packs().get(ordinal);
                GuardedRead guard = packs.get(pack.retained());
                if (guard == null || selected.put(pack.retained(), new Entry(ordinal, pack, guard)) != null) throw unavailable();
                guard.verifyUnchanged(); inputs.add(guard);
            }
            retained = true;
            return new RetainedOrigins(descriptor, agent, agentSHA, configSHA, authority, inputs, selected);
        } finally {
            if (!retained) for (GuardedRead guard : authority) try { guard.close(); } catch (Exception ignored) { }
        }
    }

    Map<String, Object> lookup(String run, String profile, int slot, String snapshot, Path inputs, Path path,
                               String expectedAgentSHA, String expectedConfigSHA) {
        try {
            if (!descriptor.runId().equals(run) || !descriptor.profileId().equals(profile) || descriptor.slot() != slot
                    || !descriptor.snapshotId().equals(snapshot) || !descriptor.inputs().equals(inputs)
                    || !startupAgent.equals(inputs.resolve("a/datapack-route.jar"))
                    || !agentSHA.equals(expectedAgentSHA) || !configSHA.equals(expectedConfigSHA)) throw unavailable();
            for (GuardedRead guard : authorityGuards) guard.verifyUnchanged();
            for (GuardedRead guard : inputGuards) guard.verifyUnchanged();
            // A null candidate is an authority-only handshake. It is not a
            // claim that any PackResources object uses one of these files.
            if (path == null) return Map.of();
            if (path.getFileSystem() != FileSystems.getDefault() || !path.isAbsolute()
                    || !path.normalize().equals(path)) return Map.of();
            Entry entry = selected.get(path);
            if (entry == null) return Map.of();
            return Map.of("ordinal", entry.ordinal(), "size", entry.pack().size(), "sha256", entry.pack().sha256());
        } catch (Exception error) {
            throw new IllegalStateException("Retained datapack origin unavailable", error);
        }
    }

    private static String hash(GuardedRead guard, int maximum) throws Exception {
        long size = guard.before().size();
        if (size <= 0 || size > maximum) throw unavailable();
        byte[] raw = guard.input().readNBytes(maximum + 1);
        guard.verifyUnchanged();
        if (raw.length != size) throw unavailable();
        return DatapackBridge.sha256(raw);
    }

    @Override public void close() {
        for (GuardedRead guard : authorityGuards) try { guard.close(); } catch (Exception ignored) { }
    }
    private static IllegalStateException unavailable() {
        return new IllegalStateException("Retained datapack origin unavailable");
    }
}
