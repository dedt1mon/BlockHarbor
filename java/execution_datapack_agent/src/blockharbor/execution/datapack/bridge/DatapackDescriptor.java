package blockharbor.execution.datapack.bridge;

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

/** Immutable, bounded authority for selected Paxi ZIPs and an optional ordering input. */
public record DatapackDescriptor(Path file, Path inputs, Path lease, String runId, String profileId, int slot,
                                 String snapshotId, Path instance, Path producer, Path secure, Path modlauncher,
                                 List<Pack> packs, Order order) {
    public static final String FORMAT = "BlockHarborExecutionDatapacks/1";
    public static final String ORDER_FORMAT = "BlockHarborExecutionDatapacks/2";
    public static final String POLICY = "selected-paxi-zip-supplier-v1";
    public static final String ORDER_POLICY = "selected-paxi-zip-order-input-v1";
    public static final String ORDER_SOURCE = "config/paxi/datapack_load_order.json";
    public static final String ORDER_RETAINED = "o/paxi-order.json";
    public static final String PRODUCER_SHA = "4b60f8eb3b8b8880eff7c3ac825cde84394848eac3915ed61ade607cdd331ce7";
    public static final long PRODUCER_SIZE = 102980;
    public static final int MAX_CONFIG = 65536, MAX_SELECTED = 32, MAX_ORDER = 65536;
    public static final long MAX_FILE = 64L * 1024 * 1024, MAX_TOTAL = 256L * 1024 * 1024;
    private static final String PREFIX = "config/paxi/datapacks/";

    public record Pack(String relative, Path source, Path retained, long size, String sha256) { }
    public record Order(Path source, Path retained, long size, String sha256) { }

    public DatapackDescriptor {
        packs = List.copyOf(packs);
    }

    public static DatapackDescriptor read(String option) throws Exception {
        if (option == null || option.length() > MAX_CONFIG) throw invalid();
        boolean ordered = option.startsWith("v2:");
        Path file = path(option, ordered ? "v2:" : "v1:");
        byte[] bytes = DatapackBridge.read(file, MAX_CONFIG);
        for (byte value : bytes) if (value < 0 || value == 13 || value == 0) throw invalid();
        String[] lines = new String(bytes, StandardCharsets.US_ASCII).split("\n", -1);
        if (lines.length < 13 || !lines[0].equals(ordered ? ORDER_FORMAT : FORMAT)
                || !lines[lines.length - 1].isEmpty()) throw invalid();
        String run = hex(lines[1], "run=", 32), profile = hex(lines[2], "profile=", 32);
        int slot = (int) number(lines[3], "slot=", 127, true);
        String snapshot = hex(lines[4], "snapshot=", 64);
        Path instance = path(lines[5], "instance="), producer = path(lines[6], "producer=");
        if (!hex(lines[7], "producer-sha256=", 64).equals(PRODUCER_SHA)) throw invalid();
        Path secure = path(lines[8], "secure="), modlauncher = path(lines[9], "modlauncher=");
        int count = (int) number(lines[10], "count=", MAX_SELECTED, false);
        if (lines.length != 12 + count + (ordered ? 1 : 0)) throw invalid();
        Path agent = file.getParent(), inputs = agent == null ? null : agent.getParent();
        Path lease = inputs == null ? null : inputs.getParent();
        if (lease == null || lease.getParent() == null
                || !file.getFileName().toString().equals("datapack-route.conf")
                || !agent.getFileName().toString().equals("a") || !inputs.getFileName().toString().equals("inputs")
                || !lease.getParent().getFileName().toString().equals("execution-revisions")
                || !lease.getFileName().toString().matches(profile + "\\." + slot + "\\." + run + "\\.[a-f0-9]{16}")
                || producer.getParent() == null || !producer.getParent().equals(inputs.resolve("m"))
                || !producer.getFileName().toString().endsWith(".jar")
                || !library(secure, inputs, "securejarhandler-3.0.8.jar")
                || !library(modlauncher, inputs, "modlauncher-11.0.5.jar")
                || new HashSet<>(List.of(producer, secure, modlauncher)).size() != 3
                || instance.startsWith(lease) || lease.startsWith(instance)) throw invalid();
        DatapackBridge.ordinary(lease, true);
        DatapackBridge.ordinary(inputs, true);
        DatapackBridge.ordinary(instance, true);
        DatapackBridge.ordinary(producer, false);
        DatapackBridge.ordinary(secure, false);
        DatapackBridge.ordinary(modlauncher, false);
        List<Pack> packs = new ArrayList<>();
        Set<String> normalized = new HashSet<>();
        String previous = null;
        long total = 0;
        for (int i = 0; i < count; i++) {
            if (!lines[11 + i].startsWith("pack=")) throw invalid();
            String[] fields = lines[11 + i].substring(5).split("\\|", -1);
            if (fields.length != 3) throw invalid();
            String relative = decoded(fields[0]);
            if (!selectedPath(relative) || previous != null && compareCodePoints(previous, relative) >= 0
                    || !normalized.add(Normalizer.normalize(relative, Normalizer.Form.NFC).toLowerCase(Locale.ROOT))) throw invalid();
            long size = number(fields[1], "", MAX_FILE, false);
            String digest = hex(fields[2], "", 64);
            total += size;
            if (total > MAX_TOTAL) throw invalid();
            Path source = instance.resolve(relative), retained = inputs.resolve(String.format(Locale.ROOT, "p/%04d.zip", i));
            DatapackBridge.ordinary(retained, false);
            packs.add(new Pack(relative, source, retained, size, digest));
            previous = relative;
        }
        Order order = null;
        if (ordered) {
            String line = lines[11 + count];
            if (!line.startsWith("order=")) throw invalid();
            String[] fields = line.substring(6).split("\\|", -1);
            if (fields.length != 2) throw invalid();
            long size = number(fields[0], "", MAX_ORDER, false);
            String digest = hex(fields[1], "", 64);
            Path retained = inputs.resolve(ORDER_RETAINED);
            DatapackBridge.ordinary(retained, false);
            order = new Order(instance.resolve(ORDER_SOURCE), retained, size, digest);
        }
        return new DatapackDescriptor(file, inputs, lease, run, profile, slot, snapshot, instance, producer,
                secure, modlauncher, packs, order);
    }

    public static boolean selectedPath(String value) {
        if (value == null || value.codePointCount(0, value.length()) > 512 || !value.startsWith(PREFIX)) return false;
        String name = value.substring(PREFIX.length());
        return !name.isEmpty() && name.codePointCount(0, name.length()) <= 180 && !name.startsWith(".") && name.endsWith(".zip")
                && !name.endsWith(" ") && !name.endsWith(".")
                && name.codePoints().noneMatch(c -> c < 32 || c == 127 || "<>:\"/\\|?*".indexOf(c) >= 0)
                && !name.matches("(?i)^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\\..*)?$");
    }

    private static boolean library(Path path, Path inputs, String name) {
        if (!path.startsWith(inputs)) return false;
        Path relative = inputs.relativize(path);
        return relative.getNameCount() == 3 && relative.getName(0).toString().equals("j")
                && relative.getName(1).toString().matches("[0-9]{4}")
                && relative.getName(2).toString().equals(name);
    }

    private static int compareCodePoints(String left, String right) {
        int[] a = left.codePoints().toArray(), b = right.codePoints().toArray();
        for (int i = 0; i < Math.min(a.length, b.length); i++) if (a[i] != b[i]) return Integer.compare(a[i], b[i]);
        return Integer.compare(a.length, b.length);
    }

    private static Path path(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix)) throw invalid();
        String text = decoded(line.substring(prefix.length()));
        Path path = Path.of(text);
        if (path.getFileSystem() != FileSystems.getDefault() || !path.isAbsolute()
                || !path.normalize().equals(path) || !path.toString().equals(text)) throw invalid();
        return path;
    }

    private static String decoded(String encoded) throws Exception {
        byte[] bytes = Base64.getDecoder().decode(encoded);
        if (!Base64.getEncoder().encodeToString(bytes).equals(encoded)) throw invalid();
        String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
        if (text.isEmpty() || text.codePoints().anyMatch(value -> value < 32 || value == 127)) throw invalid();
        return text;
    }

    private static long number(String line, String prefix, long maximum, boolean zero) {
        if (!line.startsWith(prefix)) throw invalid();
        String text = line.substring(prefix.length());
        if (!text.matches(zero ? "0|[1-9][0-9]{0,9}" : "[1-9][0-9]{0,9}")) throw invalid();
        long result = Long.parseLong(text);
        if (result > maximum) throw invalid();
        return result;
    }

    private static String hex(String line, String prefix, int length) {
        if (!line.startsWith(prefix) || !line.substring(prefix.length()).matches("[0-9a-f]{" + length + "}")) throw invalid();
        return line.substring(prefix.length());
    }

    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Invalid selected-datapack authority"); }
}
