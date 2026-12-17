package blockharbor.lan;

import java.io.IOException;
import java.io.InputStream;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Per-client handoff from a verified Steam acceptance to Minecraft's own connection screen. */
final class GuestJoin {
    private static final String LOOPBACK = "127.0.0.1";
    private static final MethodHandles.Lookup PUBLIC = MethodHandles.publicLookup();
    private static final Pattern RECORD = Pattern.compile("([0-9a-f]{32}) ([1-9][0-9]{3,4}) ([0-9]{13}) ([0-9a-f]{64})");

    private static final class Menu {
        final Object screen;
        final String nonce;
        Menu(Object screen, SecureRandom random) {
            this.screen = screen;
            byte[] data = new byte[16];
            random.nextBytes(data);
            nonce = LanSession.hex(data);
        }
    }

    private final SecretKeySpec secret;
    private final Class<?> browser;
    private final LegacyWorlds worlds;
    private final MethodHandle level, allowed;
    private final Properties names;
    private final ClassLoader loader;
    private volatile Menu menu;
    private final AtomicReference<Attempt> accepted = new AtomicReference<>();

    private static final class Attempt {
        final Menu source;
        final int port;
        final long timestamp;
        Attempt(Menu source, int port, long timestamp) {
            this.source = source;
            this.port = port;
            this.timestamp = timestamp;
        }
        boolean fresh() {
            long age = System.currentTimeMillis() - timestamp;
            return age >= -1000 && age < 4000;
        }
    }

    static GuestJoin create(Properties names, ClassLoader loader) {
        try {
            String key = System.getenv("BLOCKHARBOR_LAN_KEY");
            if (key != null && key.matches("[a-f0-9]{64}") && names.containsKey("joinMode"))
                return new GuestJoin(names, loader, key);
        } catch (ReflectiveOperationException | LinkageError | RuntimeException ignored) {
            // A modded client can replace the vanilla browser. Preserve chat and manual LAN.
        }
        return null;
    }

    GuestJoin(Properties names, ClassLoader loader, String key) throws ReflectiveOperationException {
        this.names = names;
        this.loader = loader;
        byte[] bytes = new byte[32];
        for (int i = 0; i < bytes.length; i++)
            bytes[i] = (byte) Integer.parseInt(key.substring(i * 2, i * 2 + 2), 16);
        secret = new SecretKeySpec(bytes, "HmacSHA256");
        browser = type("JoinScreen");
        worlds = LegacyWorlds.create(browser, type("Minecraft"));
        level = PUBLIC.findGetter(type("Minecraft"), names.getProperty("levelField"), type("levelType"));
        allowed = names.containsKey("allowsMultiplayer") ? PUBLIC.findVirtual(type("Minecraft"),
                names.getProperty("allowsMultiplayer"), MethodType.methodType(boolean.class)) : null;
    }

    private Class<?> type(String name) throws ClassNotFoundException {
        return Class.forName(names.getProperty(name), false, loader);
    }

    String nonce() {
        Menu visible = menu;
        return visible == null ? null : visible.nonce;
    }

    // Only the file worker reads requests. Ignore stale, partial or malformed records.
    void read(Path path) throws IOException {
        Menu current = menu;
        if (worlds != null && current != null && browser.isInstance(current.screen))
            worlds.read(path.resolveSibling("bh-lan.worlds"), current.nonce, secret);
        if (current == null || !Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) return;
        byte[] data = new byte[120];
        int count = 0;
        try (InputStream in = Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS)) {
            while (count < data.length) {
                int n = in.read(data, count, data.length - count);
                if (n < 0) break;
                count += n;
            }
        }
        Files.deleteIfExists(path);
        if (count == data.length) return;
        Matcher match = RECORD.matcher(new String(data, 0, count, StandardCharsets.US_ASCII));
        if (!match.matches() || !current.nonce.equals(match.group(1))) return;
        int port = Integer.parseInt(match.group(2));
        if (port < 1024 || port > 65535) return;
        Attempt command = new Attempt(current, port, Long.parseLong(match.group(3)));
        if (!command.fresh()) return;
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(secret);
            mac.update(data, 0, count - 65);
            byte[] expected = LanSession.hex(mac.doFinal()).getBytes(StandardCharsets.US_ASCII);
            if (MessageDigest.isEqual(expected, Arrays.copyOfRange(data, count - 64, count)) && menu == current)
                accepted.compareAndSet(null, command);
        } catch (GeneralSecurityException ignored) {
            // Never downgrade to an unsigned local request.
        }
    }

    // Called only on the Minecraft thread. Do not disconnect an active player or
    // dismiss arbitrary UI. Changing screen invalidates even a correctly signed request.
    void tick(Object client, Object screen, boolean title, SecureRandom random) {
        Attempt attempt = accepted.getAndSet(null);
        try {
            if (screen == null || (!title && !browser.isInstance(screen)) || level.invoke(client) != null
                    || (allowed != null && !(boolean) allowed.invoke(client))) {
                menu = null;
                return;
            }
            if (menu == null || menu.screen != screen) {
                menu = new Menu(screen, random);
                return;
            }
            if (worlds != null && !title) worlds.tick(screen, menu.nonce);
            if (attempt == null || attempt.source != menu || !attempt.fresh()) return;
            menu = null;
            connect(client, screen, attempt.port);
        } catch (Throwable failure) {
            if (failure instanceof VirtualMachineError) throw (VirtualMachineError) failure;
            if (failure instanceof ThreadDeath) throw (ThreadDeath) failure;
            menu = null;
        }
    }

    private void connect(Object client, Object parent, int port) throws Throwable {
        String mode = names.getProperty("joinMode");
        Class<?> game = type("Minecraft"), screen = type("Screen"), connecting = type("ConnectScreen");
        if (mode.equals("constructor") || mode.equals("legacy")) {
            MethodHandle show = PUBLIC.findVirtual(game, names.getProperty("setScreen"),
                    MethodType.methodType(void.class, screen));
            Object dialog;
            if (mode.equals("legacy")) {
                MethodHandle create = PUBLIC.findConstructor(connecting,
                        MethodType.methodType(void.class, game, String.class, int.class));
                dialog = create.invoke(client, LOOPBACK, port);
            } else if (names.containsKey("ServerData")) {
                // Use the same LAN entry as Minecraft's multiplayer browser.
                // The raw host/port overload drops the current server in 1.16.2.
                Class<?> data = type("ServerData");
                Object entry = PUBLIC.findConstructor(data, MethodType.methodType(void.class, String.class,
                        String.class, boolean.class)).invoke("Steam", LOOPBACK + ":" + port, true);
                MethodHandle create = PUBLIC.findConstructor(connecting,
                        MethodType.methodType(void.class, screen, game, data));
                dialog = create.invoke(parent, client, entry);
            } else {
                MethodHandle create = PUBLIC.findConstructor(connecting,
                        MethodType.methodType(void.class, screen, game, String.class, int.class));
                dialog = create.invoke(parent, client, LOOPBACK, port);
            }
            show.invoke(client, dialog);
            return;
        }
        String endpoint = LOOPBACK + ":" + port;
        Class<?> address = type("ServerAddress"), data = type("ServerData");
        Object target = PUBLIC.findStatic(address, names.getProperty("parseString"),
                MethodType.methodType(address, String.class)).invoke(endpoint);
        Object server;
        if (names.containsKey("ServerType")) {
            Class<?> kind = type("ServerType");
            Object lan = PUBLIC.findStaticGetter(kind, names.getProperty("lanType"), kind).invoke();
            server = PUBLIC.findConstructor(data, MethodType.methodType(void.class, String.class,
                    String.class, kind)).invoke("Steam", endpoint, lan);
        } else {
            server = PUBLIC.findConstructor(data, MethodType.methodType(void.class, String.class,
                    String.class, boolean.class)).invoke("Steam", endpoint, true);
        }
        MethodType signature = MethodType.methodType(void.class, screen, game, address, data);
        if (mode.equals("static5") || mode.equals("static6")) signature = signature.appendParameterTypes(boolean.class);
        if (mode.equals("static6")) signature = signature.appendParameterTypes(type("TransferState"));
        MethodHandle start = PUBLIC.findStatic(connecting, names.getProperty("startConnecting"), signature);
        switch (mode) {
            case "static4": start.invoke(parent, client, target, server); break;
            case "static5": start.invoke(parent, client, target, server, false); break;
            case "static6": start.invoke(parent, client, target, server, false, (Object) null); break;
            default: throw new IllegalArgumentException("Unexpected connection binding");
        }
    }
}
