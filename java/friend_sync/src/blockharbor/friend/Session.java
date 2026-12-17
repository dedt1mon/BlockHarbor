package blockharbor.friend;

import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.math.BigInteger;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.Executor;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** A per-JVM loopback exchange. No paths, mod files or arbitrary commands cross this interface. */
final class Session {
    private static final Pattern ADDRESS = Pattern.compile("s-[1-9a-z][0-9a-z]{0,12}-(?:0|[1-9a-z][0-9a-z]{0,24})\\.steam");
    private final InetSocketAddress local;
    private final String key;
    private final boolean resume;
    private volatile Game game;
    private boolean started;

    Session(String port, String key, boolean resume) throws IOException {
        if (key == null || !key.matches("[0-9a-f]{64}") || port == null || !port.matches("[1-9][0-9]{3,4}"))
            throw new IllegalArgumentException();
        int number = Integer.parseInt(port);
        if (number < 1024 || number > 65535) throw new IllegalArgumentException();
        this.local = new InetSocketAddress(InetAddress.getByAddress(new byte[]{127,0,0,1}), number);
        this.key = key;
        this.resume = resume;
    }

    static boolean valid(String endpoint) {
        if (endpoint == null || !ADDRESS.matcher(endpoint).matches()) return false;
        int sep = endpoint.indexOf('-', 2);
        BigInteger account = new BigInteger(endpoint.substring(2, sep), 36);
        return account.shiftRight(32).equals(BigInteger.valueOf(0x01100001L)) && account.intValue() != 0
                && new BigInteger(endpoint.substring(sep+1, endpoint.length()-6), 36).bitLength() <= 128;
    }

    private String request(String message) throws IOException {
        try (Socket socket = new Socket(Proxy.NO_PROXY)) {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            socket.connect(local, 2000);
            socket.getOutputStream().write((key + " " + message + "\n").getBytes(StandardCharsets.US_ASCII));
            InputStream in = socket.getInputStream();
            StringBuilder response = new StringBuilder();
            while (response.length() < 80) {
                long left = deadline - System.nanoTime();
                if (left <= 0) break;
                socket.setSoTimeout((int)Math.max(1, TimeUnit.NANOSECONDS.toMillis(left)));
                int c = in.read();
                if (c == '\n') return response.toString();
                if (c < 32 || c > 126) break;
                response.append((char)c);
            }
            return "";
        }
    }

    synchronized void observe(ClassLoader loader) {
        if (started) return;
        started = true;
        Thread monitor = new Thread(() -> {
            try {
                // Resolve the mod API off the class-loading thread.
                Thread.sleep(500);
                Game api = new Game(loader);
                game = api;
                monitor(api);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            } catch (Exception | LinkageError ignored) {
                // This client does not expose the expected 0.3.8 API.
            }
        }, "BlockHarbor friend sessions");
        monitor.setDaemon(true);
        monitor.start();
    }

    private void monitor(Game api) throws Exception {
        long expiry = System.nanoTime() + TimeUnit.MINUTES.toNanos(8);
        Object title = null;
        long first = 0;
        boolean pending = resume;
        for (;;) {
            try {
                String opened = api.host();
                if (opened != null) {
                    pending = false;
                    request("HOST " + opened);
                } else if (pending) {
                    Object client = api.client.invoke(null);
                    Object screen = client == null ? null : api.screen.invoke(null, client);
                    long now = System.nanoTime();
                    if (now >= expiry || title != null && screen != title
                            || client != null && api.level.get(client) != null
                            || screen != null && !api.title.isInstance(screen)) {
                        pending = false;
                    } else if (screen != null && title == null) {
                        title = screen;
                        first = now;
                    } else if (title != null && now - first >= TimeUnit.SECONDS.toNanos(31)) {
                        pending = false;
                    } else if (title != null && now - first >= TimeUnit.SECONDS.toNanos(1)) {
                        String reply = request("TITLE");
                        pending = "WAIT".equals(reply);
                        if (reply.startsWith("JOIN ") && valid(reply.substring(5)))
                            api.rejoin(client, title, reply.substring(5));
                    }
                }
            } catch (IOException transientFailure) {
                // Check screen and game identity again before the next short-lived request.
            } catch (ReflectiveOperationException | RuntimeException ignored) {
                pending = false;
            }
            Thread.sleep(pending ? 150 : 1000);
        }
    }

    // e4steam resolves a selected world on Minecraft's connecting worker thread.
    // The game can still cancel, close, or switch screens while the launcher checks.
    void beforeConnect(Object address) throws Exception {
        Game api = game;
        if (api == null || address == null || address.getClass() != api.invite.getDeclaringClass()
                || Boolean.TRUE.equals(api.probe.invoke(null))) return;
        Object client = api.client.invoke(null);
        if (client == null || api.level.get(client) != null) return;
        Object screen = api.screen.invoke(null, client);
        if (!api.connect.isInstance(screen)) return;
        String endpoint = (String)api.invite.invoke(address);
        if (!valid(endpoint)) return;
        String nonce = UUID.randomUUID().toString().replace("-", "");
        String query = "JOIN " + nonce + " " + endpoint;
        long end = System.nanoTime() + TimeUnit.MINUTES.toNanos(21);
        boolean waiting = false;
        try {
            while (System.nanoTime() < end && !Thread.currentThread().isInterrupted()
                    && api.client.invoke(null) == client && api.level.get(client) == null
                    && api.screen.invoke(null, client) == screen) {
                waiting = true;
                String answer = request(query);
                if (!"WAIT".equals(answer)) {
                    waiting = !"PASS".equals(answer);
                    return;
                }
                Thread.sleep(200);
            }
        } finally {
            // Revoke this exact selection before returning to the original connection resolver.
            if (waiting) request("CANCEL " + nonce);
        }
    }

    /** Use public entry points in the game's loader. Support Mojang, SRG and intermediary names. */
    private static final class Game {
        final Field session, state, level;
        final Method client, screen, address, invite, probe, accept;
        final Class<?> connect, title;

        Game(ClassLoader loader) throws ReflectiveOperationException {
            Class<?> mod = loader.loadClass("link.e4steam.E4steamClient");
            Class<?> ui = loader.loadClass("link.e4steam.MinecraftUiCompat");
            Class<?> host = loader.loadClass("link.e4steam.steam.SteamSession");
            session = mod.getField("session");
            state = host.getField("state");
            address = host.getMethod("address");
            invite = loader.loadClass("link.e4steam.steam.SteamAddress").getMethod("inviteString");
            probe = loader.loadClass("link.e4steam.steam.SteamResolverContext").getMethod("isStatusProbe");
            accept = mod.getMethod("acceptDirectSteamInvite", String.class, String.class);
            if (session.getType() != host || address.getReturnType() != invite.getDeclaringClass())
                throw new IllegalArgumentException();
            Method current = null;
            for (Method method : ui.getMethods())
                if ("currentScreen".equals(method.getName()) && method.getParameterCount() == 1) current = method;
            if (current == null) throw new NoSuchMethodException();
            screen = current;
            Class<?> mc = screen.getParameterTypes()[0];
            boolean yarn = "net.minecraft.class_310".equals(mc.getName());
            if (!yarn && !"net.minecraft.client.Minecraft".equals(mc.getName()))
                throw new IllegalArgumentException();
            connect = loader.loadClass(yarn ? "net.minecraft.class_412" : "net.minecraft.client.gui.screens.ConnectScreen");
            title = loader.loadClass(yarn ? "net.minecraft.class_442" : "net.minecraft.client.gui.screens.TitleScreen");
            Method accessor;
            Field world;
            try {
                accessor = mc.getMethod(yarn ? "method_1551" : "getInstance");
                world = mc.getField(yarn ? "field_1687" : "level");
            } catch (NoSuchMethodException | NoSuchFieldException srg) {
                accessor = mc.getMethod("m_91087_");
                world = mc.getField("f_91073_");
            }
            client = accessor;
            level = world;
        }

        String host() throws ReflectiveOperationException {
            Object current = session.get(null);
            if (current == null) return null;
            Object status = state.get(current);
            if (!(status instanceof Enum) || !"STARTED".equals(((Enum<?>)status).name())) return null;
            Object target = address.invoke(current);
            if (target == null) return null;
            String endpoint = (String)invite.invoke(target);
            return valid(endpoint) && session.get(null) == current && state.get(current) == status ? endpoint : null;
        }

        void rejoin(Object mc, Object titleScreen, String endpoint) {
            if (!(mc instanceof Executor)) return;
            ((Executor)mc).execute(() -> {
                try {
                    if (client.invoke(null) == mc && level.get(mc) == null && screen.invoke(null, mc) == titleScreen
                            && host() == null)
                        accept.invoke(null, endpoint, "Steam");
                } catch (Exception | LinkageError ignored) {
                    // Never retry or replace the current screen on failure.
                }
            });
        }
    }
}
