package blockharbor.lan;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.util.Enumeration;
import java.util.Properties;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;
import java.util.jar.JarOutputStream;

/** Standalone JVM test using a miniature local client, never a running game. */
public final class LanHarness {
    public static class World {
        public int port = 51123;
        public boolean published() { return port > 0; }
        public int port() { return port; }
    }

    public static class Client {
        public Player player = new Player();
        public Screen screen = new Title();
        World world;
        public World server() { return world; }
        int ticks;
        public void tick() { ticks++; }
    }

    public static class Player {
        Text last;
        int received;
        public void display(Text text, boolean overlay) {
            if (overlay) throw new AssertionError();
            last = text;
            received++;
        }
    }

    public static class Text {
        String label;
        Style style;
        Text child;
        public static Text literal(String label) { Text result = new Text(); result.label = label; return result; }
        public Text setStyle(Style value) { style = value; return this; }
        public Text append(Text value) { child = value; return this; }
    }

    public static class Suggest {
        final String text;
        public Suggest(String text) { this.text = text; }
    }

    public static class Green {
        public static final Green green = new Green();
    }

    public static class Style {
        public static final Style empty = new Style();
        Suggest action;
        public Suggest getClick() { return action; }
        public Style color(Green green) { return new Style(); }
        public Style underline(Boolean value) { return this; }
        public Style withClick(Suggest value) { action = value; return this; }
    }

    public static class Screen {
        int passthrough;
        public boolean click(Style style) { passthrough++; return false; }
    }
    public static class Title extends Screen {}

    private static byte[] bytes(InputStream in) throws Exception {
        try (InputStream source = in) {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            for (int size; (size = source.read(buffer)) >= 0;) output.write(buffer, 0, size);
            return output.toByteArray();
        }
    }

    private static String hash(Class<?> c) throws Exception {
        String name = "/" + c.getName().replace('.', '/') + ".class";
        return LanSession.hex(MessageDigest.getInstance("SHA-256").digest(bytes(c.getResourceAsStream(name))));
    }

    static void make(Path path, Path base) throws Exception {
        Files.createDirectories(base);
        Properties names = new Properties();
        String[] keys = {"Minecraft","clickOwner","TitleScreen","LocalPlayer","IntegratedServer",
                "Component","textType","Style","ClickEvent","ChatFormatting","Screen","suggestType"};
        Class<?>[] classes = {Client.class,Screen.class,Title.class,Player.class,World.class,Text.class,
                Text.class,Style.class,Suggest.class,Green.class,Screen.class,Suggest.class};
        for (int i = 0; i < keys.length; i++) names.setProperty(keys[i], classes[i].getName());
        for (String key : ("tick click player server port published screen display append setStyle getClick green "
                + "color underline withClick empty literal").split(" ")) names.setProperty(key, key);
        names.setProperty("clickDesc", "(L" + Style.class.getName().replace('.', '/') + ";)Z");
        names.setProperty("MinecraftHash", hash(Client.class));
        names.setProperty("clickOwnerHash", hash(Screen.class));
        try (JarFile input = new JarFile(path.toFile());
             JarOutputStream out = new JarOutputStream(Files.newOutputStream(base.resolve("bh-lan.jar")))) {
            for (Enumeration<JarEntry> entries = input.entries(); entries.hasMoreElements();) {
                JarEntry entry = entries.nextElement();
                out.putNextEntry(new JarEntry(entry.getName()));
                out.write(bytes(input.getInputStream(entry)));
                out.closeEntry();
            }
            out.putNextEntry(new JarEntry("META-INF/lan/0.1.properties"));
            names.store(out, null);
            out.closeEntry();
        }
    }

    static void verify(Path path, Path clients) throws Exception {
        int count = 0;
        try (JarFile input = new JarFile(path.toFile())) {
            for (Enumeration<JarEntry> entries = input.entries(); entries.hasMoreElements();) {
                JarEntry entry = entries.nextElement();
                if (!entry.getName().startsWith("META-INF/lan/")) continue;
                String version = entry.getName().substring("META-INF/lan/".length()).replace(".properties", "");
                Properties names = new Properties();
                try (InputStream source = input.getInputStream(entry)) { names.load(source); }
                if (names.containsKey("loader")) continue;
                LanAgent agent = new LanAgent(clients, names);
                try (JarFile client = new JarFile(clients.resolve(version + ".jar").toFile())) {
                    for (String key : new String[]{"Minecraft", "clickOwner", "IntegratedServer"}) {
                        if (!names.containsKey(key + "Hash")) continue;
                        String name = names.getProperty(key).replace('.', '/');
                        byte[] original = bytes(client.getInputStream(client.getJarEntry(name + ".class")));
                        ClassLoader loader = LanHarness.class.getClassLoader();
                        byte[] changed = agent.transform(loader, name, null, null, original);
                        if (changed == null || changed.length <= original.length) throw new AssertionError(version + "/" + key);
                        original[9] ^= 1;
                        if (agent.transform(loader, name, null, null, original) != null) throw new AssertionError();
                        count++;
                    }
                }
            }
        }
        System.out.println("PASS " + count + " exact client classes + altered-class rejection");
    }

    private interface Condition { boolean test() throws Exception; }
    private static void await(Client client, Condition condition, String step) throws Exception {
        long end = System.nanoTime() + 4_000_000_000L;
        do {
            client.tick();
            if (condition.test()) return;
            Thread.sleep(30);
        } while (System.nanoTime() < end);
        throw new AssertionError(step);
    }

    static String read(Path path) throws Exception {
        return new String(Files.readAllBytes(path), StandardCharsets.US_ASCII);
    }

    public static void main(String[] args) throws Exception {
        if (args[0].equals("make")) { make(Paths.get(args[1]), Paths.get(args[2])); return; }
        if (args[0].equals("verify")) { verify(Paths.get(args[1]), Paths.get(args[2])); return; }
        Path folder = Paths.get(args[0]);
        Path ready = folder.resolve("bh-lan.ready"), title = folder.resolve("bh-lan.title");
        Path state = folder.resolve("bh-lan.state"), offline = folder.resolve("bh-lan.offline");
        Path world = folder.resolve("bh-lan.world"), invite = folder.resolve("bh-lan.invite");
        Client client = new Client();
        await(client, () -> Files.exists(ready) && Files.exists(title), "ready/title");
        client.screen = new Screen();
        await(client, () -> !Files.exists(title), "left title");
        assert !Files.exists(world);
        client.world = new World();
        await(client, () -> Files.exists(world), "published");
        String first = read(world);
        assert first.matches("51123 [0-9a-f]{32}");
        Files.write(state, ("51122 " + first.substring(6) + " en").getBytes(StandardCharsets.US_ASCII));
        Files.write(offline, (first + " ru").getBytes(StandardCharsets.US_ASCII));
        await(client, () -> client.player.received == 1, "offline");
        assert client.player.last.label.contains("Нет связи со Steam.") && client.player.last.child == null;
        assert client.player.last.label.contains("повторит попытку автоматически");
        Files.delete(offline);
        Files.write(state, (first + " ru").getBytes(StandardCharsets.US_ASCII));
        await(client, () -> client.player.received == 2, "online");
        Text text = client.player.last;
        assert text.label.contains("51123") && text.child.label.equals("[Пригласить друзей Steam]");
        assert text.child.style.action.text.isEmpty();
        assert !client.screen.click(new Style().withClick(new Suggest("")));
        assert client.screen.passthrough == 1 && !Files.exists(invite);
        assert client.screen.click(text.child.style) && client.screen.passthrough == 1;
        await(client, () -> client.player.received == 3, "offer backup");
        Text backup = client.player.last;
        assert backup.child.label.equals("[Список BlockHarbor]") && !Files.exists(invite);
        assert client.screen.click(text.child.style);
        Thread.sleep(300);
        client.tick();
        assert client.player.received == 3 && !Files.exists(invite);
        assert client.screen.click(backup.child.style);
        await(client, () -> Files.exists(invite) && Files.size(invite) == 32, "invite");
        assert read(invite).equals(first.substring(6));
        Files.delete(invite);
        Files.delete(state);
        assert client.screen.click(text.child.style);
        Thread.sleep(300);
        client.tick();
        assert !Files.exists(invite);

        // No raw or unrecognised strings are accepted as reason codes.
        for (String malformed : new String[]{"ru call-me", "ru disconnected\n", "en helper-busy extra",
                "ru login-required " + first, "de helper-missing", "ru "}) {
            Files.write(offline, (first + " " + malformed).getBytes(StandardCharsets.US_ASCII));
            Thread.sleep(250);
            client.tick();
            assert client.player.received == 3 : malformed;
        }
        String[][] failures = {
                {"ru login-required", "Войди в Steam."},
                {"en steam-client-not-running", "cannot detect the Steam client"},
                {"ru initialization-failed", "Не удалось установить соединение со Steam."},
                {"en helper-missing", "connector is missing"},
                {"ru integrity-error", "не прошёл проверку"},
                {"en disconnected", "connection was lost"},
                {"ru helper-busy", "занят"},
                {"en unsupported-platform", "unavailable on this platform"}
        };
        for (String[] failure : failures) {
            int before = client.player.received;
            Style stale = client.player.last.child.style;
            Files.deleteIfExists(state);
            Files.write(offline, (first + " " + failure[0]).getBytes(StandardCharsets.US_ASCII));
            await(client, () -> client.player.received == before + 1, failure[0]);
            String message = client.player.last.label;
            assert client.player.last.child == null && message.contains(failure[1]) : message;
            assert message.contains(failure[0].startsWith("ru ") ? "в локальной сети" : "LAN only");
            assert message.contains(failure[0].startsWith("ru ") ? "автоматически" : "automatically");
            assert !client.screen.click(stale);
            // Retries, even with a changing reason, must not flood chat.
            Files.write(offline, (first + " ru disconnected").getBytes(StandardCharsets.US_ASCII));
            Thread.sleep(275);
            client.tick();
            assert client.player.received == before + 1 && !Files.exists(invite);
            Files.delete(offline);
            Files.write(state, (first + " en").getBytes(StandardCharsets.US_ASCII));
            await(client, () -> client.player.received == before + 2, "recovered");
            assert client.player.last.child.label.equals("[Invite Steam friends]");
            assert !client.screen.click(stale) && !Files.exists(invite);
        }
        Text recovered = client.player.last;
        assert !client.screen.click(backup.child.style);
        assert client.screen.click(recovered.child.style);
        await(client, () -> client.player.last != recovered, "offer manual roster");
        assert client.player.last.child.label.equals("[BlockHarbor friends]") && !Files.exists(invite);
        assert client.screen.click(client.player.last.child.style);
        await(client, () -> Files.exists(invite) && Files.size(invite) == 32, "fresh click");
        assert read(invite).equals(first.substring(6));
        Files.delete(invite);
        client.world = new World();
        await(client, () -> !read(world).equals(first), "same-port renewal");
        assert !client.screen.click(recovered.child.style);
        assert !Files.exists(invite);
        client.world = null;
        await(client, () -> !Files.exists(world), "closed world");
        assert client.ticks > 2;
        System.out.println("PASS title, LAN, 8 reasons, legacy status, malformed input, recovery, stale clicks, reusing port");
    }
}
