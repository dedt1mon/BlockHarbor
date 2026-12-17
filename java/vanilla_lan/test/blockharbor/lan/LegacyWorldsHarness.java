package blockharbor.lan;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** A signed browser update cannot alter the physical LAN, another guest or the target address. */
public final class LegacyWorldsHarness {
    public static final class Row {
        final String title, address;
        public Row(String name, String endpoint) { title = name; address = endpoint; }
        public String a() { return title; }
    }
    public static final class Scanner {
        final List<Row> local = new ArrayList<>();
        public List<Row> c() { return local; }
    }
    public static final class View {
        List<Row> rendered = new ArrayList<>();
        public void a(List<Row> rows) { rendered = rows; }
    }
    public static final class Browser {
        private final Scanner A = new Scanner();
        private final View h = new View();
        public void b(int n) { assert n == -1; }
    }

    private static final SecretKeySpec KEY = new SecretKeySpec(new byte[32], "HmacSHA256");
    private static final String MENU = "1234567890abcdef1234567890abcdef";

    private static void publish(Path file, LegacyWorlds worlds, String label, long age) throws Exception {
        String body = "BH18 " + MENU + " " + (System.currentTimeMillis() - age) + label;
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(KEY);
        String signed = body + "\n" + LanSession.hex(mac.doFinal(body.getBytes(StandardCharsets.UTF_8)));
        Files.write(file, signed.getBytes(StandardCharsets.UTF_8));
        worlds.read(file, MENU, KEY);
    }

    public static void main(String[] args) throws Exception {
        if (args.length == 2) {
            ClassLoader loader = LegacyWorldsHarness.class.getClassLoader();
            assert LegacyWorlds.create(Class.forName(args[0], false, loader),
                                       Class.forName(args[1], false, loader)) != null;
        }
        Path file = Files.createTempFile("legacy18-browser-", ".test");
        try {
            LegacyWorlds worlds = new LegacyWorlds(Browser.class, Row.class);
            Browser screen = new Browser();
            Row nativeWorld = new Row("Игрок - Остров", "192.0.2.25:51200");
            screen.A.local.add(nativeWorld);
            publish(file, worlds, "\n51234 Дальний мир", 6000);
            publish(file, worlds, "\n51234 [AD]9999[/AD]", 0);
            publish(file, worlds, "\n80 localhost", 0);
            publish(file, worlds, "\n51234 127.0.0.1:1234", 0);
            worlds.tick(screen, MENU);
            assert screen.h.rendered.isEmpty();
            publish(file, worlds, "\n51234 Игрок - Остров\n51235 Дальний мир", 0);
            Browser other = new Browser();
            worlds.tick(other, "other-menu");
            assert other.h.rendered.isEmpty();
            worlds.tick(screen, MENU);
            assert screen.h.rendered.size() == 2;
            assert screen.h.rendered.get(0) == nativeWorld;
            assert screen.h.rendered.get(1).title.equals("Дальний мир");
            assert screen.h.rendered.get(1).address.equals("127.0.0.1:51235");
            assert screen.A.local.size() == 1;
            publish(file, worlds, "", 0);
            Thread.sleep(225);
            worlds.tick(screen, MENU);
            assert screen.h.rendered.equals(screen.A.local);
        } finally {
            Files.deleteIfExists(file);
        }
        System.out.println("PASS private, bounded legacy LAN view with native-world deduplication");
    }
}
