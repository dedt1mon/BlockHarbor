package blockharbor.execution.script.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** Local authority for individually selected stock KubeJS sources. */
public record ScriptDescriptor(Path file, Path inputs, Path lease, String sha256,
        String runId, String profileId, int slot, String snapshotId, String nonce,
        Path instance, Path producer, Path dependency, Path secure, Path modlauncher, Path world, String worldSha256,
        int unsupported, List<Source> sources) {
    public static final String FORMAT = "BlockHarborSelectedScriptRoute/1";
    public static final String POLICY = "kubejs-selected-scripts-v1";
    public static final String PRODUCER_SHA = "07d8cb7ac1f7ef81f17ae00bfd84c92c18ac0398e83e64a27d91717969316bc0";
    public static final long PRODUCER_SIZE = 2295092;
    public static final String DEPENDENCY_SHA = "c79f19d9acea367adc1a8631ffc04c300a6e2b4902994a0111bd283b5e7f19fb";
    public static final long DEPENDENCY_SIZE = 882033;
    public static final int MAX_CONFIG = 65536, MAX_SELECTED = 128, MAX_FILE = 1024 * 1024, MAX_TOTAL = 8 * 1024 * 1024;
    public static final List<String> SCOPES = List.of("startup", "client", "server");

    public record Source(int ordinal, String relative, String scope, Path source, Path retained, int size, String sha256) { }

    public ScriptDescriptor { sources = List.copyOf(sources); }

    public static ScriptDescriptor read(String option) throws Exception {
        if (option == null || option.length() > MAX_CONFIG) throw invalid();
        Path file = path(option, "v1:");
        byte[] raw = ScriptBridge.read(file, MAX_CONFIG);
        for (byte value : raw) if (value < 0 || value == 13 || value == 0) throw invalid();
        String[] lines = new String(raw, StandardCharsets.US_ASCII).split("\n", -1);
        if (lines.length < 16 || !lines[0].equals(FORMAT) || !lines[lines.length - 1].isEmpty()) throw invalid();
        String run = hex(lines[1], "run=", 32), profile = hex(lines[2], "profile=", 32);
        int slot = number(lines[3], "slot=", 127), unsupported = number(lines[13], "unsupported=", 4096);
        String snapshot = hex(lines[4], "snapshot=", 64), nonce = hex(lines[5], "nonce=", 32);
        Path instance = path(lines[6], "instance="), producer = path(lines[7], "producer=");
        Path dependency = path(lines[8], "dependency="), secure = path(lines[9], "secure=");
        Path modlauncher = path(lines[10], "modlauncher=");
        Path world = lines[11].equals("world=-") ? null : path(lines[11], "world=");
        String worldSha = lines[12].equals("world-sha256=-") ? null : hex(lines[12], "world-sha256=", 64);
        if ((world == null) != (worldSha == null)) throw invalid();
        int count = number(lines[14], "count=", MAX_SELECTED);
        if (lines.length != 16 + count) throw invalid();
        Path agent = file.getParent(), inputs = agent == null ? null : agent.getParent();
        Path lease = inputs == null ? null : inputs.getParent();
        if (lease == null || lease.getParent() == null
                || !file.getFileName().toString().equals("script-route.conf") || !agent.getFileName().toString().equals("a")
                || !inputs.getFileName().toString().equals("inputs")
                || !lease.getParent().getFileName().toString().equals("execution-revisions")
                || !lease.getFileName().toString().matches(profile + "\\." + slot + "\\." + run + "\\.[a-f0-9]{16}")
                || !mod(producer, inputs) || !mod(dependency, inputs)
                || !library(secure, inputs, "securejarhandler-3.0.8.jar")
                || !library(modlauncher, inputs, "modlauncher-11.0.5.jar")
                || world != null && !world.equals(inputs.resolve("a/world-observer.jar"))
                || new HashSet<>(List.of(producer, dependency, secure, modlauncher)).size() != 4
                || instance.startsWith(lease) || lease.startsWith(instance)) throw invalid();
        ScriptBridge.ordinary(lease, true); ScriptBridge.ordinary(inputs, true); ScriptBridge.ordinary(instance, true);
        for (Path jar : List.of(producer, dependency, secure, modlauncher)) ScriptBridge.ordinary(jar, false);
        if (world != null) ScriptBridge.ordinary(world, false);
        List<Source> sources = new ArrayList<>(); Set<String> normalized = new HashSet<>();
        String previous = null; int total = 0;
        for (int i = 0; i < count; i++) {
            if (!lines[15 + i].startsWith("script=")) throw invalid();
            String[] fields = lines[15 + i].substring(7).split("\\|", -1);
            if (fields.length != 3) throw invalid();
            String relative = decoded(fields[0]), scope = scope(relative);
            if (scope == null || previous != null && compareCodePoints(previous, relative) >= 0
                    || !normalized.add(Normalizer.normalize(relative, Normalizer.Form.NFC).toLowerCase(Locale.ROOT))) throw invalid();
            int size = number(fields[1], "", MAX_FILE); total += size;
            if (total > MAX_TOTAL) throw invalid();
            Path retained = inputs.resolve(String.format(Locale.ROOT, "s/%04d.script", i));
            ScriptBridge.ordinary(retained, false);
            sources.add(new Source(i, relative, scope, instance.resolve(relative), retained, size, hex(fields[2], "", 64)));
            previous = relative;
        }
        return new ScriptDescriptor(file, inputs, lease, ScriptBridge.sha256(raw), run, profile, slot, snapshot, nonce,
                instance, producer, dependency, secure, modlauncher, world, worldSha, unsupported, sources);
    }

    public static String scope(String relative) {
        if (relative == null || relative.codePointCount(0, relative.length()) > 512) return null;
        String[] parts = relative.split("/", -1);
        if (parts.length < 3 || parts.length > 12 || !parts[0].equals("kubejs")
                || !parts[1].endsWith("_scripts")) return null;
        String scope = parts[1].substring(0, parts[1].length() - 8);
        if (!SCOPES.contains(scope) || !(relative.endsWith(".js") || relative.endsWith(".ts"))
                || relative.endsWith(".d.ts")) return null;
        for (String part : parts) {
            if (part.isEmpty() || part.equals(".") || part.equals("..") || part.startsWith(".")
                    || part.codePointCount(0, part.length()) > 180 || part.endsWith(" ") || part.endsWith(".")
                    || part.codePoints().anyMatch(c -> c < 32 || c == 127 || "<>:\"\\|?*".indexOf(c) >= 0)
                    || part.matches("(?i)^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\\..*)?$")) return null;
        }
        return scope;
    }

    private static boolean mod(Path path, Path inputs) {
        return path.getParent() != null && path.getParent().equals(inputs.resolve("m")) && path.getFileName().toString().endsWith(".jar");
    }
    private static boolean library(Path path, Path inputs, String name) {
        if (!path.startsWith(inputs)) return false;
        Path relative = inputs.relativize(path);
        return relative.getNameCount() == 3 && relative.getName(0).toString().equals("j")
                && relative.getName(1).toString().matches("[0-9]{4}") && relative.getName(2).toString().equals(name);
    }
    private static Path path(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix)) throw invalid();
        String text = decoded(line.substring(prefix.length())); Path result = Path.of(text);
        if (result.getFileSystem() != FileSystems.getDefault() || !result.isAbsolute()
                || !result.normalize().equals(result) || !result.toString().equals(text)) throw invalid();
        return result;
    }
    private static String decoded(String value) throws Exception {
        byte[] raw = Base64.getDecoder().decode(value);
        if (!Base64.getEncoder().encodeToString(raw).equals(value)) throw invalid();
        String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(raw)).toString();
        if (text.isEmpty() || text.codePoints().anyMatch(c -> c < 32 || c == 127)) throw invalid();
        return text;
    }
    private static int number(String value, String prefix, int maximum) {
        if (!value.startsWith(prefix)) throw invalid(); String text = value.substring(prefix.length());
        if (!text.matches("0|[1-9][0-9]{0,8}")) throw invalid();
        int result = Integer.parseInt(text); if (result > maximum) throw invalid(); return result;
    }
    private static String hex(String value, String prefix, int length) {
        if (!value.startsWith(prefix) || !value.substring(prefix.length()).matches("[a-f0-9]{" + length + "}")) throw invalid();
        return value.substring(prefix.length());
    }
    private static int compareCodePoints(String left, String right) {
        int[] a = left.codePoints().toArray(), b = right.codePoints().toArray();
        for (int i = 0; i < Math.min(a.length, b.length); i++) if (a[i] != b[i]) return Integer.compare(a[i], b[i]);
        return Integer.compare(a.length, b.length);
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Invalid selected-script authority"); }
}
