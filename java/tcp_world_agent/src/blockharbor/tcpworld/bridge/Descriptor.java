package blockharbor.tcpworld.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

record Descriptor(Path path, byte[] bytes, String run, String profile, int slot, String nonce, String inputDigest,
                  Path client, Path report, Path agent, List<Input> inputs) {
    record Input(Path path, long size, String sha256, String kind) { }
    static final String RECIPE = "minecraft-1.21.1-vanilla-tcp-v1";
    static final String CLIENT_SHA = "499f6897d1837516680f3114072d8106e11c9adcd933fe5cf051b551089b0c99";
    static final int CLIENT_SIZE = 26836906;

    static Descriptor read(String option, Path actualAgent) throws Exception {
        Path path = decode(option);
        byte[] bytes = ObserverFiles.read(path, 65536);
        if (!java.util.Arrays.equals(bytes, new String(bytes, StandardCharsets.US_ASCII).getBytes(StandardCharsets.US_ASCII))) throw bad();
        String[] lines = new String(bytes, StandardCharsets.US_ASCII).split("\n", -1);
        if (lines.length < 12 || lines.length > 150 || !lines[0].equals("BlockHarborTcpWorld/1") || !lines[lines.length - 1].isEmpty()) throw bad();
        Map<String, String> fields = new HashMap<>();
        for (int i = 1; i < lines.length - 1; i++) {
            int at = lines[i].indexOf('=');
            if (at < 1 || fields.put(lines[i].substring(0, at), lines[i].substring(at + 1)) != null) throw bad();
        }
        int count = number(fields.get("files"), 3, 133), slot = number(fields.get("slot"), 0, 127);
        Set<String> expected = new HashSet<>(Set.of("run", "profile", "slot", "nonce", "inputDigest", "client", "report", "agent", "files"));
        for (int i = 0; i < count; i++) expected.add("file" + i);
        if (!fields.keySet().equals(expected) || !hex(fields.get("run"), 32) || !hex(fields.get("profile"), 32)
                || !hex(fields.get("nonce"), 64) || !hex(fields.get("inputDigest"), 64)) throw bad();
        Path parent = path.getParent();
        if (parent == null || !parent.getFileName().toString().equals("a") || !path.getFileName().toString().equals("tcp-world.txt")) throw bad();
        Path inputs = parent.getParent(), directory = inputs.getParent();
        if (!inputs.getFileName().toString().equals("inputs")) throw bad();
        Path client = decode(fields.get("client")), report = decode(fields.get("report")), agent = decode(fields.get("agent"));
        if (!agent.equals(parent.resolve("tcp-world.jar")) || !agent.equals(actualAgent)
                || !report.equals(directory.resolve("tcp-world/status.json"))) throw bad();
        ObserverFiles.ordinary(report.getParent(), true);
        List<Input> files = new ArrayList<>(); Set<Path> names = new HashSet<>();
        int clients = 0, agents = 0, metadata = 0, logging = 0; long total = 0;
        for (int i = 0; i < count; i++) {
            String[] item = fields.get("file" + i).split("\\|", -1);
            if (item.length != 4) throw bad();
            Path file = decode(item[0]); long size = number(item[1], 1, 512 * 1024 * 1024);
            if (!file.startsWith(inputs) || !names.add(file) || !hex(item[2], 64)) throw bad();
            Path relative = inputs.relativize(file);
            String name = relative.toString().replace('\\', '/');
            switch (item[3]) {
                case "client" -> { clients++; if (!file.equals(client) || size != CLIENT_SIZE || !item[2].equals(CLIENT_SHA)
                        || !name.matches("c/[0-9]{4}\\.jar")) throw bad(); }
                case "library" -> { if (!name.matches("c/[0-9]{4}\\.jar")) throw bad(); }
                case "version-metadata" -> { metadata++; if (!name.equals("versions/1.21.1/1.21.1.json") || size > 4 * 1024 * 1024) throw bad(); }
                case "logging-config" -> { logging++; if (!name.equals("log.xml") || size > 65536) throw bad(); }
                case "tcp-world-agent" -> { agents++; if (!file.equals(agent) || size > 512 * 1024) throw bad(); }
                default -> throw bad();
            }
            total += size; if (total > 512L * 1024 * 1024) throw bad();
            files.add(new Input(file, size, item[2], item[3]));
        }
        if (clients != 1 || agents != 1 || metadata != 1 || logging > 1) throw bad();
        return new Descriptor(path, bytes, fields.get("run"), fields.get("profile"), slot, fields.get("nonce"),
                fields.get("inputDigest"), client, report, agent, List.copyOf(files));
    }

    static Path decode(String text) throws Exception {
        if (text == null || text.length() > 16384 || !text.matches("[A-Za-z0-9_-]+")) throw bad();
        byte[] bytes = Base64.getUrlDecoder().decode(text);
        String decoded = new String(bytes, StandardCharsets.UTF_8);
        if (!java.util.Arrays.equals(bytes, decoded.getBytes(StandardCharsets.UTF_8)) || decoded.chars().anyMatch(c -> c < 32)) throw bad();
        Path path = Path.of(decoded);
        if (!path.isAbsolute() || !path.normalize().equals(path)) throw bad();
        return path;
    }

    static boolean hex(String value, int digits) { return value != null && value.matches("[a-f0-9]{" + digits + "}"); }
    private static int number(String value, int low, int high) {
        if (value == null || !value.matches("0|[1-9][0-9]{0,9}")) throw bad();
        long result = Long.parseLong(value); if (result < low || result > high) throw bad(); return (int) result;
    }
    static IllegalArgumentException bad() { return new IllegalArgumentException("Vanilla observer descriptor unavailable"); }
}
