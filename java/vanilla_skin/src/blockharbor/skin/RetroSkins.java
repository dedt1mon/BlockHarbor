package blockharbor.skin;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * Optional E4Steam Retro 0.3.2 addon. Observes the mod's own class loader,
 * never rewrites the mod or Minecraft and never delays TCP or Steam login.
 * No URL, path, avatar or account credentials are accepted from the wire.
 */
final class RetroSkins implements ClassFileTransformer {
    private static final String NS = "link.e4steam.steam.";
    private static final String HOOKS = "link/e4steam/steam/SteamAddonHooks";
    private static final String PIN = "a8340150eae3529e1090ca4502afdf763101452b6189038daa4ec3856594f5b0";
    private static final byte[] MAGIC = {'B','H','S','K',1};
    private static final int EMPTY = 17, FULL = EMPTY + 64 * 64 * 4;
    private static final int HEADER = MAGIC.length + 16;

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> previous,
                            ProtectionDomain domain, byte[] bytes) {
        if (loader == null || !HOOKS.equals(name) || previous != null) return null;
        // Do not load siblings from inside a class definition / Forge remapper.
        Thread worker = new Thread(() -> {
            try {
                if (!PIN.equals(SkinAgent.sha256(bytes))) {
                    // LaunchWrapper can remap class metadata before definition.
                    try (InputStream raw = loader.getResourceAsStream(HOOKS + ".class")) {
                        if (raw == null || !PIN.equals(SkinAgent.sha256(read(raw, 65536)))) return;
                    }
                }
                Class<?> hooks = Class.forName(NS + "SteamAddonHooks", true, loader);
                if (hooks.getClassLoader() != loader) return;
                Class<?> api = loader.loadClass(NS + "SteamAddonHooks$Delegate");
                Object proxy = Proxy.newProxyInstance(loader, new Class<?>[]{api}, new Addon(loader));
                // install is compare-and-set. Never replace an existing addon.
                hooks.getMethod("install", api).invoke(null, proxy);
            } catch (Exception | LinkageError ignored) {
                // A missing optional API leaves ordinary Steam play untouched.
            }
        }, "BlockHarbor-Retro-Skins");
        worker.setDaemon(true);
        worker.start();
        return null;
    }

    private static byte[] read(InputStream in, int max) throws Exception {
        ByteArrayOutputStream result = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        for (int n; (n = in.read(buf)) >= 0;) {
            if (n == 0 || result.size() + n > max) throw new java.io.IOException();
            result.write(buf, 0, n);
        }
        return result.toByteArray();
    }

    static boolean matches(UUID id, String name) {
        if (!name.matches("[A-Za-z0-9_]{3,16}")) return false;
        try (InputStream stream = Files.newInputStream(SkinAgent.directory().resolve(
                "bh-retro-" + id + ".name"), LinkOption.NOFOLLOW_LINKS)) {
            return name.equals(new String(read(stream, 16), java.nio.charset.StandardCharsets.US_ASCII));
        } catch (Exception ignored) {
            return false;
        }
    }

    private static Method method(Class<?> owner, String name, Class<?>... args) throws Exception {
        Method member = owner.getDeclaredMethod(name, args);
        member.setAccessible(true);
        return member;
    }

    private static final class Session {
        final byte[] challenge = Arrays.copyOf(MAGIC, HEADER);
        final String suffix;
        boolean requested, received;
        volatile boolean closed;
        Session(UUID peer) {
            UUID ticket = UUID.randomUUID();
            java.nio.ByteBuffer.wrap(challenge, MAGIC.length, 16)
                .putLong(ticket.getMostSignificantBits()).putLong(ticket.getLeastSignificantBits());
            suffix = "-" + peer.toString().replace("-", "") + "-" + ticket.toString().replace("-", "");
        }
    }

    private static final class Addon implements InvocationHandler {
        final Method runtime, sendHello, sendData, hello, data, remote, identity, id, dedicated;
        final Path mail;
        final Map<Object, Session> sessions = new IdentityHashMap<>();
        final ScheduledThreadPoolExecutor io = new ScheduledThreadPoolExecutor(1, task -> {
            Thread thread = new Thread(task, "BlockHarbor-Retro-Appearance");
            thread.setDaemon(true);
            return thread;
        });

        Addon(ClassLoader loader) throws Exception {
            Class<?> bridge = loader.loadClass(NS + "SteamConnectionBridge");
            Class<?> core = loader.loadClass(NS + "SteamRuntime");
            Class<?> protocol = loader.loadClass(NS + "SteamProtocol");
            runtime = method(core, "get");
            sendHello = method(core, "sendAddonHello", bridge, byte[].class);
            sendData = method(core, "sendAddonFrame", bridge, byte[].class, boolean.class);
            hello = method(protocol, "encodeAddonHello", int.class, byte[].class);
            data = method(protocol, "encodeAddonData", int.class, byte[].class);
            remote = method(bridge, "remoteSteamId");
            identity = method(loader.loadClass(NS + "SteamMinecraftIdentity"), "uuid", long.class);
            id = method(bridge, "connectionId");
            dedicated = method(bridge, "dedicatedSessionGeneration");
            mail = SkinAgent.directory().resolve("bh-retro");
            if (!Files.isDirectory(mail, LinkOption.NOFOLLOW_LINKS)) throw new java.io.IOException();
        }

        @Override public Object invoke(Object proxy, Method op, Object[] args) {
            try {
                String action = op.getName();
                if ("tick".equals(action)) return null;
                if ("hashCode".equals(action)) return System.identityHashCode(proxy);
                if ("equals".equals(action)) return proxy == args[0];
                if ("toString".equals(action)) return "BlockHarbor Retro skins";
                Object bridge = args[0];
                synchronized (sessions) {
                    Session session = sessions.get(bridge);
                    if ("bridgeClosed".equals(action)) {
                        if (session != null) sessions.remove(bridge).closed = true;
                    } else if ("bridgeReady".equals(action)) {
                        if (session != null || sessions.size() >= 32 || (Long) dedicated.invoke(bridge) != 0L) return null;
                        UUID peer = (UUID) identity.invoke(null, remote.invoke(bridge));
                        Session opened = new Session(peer);
                        sessions.put(bridge, opened);
                        // Public challenge only. No nickname or pixels before a
                        // compatible reply AND a fresh launcher consent check.
                        Object packet = hello.invoke(null, id.invoke(bridge), opened.challenge);
                        sendHello.invoke(runtime.invoke(null), bridge, packet);
                    } else if ("accept".equals(action) && session != null) {
                        accept(bridge, session, (Byte) args[1], (byte[]) args[2]);
                    }
                }
            } catch (Exception | LinkageError ignored) {
                // A cosmetic handoff must never break the Steam worker.
            }
            return null;
        }

        private void accept(Object bridge, Session session, byte type, byte[] payload) {
            if (payload == null || payload.length < HEADER) return;
            if (type == 10 && !session.requested && payload.length == HEADER &&
                    Arrays.equals(MAGIC, Arrays.copyOf(payload, MAGIC.length))) {
                session.requested = true;
                byte[] challenge = payload.clone();
                io.execute(() -> respond(bridge, session, challenge, 0));
            } else if (type == 11 && !session.received && (payload.length == HEADER + EMPTY ||
                    payload.length == HEADER + FULL) && Arrays.equals(session.challenge, Arrays.copyOf(payload, HEADER))) {
                session.received = true;
                byte[] frame = Arrays.copyOfRange(payload, HEADER, payload.length);
                io.execute(() -> {
                    if (session.closed) return;
                    try {
                        Path temp = Files.createTempFile(mail, "incoming-", ".tmp");
                        try {
                            Files.write(temp, frame, LinkOption.NOFOLLOW_LINKS);
                            Files.move(temp, mail.resolve("in" + session.suffix));
                        } finally {
                            Files.deleteIfExists(temp);
                        }
                    } catch (Exception ignored) {}
                });
            }
        }

        private void respond(Object bridge, Session session, byte[] challenge, int attempt) {
            if (session.closed) return;
            try {
                if (attempt == 0) Files.createFile(mail.resolve("ask" + session.suffix));
                Path source = mail.resolve("out" + session.suffix);
                if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)) {
                    if (attempt < 80)
                        io.schedule(() -> respond(bridge, session, challenge, attempt + 1), 25, TimeUnit.MILLISECONDS);
                    return;
                }
                byte[] frame;
                try (InputStream stream = Files.newInputStream(source, LinkOption.NOFOLLOW_LINKS)) {
                    frame = read(stream, FULL);
                }
                Files.deleteIfExists(source);
                if (session.closed || (frame.length != EMPTY && frame.length != FULL)) return;
                byte[] payload = Arrays.copyOf(challenge, HEADER + frame.length);
                System.arraycopy(frame, 0, payload, HEADER, frame.length);
                Object packet = data.invoke(null, id.invoke(bridge), payload);
                sendData.invoke(runtime.invoke(null), bridge, packet, true);
            } catch (Exception | LinkageError ignored) {}
        }
    }
}
