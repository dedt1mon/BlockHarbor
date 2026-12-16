package blockharbor.lan;

import blockharbor.lan.ClientBindings.Problem;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.security.SecureRandom;
import java.util.concurrent.atomic.AtomicReference;

/** Local, per-process file exchange. No IO or network work on the render thread. */
final class LanSession implements Runnable {
    private static final long SECOND = 1_000_000_000L;
    private static final class World {
        final Object server;
        final int port;
        final String token;
        World(Object server, int port, String token) {
            this.server = server;
            this.port = port;
            this.token = token;
        }
    }
    private static final class Notice {
        final World world;
        final boolean russian;
        final Problem problem;
        Notice(World world, boolean russian, Problem problem) {
            this.world = world;
            this.russian = russian;
            this.problem = problem;
        }
        boolean online() { return problem == null; }
    }

    private final Path base;
    private final ClientBindings api;
    private final Thread thread;
    private final GameOverlay overlay;
    private final SecureRandom random = new SecureRandom();
    private final AtomicReference<Notice> request = new AtomicReference<>();
    private volatile boolean stopped, onTitle;
    private volatile long heartbeat;
    private volatile World current;
    private volatile Notice notice;
    // Only the game thread touches these fields.
    private Object event, backupEvent;
    private Notice displayed, requested;
    private boolean keyHeld, backupHeld, backupOffered, wantsOverlay;

    LanSession(Path base, ClientBindings api, GameOverlay overlay) {
        this.overlay = overlay;
        this.base = base;
        this.api = api;
        thread = new Thread(this, "BlockHarbor-LAN");
        thread.setDaemon(true);
    }

    void start() { thread.start(); }
    void stop() { stopped = true; thread.interrupt(); }

    static String hex(byte[] bytes) {
        StringBuilder result = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) {
            result.append(Character.forDigit((value >> 4) & 15, 16));
            result.append(Character.forDigit(value & 15, 16));
        }
        return result.toString();
    }

    void tick(Object client) throws Throwable {
        Object server = api.server.invoke(client);
        int port = api.publishedPort(server);
        if (port < 1 || port > 65535) port = 0;
        World old = current;
        if (old == null ? port != 0 : server != old.server || port != old.port) {
            event = backupEvent = null;
            backupOffered = wantsOverlay = false;
            requested = null;
            displayed = null;
            if (port > 0) {
                byte[] token = new byte[16];
                random.nextBytes(token);
                current = new World(server, port, hex(token));
            } else current = null;
        }
        Object screen = server == null ? api.currentScreen(client) : null;
        onTitle = api.title(screen);
        if (api.guest != null) api.guest.tick(client, screen, onTitle, random);
        heartbeat = System.nanoTime();
        Notice pending = notice;
        boolean ready = pending != null && pending == displayed && pending.online() && pending.world == current;
        if (!ready || requested != pending) {
            overlay.cancel();
            requested = null;
        }
        boolean pressed = ready && api.inviteKey(client, false);
        boolean backup = ready && backupOffered && api.inviteKey(client, true);
        if (backup && !backupHeld) request.compareAndSet(null, pending);
        boolean open = ready && (wantsOverlay || (pressed && !keyHeld));
        keyHeld = pressed;
        backupHeld = backup;
        wantsOverlay = false;
        if (open) requested = pending;
        if (overlay.tick(open) && ready && requested == pending && !backupOffered) {
            Object player = api.player(client);
            if (player != null) {
                backupEvent = api.showBackup(player, pending.russian);
                backupOffered = true;
            }
        }
        if (pending == null || pending.world != current || pending == displayed) return;
        Object player = api.player(client);
        if (player != null) {
            event = api.show(player, port, pending.russian, pending.problem);
            backupEvent = requested = null;
            backupOffered = false;
            displayed = pending;
        }
    }

    boolean click(Object value) throws Throwable {
        if (event == null) return false;
        Object clicked = api.event(value);
        if (clicked == null || (clicked != event && clicked != backupEvent)) return false;
        Notice shown = notice;
        World active = current;
        if (active != null && shown != null && shown == displayed && shown.online() && shown.world == active
                && api.publishedPort(active.server) == active.port) {
            if (clicked == event) wantsOverlay = true;
            else request.compareAndSet(null, shown);
        }
        return true;
    }

    private Path file(String suffix) { return base.resolve("bh-lan." + suffix); }

    private boolean local() throws IOException {
        return base.equals(base.toRealPath()) && !Files.isSymbolicLink(base);
    }

    private void remove(String suffix) throws IOException {
        Path dest = file(suffix);
        if (Files.isRegularFile(dest, LinkOption.NOFOLLOW_LINKS)) Files.deleteIfExists(dest);
    }

    private void replace(String suffix, String data) throws IOException {
        Path temp = Files.createTempFile(base, "bh-lan-", ".tmp");
        try {
            Files.write(temp, data.getBytes(StandardCharsets.US_ASCII), StandardOpenOption.WRITE,
                    StandardOpenOption.TRUNCATE_EXISTING, LinkOption.NOFOLLOW_LINKS);
            Path target = file(suffix);
            if (Files.isSymbolicLink(target)) throw new IOException();
            Files.move(temp, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(temp);
        }
    }

    private Notice read(World world, boolean online) {
        Path path = file(online ? "state" : "offline");
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) return null;
        try (InputStream in = Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS)) {
            byte[] bytes = new byte[80];
            int count = 0;
            while (count < bytes.length) {
                int n = in.read(bytes, count, bytes.length - count);
                if (n < 0) break;
                count += n;
            }
            if (count == bytes.length) return null;
            String value = new String(bytes, 0, count, StandardCharsets.US_ASCII);
            String prefix = world.port + " " + world.token + " ";
            if (!value.startsWith(prefix)) return null;
            String tail = value.substring(prefix.length());
            boolean russian = tail.startsWith("ru");
            if (!russian && !tail.startsWith("en")) return null;
            if (tail.length() == 2) return new Notice(world, russian, online ? null : Problem.UNKNOWN);
            if (online || tail.length() < 4 || tail.charAt(2) != ' ') return null;
            Problem problem = Problem.forCode(tail.substring(3));
            if (problem != null) return new Notice(world, russian, problem);
        } catch (IOException ignored) { /* concurrent replacement, recover on next poll */ }
        return null;
    }

    @Override
    public void run() {
        World previous = null;
        Notice phase = null;
        boolean hadTitle = false, initialized = false;
        long last = 0, lastMenu = 0;
        String previousMenu = null;
        try {
            while (!stopped) {
                try {
                    if (!local()) return;
                    if (!initialized) {
                        replace("ready", "");
                        initialized = true;
                    }
                    long now = System.nanoTime();
                    boolean live = now - heartbeat < 5 * SECOND;
                    World world = live ? current : null;
                    boolean title = live && world == null && onTitle;
                    if (world != previous || title != hadTitle || now - last >= SECOND * 3 / 2) {
                        if (hadTitle && !title) remove("title");
                        if (previous != null && previous != world) remove("world");
                        if (world != null) replace("world", world.port + " " + world.token);
                        else if (title) replace("title", "");
                        hadTitle = title;
                        previous = world;
                        last = now;
                    }
                    if (api.guest != null) {
                        String menu = live && world == null ? api.guest.nonce() : null;
                        if (menu != previousMenu || menu != null && now - lastMenu >= SECOND * 3 / 2) {
                            if (menu != null) replace("menu", menu);
                            else remove("menu");
                            previousMenu = menu;
                            lastMenu = now;
                        }
                        if (menu != null) api.guest.read(file("join"));
                    }
                    Notice response = world == null ? null : read(world, true);
                    if (world != null && response == null) response = read(world, false);
                    // Keep one event per online/offline transition, including when
                    // retries report different errors. A transient missing file
                    // blocks clicks without spamming the chat when it reappears.
                    if (phase != null && phase.world != world) phase = null;
                    if (response != null && (phase == null || phase.online() != response.online())) phase = response;
                    notice = response == null ? null : phase;
                    Notice clicked = request.getAndSet(null);
                    if (clicked != null && clicked == notice && clicked.online() && clicked.world == current) {
                        Files.write(file("invite"), clicked.world.token.getBytes(StandardCharsets.US_ASCII),
                                StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
                    }
                } catch (IOException ignored) { /* transient Windows sharing violation */ }
                Thread.sleep(200);
            }
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
        } finally {
            notice = null;
            try {
                if (local()) {
                    remove("title");
                    remove("world");
                    remove("ready");
                    remove("menu");
                    remove("join");
                }
            } catch (IOException ignored) { /* the launcher expires each lease separately */ }
        }
    }
}
