package blockharbor.execution.script.bridge;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Independent stock script generations; no resource/world generation is borrowed. */
final class ScriptState {
    static final long MAX_GENERATION = 9_007_199_254_740_991L;
    record Snapshot(String status, long generation, int selectedCount, int readCount, int evaluatedCount,
                    int ignoredCount, int unknownCount, int failedCount, String digest) { }
    static final class Entry {
        final int ordinal;
        final String sourceDigest;
        String textDigest;
        boolean filtered, ignored, evaluated, failed;
        Entry(int ordinal, String sourceDigest) { this.ordinal = ordinal; this.sourceDigest = sourceDigest; }
    }
    static final class Capture {
        final Object manager;
        final String scope;
        final long generation;
        final Map<Integer, Entry> entries = new LinkedHashMap<>();
        final List<Integer> evaluationOrder = new ArrayList<>();
        int unknown, failed;
        volatile boolean finished, invalid;
        Capture(Object manager, String scope, long generation) { this.manager = manager; this.scope = scope; this.generation = generation; }
    }
    private final Map<String, Integer> selected = new HashMap<>();
    private final Map<String, Capture> current = new HashMap<>();
    private final Map<String, Long> generations = new HashMap<>();
    private long revision;

    ScriptState(List<ScriptDescriptor.Source> sources) {
        for (String scope : ScriptDescriptor.SCOPES) { selected.put(scope, 0); generations.put(scope, 0L); }
        for (ScriptDescriptor.Source source : sources) selected.compute(source.scope(), (key, value) -> value + 1);
    }
    synchronized Capture begin(Object manager, String scope) {
        if (manager == null || !selected.containsKey(scope)) throw invalid();
        long generation = generations.get(scope);
        if (generation >= MAX_GENERATION) throw invalid();
        Capture result = new Capture(manager, scope, generation + 1);
        advance(); generations.put(scope, result.generation); current.put(scope, result); return result;
    }
    synchronized void unload(Object manager, String scope) {
        Capture value = current.get(scope);
        if (value != null && value.manager == manager) { advance(); value.invalid = true; value.finished = true; }
    }
    synchronized Entry read(Capture capture, ScriptDescriptor.Source source) {
        if (!active(capture)) return null;
        if (source == null || !source.scope().equals(capture.scope)) { unknown(capture); return null; }
        if (capture.entries.containsKey(source.ordinal())) { capture.invalid = true; return null; }
        Entry entry = new Entry(source.ordinal(), source.sha256()); capture.entries.put(source.ordinal(), entry); return entry;
    }
    synchronized void filtered(Capture capture, Entry entry, String textDigest, boolean ignored) {
        if (!active(capture) || !owned(capture, entry)) return;
        if (entry.filtered || !hash(textDigest)) { capture.invalid = true; return; }
        entry.textDigest = textDigest; entry.filtered = true; entry.ignored = ignored;
    }
    synchronized boolean evaluating(Capture capture, Entry entry, String textDigest) {
        if (!active(capture) || !owned(capture, entry)) return false;
        if (!entry.filtered || entry.ignored || entry.evaluated || entry.failed || !textDigest.equals(entry.textDigest)) {
            capture.invalid = true; return false;
        }
        return true;
    }
    synchronized void evaluated(Capture capture, Entry entry, boolean success) {
        if (!active(capture) || !owned(capture, entry)) return;
        if (entry.evaluated || entry.failed) { capture.invalid = true; return; }
        entry.evaluated = success; entry.failed = !success;
        if (success) capture.evaluationOrder.add(entry.ordinal);
    }
    synchronized void unknown(Capture capture) {
        if (active(capture)) { if (++capture.unknown > 4096) capture.invalid = true; }
    }
    synchronized void finish(Capture capture, boolean success) {
        if (!active(capture)) return;
        advance();
        capture.finished = true;
        if (!success) capture.failed++;
        for (Entry entry : capture.entries.values()) if (!entry.ignored && !entry.evaluated && !entry.failed) entry.failed = true;
    }
    synchronized void disable() { advance(); for (Capture capture : current.values()) capture.invalid = true; }
    synchronized long revision() { return revision; }
    synchronized void changed() { advance(); }
    private void advance() { if (revision >= MAX_GENERATION) throw invalid(); revision++; }
    synchronized boolean active(Capture capture) {
        return capture != null && current.get(capture.scope) == capture && !capture.finished && !capture.invalid;
    }
    private static boolean owned(Capture capture, Entry entry) { return entry != null && capture.entries.get(entry.ordinal) == entry; }
    synchronized Map<String, Snapshot> snapshots() throws Exception {
        Map<String, Snapshot> result = new LinkedHashMap<>();
        for (String scope : ScriptDescriptor.SCOPES) result.put(scope, snapshot(scope));
        return Map.copyOf(result);
    }
    private Snapshot snapshot(String scope) throws Exception {
        int expected = selected.get(scope); Capture capture = current.get(scope);
        if (capture == null) return new Snapshot("pending", 0, expected, 0, 0, 0, 0, 0, null);
        if (capture.invalid) return new Snapshot("unavailable", capture.generation, expected, 0, 0, 0, 0, 0, null);
        if (!capture.finished) return new Snapshot("pending", capture.generation, expected, 0, 0, 0, 0, 0, null);
        int read = capture.entries.size(), evaluated = 0, ignored = 0, failed = capture.failed;
        StringBuilder text = new StringBuilder("BlockHarborAcceptedKubeScripts/1\n").append(scope).append('\n');
        for (Entry entry : capture.entries.values().stream().sorted(java.util.Comparator.comparingInt(value -> value.ordinal)).toList()) {
            if (entry.evaluated) evaluated++;
            if (entry.ignored) ignored++;
            if (entry.failed) failed++;
            text.append(entry.ordinal).append('|').append(entry.sourceDigest).append('|').append(entry.textDigest)
                    .append('|').append(entry.ignored ? 'i' : entry.evaluated ? 'e' : 'f').append('\n');
        }
        text.append("order=").append(capture.evaluationOrder).append('\n');
        boolean complete = read == expected && evaluated + ignored == read && capture.unknown == 0 && failed == 0;
        return new Snapshot(complete ? "observed" : "partial", capture.generation, expected, read, evaluated,
                ignored, capture.unknown, failed, ScriptBridge.sha256(text.toString().getBytes(StandardCharsets.UTF_8)));
    }
    private static boolean hash(String value) { return value != null && value.matches("[a-f0-9]{64}"); }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Script generation unavailable"); }
}
