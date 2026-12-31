package org.blockharbor.widget;

import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.LinkedHashSet;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicLong;

/** Native LAN menu action for one explicitly accepted Steam invitation.
 * The game sees only a fresh nonce and a launcher-owned loopback port.
 * Never replace an open world, a connection in progress, or a custom menu.
 */
final class LiveJoin {
    private static final String HOST = "127.0.0.1";
    private static final String TITLE = "BlockHarbor · Steam";
    private static final String MC = "net.minecraft.client.";
    private static final String GUI = MC + "gui.screens.";
    private static final String FAB = "net.minecraft.class_";
    private final Path folder, ready;
    private final Object client;
    private final Field level, screen;
    private final Method gui, schedule, overlay, loaded;
    private final Class<?> base, connector, data;
    private final String[] menu;
    // Minecraft can discard queued callbacks while clearing a level.
    // Positive tickets are pending, negative tickets executing on the
    // game thread. A late callback must never consume a new invitation.
    private final AtomicLong queued = new AtomicLong();
    private volatile boolean disabled, available;
    // The longest valid request lives 45 s. With a 200 ms tick, at
    // most 225 distinct signals can be observed during that window.
    private final LinkedHashSet<String> used = new LinkedHashSet<>();

    static void start(Thread launch, String version, String directory) {
        Thread helper = new Thread(() -> {
            try {
                Path folder = Paths.get(directory);
                String[] vanilla = null;
                boolean legacy112 = "1.12.2".equals(version);
                boolean old = version.startsWith("1.8") || legacy112;
                if (legacy112)
                    vanilla = new String[]{version, "bib", "z", "-", "blk"};
                else if (version.startsWith("1."))
                    vanilla = ChatButton.vanilla(old ? "legacy.tsv" : "screen.tsv", version);
                // Wait for a real Minecraft frame. Loading classes during
                // bootstrap can select the wrong loader or initialize mods early.
                while (Files.isDirectory(folder, LinkOption.NOFOLLOW_LINKS)) {
                    Thread.sleep(250);
                    String type = vanilla == null ? MC + "Minecraft" : vanilla[1];
                    for (StackTraceElement frame : launch.getStackTrace()) {
                        String name = frame.getClassName();
                        if (!type.equals(name) && !(vanilla == null && name.equals(FAB+"310"))) continue;
                        ClassLoader loader = launch.getContextClassLoader();
                        if (loader == null) loader = LiveJoin.class.getClassLoader();
                        Class<?> game = loader.loadClass(name);
                        if (vanilla == null && !name.equals(FAB+"310")) {
                            try { game.getMethod("getInstance"); type = "official"; }
                            catch (NoSuchMethodException e) { type = "srg"; }
                        } else if (vanilla == null) {
                            type = "intermediary";
                        }
                        String[] binding = vanilla == null ? named(type) : vanilla;
                        Object instance = game.getMethod(binding[2]).invoke(null);
                        if (instance == null) break;
                        new LiveJoin(folder, game, instance, binding, old).poll();
                        return;
                    }
                }
            } catch (Exception | LinkageError e) {
                unavailable();
            }
        }, "BlockHarbor LAN invitation");
        helper.setDaemon(true);
        helper.start();
    }

    private static void unavailable() {
        System.err.println("[BlockHarbor] Automatic join unavailable. Use Multiplayer.");
    }

    private static String[] named(String namespace) {
        switch (namespace) {
            case "intermediary":
                return new String[]{namespace, FAB+"310", "method_1551", "-", "field_1755", FAB+"437"};
            case "srg":
                return new String[]{namespace, MC+"Minecraft", "m_91087_", "-", "f_91080_", GUI+"Screen"};
            default:
                return new String[]{namespace, MC+"Minecraft", "getInstance", "-", "screen", GUI+"Screen"};
        }
    }

    // level, setScreen (pre-1.17), title, multiplayer, disconnected,
    // connection screen and ServerData, in the running namespace.
    private static String[] menus(String version) throws IOException {
        switch (version) {
            case "official":
            case "srg":
                return new String[]{version, version.equals("srg") ? "f_91073_" : "level", "-",
                    GUI+"TitleScreen", GUI+"multiplayer.JoinMultiplayerScreen", GUI+"DisconnectedScreen",
                    GUI+"ConnectScreen", MC+"multiplayer.ServerData",
                    version.equals("srg") ? "m_91265_" : "getOverlay",
                    version.equals("srg") ? "-" : "isGameLoadFinished"};
            case "intermediary":
                return new String[]{version, "field_1687", "-", FAB+"442", FAB+"500", FAB+"419", FAB+"412", FAB+"642",
                    "method_18506", "method_53466"};
            case "1.12.2": return new String[]{version,"f","a","blr","bnf","bky","bkr","bse"};
            case "1.8": return new String[]{version,"f","a","bxq","bzp","bwx","bwb","cew"};
            case "1.8.1": return new String[]{version,"f","a","bxp","bzo","bww","bvz","cev"};
            case "1.8.2":
            case "1.8.3": return new String[]{version,"f","a","ayb","azi","axi","axa","bdf"};
            default:
                if (version.startsWith("1.8."))
                    return new String[]{version,"f","a","aya","azh","axh","awz","bde"};
                return ChatButton.vanilla("join.tsv", version);
        }
    }

    private LiveJoin(Path folder, Class<?> game, Object client, String[] binding, boolean old)
            throws ReflectiveOperationException, IOException {
        this.folder = folder;
        ready = folder.resolve("join-ready");
        this.client = client;
        menu = menus(binding[0]);
        ClassLoader loader = game.getClassLoader();
        level = game.getField(menu[1]);
        // The initial title is assigned before Minecraft loads its textures.
        // Its loading screen lives in a separate overlay, including on reload.
        overlay = old ? null : game.getMethod(menu[8]);
        Method finished = null;
        if (!old && !menu[9].equals("-")) {
            try { finished = game.getMethod(menu[9]); }
            catch (NoSuchMethodException ignored) {
                // One runtime namespace covers clients before and after 1.20.2.
            }
        }
        loaded = finished;
        schedule = old ? game.getMethod("a", Runnable.class) : null;
        Field page;
        Method read = null;
        try {
            page = game.getField(old ? "m" : binding[4]);
        } catch (NoSuchFieldException e) {
            page = game.getField("gui");
            read = page.getType().getMethod("screen");
        }
        screen = page;
        gui = read;
        base = loader.loadClass(binding[old ? 4 : 5]);
        connector = loader.loadClass(menu[6]);
        data = loader.loadClass(menu[7]);
    }

    private void poll() throws Exception {
        long next = 0;
        int waiting = 0;
        try {
            while (!disabled && Files.isDirectory(folder, LinkOption.NOFOLLOW_LINKS)) {
                long previous = queued.get();
                long ticket = ++next;
                if ((previous == 0 || (previous > 0 && ++waiting >= 6))
                        && queued.compareAndSet(previous, ticket)) {
                    waiting = 0;
                    // All idle file polling stays off the render thread.
                    // A fresh command is rechecked in the client callback.
                    Path file = folder.resolve("join");
                    String intent = available && Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)
                            ? request(file) : "";
                    Runnable task = () -> {
                        if (!queued.compareAndSet(ticket, -ticket)) return;
                        try { update(file, intent); }
                        catch (Exception | LinkageError e) { disabled = true; unavailable(); }
                        finally { queued.set(0); }
                    };
                    if (schedule != null) schedule.invoke(client, task);
                    else ((Executor) client).execute(task);
                }
                Thread.sleep(200);
            }
        } finally {
            Files.deleteIfExists(ready);
        }
    }

    private static String request(Path file) {
        try {
            BasicFileAttributes attrs = Files.readAttributes(
                file, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            long age = System.currentTimeMillis() - attrs.lastModifiedTime().toMillis();
            if (!attrs.isRegularFile() || attrs.size() < 37 || attrs.size() > 38 || age < 0 || age > 45000) return "";
            try (InputStream input = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
                byte[] bytes = new byte[39];
                int n = 0;
                while (n < bytes.length) {
                    int count = input.read(bytes, n, bytes.length - n);
                    if (count <= 0) break;
                    n += count;
                }
                if (n != attrs.size()) return "";
                String body = new String(bytes, 0, n, StandardCharsets.US_ASCII);
                if (!body.matches("[0-9a-f]{32}:[1-9][0-9]{3,4}")) return "";
                int port = Integer.parseInt(body.substring(33));
                return port >= 1024 && port <= 65535 ? body : "";
            }
        } catch (IOException ignored) { return ""; }
    }

    // Runs exclusively on Minecraft's own UI thread. Recheck at dispatch,
    // including when a queued frame spent time behind the loading screen.
    private void update(Path file, String intent) throws Exception {
        Object page = screen.get(client);
        if (gui != null) page = gui.invoke(page);
        String name = page == null ? "" : page.getClass().getName();
        if (level.get(client) != null || (overlay != null && overlay.invoke(client) != null)
                || (loaded != null && !Boolean.TRUE.equals(loaded.invoke(client)))
                || !(menu[3].equals(name) || menu[4].equals(name) || menu[5].equals(name))) {
            if (available) {
                available = false;
                Files.deleteIfExists(ready);
                consume(request(file));
            }
            return;
        }
        if (!available) {
            Files.createFile(ready);
            available = true;
        }
        if (!consume(intent)) return;
        int port = Integer.parseInt(intent.substring(33));
        Object server = server(port);
        if (!intent.equals(request(file))) return;
        available = false;
        Files.deleteIfExists(ready);
        connect(page, port, server);
    }

    private boolean consume(String intent) {
        if (intent.isEmpty() || !used.add(intent.substring(0, 32))) return false;
        if (used.size() > 256) used.remove(used.iterator().next());
        return true;
    }

    private Object server(int port) throws ReflectiveOperationException {
        // Native LAN entries use boolean true in older clients and the LAN
        // enum on newer ones. Never substitute a public server or Realms.
        for (Constructor<?> create : data.getConstructors()) {
            Class<?>[] args = create.getParameterTypes();
            if (args.length != 3 || args[0] != String.class || args[1] != String.class) continue;
            Object lan = null;
            if (args[2] == boolean.class) lan = Boolean.TRUE;
            else if (args[2].isEnum()) {
                for (Object value : args[2].getEnumConstants())
                    if ("LAN".equals(((Enum<?>) value).name())) lan = value;
            }
            if (lan != null) return create.newInstance(TITLE, HOST+":"+port, lan);
        }
        throw new NoSuchMethodException();
    }

    private void connect(Object parent, int port, Object server) throws ReflectiveOperationException {
        for (Method start : connector.getDeclaredMethods()) {
            Class<?>[] p = start.getParameterTypes();
            if (!Modifier.isPublic(start.getModifiers()) || !Modifier.isStatic(start.getModifiers())
                    || start.getReturnType() != void.class || p.length < 4 || p.length > 6
                    || p[0] != base || !p[1].isInstance(client) || p[3] != data
                    || (p.length >= 5 && p[4] != boolean.class) || (p.length == 6 && p[5].isPrimitive())) continue;
            Object address = p[2].getConstructor(String.class, int.class).newInstance(HOST, port);
            Object[] args = {parent, client, address, server, Boolean.FALSE, null};
            start.invoke(null, java.util.Arrays.copyOf(args, p.length));
            return;
        }
        // Through 1.16 the native connection begins in the screen constructor.
        Method open = client.getClass().getMethod(menu[2], base);
        Object page = connector.getConstructor(base, client.getClass(), data).newInstance(parent, client, server);
        open.invoke(client, page);
    }
}
