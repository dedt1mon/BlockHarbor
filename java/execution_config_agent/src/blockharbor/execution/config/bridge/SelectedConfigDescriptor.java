package blockharbor.execution.config.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Strict bounded companion; paths are private and independent of file names. */
public record SelectedConfigDescriptor(Path file, String digest, String run, String profile, int slot,
        String snapshot, String nonce, Path instance, Path loader, Path consumer, String consumerSHA,
        Path secure, Path world, String worldSHA, Path receipt, List<Origin> origins, List<Entry> entries) {
    static final int MAX_FILE = 4 * 1024 * 1024, MAX_TOTAL = 32 * 1024 * 1024, MAX_REPORT = 256 * 1024;
    static final String FORMAT = "BlockHarborSelectedConfigRoute/1", POLICY = "fml-selected-ordinary-v1";
    static final String SECURE_SHA = "945c63d6deafc821616b0380c23867d9b8c2852438f8a6df72732ab933fc587d";
    public record Origin(Path path, String sha256) { }
    public record Entry(int index, String relative, long size, String sha256, boolean supported, Path seed, Path working) { }
    Path inputs() { return file.getParent().getParent(); }

    public static SelectedConfigDescriptor read(String encoded) throws Exception {
        Path file = ConfigBridge.path(encoded, "selected64/1:");
        byte[] raw = ConfigBridge.read(file, MAX_REPORT);
        String[] lines = ConfigBridge.utf8(raw).split("\n", -1);
        if (lines.length < 20 || !lines[0].equals(FORMAT) || !lines[lines.length-1].isEmpty()) throw invalid();
        int n = 1;
        String run = id(lines[n++], "run=", 32), profile = id(lines[n++], "profile=", 32);
        int slot = count(lines[n++], "slot=", 127);
        String snapshot = id(lines[n++], "snapshot=", 64), nonce = id(lines[n++], "nonce=", 64);
        Path instance = ConfigBridge.path(lines[n++], "instance="), loader = ConfigBridge.path(lines[n++], "loader=");
        if (!id(lines[n++], "loaderSHA=", 64).equals(ConfigBridge.LOADER_SHA)) throw invalid();
        Path consumer = ConfigBridge.path(lines[n++], "consumer=");
        String consumerSHA = id(lines[n++], "consumerSHA=", 64);
        Path secure = ConfigBridge.path(lines[n++], "secure=");
        if (!id(lines[n++], "secureSHA=", 64).equals(SECURE_SHA)) throw invalid();
        Path world = lines[n].equals("worldAgent=-") ? null : ConfigBridge.path(lines[n], "worldAgent="); n++;
        String worldSHA = lines[n].equals("worldSHA=-") ? null : id(lines[n], "worldSHA=", 64); n++;
        if ((world == null) != (worldSHA == null)) throw invalid();
        Path receipt = ConfigBridge.path(lines[n++], "receipt=");
        Path inputs = file.getParent().getParent(), lease = inputs.getParent();
        if (!file.equals(inputs.resolve("a/selected-configs.conf")) || !inputs.getFileName().toString().equals("inputs")
                || !receipt.equals(lease.resolve("selected-configs.receipt")) || instance.startsWith(lease) || lease.startsWith(instance)
                || !library(loader, inputs, "loader-4.0.45.jar") || !library(secure, inputs, "securejarhandler-3.0.8.jar")
                || !consumer.startsWith(inputs) || world != null && !world.equals(inputs.resolve("a/world-observer.jar"))) throw invalid();
        ConfigBridge.ordinary(instance, true); ConfigBridge.ordinary(instance.resolve("config"), true);
        ConfigBridge.ordinary(lease, true);
        if (Files.exists(receipt, LinkOption.NOFOLLOW_LINKS)) throw invalid();
        int origins = count(lines[n++], "origins=", 512);
        if (origins == 0) throw invalid();
        List<Origin> originRows = new ArrayList<>(); Set<Path> paths = new HashSet<>();
        for (int i=0; i<origins; i++) {
            String[] row = lines[n++].split("\t", -1);
            if (row.length != 2) throw invalid();
            Path path = ConfigBridge.path(row[0], "origin="); String hash = id(row[1], "", 64);
            if (!path.startsWith(inputs) || !path.getFileName().toString().endsWith(".jar") || !paths.add(path)) throw invalid();
            originRows.add(new Origin(path, hash));
        }
        if (!originRows.getFirst().equals(new Origin(consumer, consumerSHA))) throw invalid();
        int entries = count(lines[n++], "entries=", 128); long total = 0;
        List<Entry> entryRows = new ArrayList<>(); Set<String> names = new HashSet<>();
        for (int i=0; i<entries; i++) {
            String[] row = lines[n++].split("\t", -1);
            if (row.length != 7 || count(row[0], "entry=", 127) != i) throw invalid();
            String relative = decoded(row[1]);
            if (!relative.startsWith("config/") || relative.length()>1024 || relative.contains("\\") || relative.contains("//")
                    || List.of(relative.split("/",-1)).stream().anyMatch(x -> x.isEmpty() || x.equals(".") || x.equals(".."))
                    || !names.add(relative)) throw invalid();
            int size = count(row[2], "", MAX_FILE); total += size;
            String hash = id(row[3], "", 64);
            if (!Set.of("toml", "unsupported").contains(row[4])) throw invalid();
            boolean supported = row[4].equals("toml");
            if (supported != relative.endsWith(".toml")) throw invalid();
            Path seed = ConfigBridge.path(row[5], ""), working = ConfigBridge.path(row[6], "");
            if (!seed.equals(inputs.resolve(String.format(java.util.Locale.ROOT,"qs/%04d.toml",i)))
                    || !working.equals(lease.resolve(String.format(java.util.Locale.ROOT,"selected-config-work/%04d.toml",i)))
                    || Files.isSameFile(seed, working)) throw invalid();
            Entry entry = new Entry(i,relative,size,hash,supported,seed,working);
            verifySeed(entry); verifyWorking(entry, true); entryRows.add(entry);
        }
        if (total > MAX_TOTAL || n != lines.length-1) throw invalid();
        return new SelectedConfigDescriptor(file,ConfigBridge.sha256(raw),run,profile,slot,snapshot,nonce,instance,
                loader,consumer,consumerSHA,secure,world,worldSHA,receipt,List.copyOf(originRows),List.copyOf(entryRows));
    }

    static void verifySeed(Entry entry) throws Exception {
        byte[] value = bytes(entry.seed());
        if (value.length != entry.size() || !ConfigBridge.sha256(value).equals(entry.sha256())) throw invalid();
    }
    static void verifyWorking(Entry entry, boolean initial) throws Exception {
        byte[] value = bytes(entry.working());
        if (Files.isSameFile(entry.seed(), entry.working()) || initial && (value.length != entry.size()
                || !ConfigBridge.sha256(value).equals(entry.sha256()))) throw invalid();
    }
    private static byte[] bytes(Path path) throws Exception {
        try (GuardedRead guard = GuardedRead.open(path)) {
            if (guard.before().size() > MAX_FILE) throw invalid();
            byte[] value = guard.input().readNBytes(MAX_FILE+1); guard.verifyUnchanged();
            if (value.length != guard.before().size()) throw invalid();
            return value;
        }
    }
    private static boolean library(Path p, Path inputs, String name) {
        Path relative = inputs.relativize(p);
        return p.startsWith(inputs) && relative.getNameCount()==3 && relative.getName(0).toString().equals("j")
                && relative.getName(1).toString().matches("[0-9]{4}") && relative.getName(2).toString().equals(name);
    }
    private static String decoded(String value) throws Exception {
        byte[] raw = Base64.getDecoder().decode(value);
        if (!Base64.getEncoder().encodeToString(raw).equals(value)) throw invalid();
        String text = ConfigBridge.utf8(raw);
        if (text.isEmpty() || text.codePoints().anyMatch(c -> c<32 || c==127)) throw invalid();
        return text;
    }
    private static String id(String value, String prefix, int count) {
        if (!value.startsWith(prefix) || !value.substring(prefix.length()).matches("[0-9a-f]{"+count+"}")) throw invalid();
        return value.substring(prefix.length());
    }
    private static int count(String value, String prefix, int limit) {
        if (!value.startsWith(prefix) || !value.substring(prefix.length()).matches("0|[1-9][0-9]{0,8}")) throw invalid();
        int n = Integer.parseInt(value.substring(prefix.length()));
        if (n>limit) throw invalid(); return n;
    }
    static IllegalArgumentException invalid() { return new IllegalArgumentException("Unsupported selected config evidence"); }
}
